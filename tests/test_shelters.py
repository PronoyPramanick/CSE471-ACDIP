"""Smoke tests for the Shelter Locator. Run from the repo root:

    python -m unittest tests.test_shelters -v

Uses a throw-away SQLite file, never the shared Neon database.
"""
import os
import re
import tempfile
import unittest

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["DATABASE_URL"] = "sqlite:///" + _tmp.name.replace("\\", "/")
os.environ["SECRET_KEY"] = "test-key"

from app import app, db  # noqa: E402
from shelters import AdministrativeArea, Shelter, seed  # noqa: E402


class ShelterLocatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config["TESTING"] = True
        cls.ctx = app.app_context()
        cls.ctx.push()
        db.create_all()
        result = app.test_cli_runner().invoke(seed, ["--sample-data"], input="y\n")
        assert result.exit_code == 0, result.output
        cls.client = app.test_client()

    @classmethod
    def tearDownClass(cls):
        db.session.remove()
        db.engine.dispose()
        cls.ctx.pop()
        os.unlink(_tmp.name)

    def test_public_list(self):
        r = self.client.get("/shelters")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("Kutubdia Cyclone Shelter", html)
        self.assertIn("Verified:", html)

    def test_filter_and_search(self):
        area = AdministrativeArea.query.filter_by(area_name="Barguna").one()
        html = self.client.get(f"/shelters?district={area.id}").get_data(as_text=True)
        self.assertIn("Barguna Multipurpose", html)
        self.assertNotIn("Kutubdia", html)
        html = self.client.get("/shelters?q=teknaf").get_data(as_text=True)
        self.assertIn("Teknaf", html)
        self.assertNotIn("Barguna Multipurpose", html)
        # junk input must not crash
        self.assertEqual(self.client.get("/shelters?district=not-a-uuid&q=%25_").status_code, 200)

    def test_detail(self):
        sid = str(Shelter.query.first().id)
        self.assertEqual(self.client.get(f"/shelters/{sid}").status_code, 200)
        self.assertEqual(self.client.get("/shelters/00000000-0000-0000-0000-000000000000").status_code, 404)

    def test_staff_pages_need_admin(self):
        for url in ["/staff/shelters", "/staff/shelters/new"]:
            self.assertEqual(self.client.get(url).status_code, 302)
        with self.client.session_transaction() as s:
            s.update(user_id=1, user_name="C", user_role="citizen")
        r = self.client.get("/staff/shelters")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/shelters", r.headers["Location"])

    def _admin(self):
        c = app.test_client()
        with c.session_transaction() as s:
            s.update(user_id=1, user_name="Admin", user_role="admin")
        return c

    def test_staff_create_and_validation(self):
        c = self._admin()
        area = AdministrativeArea.query.first()
        html = c.get("/staff/shelters/new").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        # missing token is rejected
        self.assertEqual(c.post("/staff/shelters/new", data={"shelter_name": "X"}).status_code, 400)
        bad = c.post("/staff/shelters/new", data={
            "csrf_token": token, "shelter_name": "Bad", "address_text": "A",
            "area_id": str(area.id), "total_capacity": "200", "latitude": "95", "longitude": "90"})
        self.assertEqual(bad.status_code, 200)
        self.assertIn("Latitude must be between", bad.get_data(as_text=True))
        half = c.post("/staff/shelters/new", data={
            "csrf_token": token, "shelter_name": "Half", "address_text": "A",
            "area_id": str(area.id), "total_capacity": "200", "latitude": "22.1"})
        self.assertIn("both latitude and longitude", half.get_data(as_text=True))
        ok = c.post("/staff/shelters/new", data={
            "csrf_token": token, "shelter_name": "New Test Shelter", "address_text": "Somewhere",
            "area_id": str(area.id), "total_capacity": "200", "latitude": "23.8103",
            "longitude": "90.4125", "mark_verified": "on"})
        self.assertEqual(ok.status_code, 302)
        s = Shelter.query.filter_by(shelter_name="New Test Shelter").one()
        self.assertEqual(s.information_status, "verified")
        self.assertIsNotNone(s.last_verified_at)
        self.assertEqual((s.total_capacity, s.current_occupancy), (200, 0))
        # capacity is required and must be a sensible whole number
        for bad_capacity in ("", "0", "abc", "-5", "2000000"):
            r = c.post("/staff/shelters/new", data={
                "csrf_token": token, "shelter_name": "Cap", "address_text": "A",
                "area_id": str(area.id), "total_capacity": bad_capacity})
            self.assertEqual(r.status_code, 200, bad_capacity)
            self.assertIn("Total capacity must be", r.get_data(as_text=True))

    def test_seed_is_idempotent(self):
        before = Shelter.query.count()
        res = app.test_cli_runner().invoke(seed, ["--sample-data"], input="y\n")
        self.assertEqual(res.exit_code, 0)
        self.assertEqual(Shelter.query.count(), before)


if __name__ == "__main__":
    unittest.main()
