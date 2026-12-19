"""Tests for Shelter Capacity Management. Run: python -m unittest tests.test_capacity -v
Uses a throw-away SQLite file, never the shared database."""
import os
import re
import tempfile
import unittest
import uuid
from datetime import timedelta

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["DATABASE_URL"] = "sqlite:///" + _tmp.name.replace("\\", "/")
os.environ["SECRET_KEY"] = "test-key"

from app import app, db  # noqa: E402
from capacity import CapacityHistory  # noqa: E402
from shelters import Shelter, seed, utcnow  # noqa: E402


class CapacityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config["TESTING"] = True
        cls.ctx = app.app_context()
        cls.ctx.push()
        db.create_all()
        assert app.test_cli_runner().invoke(seed, ["--sample-data"], input="y\n").exit_code == 0
        cls.sid = str(Shelter.query.order_by(Shelter.shelter_name).first().id)

    @classmethod
    def tearDownClass(cls):
        db.session.remove()
        db.engine.dispose()
        cls.ctx.pop()
        os.unlink(_tmp.name)

    def setUp(self):  # every test starts from "never updated"
        CapacityHistory.query.delete()
        Shelter.query.update({"current_occupancy": 0})
        db.session.commit()

    def shelter(self):
        db.session.expire_all()
        return db.session.get(Shelter, uuid.UUID(self.sid))

    def admin(self):
        c = app.test_client()
        with c.session_transaction() as s:
            s.update(user_id=1, user_name="Admin", user_role="admin")
        return c

    def post(self, c, **data):
        url = f"/staff/capacity/{self.sid}"
        token = re.search(r'name="csrf_token" value="([^"]+)"', c.get(url).get_data(as_text=True))[1]
        return c.post(url, data=dict(csrf_token=token, **data), follow_redirects=True).get_data(as_text=True)

    def test_staff_only_and_csrf(self):
        anon = app.test_client()
        for url in ("/staff/capacity", f"/staff/capacity/{self.sid}"):
            self.assertEqual(anon.get(url).status_code, 302)
        self.assertEqual(self.admin().post(f"/staff/capacity/{self.sid}", data={}).status_code, 400)

    def test_never_updated_is_not_called_current(self):
        page = app.test_client().get("/shelters").get_data(as_text=True)
        self.assertIn("not yet confirmed by staff", page)
        self.assertIn("does not guarantee a place", page)

    def test_validation(self):
        c = self.admin()
        for total, occ, msg in (("100", "101", "cannot be more"), ("abc", "1", "whole number"),
                                ("0", "0", "whole number"), ("50", "-1", "whole number")):
            self.assertIn(msg, self.post(c, total_capacity=total, current_occupancy=occ))
        self.assertEqual(CapacityHistory.query.count(), 0)

    def test_update_calculates_remaining_and_records_history(self):
        self.assertIn("Capacity saved: 70 of 100", self.post(self.admin(), total_capacity="100", current_occupancy="30"))
        s = self.shelter()
        self.assertEqual((s.total_capacity, s.current_occupancy), (100, 30))
        self.assertEqual(CapacityHistory.query.filter_by(shelter_id=s.id).count(), 1)
        detail = app.test_client().get(f"/shelters/{self.sid}").get_data(as_text=True)
        self.assertIn("<strong>70</strong> of 100 places remaining", detail)
        self.assertIn("Capacity updated", detail)

    def test_full_and_stale_wording(self):
        self.post(self.admin(), total_capacity="100", current_occupancy="100")
        self.assertIn("full when last updated", app.test_client().get(f"/shelters/{self.sid}").get_data(as_text=True))
        CapacityHistory.query.update({"recorded_at": utcnow() - timedelta(hours=30)})
        db.session.commit()
        self.assertIn("May be out of date", app.test_client().get(f"/shelters/{self.sid}").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
