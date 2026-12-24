"""Tests for Community Needs & Verified Help Board. Run from the repo root:

    python -m unittest tests.test_community -v

Uses a throw-away SQLite file, never the shared Neon database.
"""
import os
import tempfile
import unittest
from datetime import timedelta

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["DATABASE_URL"] = "sqlite:///" + _tmp.name.replace("\\", "/")
os.environ["SECRET_KEY"] = "test-key"

from werkzeug.security import generate_password_hash  # noqa: E402

from app import User, app, db  # noqa: E402
from community import CommunityNeed, CommunityNeedHistory  # noqa: E402
from damage import Area, now  # noqa: E402

TOKEN = "test-csrf-token"


class CommunityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config["TESTING"] = True
        cls.ctx = app.app_context()
        cls.ctx.push()
        db.create_all()
        cls.barguna = Area(area_name="Barguna", area_type="DISTRICT")
        cls.khulna = Area(area_name="Khulna", area_type="DISTRICT")
        admin = User(name="Admin", email="admin@example.com", role="admin",
                     password_hash=generate_password_hash("x"))
        db.session.add_all([cls.barguna, cls.khulna, admin])
        db.session.commit()
        cls.barguna_id, cls.khulna_id, cls.admin_id = str(cls.barguna.id), str(cls.khulna.id), admin.id

    @classmethod
    def tearDownClass(cls):
        db.session.remove()
        db.engine.dispose()
        cls.ctx.pop()
        os.unlink(_tmp.name)

    def setUp(self):
        CommunityNeedHistory.query.delete()
        CommunityNeed.query.delete()
        db.session.commit()

    # ---- helpers
    def client(self, role=None):
        c = app.test_client()
        with c.session_transaction() as s:
            s["csrf"] = TOKEN
            if role == "admin":
                s.update(user_id=self.admin_id, user_name="Admin", user_role="admin")
            elif role == "citizen":
                s.update(user_id=99, user_name="Citizen", user_role="citizen")
        return c

    def form(self, **over):
        data = {"csrf": TOKEN, "need_category": "FOOD", "area_id": self.barguna_id,
                "location_text": "Char Fasson primary school", "need_description": "Forty families need dry food for three days."}
        data.update(over)
        return {k: v for k, v in data.items() if v is not None}

    def make(self, status="PENDING", **over):
        fields = dict(reference_code=f"CN-T{CommunityNeed.query.count():08d}", need_category="FOOD",
                      area_id=self.barguna.id, location_text="Sadar road market",
                      need_description="Rice and lentils needed urgently.", review_status=status,
                      publicly_visible=status == "VERIFIED", submitted_at=now(),
                      verified_at=now() if status == "VERIFIED" else None)
        fields.update(over)
        need = CommunityNeed(**fields)
        db.session.add(need)
        db.session.commit()
        return need

    def review(self, c, need, **data):
        return c.post(f"/staff/community-needs/{need.id}", data={"csrf": TOKEN, **data},
                      follow_redirects=True).get_data(as_text=True)

    def reload(self, need):
        db.session.expire_all()
        return db.session.get(CommunityNeed, need.id)

    # ---- public pages
    def test_public_pages_load(self):
        c = self.client()
        for url in ("/community-needs", "/community-needs/submit", "/community-needs/track"):
            self.assertEqual(c.get(url).status_code, 200, url)
        html = c.get("/community-needs/submit").get_data(as_text=True)
        self.assertIn("does not guarantee", html)
        self.assertIn("Barguna", html)

    def test_submit_creates_pending_hidden_need(self):
        c = self.client()
        r = c.post("/community-needs/submit", data=self.form())
        self.assertEqual(r.status_code, 302)
        need = CommunityNeed.query.one()
        self.assertTrue(need.reference_code.startswith("CN-"))
        self.assertEqual((need.review_status, need.publicly_visible), ("PENDING", False))
        self.assertIn(need.reference_code, r.headers["Location"])
        self.assertEqual(CommunityNeedHistory.query.filter_by(community_need_id=need.id).count(), 1)
        page = c.get(r.headers["Location"]).get_data(as_text=True)
        self.assertIn("Your request was received", page)
        self.assertIn("Pending review", page)
        board = c.get("/community-needs").get_data(as_text=True)
        self.assertNotIn("Forty families", board)

    def test_submit_validation(self):
        c = self.client()
        bad = [
            self.form(need_category="WEAPONS"), self.form(need_category=None),
            self.form(area_id=None), self.form(area_id="not-a-uuid"),
            self.form(area_id="00000000-0000-0000-0000-000000000000"),
            self.form(location_text="abc"), self.form(need_description="short"),
            self.form(need_description="x" * 2001), self.form(location_text="y" * 501),
        ]
        for data in bad:
            r = c.post("/community-needs/submit", data=data)
            self.assertEqual(r.status_code, 200, data)
            self.assertIn("alert-danger", r.get_data(as_text=True))
        self.assertEqual(CommunityNeed.query.count(), 0)

    def test_submit_requires_csrf_token(self):
        c = self.client()
        data = self.form()
        del data["csrf"]
        self.assertEqual(c.post("/community-needs/submit", data=data).status_code, 400)
        self.assertEqual(CommunityNeed.query.count(), 0)

    def test_bot_trap_and_duplicate_submit(self):
        c = self.client()
        c.post("/community-needs/submit", data=self.form(website="http://spam.example"))
        self.assertEqual(CommunityNeed.query.count(), 0)
        first = c.post("/community-needs/submit", data=self.form())
        second = c.post("/community-needs/submit", data=self.form(location_text="  Char  Fasson primary school "))
        self.assertEqual(CommunityNeed.query.count(), 1)
        self.assertEqual(first.headers["Location"].split("?")[1].split("&")[0],
                         second.headers["Location"].split("?")[1].split("&")[0])
        c.post("/community-needs/submit", data=self.form(need_category="MEDICINE"))
        self.assertEqual(CommunityNeed.query.count(), 2)

    def test_track_hides_details_and_handles_unknown(self):
        need = self.make()
        c = self.client()
        html = c.get(f"/community-needs/track?ref={need.reference_code.lower()}").get_data(as_text=True)
        self.assertIn(need.reference_code, html)
        self.assertIn("Pending review", html)
        self.assertNotIn("Rice and lentils", html)
        self.assertIn("No request was found", c.get("/community-needs/track?ref=CN-NOPE").get_data(as_text=True))

    # ---- public board
    def test_board_shows_only_verified_public_and_filters(self):
        self.make("VERIFIED", need_description="Verified food need AAA")
        self.make("VERIFIED", need_category="MEDICINE", need_description="Verified medicine need BBB")
        self.make("VERIFIED", area_id=self.khulna.id, need_description="Verified Khulna need CCC")
        self.make("PENDING", need_description="Pending need DDD")
        self.make("REJECTED", need_description="Rejected need EEE")
        self.make("RESOLVED", need_description="Resolved need FFF")
        self.make("VERIFIED", publicly_visible=False, need_description="Hidden need GGG")
        c = self.client()
        html = c.get("/community-needs").get_data(as_text=True)
        for shown in ("AAA", "BBB", "CCC"):
            self.assertIn(shown, html)
        for hidden in ("DDD", "EEE", "FFF", "GGG"):
            self.assertNotIn(hidden, html)
        by_cat = c.get("/community-needs?category=MEDICINE").get_data(as_text=True)
        self.assertIn("BBB", by_cat)
        self.assertNotIn("AAA", by_cat)
        by_area = c.get(f"/community-needs?district={self.khulna_id}").get_data(as_text=True)
        self.assertIn("CCC", by_area)
        self.assertNotIn("AAA", by_area)
        self.assertEqual(c.get("/community-needs?district=junk&category=junk").status_code, 200)

    def test_board_escapes_html(self):
        self.make("VERIFIED", need_description="<script>alert(1)</script> flood")
        html = self.client().get("/community-needs").get_data(as_text=True)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    # ---- staff access
    def test_staff_pages_need_admin(self):
        need = self.make()
        urls = ["/staff/community-needs", f"/staff/community-needs/{need.id}"]
        for role in (None, "citizen"):
            c = self.client(role)
            for url in urls:
                self.assertEqual(c.get(url).status_code, 302, (role, url))
            r = c.post(urls[1], data={"csrf": TOKEN, "status": "VERIFIED"})
            self.assertEqual(r.status_code, 302)
        self.assertEqual(self.reload(need).review_status, "PENDING")
        admin = self.client("admin")
        self.assertEqual(admin.get(urls[0]).status_code, 200)
        self.assertEqual(admin.get(urls[1]).status_code, 200)
        self.assertEqual(admin.get("/staff/community-needs/00000000-0000-0000-0000-000000000000").status_code, 404)

    def test_staff_list_filters(self):
        a = self.make("PENDING", need_description="Pending alpha")
        self.make("VERIFIED", need_category="MEDICINE", need_description="Verified bravo")
        c = self.client("admin")
        html = c.get("/staff/community-needs").get_data(as_text=True)
        self.assertIn(a.reference_code, html)
        self.assertNotIn("bravo", html)
        self.assertIn("bravo", c.get("/staff/community-needs?status=VERIFIED").get_data(as_text=True))
        self.assertIn(a.reference_code, c.get(f"/staff/community-needs?status=&ref={a.reference_code[3:8]}").get_data(as_text=True))
        self.assertEqual(c.get("/staff/community-needs?status=bad&district=bad&category=bad").status_code, 200)

    # ---- review workflow
    def test_verify_publishes_and_logs_history(self):
        need = self.make()
        c = self.client("admin")
        html = self.review(c, need, status="VERIFIED", note="Called the union chairman")
        self.assertIn("Review saved", html)
        need = self.reload(need)
        self.assertEqual((need.review_status, need.publicly_visible), ("VERIFIED", True))
        self.assertIsNotNone(need.verified_by)
        self.assertIsNotNone(need.verified_at)
        hist = CommunityNeedHistory.query.filter_by(community_need_id=need.id).all()
        self.assertEqual([(h.old_status, h.new_status) for h in hist], [("PENDING", "VERIFIED")])
        self.assertIn("Rice and lentils", self.client().get("/community-needs").get_data(as_text=True))
        self.assertNotIn("Called the union chairman", self.client().get("/community-needs").get_data(as_text=True))

    def test_reject_and_duplicate_need_a_note(self):
        need = self.make()
        c = self.client("admin")
        for status in ("REJECTED", "DUPLICATE"):
            self.assertIn("Add a short note", self.review(c, need, status=status, note="  "))
            self.assertEqual(self.reload(need).review_status, "PENDING")
        self.assertIn("Review saved", self.review(c, need, status="REJECTED", note="Could not reach anyone"))
        need = self.reload(need)
        self.assertEqual((need.review_status, need.publicly_visible), ("REJECTED", False))
        self.assertIsNone(need.verified_at)

    def test_resolve_rules_and_unpublish(self):
        need = self.make()
        c = self.client("admin")
        self.assertIn("Only a verified request", self.review(c, need, status="RESOLVED"))
        self.assertEqual(self.reload(need).review_status, "PENDING")
        self.review(c, need, status="VERIFIED")
        self.assertIn("Nothing to save", self.review(c, need, status="VERIFIED"))
        self.review(c, need, status="RESOLVED", note="Food delivered")
        need = self.reload(need)
        self.assertEqual((need.review_status, need.publicly_visible), ("RESOLVED", False))
        self.assertNotIn("Rice and lentils", self.client().get("/community-needs").get_data(as_text=True))
        self.assertEqual(CommunityNeedHistory.query.filter_by(community_need_id=need.id).count(), 2)

    def test_invalid_status_and_missing_csrf(self):
        need = self.make()
        c = self.client("admin")
        self.assertIn("Choose a valid status", self.review(c, need, status="HACKED"))
        r = c.post(f"/staff/community-needs/{need.id}", data={"status": "VERIFIED"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.reload(need).review_status, "PENDING")

    def test_possible_duplicates_listed_for_staff(self):
        a = self.make(location_text="Sadar road market")
        b = self.make(location_text="sadar  road market", need_description="Same place again")
        self.make(need_category="MEDICINE", need_description="Different need zzz")
        self.make(area_id=self.khulna.id, need_description="Different district yyy")
        self.make(submitted_at=now() - timedelta(days=10), need_description="Too old xxx")
        html = self.client("admin").get(f"/staff/community-needs/{a.id}").get_data(as_text=True)
        self.assertIn(b.reference_code, html)
        self.assertIn("Same location", html)
        for other in CommunityNeed.query.filter(CommunityNeed.need_description.in_(
                ["Different need zzz", "Different district yyy", "Too old xxx"])):
            self.assertNotIn(other.reference_code, html)


if __name__ == "__main__":
    unittest.main()
