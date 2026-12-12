"""End-to-end check on a throwaway SQLite file, never the shared database."""
import json, os, re, tempfile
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
assert c.get("/volunteer").status_code == 302 and c.get("/staff/volunteers").status_code == 302
c.post("/volunteer/apply", data=dict(
    csrf=token("/volunteer/apply"), full_name="Test", email="v@x.com", phone="01700000000",
    address_text="Dhaka", area_id=district, relevant_skills="First aid", areas_of_interest="Relief"))
with app.app_context():
    app_id = Application.query.one().id
c.post("/login", data=dict(email="a@x.com", password="pass12345", role="admin"))
page = c.post(f"/staff/volunteers/{app_id}", follow_redirects=True,
              data=dict(csrf=token("/staff/volunteers"), decision="APPROVED")).text
link = re.search(r"/volunteer/password/[\w.\-]+", page)[0]
c.post(link, data=dict(csrf=token(link), password="newpass123"))
assert c.get(link).status_code == 302  # the link works only once
c.post("/volunteer/login", data=dict(csrf=token("/volunteer/login"), email="v@x.com", password="newpass123"))
assert "Welcome, Test" in c.get("/volunteer").text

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
    c.post("/volunteer/apply", data=dict(csrf=token("/volunteer/apply"), full_name="G", email=email,
           phone="017", address_text="D", area_id=district, relevant_skills="x", areas_of_interest="y"))
    c.post("/login", data=dict(email="a@x.com", password="pass12345", role="admin"))
    with app.app_context():
        aid = Application.query.filter_by(email=email).one().id
    return c.post(f"/staff/volunteers/{aid}", follow_redirects=True,
                  data=dict(csrf=token("/staff/volunteers"), decision="APPROVED")).text
page = apply_and_approve("g@x.com")
assert "/volunteer/password/" not in page and "Email status: Sent" in page and calls[-1].endswith("/messages/send")
from volunteer import Notification
with app.app_context():
    log = Notification.query.filter_by(recipient_email="g@x.com").one()
    assert log.delivery_status == "SENT" and log.provider_message_id == "msg1"
    assert "[password link]" in log.message_body and "password/" not in log.message_body
def broken(req, data=None, timeout=None): raise URLError("offline")
volunteer.urlopen = broken
page = apply_and_approve("h@x.com")
assert "Email status: Failed" in page and "URLError" in page and "/volunteer/password/" in page
print("ALL CHECKS PASSED")
