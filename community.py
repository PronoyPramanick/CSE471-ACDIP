"""Module 4: Community Needs & Verified Help Board.

Citizens submit community needs (food, drinking water, medicine, transport or
temporary shelter) without registering. Each entry keeps its location, need
description, submission time and a review status. Authorized staff verify an
entry before it appears on the public board as verified help, which reduces the
risk of misinformation, scams and duplicate requests.

Uses the existing ERD tables `community_needs` and
`community_need_status_history` (SURAKSHA_Database_Schema_Corrected.pdf, section
15). They already exist in the shared database, so NO migration is needed and
you must NOT run `flask db migrate` expecting it to create them. The staff
helpers (Area, current_staff, staff_only) are reused from damage.py.
"""
import re
import secrets
import uuid
from datetime import timedelta, timezone

from flask import (Blueprint, abort, flash, redirect, render_template, request,
                   session, url_for)

from damage import BD, Area, Col, Str, Time, current_staff, now, staff_only
from extensions import db

bp = Blueprint("community", __name__)

# ---- Settings you may want to tweak -------------------------------------
CATEGORIES = {
    "FOOD": "Food",
    "DRINKING_WATER": "Drinking water",
    "MEDICINE": "Medicine",
    "TRANSPORT": "Transport",
    "TEMPORARY_SHELTER": "Temporary shelter",
}
STATUSES = ["PENDING", "VERIFIED", "REJECTED", "DUPLICATE", "RESOLVED"]
STATUS_LABELS = {
    "PENDING": "Pending review",
    "VERIFIED": "Verified by staff",
    "REJECTED": "Not verified",
    "DUPLICATE": "Duplicate",
    "RESOLVED": "Resolved",
}
STATUS_HELP = {
    "PENDING": "Your request has been received. Staff have not reviewed it yet.",
    "VERIFIED": "Staff reviewed and verified this request. It is shown on the public help board.",
    "REJECTED": "Staff could not verify this request, so it is not shown publicly.",
    "DUPLICATE": "Staff found this request is already covered by another entry.",
    "RESOLVED": "This need has been dealt with and is no longer on the public help board.",
}
NOTE_REQUIRED = {"REJECTED", "DUPLICATE"}      # staff must explain these decisions
LOCATION_LEN, DESCRIPTION_LEN = (5, 500), (10, 2000)
DUPLICATE_WINDOW = timedelta(hours=72)         # "possible duplicates" look-back for staff
RESUBMIT_WINDOW = timedelta(minutes=10)        # identical re-submits inside this are merged
BOARD_LIMIT = 100
STAFF_LIMIT = 200


# ---- Models (column names follow SURAKSHA_Database_Schema_Corrected.pdf) --
class CommunityNeed(db.Model):
    __tablename__ = "community_needs"
    id = Col(db.Uuid, primary_key=True, default=uuid.uuid4)
    reference_code = Col(Str(30), unique=True, nullable=False)
    need_category = Col(Str(50), nullable=False)
    area_id = Col(db.Uuid, db.ForeignKey("administrative_areas.id"))
    location_text = Col(Str(500), nullable=False)
    need_description = Col(db.Text, nullable=False)
    submitted_at = Col(Time, default=now)
    review_status = Col(Str(20), nullable=False, default="PENDING")
    verification_notes = Col(db.Text)
    verified_by = Col(db.Uuid, db.ForeignKey("staff_users.id"))
    verified_at = Col(Time)
    publicly_visible = Col(db.Boolean, nullable=False, default=False)

    area = db.relationship(Area)


class CommunityNeedHistory(db.Model):
    __tablename__ = "community_need_status_history"
    id = Col(db.BigInteger().with_variant(db.Integer, "sqlite"), db.Identity(), primary_key=True)
    community_need_id = Col(db.Uuid, db.ForeignKey("community_needs.id"), nullable=False)
    old_status, new_status = Col(Str(20)), Col(Str(20))
    note = Col(db.Text)
    changed_by = Col(db.Uuid, db.ForeignKey("staff_users.id"))
    changed_at = Col(Time, default=now)


# ---- Helpers ----------------------------------------------------------------
def _aware(ts):
    if ts is not None and ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)   # SQLite returns naive datetimes
    return ts


@bp.app_template_filter("need_dt")
def need_dt(ts):
    ts = _aware(ts)
    return ts.astimezone(BD).strftime("%d %b %Y, %I:%M %p") + " (Bangladesh time)" if ts else "-"


@bp.app_template_filter("need_label")
def need_label(status):
    return STATUS_LABELS.get(status, status)


@bp.app_template_filter("need_category")
def need_category(code):
    return CATEGORIES.get(code, (code or "").replace("_", " ").title())


def _csrf_ok():
    sent = request.form.get("csrf", "")
    return bool(sent) and secrets.compare_digest(sent.encode(), session.get("csrf", "-").encode())


@bp.before_request
def check_csrf():
    if request.method == "POST" and not _csrf_ok():
        abort(400, "Your form expired. Reload the page and try again.")


def _parse_uuid(value):
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


def _districts():
    return Area.query.filter_by(is_active=True).order_by(Area.area_name).all()


def _squash(text):
    return re.sub(r"\s+", " ", (text or "")).strip().lower()


def _new_reference():
    for _ in range(10):
        code = f"CN-{secrets.token_hex(5).upper()}"
        if not CommunityNeed.query.filter_by(reference_code=code).first():
            return code
    raise RuntimeError("Could not create a unique reference code.")


def possible_duplicates(need):
    """Recent entries with the same category and district, for staff to compare."""
    cutoff = now() - DUPLICATE_WINDOW
    others = (CommunityNeed.query
              .filter(CommunityNeed.id != need.id,
                      CommunityNeed.need_category == need.need_category,
                      CommunityNeed.area_id == need.area_id,
                      CommunityNeed.submitted_at >= cutoff,
                      CommunityNeed.review_status.in_(["PENDING", "VERIFIED"]))
              .order_by(CommunityNeed.submitted_at.desc()).limit(10).all())
    here = _squash(need.location_text)
    return [{"need": o, "same_location": _squash(o.location_text) == here} for o in others]


# ---- Public: submit a need ---------------------------------------------------
@bp.route("/community-needs/submit", methods=["GET", "POST"])
def submit():
    areas = _districts()
    errors = []
    if request.method == "POST":
        f = {k: v.strip() for k, v in request.form.items()}
        if f.get("website"):          # hidden trap field: only bots fill it in
            flash("Your request was received.")
            return redirect(url_for("community.board"))
        category = f.get("need_category")
        if category not in CATEGORIES:
            errors.append("Choose what kind of help is needed.")
        area_id = _parse_uuid(f.get("area_id"))
        if area_id not in {a.id for a in areas}:
            errors.append("Choose a district from the list.")
        location = re.sub(r"\s+", " ", f.get("location_text", ""))
        if not LOCATION_LEN[0] <= len(location) <= LOCATION_LEN[1]:
            errors.append(f"Enter the location or landmark ({LOCATION_LEN[0]} to {LOCATION_LEN[1]} characters).")
        description = f.get("need_description", "")
        if not DESCRIPTION_LEN[0] <= len(description) <= DESCRIPTION_LEN[1]:
            errors.append(f"Describe what is needed ({DESCRIPTION_LEN[0]} to {DESCRIPTION_LEN[1]} characters).")
        if not errors:
            # A double click or a page refresh must not create two entries.
            recent = CommunityNeed.query.filter(
                CommunityNeed.need_category == category, CommunityNeed.area_id == area_id,
                CommunityNeed.submitted_at >= now() - RESUBMIT_WINDOW).all()
            twin = next((n for n in recent if _squash(n.location_text) == _squash(location)
                         and _squash(n.need_description) == _squash(description)), None)
            if twin:
                flash("We already received this request a moment ago.")
                return redirect(url_for("community.track", ref=twin.reference_code))
            need = CommunityNeed(reference_code=_new_reference(), need_category=category,
                                 area_id=area_id, location_text=location,
                                 need_description=description, review_status="PENDING",
                                 publicly_visible=False)
            db.session.add(need)
            db.session.flush()
            db.session.add(CommunityNeedHistory(community_need_id=need.id, old_status=None,
                                                new_status="PENDING", note="Submitted by a citizen."))
            db.session.commit()
            return redirect(url_for("community.track", ref=need.reference_code, new=1))
    return render_template("community/submit.html", areas=areas, categories=CATEGORIES, errors=errors)


# ---- Public: verified help board ---------------------------------------------
@bp.route("/community-needs")
def board():
    category = request.args.get("category")
    category = category if category in CATEGORIES else ""
    area_id = _parse_uuid(request.args.get("district"))
    query = (CommunityNeed.query
             .filter(CommunityNeed.publicly_visible.is_(True), CommunityNeed.review_status == "VERIFIED"))
    if category:
        query = query.filter(CommunityNeed.need_category == category)
    if area_id:
        query = query.filter(CommunityNeed.area_id == area_id)
    needs = (query.order_by(CommunityNeed.verified_at.desc(), CommunityNeed.submitted_at.desc())
             .limit(BOARD_LIMIT).all())
    return render_template("community/board.html", needs=needs, categories=CATEGORIES,
                           districts=_districts(), category=category,
                           sel_district=str(area_id) if area_id else "")


# ---- Public: track a submitted need by reference ----------------------------
@bp.route("/community-needs/track")
def track():
    ref = request.args.get("ref", "").strip().upper()[:30]
    need = CommunityNeed.query.filter_by(reference_code=ref).first() if ref else None
    return render_template("community/track.html", ref=ref, need=need,
                           is_new=bool(request.args.get("new")) and need is not None,
                           status_help=STATUS_HELP)


# ---- Staff: review queue ----------------------------------------------------
@bp.route("/staff/community-needs")
@staff_only
def staff_list():
    status = request.args.get("status", "PENDING")
    status = status if status in STATUSES else ""          # "" means all
    category = request.args.get("category")
    category = category if category in CATEGORIES else ""
    area_id = _parse_uuid(request.args.get("district"))
    ref = request.args.get("ref", "").strip().upper()[:30]

    query = CommunityNeed.query
    if status:
        query = query.filter(CommunityNeed.review_status == status)
    if category:
        query = query.filter(CommunityNeed.need_category == category)
    if area_id:
        query = query.filter(CommunityNeed.area_id == area_id)
    if ref:
        query = query.filter(CommunityNeed.reference_code.contains(ref, autoescape=True))
    needs = query.order_by(CommunityNeed.submitted_at.desc()).limit(STAFF_LIMIT).all()

    counts = dict(db.session.query(CommunityNeed.review_status, db.func.count(CommunityNeed.id))
                  .group_by(CommunityNeed.review_status).all())
    return render_template("community/staff_list.html", needs=needs, statuses=STATUSES,
                           categories=CATEGORIES, districts=_districts(), counts=counts,
                           status=status, category=category, ref=ref,
                           sel_district=str(area_id) if area_id else "")


# ---- Staff: verify / reject / mark duplicate / resolve ----------------------
@bp.route("/staff/community-needs/<uuid:need_id>", methods=["GET", "POST"])
@staff_only
def review(need_id):
    need = db.get_or_404(CommunityNeed, need_id)
    if request.method == "POST":
        status = request.form.get("status", "")
        note = request.form.get("note", "").strip()[:2000]
        old = need.review_status
        if status not in STATUSES:
            flash("Choose a valid status.")
        elif status == old and not note:
            flash("Nothing to save: change the status or add a note.")
        elif status in NOTE_REQUIRED and not note:
            flash("Add a short note explaining why this request is not verified or is a duplicate.")
        elif status == "RESOLVED" and old != "VERIFIED":
            flash("Only a verified request can be marked as resolved. Verify it first.")
        else:
            staff = current_staff()
            db.session.add(CommunityNeedHistory(community_need_id=need.id, old_status=old,
                                                new_status=status, note=note or None,
                                                changed_by=staff.id))
            need.review_status = status
            if note:
                need.verification_notes = note
            need.publicly_visible = status == "VERIFIED"          # only verified help is public
            if status == "VERIFIED":
                need.verified_by, need.verified_at = staff.id, now()
            elif status in ("PENDING", "REJECTED", "DUPLICATE"):
                need.verified_by = need.verified_at = None
            db.session.commit()
            flash("Review saved." if status != old else "Note saved.")
        return redirect(url_for("community.review", need_id=need.id))
    history = (CommunityNeedHistory.query.filter_by(community_need_id=need.id)
               .order_by(CommunityNeedHistory.changed_at.desc(), CommunityNeedHistory.id.desc()).all())
    return render_template("community/review.html", n=need, history=history, statuses=STATUSES,
                           duplicates=possible_duplicates(need), note_required=NOTE_REQUIRED)
