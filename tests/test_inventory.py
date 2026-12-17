"""Tests for Relief Resource Inventory. Run from the repo root:

    python -m unittest tests.test_inventory -v

Uses a throw-away SQLite file, never the shared Neon database.
"""
import os
import re
import tempfile
import unittest
from decimal import Decimal

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["DATABASE_URL"] = "sqlite:///" + _tmp.name.replace("\\", "/")
os.environ["SECRET_KEY"] = "test-key"

from app import User, app, db  # noqa: E402
from damage import Area  # noqa: E402
from inventory import (InventoryBalance, InventoryLocation, InventoryTransaction,  # noqa: E402
                       ReliefItem, StockError, apply_stock_change, parse_quantity, seed,
                       stock_status)


class InventoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config["TESTING"] = True
        cls.ctx = app.app_context()
        cls.ctx.push()
        db.create_all()
        db.session.add(User(id=1, name="Admin", email="admin@example.test",
                            password_hash="x", role="admin"))
        db.session.add(Area(area_name="Testville", area_type="district", is_active=True))
        db.session.commit()
        r = app.test_cli_runner().invoke(seed, ["--sample-data"], input="y\n")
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
    def _token(client, url):
        html = client.get(url).get_data(as_text=True)
        return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)

    # ---- seed ----
    def test_seed_data(self):
        names = {i.item_name for i in ReliefItem.query.all()}
        self.assertTrue({"Food packs", "Drinking water", "Medicine kits", "Blankets", "Tents"} <= names)
        self.assertEqual(InventoryLocation.query.filter(
            InventoryLocation.location_name.like("[SAMPLE]%")).count(), 2)
        self.assertGreater(InventoryTransaction.query.count(), 0)

    # ---- pure helpers ----
    def test_status_thresholds(self):
        self.assertEqual(stock_status(0, 10), "out")
        self.assertEqual(stock_status(10, 10), "low")
        self.assertEqual(stock_status("10.001", 10), "ok")
        self.assertEqual(stock_status(5, 0), "ok")   # threshold 0 = no warning

    def test_parse_quantity(self):
        self.assertEqual(parse_quantity("12.5"), Decimal("12.5"))
        for bad in ["", "abc", "0", "-1", "NaN", "Infinity", "1.2345", "1e20", "100000000000"]:
            with self.assertRaises(StockError, msg=bad):
                parse_quantity(bad)
        self.assertEqual(parse_quantity("0", allow_zero=True), 0)

    # ---- stock rules ----
    def _pair(self):
        item = ReliefItem.query.filter_by(item_name="Tents").one()
        loc = InventoryLocation.query.filter_by(location_name="[SAMPLE] Coastal Storage Hub").one()
        return loc, item

    def test_cannot_go_negative(self):
        loc, item = self._pair()
        bal = db.session.get(InventoryBalance, (loc.id, item.id))
        before, tx_before = bal.quantity, InventoryTransaction.query.count()
        with self.assertRaises(StockError):
            apply_stock_change(loc.id, item.id, -(Decimal(before) + 1), "stock_out")
        db.session.rollback()
        self.assertEqual(db.session.get(InventoryBalance, (loc.id, item.id)).quantity, before)
        self.assertEqual(InventoryTransaction.query.count(), tx_before)

    def test_remove_with_no_balance_row_refused(self):
        loc = InventoryLocation.query.filter_by(location_name="[SAMPLE] Coastal Storage Hub").one()
        item = ReliefItem(item_name="Rope", unit_name="metres", low_stock_threshold=0)
        db.session.add(item)
        db.session.commit()
        with self.assertRaises(StockError):
            apply_stock_change(loc.id, item.id, Decimal(-1), "stock_out")
        db.session.rollback()

    # ---- web ----
    def test_staff_only(self):
        for url in ["/staff/inventory", "/staff/inventory/stock", "/staff/inventory/history",
                    "/staff/inventory/items", "/staff/inventory/locations"]:
            self.assertEqual(self.client.get(url).status_code, 302, url)
        with self.client.session_transaction() as s:
            s.update(user_id=2, user_name="C", user_role="citizen")
        self.assertEqual(self.client.get("/staff/inventory").status_code, 302)
        r = self.client.post("/staff/inventory/stock", data={"quantity": "5"})
        self.assertEqual(r.status_code, 302)

    def test_pages_render_and_highlight_low(self):
        c = self._admin()
        for url in ["/staff/inventory", "/staff/inventory/stock", "/staff/inventory/history",
                    "/staff/inventory/items", "/staff/inventory/locations",
                    "/staff/inventory/items/new", "/staff/inventory/locations/new",
                    "/staff/inventory?status=attention", "/staff/inventory?location=bad&item=bad&status=zzz"]:
            self.assertEqual(c.get(url).status_code, 200, url)
        html = c.get("/staff/inventory").get_data(as_text=True)
        self.assertIn("Low stock", html)
        self.assertIn("Out of stock", html)
        only_low = c.get("/staff/inventory?status=low").get_data(as_text=True)
        self.assertNotIn("inv-status ok", only_low)
        self.assertEqual(c.get("/staff/inventory/items/00000000-0000-0000-0000-000000000000/edit").status_code, 404)

    def test_update_flow_and_validation(self):
        c = self._admin()
        loc, item = self._pair()
        token = self._token(c, "/staff/inventory/stock")
        base = {"csrf_token": token, "item_id": str(item.id), "location_id": str(loc.id)}
        self.assertEqual(c.post("/staff/inventory/stock", data={"quantity": "1"}).status_code, 400)  # no token
        before = db.session.get(InventoryBalance, (loc.id, item.id)).quantity

        r = c.post("/staff/inventory/stock", data={**base, "action": "remove", "quantity": "99999"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("Not enough stock", r.get_data(as_text=True))
        r = c.post("/staff/inventory/stock", data={**base, "action": "add", "quantity": "-3"})
        self.assertIn("greater than zero", r.get_data(as_text=True))
        db.session.expire_all()
        self.assertEqual(db.session.get(InventoryBalance, (loc.id, item.id)).quantity, before)

        r = c.post("/staff/inventory/stock", data={**base, "action": "add", "quantity": "8",
                                                    "reference_text": "DN-1"})
        self.assertEqual(r.status_code, 302)
        r = c.post("/staff/inventory/stock", data={**base, "action": "remove", "quantity": "3"})
        self.assertEqual(r.status_code, 302)
        db.session.expire_all()
        self.assertEqual(db.session.get(InventoryBalance, (loc.id, item.id)).quantity, Decimal(before) + 5)
        last = InventoryTransaction.query.order_by(InventoryTransaction.occurred_at.desc()).first()
        self.assertEqual(last.transaction_type, "stock_out")
        self.assertEqual(last.quantity, 3)
        self.assertIsNotNone(last.performed_by)

    def test_item_and_location_forms(self):
        c = self._admin()
        token = self._token(c, "/staff/inventory/items/new")
        dup = c.post("/staff/inventory/items/new", data={"csrf_token": token, "item_name": "tents",
                                                          "unit_name": "pieces", "low_stock_threshold": "5"})
        self.assertEqual(dup.status_code, 200)
        self.assertIn("already exists", dup.get_data(as_text=True))
        bad = c.post("/staff/inventory/items/new", data={"csrf_token": token, "item_name": "Lamps",
                                                          "unit_name": "pieces", "low_stock_threshold": "-4"})
        self.assertIn("cannot be negative", bad.get_data(as_text=True))
        ok = c.post("/staff/inventory/items/new", data={"csrf_token": token, "item_name": "Lamps",
                                                         "unit_name": "pieces", "low_stock_threshold": "15"})
        self.assertEqual(ok.status_code, 302)
        lamps = ReliefItem.query.filter_by(item_name="Lamps").one()
        self.assertEqual(lamps.low_stock_threshold, 15)
        edit = c.post(f"/staff/inventory/items/{lamps.id}/edit", data={
            "csrf_token": token, "item_name": "Lamps", "unit_name": "pieces", "low_stock_threshold": "30"})
        self.assertEqual(edit.status_code, 302)
        db.session.expire_all()
        self.assertEqual(ReliefItem.query.filter_by(item_name="Lamps").one().low_stock_threshold, 30)
        self.assertFalse(ReliefItem.query.filter_by(item_name="Lamps").one().is_active)  # box not ticked

        area = Area.query.first()
        t2 = self._token(c, "/staff/inventory/locations/new")
        self.assertEqual(c.post("/staff/inventory/locations/new", data={
            "csrf_token": t2, "location_name": "", "address_text": "x", "area_id": str(area.id)}).status_code, 200)
        self.assertEqual(c.post("/staff/inventory/locations/new", data={
            "csrf_token": t2, "location_name": "Depot A", "address_text": "Road 1",
            "area_id": str(area.id)}).status_code, 302)
        self.assertEqual(InventoryLocation.query.filter_by(location_name="Depot A").one().is_active, True)

    def test_zz_remove_sample(self):
        r = app.test_cli_runner().invoke(seed, ["--remove-sample"])
        self.assertEqual(r.exit_code, 0, r.output)
        self.assertEqual(InventoryLocation.query.filter(
            InventoryLocation.location_name.like("[SAMPLE]%")).count(), 0)


if __name__ == "__main__":
    unittest.main()
