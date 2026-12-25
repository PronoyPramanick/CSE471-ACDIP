"""Post-disaster recovery management, public updates, and citizen feedback."""
import os
import uuid
from datetime import date, datetime, timezone

from flask import (Blueprint, abort, current_app, flash, redirect,
                   render_template, request, send_from_directory, session, url_for)
from google import genai
from sqlalchemy import CheckConstraint, Numeric, Uuid, func, text
from werkzeug.utils import secure_filename

from damage import Area, Staff, check_csrf, current_staff, staff_only
from extensions import db

bp = Blueprint("recovery", __name__)
bp.before_request(check_csrf)

CATEGORIES = {
    "ROAD_BRIDGE": "Road and bridge repair",
    "ELECTRICITY": "Electricity restoration",
    "WATER": "Water restoration",
    "SCHOOL": "School reopening",
    "HOSPITAL": "Hospital reopening",
    "HOUSING": "Housing reconstruction",
    "FAMILY_REHABILITATION": "Affected family rehabilitation",
    "OTHER": "Other recovery work",
}
PRIORITIES = {"LOW", "MODERATE", "HIGH", "CRITICAL"}
STATUSES = {"PENDING", "ONGOING", "COMPLETED", "DELAYED"}
ALLOWED_EVIDENCE = {"pdf", "png", "jpg", "jpeg", "webp"}


def _now():
    return datetime.now(timezone.utc)


class RecoveryActivity(db.Model):
    __tablename__ = "recovery_activities"
    __table_args__ = (
        CheckConstraint("progress_percent BETWEEN 0 AND 100", name="ck_recovery_progress_range"),
        CheckConstraint("status IN ('PENDING','ONGOING','COMPLETED','DELAYED')", name="ck_recovery_status"),
    )

    id = db.Column(Uuid, primary_key=True, default=uuid.uuid4)
    reference_code = db.Column(db.String(30), nullable=False, unique=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=False)
    area_id = db.Column(Uuid, db.ForeignKey("administrative_areas.id"), nullable=False)
    category = db.Column("recovery_category", db.String(80), nullable=False)
    priority = db.Column(db.String(20), nullable=False, default="MODERATE")
    responsible_organization_id = db.Column(Uuid, db.ForeignKey("relief_organizations.id"))
    estimated_completion_date = db.Column(db.Date)
    status = db.Column(db.String(20), nullable=False, default="PENDING")
    progress_percent = db.Column(Numeric(5, 2), nullable=False, default=0)
    created_by = db.Column(Uuid, db.ForeignKey("staff_users.id"), nullable=False)
    verified_by = db.Column(Uuid, db.ForeignKey("staff_users.id"))
    verified_at = db.Column(db.DateTime(timezone=True))
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now, onupdate=_now)

    area = db.relationship(Area)
    organization = db.relationship("ReliefOrganization", foreign_keys=[responsible_organization_id])
    creator = db.relationship(Staff, foreign_keys=[created_by])
    verifier = db.relationship(Staff, foreign_keys=[verified_by])
    updates = db.relationship("RecoveryProgressUpdate", order_by="RecoveryProgressUpdate.created_at.desc()")
    evidence = db.relationship("RecoveryEvidence", order_by="RecoveryEvidence.uploaded_at.desc()")


class RecoveryProgressUpdate(db.Model):
    __tablename__ = "recovery_progress_updates"
    id = db.Column(Uuid, primary_key=True, default=uuid.uuid4)
    activity_id = db.Column(Uuid, db.ForeignKey("recovery_activities.id"), nullable=False)
    status = db.Column(db.String(20), nullable=False)
    progress_percent = db.Column(db.SmallInteger, nullable=False)
    note = db.Column(db.Text)
    updated_by = db.Column(Uuid, db.ForeignKey("staff_users.id"), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now)


class RecoveryEvidence(db.Model):
    __tablename__ = "recovery_evidence"
    id = db.Column(Uuid, primary_key=True, default=uuid.uuid4)
    activity_id = db.Column("recovery_activity_id", Uuid, db.ForeignKey("recovery_activities.id"), nullable=False)
    storage_key = db.Column(db.Text, nullable=False)
    original_filename = db.Column(db.String(255))
    content_type = db.Column("mime_type", db.String(100))
    uploaded_by = db.Column(Uuid, db.ForeignKey("staff_users.id"), nullable=False)
    uploaded_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now)


class RecoveryFeedback(db.Model):
    __tablename__ = "recovery_feedback"
    id = db.Column(Uuid, primary_key=True, default=uuid.uuid4)
    activity_id = db.Column("recovery_activity_id", Uuid, db.ForeignKey("recovery_activities.id"), nullable=False)
    area_id = db.Column(Uuid, db.ForeignKey("administrative_areas.id"))
    message = db.Column("feedback_text", db.Text, nullable=False)
    status = db.Column("review_status", db.String(20), nullable=False, default="OPEN")
    created_at = db.Column("submitted_at", db.DateTime(timezone=True), nullable=False, default=_now)
    resolved_by = db.Column("reviewed_by", Uuid, db.ForeignKey("staff_users.id"))
    resolved_at = db.Column("reviewed_at", db.DateTime(timezone=True))


def _areas():
    return Area.query.filter(Area.is_active.is_(True)).order_by(Area.area_name).all()


def _organizations():
    return db.session.execute(text("""
        SELECT id, organization_name FROM relief_organizations
        WHERE verification_status = 'VERIFIED' ORDER BY organization_name
    """)).mappings().all()


def _dashboard_data():
    counts = {status: 0 for status in STATUSES}
    rows = (db.session.query(RecoveryActivity.status, func.count(RecoveryActivity.id))
            .filter(RecoveryActivity.verified_at.is_not(None))
            .group_by(RecoveryActivity.status).all())
    counts.update({status: count for status, count in rows})
    area_stats = (db.session.query(Area.area_name, func.count(RecoveryActivity.id).label("total"))
                  .join(RecoveryActivity, RecoveryActivity.area_id == Area.id)
                  .filter(RecoveryActivity.verified_at.is_not(None))
                  .group_by(Area.area_name).order_by(Area.area_name).all())
    activities = (RecoveryActivity.query.filter(RecoveryActivity.verified_at.is_not(None))
                  .order_by(RecoveryActivity.updated_at.desc()).limit(100).all())
    return counts, area_stats, activities


@bp.route("/recovery")
def dashboard():
    counts, area_stats, activities = _dashboard_data()
    return render_template("recovery/dashboard.html", counts=counts,
                           area_stats=area_stats, activities=activities,
                           categories=CATEGORIES, summary=None,
                           summary_enabled=bool(os.getenv("GEMINI_API_KEY")))


@bp.route("/recovery/summary", methods=["POST"])
def summary():
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        flash("Recovery summaries are unavailable until GEMINI_API_KEY is configured.", "error")
        return redirect(url_for("recovery.dashboard"))
    counts, area_stats, activities = _dashboard_data()
    facts = [{"area": a.area.area_name, "category": CATEGORIES.get(a.category, a.category),
              "status": a.status, "progress": a.progress_percent,
              "priority": a.priority, "title": a.title} for a in activities]
    try:
        response = genai.Client(api_key=api_key).models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=("Summarize these staff-verified recovery records for the public in concise, "
                      "plain language. Only state facts present in the data, distinguish ongoing "
                      "from completed work, and do not make promises or safety claims. Data: "
                      f"{facts!r}"),
        )
        generated_summary = response.text or "No summary was returned."
    except Exception:
        current_app.logger.exception("Recovery progress summary generation failed")
        generated_summary = "The summary service is temporarily unavailable."
    return render_template("recovery/dashboard.html", counts=counts,
                           area_stats=area_stats, activities=activities,
                           categories=CATEGORIES, summary=generated_summary,
                           summary_enabled=True)


@bp.route("/recovery/<uuid:activity_id>", methods=["GET", "POST"])
def detail(activity_id):
    activity = RecoveryActivity.query.filter(
        RecoveryActivity.id == activity_id, RecoveryActivity.verified_at.is_not(None)
    ).first_or_404()
    if request.method == "POST":
        if session.get("user_role") != "citizen" or not session.get("user_id"):
            return redirect(url_for("login"))
        message = request.form.get("message", "").strip()
        if not message or len(message) > 2000:
            flash("Enter feedback (up to 2,000 characters).", "error")
            return redirect(url_for("recovery.detail", activity_id=activity.id))
        db.session.add(RecoveryFeedback(activity_id=activity.id, area_id=activity.area_id, message=message))
        db.session.commit()
        flash("Your feedback was sent to the recovery team.", "success")
        return redirect(url_for("recovery.detail", activity_id=activity.id))
    feedback_count = RecoveryFeedback.query.filter_by(activity_id=activity.id, status="OPEN").count()
    return render_template("recovery/detail.html", activity=activity,
                           category=CATEGORIES.get(activity.category, activity.category),
                           feedback_count=feedback_count)


@bp.route("/recovery/evidence/<uuid:evidence_id>")
def evidence_file(evidence_id):
    evidence = db.session.get(RecoveryEvidence, evidence_id) or abort(404)
    activity = db.session.get(RecoveryActivity, evidence.activity_id)
    if not activity or activity.verified_at is None:
        abort(404)
    path = os.path.join(current_app.instance_path, "recovery_evidence")
    return send_from_directory(path, evidence.storage_key,
                               as_attachment=False, download_name=evidence.original_filename)


@bp.route("/staff/recovery")
@staff_only
def manage():
    activities = RecoveryActivity.query.order_by(RecoveryActivity.updated_at.desc()).all()
    feedback = (RecoveryFeedback.query.filter_by(status="OPEN")
                .order_by(RecoveryFeedback.created_at.desc()).limit(100).all())
    return render_template("recovery/manage.html", activities=activities,
                           areas=_areas(), organizations=_organizations(),
                           categories=CATEGORIES, priorities=sorted(PRIORITIES),
                           statuses=sorted(STATUSES), feedback=feedback, activity=None)


def _read_activity_form(form):
    title = form.get("title", "").strip()
    description = form.get("description", "").strip()
    category = form.get("category", "").strip().upper()
    priority = form.get("priority", "").strip().upper()
    status = form.get("status", "").strip().upper()
    raw_area, raw_org = form.get("area_id", ""), form.get("organization_id", "").strip()
    try:
        area_id = uuid.UUID(raw_area)
        org_id = uuid.UUID(raw_org) if raw_org else None
        progress = int(form.get("progress_percent", "0"))
        eta_raw = form.get("estimated_completion_date", "").strip()
        eta = date.fromisoformat(eta_raw) if eta_raw else None
    except (ValueError, TypeError):
        raise ValueError("Choose a valid area, organization, date, and progress value.")
    if (not title or len(title) > 200 or not description or category not in CATEGORIES
            or priority not in PRIORITIES or status not in STATUSES or not 0 <= progress <= 100
            or not org_id or not eta
            or (status == "COMPLETED" and progress != 100)):
        raise ValueError("Complete all required fields, including organization and estimated completion date. Completed activities must be 100% done.")
    area = db.session.get(Area, area_id)
    if not area or not area.is_active:
        raise ValueError("Choose an active affected area.")
    if org_id:
        valid_org = db.session.execute(text("""
            SELECT id FROM relief_organizations
            WHERE id = CAST(:id AS uuid) AND verification_status = 'VERIFIED'
        """), {"id": str(org_id)}).first()
        if not valid_org:
            raise ValueError("Choose a verified responsible organization.")
    return dict(title=title, description=description, category=category,
                priority=priority, status=status, progress_percent=progress,
                area_id=area_id, responsible_organization_id=org_id,
                estimated_completion_date=eta)


@bp.route("/staff/recovery/new", methods=["POST"])
@staff_only
def create():
    staff = current_staff()
    try:
        values = _read_activity_form(request.form)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("recovery.manage"))
    activity = RecoveryActivity(reference_code="REC-" + uuid.uuid4().hex[:10].upper(),
                                created_by=staff.id, **values)
    db.session.add(activity)
    db.session.flush()
    db.session.add(RecoveryProgressUpdate(
        activity_id=activity.id, status=activity.status,
        progress_percent=activity.progress_percent,
        note=request.form.get("update_note", "").strip() or "Activity created.",
        updated_by=staff.id))
    db.session.commit()
    flash("Recovery activity created. Verify it when the public update is ready.", "success")
    return redirect(url_for("recovery.edit", activity_id=activity.id))


@bp.route("/staff/recovery/<uuid:activity_id>", methods=["GET", "POST"])
@staff_only
def edit(activity_id):
    activity = db.get_or_404(RecoveryActivity, activity_id)
    staff = current_staff()
    if request.method == "POST":
        try:
            values = _read_activity_form(request.form)
            file = request.files.get("evidence")
            evidence_bytes = file.read() if file and file.filename else None
            evidence_type = None
            if evidence_bytes is not None:
                ext = secure_filename(file.filename).rsplit(".", 1)[-1].lower()
                if ext not in ALLOWED_EVIDENCE or len(evidence_bytes) > 10 * 1024 * 1024:
                    raise ValueError("Evidence must be a PDF or image up to 10 MB.")
                valid = ((ext == "pdf" and evidence_bytes.startswith(b"%PDF-"))
                         or (ext in {"jpg", "jpeg"} and evidence_bytes.startswith(b"\xff\xd8\xff"))
                         or (ext == "png" and evidence_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
                         or (ext == "webp" and evidence_bytes[:4] == b"RIFF" and evidence_bytes[8:12] == b"WEBP"))
                if not valid:
                    raise ValueError("The evidence file contents do not match its file type.")
                evidence_type = "application/pdf" if ext == "pdf" else f"image/{'jpeg' if ext == 'jpg' else ext}"
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("recovery.edit", activity_id=activity.id))

        for key, value in values.items():
            setattr(activity, key, value)
        activity.verified_by = None
        activity.verified_at = None
        activity.updated_at = _now()
        db.session.add(RecoveryProgressUpdate(
            activity_id=activity.id, status=activity.status,
            progress_percent=activity.progress_percent,
            note=request.form.get("update_note", "").strip() or None,
            updated_by=staff.id))
        if evidence_bytes is not None:
            safe_original = secure_filename(file.filename)[:255] or "evidence"
            ext = safe_original.rsplit(".", 1)[-1].lower()
            stored = f"{uuid.uuid4().hex}.{ext}"
            path = os.path.join(current_app.instance_path, "recovery_evidence")
            os.makedirs(path, exist_ok=True)
            with open(os.path.join(path, stored), "wb") as target:
                target.write(evidence_bytes)
            db.session.add(RecoveryEvidence(
                activity_id=activity.id, storage_key=stored,
                original_filename=safe_original, content_type=evidence_type,
                uploaded_by=staff.id))
        db.session.commit()
        flash("Recovery activity updated. Re-verify it before the changes appear publicly.", "success")
        return redirect(url_for("recovery.edit", activity_id=activity.id))

    feedback = RecoveryFeedback.query.filter_by(activity_id=activity.id).order_by(RecoveryFeedback.created_at.desc()).all()
    return render_template("recovery/manage.html", activities=None, areas=_areas(),
                           organizations=_organizations(), categories=CATEGORIES,
                           priorities=sorted(PRIORITIES), statuses=sorted(STATUSES),
                           feedback=feedback, activity=activity)


@bp.route("/staff/recovery/<uuid:activity_id>/verify", methods=["POST"])
@staff_only
def verify(activity_id):
    activity = db.get_or_404(RecoveryActivity, activity_id)
    if activity.status == "COMPLETED" and activity.progress_percent != 100:
        flash("A completed activity must have 100% progress before verification.", "error")
    else:
        activity.verified_by = current_staff().id
        activity.verified_at = _now()
        db.session.commit()
        flash("Recovery update verified and published.", "success")
    return redirect(url_for("recovery.edit", activity_id=activity.id))


@bp.route("/staff/recovery/feedback/<uuid:feedback_id>/resolve", methods=["POST"])
@staff_only
def resolve_feedback(feedback_id):
    feedback = db.get_or_404(RecoveryFeedback, feedback_id)
    feedback.status = "RESOLVED"
    feedback.resolved_by = current_staff().id
    feedback.resolved_at = _now()
    db.session.commit()
    flash("Citizen feedback marked resolved.", "success")
    return redirect(url_for("recovery.edit", activity_id=feedback.activity_id))
