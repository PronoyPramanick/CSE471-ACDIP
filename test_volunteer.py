"""End-to-end check on a throwaway SQLite file, never the shared database."""
import io, json, os, re, tempfile
os.environ.update(DATABASE_URL=f"sqlite:///{tempfile.mkdtemp()}/t.db",
                  GMAIL_CLIENT_ID="", GMAIL_CLIENT_SECRET="", GMAIL_REFRESH_TOKEN="")
from app import app, db
from damage import Area
from volunteer import Application

with app.app_context():
    db.create_all()
    app.test_cli_runner().invoke(args=["damage", "seed-areas"])
    app.test_cli_runner().invoke(args=["create-admin"], input="A\na@x.com\npass12345\npass12345\n")
    district = str(Area.query.first().id)
c = app.test_client()
token = lambda url: re.search(r'name="csrf" value="(\w+)"', c.get(url).text)[1]
def application_data(email, name="Test"):
    return dict(
        full_name=name, email=email, phone="01700000000", address_text="Dhaka",
        area_id=district, relevant_skills="First aid", areas_of_interest="Relief",
        identification_type="nid",
        identification_pdf=(io.BytesIO(b"%PDF-1.4\nminimal test file"), "id.pdf"),
        profile_photo=(io.BytesIO(b"\x89PNG\r\n\x1a\nminimal"), "photo.png"),
    )
assert c.get("/volunteer").status_code == 302 and c.get("/staff/volunteers").status_code == 302
c.post("/volunteer/apply", data={"csrf": token("/volunteer/apply"), **application_data("v@x.com")})
with app.app_context():
    app_id = Application.query.one().id
c.post("/login", data=dict(email="a@x.com", password="pass12345", role="admin"))
page = c.post(f"/staff/volunteers/{app_id}", follow_redirects=True,
              data=dict(csrf=token("/staff/volunteers"), decision="APPROVED")).text
with app.app_context():
    approved_application = db.session.get(Application, app_id)
    assert re.fullmatch(r"SUR-VOL-\d{4}-[0-9A-F]{8}", approved_application.volunteer_id)
    volunteer_id = approved_application.volunteer_id
c.post("/register", data=dict(
    csrf=token("/register"), name="Test", email="v@x.com", phone="01700000000",
    role="volunteer", volunteer_id=volunteer_id, password="newpass123",
    confirm_password="newpass123",
))
c.post("/login", data=dict(email="v@x.com", password="newpass123", role="volunteer"))
volunteer_page = c.get("/volunteer").text
assert "Welcome, Test" in volunteer_page and volunteer_id in volunteer_page

# Gmail API with Google faked: no real email is sent by this test.
import volunteer
from urllib.error import URLError
class Fake:
    def __init__(self, data): self.data = data
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def read(self): return json.dumps(self.data).encode()
calls = []
def fake(req, data=None, timeout=None):
    calls.append(req if isinstance(req, str) else req.full_url)
    return Fake({"access_token": "t"} if "oauth2" in calls[-1] else {"id": "msg1"})
os.environ.update(GMAIL_CLIENT_ID="i", GMAIL_CLIENT_SECRET="s", GMAIL_REFRESH_TOKEN="r")
volunteer.urlopen = fake
def apply_and_approve(email):
    c.post("/volunteer/apply", data={"csrf": token("/volunteer/apply"), **application_data(email, "G")})
    c.post("/login", data=dict(email="a@x.com", password="pass12345", role="admin"))
    with app.app_context():
        aid = Application.query.filter_by(email=email).one().id
    return c.post(f"/staff/volunteers/{aid}", follow_redirects=True,
                  data=dict(csrf=token("/staff/volunteers"), decision="APPROVED")).text
page = apply_and_approve("g@x.com")
assert "Email status: Sent" in page and "Volunteer ID" in page and calls[-1].endswith("/messages/send")
from volunteer import Notification
with app.app_context():
    log = Notification.query.filter_by(recipient_email="g@x.com").order_by(Notification.created_at.desc()).first()
    official_id = Application.query.filter_by(email="g@x.com").one().volunteer_id
    assert log.delivery_status == "SENT" and log.provider_message_id == "msg1"
    assert official_id in log.message_body and log.delivery_error is None
    assert "register" in log.message_body.lower() and "password/" not in log.message_body
def broken(req, data=None, timeout=None): raise URLError("offline")
volunteer.urlopen = broken
page = apply_and_approve("h@x.com")
assert "Email status: Failed" in page and "URLError" in page and "Retry approval email" in page
with app.app_context():
    retry_application = Application.query.filter_by(email="h@x.com").one()
    retry_id = retry_application.volunteer_id
volunteer.urlopen = fake
page = c.post(f"/staff/volunteers/{retry_application.id}", follow_redirects=True,
              data=dict(csrf=token("/staff/volunteers"), decision="RESEND")).text
with app.app_context():
    assert Application.query.filter_by(email="h@x.com").one().volunteer_id == retry_id
assert "Email status: Sent" in page
print("ALL CHECKS PASSED")
