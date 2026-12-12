"""End-to-end check. Uses a throwaway SQLite file, never the shared database."""
import io, os, re, tempfile
tmp = tempfile.mkdtemp()
os.environ.update(DATABASE_URL=f"sqlite:///{tmp}/t.db", UPLOAD_DIR=tmp)
from app import app, db
from damage import Report

with app.app_context():
    db.create_all()
    assert app.test_cli_runner().invoke(
        args=["create-admin"], input="Admin\na@x.com\npass12345\npass12345\n").exit_code == 0
assert app.test_cli_runner().invoke(args=["damage", "seed-areas"]).exit_code == 0
with app.app_context():
    from damage import Area
    district = str(Area.query.first().id)
c = app.test_client()
token = lambda url: re.search(r'name="csrf" value="(\w+)"', c.get(url).text)[1]
assert c.get("/staff/damage").status_code == 302
assert c.post("/damage/report", data={}).status_code == 400
data = dict(csrf=token("/damage/report"), damage_type="ROAD", area_id=district, location_text="Mirpur 10 circle",
            description="Road surface washed away", incident_at="2026-01-01T10:00",
            photos=(io.BytesIO(b"\x89PNG\r\n\x1a\n123"), "a.png"))
assert c.post("/damage/report", data=data).status_code == 302
assert "Mirpur" not in c.get("/damage").text
c.post("/login", data=dict(email="a@x.com", password="pass12345", role="admin"))
with app.app_context():
    r = Report.query.one()
    url, pid = f"/staff/damage/{r.id}", r.photos[0].id
assert c.get(url).status_code == 200 and c.get(f"/staff/damage/photo/{pid}").status_code == 200
c.post(url, data=dict(csrf=token(url), status="VERIFIED", severity="HIGH", note="ok"))
assert "Mirpur" in c.get("/damage").text and "PENDING to VERIFIED" in c.get(url).text
print("ALL CHECKS PASSED")
