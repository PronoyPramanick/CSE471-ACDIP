"""Tests for Relief Distribution Management. Run from the repo root:

    python -m unittest tests.test_distribution -v

Uses a throw-away SQLite file, never the shared Neon database.
"""
import os
import re
import tempfile
import unittest
from datetime import timedelta
from decimal import Decimal

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["DATABASE_URL"] = "sqlite:///" + _tmp.name.replace("\\", "/")
os.environ["SECRET_KEY"] = "test-key"

from app import User, app, db  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402


@event.listens_for(Engine, "connect")
def _foreign_keys_on(dbapi_connection, _record):
    """Make SQLite enforce foreign keys like PostgreSQL does."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


from damage import Area  # noqa: E402
from distribution import (ReliefDistribution, ReliefDistributionItem,  # noqa: E402
                          ReliefOrganization, _today, seed as dist_seed)
from inventory import (InventoryBalance, InventoryLocation, InventoryTransaction,  # noqa: E402
                       ReliefItem, seed as inv_seed)


def qty(loc, item):
    db.session.expire_all()
    return Decimal(db.session.get(InventoryBalance, (loc.id, item.id)).quantity)


class DistributionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config["TESTING"] = True
        cls.ctx = app.app_context()
        cls.ctx.push()
        db.create_all()
        db.session.add(User(id=1, name="Admin", email="admin@example.test", password_hash="x", role="admin"))
        db.session.add(Area(area_name="Testville", area_type="district", is_active=True))
        db.session.add(ReliefOrganization(organization_name="Test Red Crescent"))
        db.session.commit()
        r = app.test_cli_runner().invoke(inv_seed, ["--sample-data"], input="y\n")
        assert r.exit_code == 0, r.output

    @classmethod
    def tearDownClass(cls):
        db.session.remove()
        db.drop_all()
        cls.ctx.pop()

    def setUp(self):
        self.client = app.test_client()

    def _admin(self):
        c = app.test_client()
        with c.session_transaction() as s:
            s.update(user_id=1, user_name="Admin", user_role="admin")
        return c

    @staticmethod
    def _token(client):
        html = client.get("/staff/distributions/new").get_data(as_text=True)
        return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)

    def _ctx(self):
        loc = InventoryLocation.query.filter_by(location_name="[SAMPLE] Central Relief Warehouse").one()
        food = ReliefItem.query.filter_by(item_name="Food packs").one()
        water = ReliefItem.query.filter_by(item_name="Drinking water").one()
        return loc, food, water, Area.query.first()

    def _post(self, c, area, **lines):
        data = {"csrf_token": self._token(c), "area_id": str(area.id),
                "distribution_date": _today().isoformat(), "responsible_team": "Ward 5 team"}
        data.update(lines)
        return c.post("/staff/distributions/new", data=data)

    # ---- access ----
    def test_staff_only(self):
        for url in ["/staff/distributions", "/staff/distributions/new", "/staff/distributions/compare"]:
            self.assertEqual(self.client.get(url).status_code, 302, url)
        with self.client.session_transaction() as s:
            s.update(user_id=2, user_name="C", user_role="citizen")
        self.assertEqual(self.client.get("/staff/distributions").status_code, 302)
        self.assertEqual(self.client.post("/staff/distributions/new", data={}).status_code, 302)

    def test_pages_render(self):
        c = self._admin()
        for url in ["/staff/distributions", "/staff/distributions/new", "/staff/distributions/compare",
                    "/staff/distributions?area=bad&item=bad&from=x&to=y",
                    "/staff/distributions/compare?area=bad&from=2020-01-01&to=2030-01-01"]:
            self.assertEqual(c.get(url).status_code, 200, url)
        self.assertEqual(c.get("/staff/distributions/00000000-0000-0000-0000-000000000000").status_code, 404)
        self.assertEqual(c.get("/staff/distributions/not-a-uuid").status_code, 404)

    # ---- the main rules ----
    def test_record_deducts_stock_in_one_go(self):
        c = self._admin()
        loc, food, water, area = self._ctx()
        food0, water0 = qty(loc, food), qty(loc, water)
        tx0 = InventoryTransaction.query.count()
        r = self._post(c, area, item_0=str(food.id), location_0=str(loc.id), quantity_0="10",
                       item_1=str(water.id), location_1=str(loc.id), quantity_1="25.5",
                       organization_id=str(ReliefOrganization.query.first().id))
        self.assertEqual(r.status_code, 302, r.get_data(as_text=True)[:500])
        self.assertEqual(qty(loc, food), food0 - 10)
        self.assertEqual(qty(loc, water), water0 - Decimal("25.5"))
        d = ReliefDistribution.query.filter_by(responsible_team="Ward 5 team").one()
        self.assertEqual(len(d.lines), 2)
        self.assertIsNotNone(d.recorded_by)
        self.assertIsNotNone(d.responsible_organization_id)
        self.assertEqual(InventoryTransaction.query.count(), tx0 + 2)
        t = InventoryTransaction.query.filter_by(reference_text=d.distribution_code).first()
        self.assertEqual(t.transaction_type, "stock_out")
        self.assertIn(d.distribution_code, c.get("/staff/distributions").get_data(as_text=True))
        self.assertIn("Ward 5 team", c.get(f"/staff/distributions/{d.id}").get_data(as_text=True))

    def test_cannot_distribute_more_than_available(self):
        c = self._admin()
        loc, food, water, area = self._ctx()
        food0, count0 = qty(loc, food), ReliefDistribution.query.count()
        r = self._post(c, area, item_0=str(food.id), location_0=str(loc.id), quantity_0=str(food0 + 1))
        self.assertEqual(r.status_code, 200)
        self.assertIn("Not enough stock", r.get_data(as_text=True))
        self.assertEqual(qty(loc, food), food0)
        self.assertEqual(ReliefDistribution.query.count(), count0)

    def test_all_or_nothing(self):
        """Line 1 is fine, line 2 is too big: line 1's deduction must be undone too."""
        c = self._admin()
        loc, food, water, area = self._ctx()
        food0, water0 = qty(loc, food), qty(loc, water)
        tx0, count0 = InventoryTransaction.query.count(), ReliefDistribution.query.count()
        r = self._post(c, area, item_0=str(food.id), location_0=str(loc.id), quantity_0="5",
                       item_1=str(water.id), location_1=str(loc.id), quantity_1=str(water0 + 1))
        self.assertIn("Drinking water", r.get_data(as_text=True))
        self.assertEqual(qty(loc, food), food0)
        self.assertEqual(qty(loc, water), water0)
        self.assertEqual(InventoryTransaction.query.count(), tx0)
        self.assertEqual(ReliefDistribution.query.count(), count0)

    def test_same_item_twice_is_added_up(self):
        c = self._admin()
        loc, food, water, area = self._ctx()
        half = qty(loc, food) / 2 + 1       # each line alone is fine, together they are too much
        before = qty(loc, food)
        r = self._post(c, area, item_0=str(food.id), location_0=str(loc.id), quantity_0=str(half),
                       item_1=str(food.id), location_1=str(loc.id), quantity_1=str(half))
        self.assertIn("Not enough stock", r.get_data(as_text=True))
        self.assertEqual(qty(loc, food), before)

    def test_validation(self):
        c = self._admin()
        loc, food, water, area = self._ctx()
        count0 = ReliefDistribution.query.count()
        good = dict(item_0=str(food.id), location_0=str(loc.id), quantity_0="1")
        self.assertEqual(c.post("/staff/distributions/new", data=good).status_code, 400)   # no CSRF token
        cases = {
            "no lines": ({}, "at least one item line"),
            "partial line": ({"item_0": str(food.id)}, "choose an item and a storage location"),
            "zero": ({**good, "quantity_0": "0"}, "greater than zero"),
            "negative": ({**good, "quantity_0": "-4"}, "greater than zero"),
            "text": ({**good, "quantity_0": "abc"}, "must be a number"),
            "decimals": ({**good, "quantity_0": "1.2345"}, "3 decimal places"),
            "no team": ({**good, "responsible_team": " "}, "Responsible team is required"),
            "bad date": ({**good, "distribution_date": "2026-13-45"}, "Enter the distribution date"),
            "future": ({**good, "distribution_date": (_today() + timedelta(days=30)).isoformat()}, "future"),
            "bad org": ({**good, "organization_id": "zzz"}, "valid responsible organisation"),
        }
        for name, (extra, message) in cases.items():
            r = self._post(c, area, **extra)
            if name == "no team":
                r = c.post("/staff/distributions/new", data={
                    "csrf_token": self._token(c), "area_id": str(area.id),
                    "distribution_date": _today().isoformat(), "responsible_team": " ", **good})
            self.assertEqual(r.status_code, 200, name)
            self.assertIn(message, r.get_data(as_text=True), name)
        self.assertEqual(ReliefDistribution.query.count(), count0)

    def test_compare_page_numbers(self):
        c = self._admin()
        html = c.get("/staff/distributions/compare").get_data(as_text=True)
        self.assertIn("Food packs", html)
        self.assertIn("Distributed by area", html)

    # ---- sample data (run last: name sorts after the others) ----
    def test_zz_sample_data_and_removal_order(self):
        runner = app.test_cli_runner()
        r = runner.invoke(dist_seed, ["--sample-data"], input="y\n")
        self.assertEqual(r.exit_code, 0, r.output)
        self.assertEqual(ReliefDistribution.query.filter(
            ReliefDistribution.distribution_code.like("SAMPLE-DST-%")).count(), 2)
        again = runner.invoke(dist_seed, ["--sample-data"], input="y\n")       # safe to repeat
        self.assertIn("Sample distributions added: 0", again.output)
        # inventory samples cannot go while distributions use them (friendly message, nothing lost)
        blocked = runner.invoke(inv_seed, ["--remove-sample"])
        self.assertIn("distribution seed --remove-sample", blocked.output)
        self.assertGreater(InventoryLocation.query.filter(
            InventoryLocation.location_name.like("[SAMPLE]%")).count(), 0)
        self.assertEqual(runner.invoke(dist_seed, ["--remove-sample"]).exit_code, 0)
        # distributions recorded by the other tests also use the sample warehouse
        for d in ReliefDistribution.query.all():
            db.session.delete(d)
        db.session.commit()
        self.assertEqual(ReliefDistributionItem.query.count(), 0)
        done = runner.invoke(inv_seed, ["--remove-sample"])
        self.assertIn("Removed 2 sample location", done.output)


if __name__ == "__main__":
    unittest.main()
