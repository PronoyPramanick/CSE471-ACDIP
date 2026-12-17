"""Module 1: Damage Reporting (public submission and staff review)."""
import os, secrets, uuid
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import (Blueprint, abort, current_app, flash, redirect, render_template,
                   request, send_from_directory, session, url_for)

from extensions import db

bp = Blueprint("damage", __name__)
BD = timezone(timedelta(hours=6))
TYPES = ["HOME", "BUILDING", "ROAD", "BRIDGE", "UTILITY", "PUBLIC_FACILITY"]
SEVERITIES = ["LOW", "MODERATE", "HIGH", "CRITICAL"]
STATUSES = ["PENDING", "VERIFIED", "REJECTED", "RESOLVED"]
now = lambda: datetime.now(timezone.utc)
Col, Str, Time = db.Column, db.String, db.DateTime(timezone=True)
pk = lambda: Col(db.Uuid, primary_key=True, default=uuid.uuid4)
fk = lambda target, **kw: Col(db.ForeignKey(target), **kw)


class Area(db.Model):
    __tablename__ = "administrative_areas"
    id = pk()
    parent_area_id = fk("administrative_areas.id")
    area_name = Col(Str(150), nullable=False)
    area_type = Col(Str(30))
    area_code = Col(Str(50), unique=True)
    latitude, longitude = Col(db.Numeric(9, 6)), Col(db.Numeric(9, 6))
    is_active = Col(db.Boolean, default=True)
    created_at = Col(Time, default=now)


class Staff(db.Model):
    __tablename__ = "staff_users"
    id = pk()
    full_name, email = Col(Str(150)), Col(Str(255), unique=True)
    password_hash = Col(db.Text)
    is_active = Col(db.Boolean, default=True)
    last_login_at = Col(Time)
    created_at, updated_at = Col(Time, default=now), Col(Time, default=now, onupdate=now)


class Report(db.Model):
    __tablename__ = "damage_reports"
    id = pk()
    reference_code = Col(Str(30), unique=True, nullable=False)
    damage_type = Col(Str(30), nullable=False)
    area_id = fk("administrative_areas.id", nullable=False)
    location_text = Col(Str(500), nullable=False)
    latitude, longitude = Col(db.Numeric(9, 6)), Col(db.Numeric(9, 6))
    description = Col(db.Text, nullable=False)
    incident_at, submitted_at = Col(Time, nullable=False), Col(Time, default=now)
    reporter_name, reporter_phone, reporter_email = Col(Str(150)), Col(Str(30)), Col(Str(255))
    reporter_user_id = fk("users.id")
    severity = Col(Str(20))
    report_status = Col(Str(20), default="PENDING", nullable=False)
    verification_notes = Col(db.Text)
    reviewed_by, reviewed_at = fk("staff_users.id"), Col(Time)
    created_at, updated_at = Col(Time, default=now), Col(Time, default=now, onupdate=now)
    photos = db.relationship("Photo")


class Photo(db.Model):
    __tablename__ = "damage_report_photos"
    id = pk()
    damage_report_id = fk("damage_reports.id", nullable=False)
    storage_key, original_filename = Col(db.Text), Col(Str(255))
    mime_type, file_size_bytes = Col(Str(100)), Col(db.BigInteger)
    uploaded_at = Col(Time, default=now)


class History(db.Model):
    __tablename__ = "damage_report_status_history"
    id = Col(db.BigInteger().with_variant(db.Integer, "sqlite"), db.Identity(), primary_key=True)
    damage_report_id = fk("damage_reports.id", nullable=False)
    old_status, new_status = Col(Str(20)), Col(Str(20))
    changed_by = fk("staff_users.id")
    note = Col(db.Text)
    changed_at = Col(Time, default=now)


def csrf_token():
    return session.setdefault("csrf", secrets.token_hex(16))


bp.add_app_template_global(csrf_token)


@bp.before_request
def check_csrf():
    if request.method == "POST" and not secrets.compare_digest(
            request.form.get("csrf", "").encode(), session.get("csrf", "-").encode()):
        abort(400, "Your form expired. Reload the page and try again.")


def current_staff():
    """The signed-in team admin, mirrored into staff_users for reviewed_by."""
    if session.get("user_role") != "admin":
        return None
    user = db.session.execute(db.text(
        "SELECT name, email, password_hash FROM users WHERE id = :id AND role = 'admin'"),
        {"id": session.get("user_id")}).first()
    if not user:
        return None
    staff = Staff.query.filter_by(email=user.email).first()
    if not staff:
        staff = Staff(full_name=user.name, email=user.email, password_hash=user.password_hash)
        db.session.add(staff)
        db.session.commit()
    return staff if staff.is_active else None


def staff_only(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_staff():
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def upload_dir():
    path = os.getenv("UPLOAD_DIR") or os.path.join(current_app.instance_path, "damage_photos")
    os.makedirs(path, exist_ok=True)
    return path


def image_kind(data):
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"


@bp.route("/damage/report", methods=["GET", "POST"])
def submit():
    areas = Area.query.filter_by(is_active=True).order_by(Area.area_name).all()
    errors = []
    if request.method == "POST":
        f = {k: v.strip() for k, v in request.form.items()}
        if f.get("damage_type") not in TYPES:
            errors.append("Choose the type of damage.")
        if not 5 <= len(f.get("location_text", "")) <= 500:
            errors.append("Enter a location or landmark (5 to 500 characters).")
        if not 10 <= len(f.get("description", "")) <= 3000:
            errors.append("Describe the damage (10 to 3000 characters).")
        for key, limit in (("reporter_name", 150), ("reporter_phone", 30), ("reporter_email", 255)):
            if len(f.get(key, "")) > limit:
                errors.append("A contact detail is too long.")
        try:
            when = datetime.fromisoformat(f.get("incident_at", "")).replace(tzinfo=BD)
            if when > now():
                errors.append("The date and time cannot be in the future.")
        except ValueError:
            errors.append("Enter the date and time of the damage.")
        try:
            area_id = uuid.UUID(f["area_id"]) if f.get("area_id") else None
            if area_id not in {a.id for a in areas}:
                raise ValueError
        except ValueError:
            errors.append("Choose a district from the list.")
        files = [x for x in request.files.getlist("photos") if x.filename]
        images = [(x.filename[-255:], x.read()) for x in files[:4]]
        if len(files) > 3 or any(len(d) > 5 * 1024 * 1024 or not image_kind(d) for _, d in images):
            errors.append("Add up to 3 JPG, PNG or WEBP photos, 5 MB each.")
        if not errors:
            report = Report(
                reference_code=f"DMG-{secrets.token_hex(5).upper()}", damage_type=f["damage_type"],
                area_id=area_id, location_text=f["location_text"], description=f["description"],
                incident_at=when.astimezone(timezone.utc),
                reporter_user_id=(session.get("user_id")
                                  if session.get("user_role") == "citizen" else None),
                **{k: f.get(k) or None for k in ("reporter_name", "reporter_phone", "reporter_email")})
            for name, data in images:
                ext, mime = image_kind(data)
                key = f"{uuid.uuid4().hex}.{ext}"
                with open(os.path.join(upload_dir(), key), "wb") as out:
                    out.write(data)
                report.photos.append(Photo(storage_key=key, original_filename=name,
                                           mime_type=mime, file_size_bytes=len(data)))
            db.session.add(report)
            db.session.commit()
            return redirect(url_for("damage.reports", ref=report.reference_code, new=1))
    return render_template("damage/report.html", areas=areas, types=TYPES, errors=errors,
                           max_time=datetime.now(BD).strftime("%Y-%m-%dT%H:%M"))


def citizen_only():
    if not session.get("user_id") or session.get("user_role") != "citizen":
        abort(403)


@bp.route("/damage/my-pending")
def my_pending():
    citizen_only()
    reports = Report.query.filter_by(
        reporter_user_id=session["user_id"], report_status="PENDING"
    ).order_by(Report.submitted_at.desc()).all()
    areas = {area.id: area.area_name for area in Area.query}
    return render_template("damage/my_pending.html", reports=reports, areas=areas)


@bp.route("/damage/my-pending/<uuid:report_id>/edit", methods=["GET", "POST"])
def edit_my_pending(report_id):
    citizen_only()
    report = Report.query.filter_by(
        id=report_id, reporter_user_id=session["user_id"], report_status="PENDING"
    ).first_or_404()
    areas = Area.query.filter_by(is_active=True).order_by(Area.area_name).all()
    errors = []
    if request.method == "POST":
        f = {key: value.strip() for key, value in request.form.items()}
        if f.get("damage_type") not in TYPES:
            errors.append("Choose the type of damage.")
        if not 5 <= len(f.get("location_text", "")) <= 500:
            errors.append("Enter a location or landmark (5 to 500 characters).")
        if not 10 <= len(f.get("description", "")) <= 3000:
            errors.append("Describe the damage (10 to 3000 characters).")
        for key, limit in (("reporter_name", 150), ("reporter_phone", 30), ("reporter_email", 255)):
            if len(f.get(key, "")) > limit:
                errors.append("A contact detail is too long.")
        try:
            when = datetime.fromisoformat(f.get("incident_at", "")).replace(tzinfo=BD)
            if when > now():
                errors.append("The date and time cannot be in the future.")
        except ValueError:
            errors.append("Enter the date and time of the damage.")
        try:
            area_id = uuid.UUID(f["area_id"]) if f.get("area_id") else None
            if area_id not in {area.id for area in areas}:
                raise ValueError
        except ValueError:
            errors.append("Choose a district from the list.")
        if not errors:
            report.damage_type = f["damage_type"]
            report.area_id = area_id
            report.location_text = f["location_text"]
            report.description = f["description"]
            report.incident_at = when.astimezone(timezone.utc)
            report.reporter_name = f.get("reporter_name") or None
            report.reporter_phone = f.get("reporter_phone") or None
            report.reporter_email = f.get("reporter_email") or None
            db.session.commit()
            flash("Your pending report was updated.")
            return redirect(url_for("damage.my_pending"))
    form_values = request.form if request.method == "POST" else {
        "damage_type": report.damage_type,
        "incident_at": report.incident_at.astimezone(BD).strftime("%Y-%m-%dT%H:%M"),
        "area_id": str(report.area_id),
        "location_text": report.location_text,
        "description": report.description,
        "reporter_name": report.reporter_name or "",
        "reporter_phone": report.reporter_phone or "",
        "reporter_email": report.reporter_email or "",
    }
    return render_template("damage/edit.html", report=report, areas=areas, types=TYPES,
                           errors=errors, form_values=form_values,
                           max_time=datetime.now(BD).strftime("%Y-%m-%dT%H:%M"))


@bp.route("/damage")
def reports():
    ref = request.args.get("ref", "").strip().upper()
    found = Report.query.filter_by(reference_code=ref).first() if ref else None
    query = Report.query.filter(Report.report_status.in_(["VERIFIED", "RESOLVED"]))
    kind = request.args.get("type")
    if kind in TYPES:
        query = query.filter_by(damage_type=kind)
    return render_template("damage/list.html", reports=query.order_by(Report.incident_at.desc()).limit(100),
                           types=TYPES, kind=kind, ref=ref, found=found)


@bp.route("/staff/damage")
@staff_only
def staff_list():
    status = request.args.get("status", "PENDING")
    query = Report.query.filter_by(report_status=status) if status in STATUSES else Report.query
    return render_template("damage/staff_list.html", statuses=STATUSES, status=status,
                           reports=query.order_by(Report.submitted_at.desc()).limit(200))


@bp.route("/staff/damage/<uuid:report_id>", methods=["GET", "POST"])
@staff_only
def review(report_id):
    report = db.get_or_404(Report, report_id)
    if request.method == "POST":
        status, severity = request.form.get("status"), request.form.get("severity") or None
        note = request.form.get("note", "").strip()[:2000]
        if status not in STATUSES or severity not in [None, *SEVERITIES]:
            flash("Choose a valid status and severity.")
        elif status in ("VERIFIED", "RESOLVED") and not severity:
            flash("Set a severity before verifying or resolving a report.")
        else:
            staff = current_staff()
            db.session.add(History(damage_report_id=report.id, old_status=report.report_status,
                                   new_status=status, changed_by=staff.id, note=note))
            report.report_status, report.severity = status, severity
            report.verification_notes = note
            report.reviewed_by, report.reviewed_at = staff.id, now()
            db.session.commit()
            flash("Review saved.")
        return redirect(url_for("damage.review", report_id=report.id))
    history = History.query.filter_by(damage_report_id=report.id).order_by(History.changed_at.desc())
    return render_template("damage/review.html", r=report, history=history,
                           statuses=STATUSES, severities=SEVERITIES)


@bp.route("/staff/damage/photo/<uuid:photo_id>")
@staff_only
def photo(photo_id):
    item = db.get_or_404(Photo, photo_id)
    return send_from_directory(upload_dir(), item.storage_key, mimetype=item.mime_type)


@bp.cli.command("seed-areas")
def seed_areas():
    """Add the 64 districts of Bangladesh (skips ones already there)."""
    have = {a.area_name for a in Area.query.all()}
    new = [Area(area_name=n, area_type="DISTRICT") for n in "Bagerhat,Bandarban,Barguna,Barishal,Bhola,Bogura,Brahmanbaria,Chandpur,Chapainawabganj,Chattogram,Chuadanga,Cox's Bazar,Cumilla,Dhaka,Dinajpur,Faridpur,Feni,Gaibandha,Gazipur,Gopalganj,Habiganj,Jamalpur,Jashore,Jhalokathi,Jhenaidah,Joypurhat,Khagrachhari,Khulna,Kishoreganj,Kurigram,Kushtia,Lakshmipur,Lalmonirhat,Madaripur,Magura,Manikganj,Meherpur,Moulvibazar,Munshiganj,Mymensingh,Naogaon,Narail,Narayanganj,Narsingdi,Natore,Netrokona,Nilphamari,Noakhali,Pabna,Panchagarh,Patuakhali,Pirojpur,Rajbari,Rajshahi,Rangamati,Rangpur,Satkhira,Shariatpur,Sherpur,Sirajganj,Sunamganj,Sylhet,Tangail,Thakurgaon".split(",") if n not in have]
    db.session.add_all(new)
    db.session.commit()
    print(f"Added {len(new)} districts.")
