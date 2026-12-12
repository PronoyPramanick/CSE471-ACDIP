"""Private missing/found person reports and staff-only match review."""
from datetime import datetime, timedelta, timezone
from functools import wraps
import os
import re
import secrets
import uuid

from flask import (Blueprint, abort, current_app, flash, redirect, render_template,
                   request, send_from_directory, session, url_for)
from sqlalchemy import or_

from damage import Area, current_staff, image_kind
from extensions import db


bp = Blueprint("person_reports", __name__, url_prefix="/person-reports")
BD = timezone(timedelta(hours=6))
REPORT_TYPES = {"MISSING", "FOUND"}
REPORT_STATUSES = ("PENDING", "VERIFIED", "FOUND", "REJECTED", "CLOSED")
MATCH_STATUSES = ("PENDING", "REVIEWED", "IDENTITY_VERIFIED", "REUNITED", "DISMISSED")
PUBLIC_REPORT_STATUSES = ("PENDING", "VERIFIED", "FOUND")
MAX_PHOTO_BYTES = 5 * 1024 * 1024


class PersonReport(db.Model):
    __tablename__ = "person_reports"

    id = db.Column(db.Uuid, primary_key=True, default=uuid.uuid4)
    reference_code = db.Column(db.String(30), unique=True, nullable=False)
    report_type = db.Column(db.String(10), nullable=False)
    person_name = db.Column(db.String(150))
    approximate_age = db.Column(db.SmallInteger)
    physical_description = db.Column(db.Text)
    last_seen_or_found_location = db.Column(db.String(500), nullable=False)
    area_id = db.Column(db.Uuid, db.ForeignKey("administrative_areas.id"))
    latitude = db.Column(db.Numeric(9, 6))
    longitude = db.Column(db.Numeric(9, 6))
    incident_at = db.Column(db.DateTime(timezone=True))
    reporter_name = db.Column(db.String(150))
    safe_contact_method = db.Column(db.Text, nullable=False)
    report_status = db.Column(db.String(20), nullable=False, default="PENDING")
    verification_notes = db.Column(db.Text)
    reviewed_by = db.Column(db.Uuid, db.ForeignKey("staff_users.id"))
    reviewed_at = db.Column(db.DateTime(timezone=True))
    submitted_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False,
                           default=lambda: datetime.now(timezone.utc),
                           onupdate=lambda: datetime.now(timezone.utc))

    area = db.relationship(Area, foreign_keys=[area_id])
    photos = db.relationship("PersonReportPhoto", cascade="all, delete-orphan", lazy="select")


class PersonReportPhoto(db.Model):
    __tablename__ = "person_report_photos"

    id = db.Column(db.Uuid, primary_key=True, default=uuid.uuid4)
    person_report_id = db.Column(db.Uuid, db.ForeignKey("person_reports.id"), nullable=False)
    storage_key = db.Column(db.Text, nullable=False)
    original_filename = db.Column(db.String(255))
    mime_type = db.Column(db.String(100))
    uploaded_at = db.Column(db.DateTime(timezone=True), nullable=False,
                             default=lambda: datetime.now(timezone.utc))


class PersonReportMatch(db.Model):
    __tablename__ = "person_report_matches"

    id = db.Column(db.Uuid, primary_key=True, default=uuid.uuid4)
    missing_report_id = db.Column(db.Uuid, db.ForeignKey("person_reports.id"), nullable=False)
    found_report_id = db.Column(db.Uuid, db.ForeignKey("person_reports.id"), nullable=False)
    match_score = db.Column(db.Numeric(5, 2))
    match_basis = db.Column(db.Text)
    match_status = db.Column(db.String(20), nullable=False, default="PENDING")
    reviewed_by = db.Column(db.Uuid, db.ForeignKey("staff_users.id"))
    reviewed_at = db.Column(db.DateTime(timezone=True))
    created_at = db.Column(db.DateTime(timezone=True), nullable=False,
                           default=lambda: datetime.now(timezone.utc))

    missing_report = db.relationship(PersonReport, foreign_keys=[missing_report_id])
    found_report = db.relationship(PersonReport, foreign_keys=[found_report_id])


def _csrf_token():
    if "person_report_csrf" not in session:
        session["person_report_csrf"] = secrets.token_urlsafe(24)
    return session["person_report_csrf"]


bp.add_app_template_global(_csrf_token, "person_report_csrf_token")


@bp.before_request
def check_csrf():
    if request.method == "POST":
        sent = request.form.get("csrf_token", "")
        if not sent or not secrets.compare_digest(sent, session.get("person_report_csrf", "")):
            abort(400, "Form expired. Reload the page and try again.")


def staff_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_staff():
            flash("Sign in as authorized staff to access private person reports.", "error")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def _photo_dir():
    path = os.path.join(current_app.instance_path, "person_report_photos")
    os.makedirs(path, exist_ok=True)
    return path


def _report_reference():
    return "PERS-" + secrets.token_hex(5).upper()


@bp.route("/")
def index():
    return render_template("person_reports/index.html", **_directory_context(
        reports=_public_reports(), report_type="ALL", district_id=""))


@bp.route("/search", methods=["POST"])
def search_report():
    """Look up a report using its private reference code; expose no report details."""
    reference = request.form.get("reference_code", "").strip().upper()
    if not re.fullmatch(r"PERS-[0-9A-F]{10}", reference):
        return render_template("person_reports/index.html", **_directory_context(
            reports=_public_reports(), report_type="ALL", district_id=""),
            person_search_message="Enter a valid reference code, for example PERS-1A2B3C4D5E."), 400

    report = PersonReport.query.filter_by(reference_code=reference).first()
    if not report:
        message = "No report was found for that code. Check it and try again."
    elif report.report_status == "PENDING":
        message = "Report received. Staff review is pending."
    elif report.report_status == "VERIFIED":
        message = "Staff reviewed the report. They will contact you if follow-up is needed."
    else:
        message = "Staff review is complete. Contact the response team if you need help."
    return render_template("person_reports/index.html", **_directory_context(
        reports=_public_reports(), report_type="ALL", district_id=""),
        person_search_message=message)


@bp.route("/search-person", methods=["POST"])
def search_person():
    """Search active submitted reports; never return reporter contacts/photos."""
    search_text = request.form.get("q", "").strip()[:150]
    # Continue accepting the earlier split fields for bookmarked/custom forms.
    name = request.form.get("name", "").strip()[:150]
    age_raw = request.form.get("age", "").strip()
    place = request.form.get("place", "").strip()[:150]
    report_type = request.form.get("report_type", "ALL").upper()
    district_raw = request.form.get("district_id", "").strip()
    if report_type not in {"ALL", *REPORT_TYPES}:
        report_type = "ALL"

    age = None
    if age_raw:
        try:
            age = int(age_raw)
            if not 0 <= age <= 130:
                raise ValueError
        except ValueError:
            return _render_person_search("Age must be between 0 and 130.", status_code=400,
                                         report_type=report_type, district_id=district_raw)

    query = PersonReport.query.filter(PersonReport.report_status.in_(PUBLIC_REPORT_STATUSES))
    if report_type in REPORT_TYPES:
        query = query.filter_by(report_type=report_type)
    if district_raw:
        try:
            district_uuid = uuid.UUID(district_raw)
            if not db.session.get(Area, district_uuid):
                raise ValueError
        except (ValueError, TypeError):
            return _render_person_search("Choose a valid district.", status_code=400,
                                         report_type=report_type, district_id="")
        query = query.filter(PersonReport.area_id == district_uuid)
    if name:
        query = query.filter(PersonReport.person_name.ilike(f"%{name}%"))
    if age is not None:
        query = query.filter(PersonReport.approximate_age == age)
    if search_text:
        search_filters = [
            PersonReport.person_name.ilike(f"%{search_text}%"),
            PersonReport.physical_description.ilike(f"%{search_text}%"),
            PersonReport.last_seen_or_found_location.ilike(f"%{search_text}%"),
        ]
        query = query.outerjoin(Area, PersonReport.area_id == Area.id)
        search_filters.append(Area.area_name.ilike(f"%{search_text}%"))
        if search_text.isdigit() and 0 <= int(search_text) <= 130:
            search_filters.append(PersonReport.approximate_age == int(search_text))
        query = query.filter(or_(*search_filters))
    if place:
        query = query.outerjoin(Area, PersonReport.area_id == Area.id).filter(or_(
            PersonReport.last_seen_or_found_location.ilike(f"%{place}%"),
            Area.area_name.ilike(f"%{place}%"),
        ))
    reports = query.order_by(PersonReport.submitted_at.desc()).all()
    return render_template("person_reports/index.html", **_directory_context(
                           reports=reports, report_type=report_type, district_id=district_raw),
                           person_search_name=name, person_search_age=age_raw,
                           person_search_place=place, person_search_query=search_text,
                           search_done=True)


def _public_reports():
    return (PersonReport.query.filter(PersonReport.report_status.in_(PUBLIC_REPORT_STATUSES))
            .order_by(PersonReport.submitted_at.desc()).all())


def _directory_context(reports, report_type, district_id):
    public_reports = PersonReport.query.filter(
        PersonReport.report_status.in_(PUBLIC_REPORT_STATUSES))
    return {
        "reports": reports,
        "areas": Area.query.filter(or_(Area.is_active.is_(True), Area.is_active.is_(None)))
            .order_by(Area.area_name).all(),
        "report_type": report_type,
        "district_id": district_id,
        "counts": {
            "ALL": public_reports.count(),
            "MISSING": public_reports.filter_by(report_type="MISSING").count(),
            "FOUND": public_reports.filter_by(report_type="FOUND").count(),
        },
    }


def _render_person_search(message, status_code=200, report_type="ALL", district_id=""):
    return render_template("person_reports/index.html",
                           **_directory_context(reports=[], report_type=report_type,
                                                district_id=district_id),
                           person_search_message=message, search_done=True,
                           person_search_name=request.form.get("name", "").strip(),
                           person_search_age=request.form.get("age", "").strip(),
                           person_search_place=request.form.get("place", "").strip(),
                           person_search_query=request.form.get("q", "").strip()), status_code


@bp.route("/new/<report_type>", methods=["GET", "POST"])
def submit(report_type):
    report_type = report_type.upper()
    if report_type not in REPORT_TYPES:
        abort(404)

    areas = Area.query.filter(or_(Area.is_active.is_(True), Area.is_active.is_(None))) \
        .order_by(Area.area_name).all()
    errors = []
    form = request.form if request.method == "POST" else {}
    max_time = datetime.now(BD).strftime("%Y-%m-%dT%H:%M")

    if request.method == "POST":
        name = request.form.get("person_name", "").strip()
        age_raw = request.form.get("approximate_age", "").strip()
        description = request.form.get("physical_description", "").strip()
        location = request.form.get("last_seen_or_found_location", "").strip()
        contact = request.form.get("safe_contact_method", "").strip()
        reporter_name = request.form.get("reporter_name", "").strip()
        area_raw = request.form.get("area_id", "").strip()
        if request.form.get("good_faith") != "yes":
            errors.append("Confirm the private-reporting notice before submitting.")

        if report_type == "MISSING" and not name:
            errors.append("Enter the missing person's name.")
        if len(name) > 150 or len(reporter_name) > 150:
            errors.append("Names must be 150 characters or fewer.")
        try:
            age = int(age_raw) if age_raw else None
            if age is not None and not 0 <= age <= 130:
                raise ValueError
            if age is None and report_type == "MISSING":
                errors.append("Enter an approximate age.")
        except ValueError:
            age = None
            errors.append("Approximate age must be between 0 and 130.")
        if not 10 <= len(description) <= 3000:
            errors.append("Add a physical description (10 to 3,000 characters).")
        if not 5 <= len(location) <= 500:
            errors.append("Add a last-seen or found location (5 to 500 characters).")
        if not 5 <= len(contact) <= 500:
            errors.append("Add a safe way for staff to contact you (5 to 500 characters).")

        area = None
        if area_raw:
            try:
                area_id = uuid.UUID(area_raw)
                area = db.session.get(Area, area_id)
                if not area:
                    raise ValueError
            except (ValueError, TypeError):
                errors.append("Choose a valid district or leave the field blank.")

        incident_at = None
        try:
            incident_at = datetime.fromisoformat(request.form.get("incident_at", ""))
            if incident_at.tzinfo is None:
                incident_at = incident_at.replace(tzinfo=BD)
            if incident_at > datetime.now(timezone.utc):
                errors.append("The date and time cannot be in the future.")
            incident_at = incident_at.astimezone(timezone.utc)
        except ValueError:
            errors.append("Enter the approximate date and time.")

        photo = request.files.get("photo")
        photo_data = photo.read() if photo and photo.filename else None
        photo_info = image_kind(photo_data) if photo_data else None
        if photo_data and (len(photo_data) > MAX_PHOTO_BYTES or not photo_info):
            errors.append("Photo must be a JPG, PNG or WEBP image under 5 MB.")

        if not errors:
            report = PersonReport(
                reference_code=_report_reference(), report_type=report_type,
                person_name=name or None, approximate_age=age,
                physical_description=description,
                last_seen_or_found_location=location, area_id=area.id if area else None,
                incident_at=incident_at, reporter_name=reporter_name or None,
                safe_contact_method=contact, report_status="PENDING",
            )
            if photo_data and photo_info:
                extension, mime_type = photo_info
                storage_key = f"{uuid.uuid4().hex}.{extension}"
                with open(os.path.join(_photo_dir(), storage_key), "wb") as output:
                    output.write(photo_data)
                report.photos.append(PersonReportPhoto(
                    storage_key=storage_key,
                    original_filename=os.path.basename(photo.filename)[:255],
                    mime_type=mime_type,
                ))
            db.session.add(report)
            try:
                db.session.commit()
            except Exception:
                db.session.rollback()
                if photo_data and photo_info:
                    try:
                        os.remove(os.path.join(_photo_dir(), storage_key))
                    except OSError:
                        pass
                raise
            session["person_report_confirmation"] = report.reference_code
            return redirect(url_for("person_reports.confirmation"))

    return render_template("person_reports/form.html", report_type=report_type,
                           areas=areas, errors=errors, form=form, max_time=max_time)


@bp.route("/confirmation")
def confirmation():
    reference = session.pop("person_report_confirmation", None)
    if not reference:
        return redirect(url_for("person_reports.index"))
    return render_template("person_reports/confirmation.html", reference=reference)


STOP_WORDS = {
    "the", "and", "with", "from", "near", "last", "seen", "found", "person", "wearing",
    "about", "around", "some", "this", "that", "into", "was", "were", "has", "have",
    "his", "her", "their", "they", "age", "years", "old", "একজন", "এবং", "তার", "ছিল",
}


def _tokens(value):
    return {word for word in re.findall(r"[^\W_]+", (value or "").casefold(), flags=re.UNICODE)
            if len(word) >= 3 and word not in STOP_WORDS}


def _overlap(left, right):
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def score_possible_match(missing, found):
    """Return a transparent, unverified similarity score and its contributing signals."""
    if missing.report_type != "MISSING" or found.report_type != "FOUND":
        return 0, []
    basis, score = [], 0.0
    if missing.approximate_age is not None and found.approximate_age is not None:
        age_gap = abs(missing.approximate_age - found.approximate_age)
        if age_gap <= 3:
            score += 20
        elif age_gap <= 8:
            score += 14
        elif age_gap <= 15:
            score += 6
        if age_gap <= 15:
            basis.append(f"ages within {age_gap} years")

    if missing.incident_at and found.incident_at:
        gap_days = abs((missing.incident_at - found.incident_at).total_seconds()) / 86400
        if gap_days <= 1:
            score += 20
        elif gap_days <= 7:
            score += 15
        elif gap_days <= 30:
            score += 8
        else:
            return 0, []
        basis.append(f"reports are {gap_days:.1f} days apart")

    location_overlap = _overlap(_tokens(missing.last_seen_or_found_location),
                                _tokens(found.last_seen_or_found_location))
    if missing.area_id and missing.area_id == found.area_id:
        score += 25
        basis.append("same district")
    if location_overlap >= 0.15:
        score += min(20, round(location_overlap * 30))
        basis.append("similar location wording")

    description_overlap = _overlap(_tokens(missing.physical_description),
                                   _tokens(found.physical_description))
    if description_overlap >= 0.1:
        score += min(35, round(description_overlap * 70))
        basis.append("overlapping physical-description terms")
    return min(100, round(score)), basis


def _generate_possible_matches():
    missing_reports = PersonReport.query.filter(
        PersonReport.report_type == "MISSING",
        PersonReport.report_status.in_(("PENDING", "VERIFIED")),
    ).all()
    found_reports = PersonReport.query.filter(
        PersonReport.report_type == "FOUND",
        PersonReport.report_status.in_(("PENDING", "VERIFIED")),
    ).all()
    existing = {(row.missing_report_id, row.found_report_id)
                for row in PersonReportMatch.query.all()}
    added = 0
    for missing in missing_reports:
        for found in found_reports:
            pair = (missing.id, found.id)
            if pair in existing:
                continue
            score, basis = score_possible_match(missing, found)
            if score >= 35 and basis:
                db.session.add(PersonReportMatch(
                    missing_report_id=missing.id, found_report_id=found.id,
                    match_score=score, match_basis="; ".join(basis), match_status="PENDING",
                ))
                added += 1
    if added:
        db.session.commit()
    return added


@bp.route("/staff")
@staff_required
def staff_board():
    status = request.args.get("status", "PENDING")
    report_type = request.args.get("type", "ALL").upper()
    query = PersonReport.query
    if status in REPORT_STATUSES:
        query = query.filter_by(report_status=status)
    if report_type in REPORT_TYPES:
        query = query.filter_by(report_type=report_type)
    reports = query.order_by(PersonReport.submitted_at.desc()).limit(250).all()
    matches = (PersonReportMatch.query
               .filter(PersonReportMatch.match_status.in_(("PENDING", "REVIEWED", "IDENTITY_VERIFIED")))
               .order_by(PersonReportMatch.match_score.desc(), PersonReportMatch.created_at.desc())
               .limit(100).all())
    counts = {kind: PersonReport.query.filter_by(report_type=kind,
                                                  report_status="PENDING").count()
              for kind in REPORT_TYPES}
    return render_template("person_reports/staff.html", reports=reports, matches=matches,
                           statuses=REPORT_STATUSES, status=status, report_type=report_type,
                           counts=counts)


@bp.route("/staff/matches/generate", methods=["POST"])
@staff_required
def generate_matches():
    added = _generate_possible_matches()
    flash(f"Generated {added} new possible match(es). All remain unverified until staff review.", "success")
    return redirect(url_for("person_reports.staff_board"))


@bp.route("/staff/<uuid:report_id>", methods=["GET", "POST"])
@staff_required
def review_report(report_id):
    report = db.get_or_404(PersonReport, report_id)
    if request.method == "POST":
        status = request.form.get("report_status", "")
        note = request.form.get("verification_notes", "").strip()[:2000]
        if status not in REPORT_STATUSES:
            flash("Choose a valid report status.", "error")
        else:
            staff = current_staff()
            report.report_status = status
            report.verification_notes = note or None
            report.reviewed_by = staff.id
            report.reviewed_at = datetime.now(timezone.utc)
            db.session.commit()
            flash("Report review saved. This does not confirm a person’s identity.", "success")
        return redirect(url_for("person_reports.review_report", report_id=report.id))
    related_matches = (PersonReportMatch.query.filter(
        or_(PersonReportMatch.missing_report_id == report.id,
            PersonReportMatch.found_report_id == report.id))
        .order_by(PersonReportMatch.match_score.desc()).all())
    return render_template("person_reports/review.html", report=report,
                           statuses=REPORT_STATUSES, matches=related_matches)


@bp.route("/staff/matches/<uuid:match_id>", methods=["POST"])
@staff_required
def review_match(match_id):
    match = db.get_or_404(PersonReportMatch, match_id)
    action = request.form.get("action", "")
    if action not in MATCH_STATUSES:
        abort(400, "Invalid match review status.")
    allowed_transitions = {
        "PENDING": {"REVIEWED", "IDENTITY_VERIFIED", "DISMISSED"},
        "REVIEWED": {"IDENTITY_VERIFIED", "DISMISSED"},
        "IDENTITY_VERIFIED": {"REUNITED", "DISMISSED"},
        "REUNITED": set(),
        "DISMISSED": set(),
    }
    if action not in allowed_transitions.get(match.match_status, set()):
        flash("That match review step is not available from its current status.", "error")
        return redirect(url_for("person_reports.staff_board"))
    if action == "IDENTITY_VERIFIED" and request.form.get("identity_check") != "on":
        flash("Confirm that you verified both identities before recording this step.", "error")
        return redirect(url_for("person_reports.staff_board"))
    if action == "REUNITED":
        if request.form.get("identity_check") != "on" or request.form.get("safe_reunification_check") != "on":
            flash("Confirm identity and safe recipient/guardian checks first.", "error")
            return redirect(url_for("person_reports.staff_board"))
    match.match_status = action
    match.reviewed_by = current_staff().id
    match.reviewed_at = datetime.now(timezone.utc)
    db.session.commit()
    flash("Match review saved. Keep identities and contacts private.", "success")
    return redirect(url_for("person_reports.staff_board"))


@bp.route("/staff/photo/<uuid:photo_id>")
@staff_required
def private_photo(photo_id):
    photo = db.get_or_404(PersonReportPhoto, photo_id)
    return send_from_directory(_photo_dir(), photo.storage_key, mimetype=photo.mime_type,
                               as_attachment=False, max_age=0)
