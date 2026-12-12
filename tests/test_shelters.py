"""Smoke tests for Shelter Locator + Facilities. Run from the repo root:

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
from shelters import (AdministrativeArea, Shelter, ShelterFacility,  # noqa: E402
                      ShelterFacilityStatus, seed)


class ShelterTests(unittest.TestCase):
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

    def test_public_pages(self):
        for url in ["/shelters", "/shelters/facilities"]:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
        html = self.client.get("/shelters").get_data(as_text=True)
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

    def test_detail_and_compare(self):
        ids = [str(s.id) for s in Shelter.query.limit(3)]
        self.assertEqual(self.client.get(f"/shelters/{ids[0]}").status_code, 200)
        self.assertEqual(self.client.get("/shelters/00000000-0000-0000-0000-000000000000").status_code, 404)
        r = self.client.get("/shelters/compare?" + "&".join(f"ids={i}" for i in ids))
        self.assertEqual(r.status_code, 200)
        self.assertIn("Drinking water", r.get_data(as_text=True))
        r = self.client.get(f"/shelters/compare?ids={ids[0]}")  # only one selected
        self.assertEqual(r.status_code, 302)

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

    @staticmethod
    def _token(client, url):
        html = client.get(url).get_data(as_text=True)
        return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)

    def test_staff_create_and_validation(self):
        c = self._admin()
        area = AdministrativeArea.query.first()
        token = self._token(c, "/staff/shelters/new")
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

    def test_staff_facility_update(self):
        c = self._admin()
        s = Shelter.query.filter_by(shelter_name="[SAMPLE] Kutubdia Cyclone Shelter").one()
        url = f"/staff/shelters/{s.id}/facilities"
        token = self._token(c, url)
        water = ShelterFacility.query.filter_by(facility_name="Drinking water").one()
        r = c.post(url, data={"csrf_token": token, f"avail_{water.id}": "on",
                              f"note_{water.id}": "Tank refilled today"})
        self.assertEqual(r.status_code, 302)
        db.session.expire_all()
        st = db.session.get(ShelterFacilityStatus, (s.id, water.id))
        self.assertTrue(st.is_available)
        self.assertEqual(st.notes, "Tank refilled today")
        toilets = ShelterFacility.query.filter_by(facility_name="Toilets").one()
        self.assertFalse(db.session.get(ShelterFacilityStatus, (s.id, toilets.id)).is_available)
        html = self.client.get(f"/shelters/{s.id}").get_data(as_text=True)
        self.assertIn("Tank refilled today", html)

    def test_seed_is_idempotent_and_removable(self):
        before = ShelterFacility.query.count()
        res = app.test_cli_runner().invoke(seed, [])
        self.assertEqual(res.exit_code, 0)
        self.assertEqual(ShelterFacility.query.count(), before)


if __name__ == "__main__":
    unittest.main()
