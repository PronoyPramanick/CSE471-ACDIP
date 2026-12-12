"""Shelter & Evacuation module: Shelter Locator + Shelter Facilities Information.

Maps onto the ERD tables that already exist in the shared Neon database
(administrative_areas, shelters, shelter_facilities, shelter_facility_status).
NO migration is needed for these tables, and you must NOT run
`flask db migrate` expecting it to create them: they are already in the DB.

Other modules that need the shelters table (e.g. Shelter Capacity Management)
should import Shelter from here instead of declaring a second model for the
same table.
"""
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from functools import wraps
import secrets

import click
from flask import (Blueprint, abort, flash, redirect, render_template, request,
                   session, url_for)
from sqlalchemy import Uuid, or_
from sqlalchemy.orm import contains_eager

from extensions import db

shelters_bp = Blueprint("shelters", __name__)

# ---- Settings you may want to tweak -------------------------------------
STAFF_ROLE = "admin"          # session["user_role"] value allowed to edit shelters
STALE_AFTER = timedelta(hours=72)   # older than this -> "may be out of date"
MAX_COMPARE = 4
DEFAULT_FACILITIES = [
    ("Drinking water", "Safe drinking water is available"),
    ("Toilets", "Working toilets are available"),
    ("Electricity", "Electricity or backup power is available"),
    ("Accessibility support", "Ramps or help for people with disabilities and the elderly"),
    ("Medical assistance", "First aid or medical staff on site"),
]
STATUS_VERIFIED = "verified"
STATUS_UNVERIFIED = "unverified"


def utcnow():
    return datetime.now(timezone.utc)


# ---- Models (column names follow SURAKSHA_Database_Schema_Corrected.pdf) --
SMALLINT = db.SmallInteger().with_variant(db.Integer(), "sqlite")


class AdministrativeArea(db.Model):
    __tablename__ = "administrative_areas"

    id = db.Column(Uuid, primary_key=True, default=uuid.uuid4)
    parent_area_id = db.Column(Uuid, db.ForeignKey("administrative_areas.id"))
    area_name = db.Column(db.String(150), nullable=False)
    area_type = db.Column(db.String(30))
    area_code = db.Column(db.String(50), unique=True)
    latitude = db.Column(db.Numeric(9, 6))
    longitude = db.Column(db.Numeric(9, 6))
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow)


class Shelter(db.Model):
    __tablename__ = "shelters"

    id = db.Column(Uuid, primary_key=True, default=uuid.uuid4)
    shelter_name = db.Column(db.String(200), nullable=False)
    address_text = db.Column(db.Text)
    area_id = db.Column(Uuid, db.ForeignKey("administrative_areas.id"))
    contact_phone = db.Column(db.String(30))
    latitude = db.Column(db.Numeric(9, 6))
    longitude = db.Column(db.Numeric(9, 6))
    # The real table rejects NULL capacity, so every new shelter must supply both numbers.
    # They are managed afterwards by Shelter Capacity Management.
    total_capacity = db.Column(db.Integer, nullable=False)
    current_occupancy = db.Column(db.Integer, nullable=False, default=0)
    information_status = db.Column(db.String(20))
    last_verified_at = db.Column(db.DateTime(timezone=True))
    # FK to staff_users.id in the real DB. The app still logs in through the legacy
    # `users` table (integer ids), so this stays NULL until auth moves to staff_users.
    managed_by = db.Column(Uuid)
    created_at = db.Column(db.DateTime(timezone=True), default=utcnow)
    updated_at = db.Column(db.DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    # Business rules from the schema document. They already exist in the real database;
    # declaring them here only makes local test databases behave the same way.
    __table_args__ = (
        db.CheckConstraint("total_capacity >= 0", name="ck_shelters_total_capacity_nonneg"),
        db.CheckConstraint("current_occupancy >= 0", name="ck_shelters_current_occupancy_nonneg"),
        db.CheckConstraint("current_occupancy <= total_capacity", name="ck_shelters_occupancy_within_capacity"),
    )

    area = db.relationship(AdministrativeArea)


class ShelterFacility(db.Model):
    __tablename__ = "shelter_facilities"

    id = db.Column(SMALLINT, primary_key=True, autoincrement=True)
    facility_name = db.Column(db.String(100), nullable=False, unique=True)
    description = db.Column(db.Text)


class ShelterFacilityStatus(db.Model):
    __tablename__ = "shelter_facility_status"

    shelter_id = db.Column(Uuid, db.ForeignKey("shelters.id"), primary_key=True)
    facility_id = db.Column(SMALLINT, db.ForeignKey("shelter_facilities.id"), primary_key=True)
    is_available = db.Column(db.Boolean, nullable=False, default=False)
    notes = db.Column(db.Text)
    last_checked_at = db.Column(db.DateTime(timezone=True))
    updated_by = db.Column(Uuid)  # FK to staff_users.id; NULL for now (see Shelter.managed_by)


# ---- Helpers --------------------------------------------------------------
def _aware(ts):
    if ts is not None and ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)  # SQLite returns naive datetimes
    return ts


def is_stale(ts):
    ts = _aware(ts)
    return ts is None or utcnow() - ts > STALE_AFTER


@shelters_bp.app_template_filter("shelter_dt")
def shelter_dt(ts):
    ts = _aware(ts)
    return ts.strftime("%d %b %Y, %I:%M %p UTC") if ts else "Never"


@shelters_bp.app_template_filter("shelter_stale")
def shelter_stale(ts):
    return is_stale(ts)


def _parse_uuid(value):
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


def _like(term):
    return "%" + term.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%"


def _districts():
    """Areas that actually have at least one shelter (works whatever area_type values the team used)."""
    return (AdministrativeArea.query.join(Shelter, Shelter.area_id == AdministrativeArea.id)
            .distinct().order_by(AdministrativeArea.area_name).all())


def _shelter_query(area_id=None, text=None):
    query = (Shelter.query.outerjoin(Shelter.area).options(contains_eager(Shelter.area))
             .order_by(AdministrativeArea.area_name, Shelter.shelter_name))
    if area_id:
        query = query.filter(Shelter.area_id == area_id)
    if text:
        query = query.filter(or_(Shelter.shelter_name.ilike(_like(text), escape="\\"),
                                 Shelter.address_text.ilike(_like(text), escape="\\")))
    return query


def _facility_data(shelters):
    """(facilities, {(shelter_id, facility_id): status}, {shelter_id: latest last_checked_at})"""
    facilities = ShelterFacility.query.order_by(ShelterFacility.id).all()
    ids = [s.id for s in shelters]
    statuses = (ShelterFacilityStatus.query.filter(ShelterFacilityStatus.shelter_id.in_(ids)).all()
                if ids else [])
    by_key = {(st.shelter_id, st.facility_id): st for st in statuses}
    latest = {}
    for st in statuses:
        ts = _aware(st.last_checked_at)
        if ts and (st.shelter_id not in latest or ts > latest[st.shelter_id]):
            latest[st.shelter_id] = ts
    return facilities, by_key, latest


def _csrf_token():
    if "shelter_csrf" not in session:
        session["shelter_csrf"] = secrets.token_urlsafe(24)
    return session["shelter_csrf"]


shelters_bp.add_app_template_global(_csrf_token, "shelter_csrf_token")


def staff_required(view):
    """Staff-only pages. Today that means the app's existing 'admin' login role."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            flash("Sign in as staff to manage shelters.", "error")
            return redirect(url_for("login"))
        if session.get("user_role") != STAFF_ROLE:
            flash("Only authorised staff can manage shelter information.", "error")
            return redirect(url_for("shelters.shelter_list"))
        if request.method == "POST":
            sent = request.form.get("csrf_token", "")
            if not sent or not secrets.compare_digest(sent, session.get("shelter_csrf", "")):
                abort(400, "Invalid or missing form token. Reload the page and try again.")
        return view(*args, **kwargs)
    return wrapped


# ---- Public: Shelter Locator ---------------------------------------------
@shelters_bp.route("/shelters")
def shelter_list():
    area_id = _parse_uuid(request.args.get("district"))
    text = request.args.get("q", "").strip()[:100]
    shelters = _shelter_query(area_id, text).all()
    points = [{"id": str(s.id), "name": s.shelter_name, "address": s.address_text or "",
               "lat": float(s.latitude), "lng": float(s.longitude),
               "url": url_for("shelters.shelter_detail", shelter_id=s.id)}
              for s in shelters if s.latitude is not None and s.longitude is not None]
    return render_template("shelters/list.html", shelters=shelters, districts=_districts(),
                           sel_district=str(area_id) if area_id else "", q=text, points=points)


@shelters_bp.route("/shelters/<uuid:shelter_id>")
def shelter_detail(shelter_id):
    shelter = db.get_or_404(Shelter, shelter_id)
    facilities, by_key, latest = _facility_data([shelter])
    return render_template("shelters/detail.html", s=shelter, facilities=facilities,
                           by_key=by_key, last_checked=latest.get(shelter.id))


# ---- Public: Shelter Facilities Information ------------------------------
@shelters_bp.route("/shelters/facilities")
def facilities_overview():
    area_id = _parse_uuid(request.args.get("district"))
    shelters = _shelter_query(area_id).all()
    facilities, by_key, latest = _facility_data(shelters)
    return render_template("shelters/facilities.html", shelters=shelters, facilities=facilities,
                           by_key=by_key, latest=latest, districts=_districts(),
                           sel_district=str(area_id) if area_id else "", max_compare=MAX_COMPARE)


@shelters_bp.route("/shelters/compare")
def compare():
    ids = []
    for raw in request.args.getlist("ids"):
        parsed = _parse_uuid(raw)
        if parsed and parsed not in ids:
            ids.append(parsed)
    ids = ids[:MAX_COMPARE]
    shelters = _shelter_query().filter(Shelter.id.in_(ids)).all() if ids else []
    if len(shelters) < 2:
        flash(f"Select between 2 and {MAX_COMPARE} shelters to compare.", "error")
        return redirect(url_for("shelters.facilities_overview"))
    facilities, by_key, latest = _facility_data(shelters)
    return render_template("shelters/compare.html", shelters=shelters, facilities=facilities,
                           by_key=by_key, latest=latest)


# ---- Staff: manage shelters & facilities ---------------------------------
@shelters_bp.route("/staff/shelters")
@staff_required
def staff_list():
    shelters = _shelter_query().all()
    _, _, latest = _facility_data(shelters)
    return render_template("shelters/staff_list.html", shelters=shelters, latest=latest)


def _decimal_coord(raw, low, high, label, errors):
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        value = Decimal(raw).quantize(Decimal("0.000001"))
    except InvalidOperation:
        errors.append(f"{label} must be a number.")
        return None
    if not (low <= value <= high):
        errors.append(f"{label} must be between {low} and {high}.")
        return None
    return value


@shelters_bp.route("/staff/shelters/new", methods=["GET", "POST"])
@shelters_bp.route("/staff/shelters/<uuid:shelter_id>/edit", methods=["GET", "POST"])
@staff_required
def staff_form(shelter_id=None):
    shelter = db.get_or_404(Shelter, shelter_id) if shelter_id else None
    areas = (AdministrativeArea.query.filter(or_(AdministrativeArea.is_active.is_(True),
                                                 AdministrativeArea.is_active.is_(None)))
             .order_by(AdministrativeArea.area_name).all())
    form = request.form if request.method == "POST" else {}

    if request.method == "POST":
        errors = []
        name = form.get("shelter_name", "").strip()
        address = form.get("address_text", "").strip()
        phone = form.get("contact_phone", "").strip()
        area_id = _parse_uuid(form.get("area_id"))
        if not name or len(name) > 200:
            errors.append("Shelter name is required (200 characters maximum).")
        if not address:
            errors.append("Address is required.")
        if len(phone) > 30:
            errors.append("Contact phone must be 30 characters or fewer.")
        if not area_id or not db.session.get(AdministrativeArea, area_id):
            errors.append("Choose a district or area from the list.")
        lat = _decimal_coord(form.get("latitude"), Decimal(-90), Decimal(90), "Latitude", errors)
        lng = _decimal_coord(form.get("longitude"), Decimal(-180), Decimal(180), "Longitude", errors)
        if (lat is None) != (lng is None) and not errors:
            errors.append("Enter both latitude and longitude, or leave both empty.")
        capacity = None
        if shelter is None:  # capacity is set once here; later changes belong to capacity management
            raw = form.get("total_capacity", "").strip()
            if raw.isascii() and raw.isdigit() and 1 <= int(raw) <= 1_000_000:
                capacity = int(raw)
            else:
                errors.append("Total capacity must be a whole number between 1 and 1,000,000.")

        if errors:
            for message in errors:
                flash(message, "error")
        else:
            if shelter is None:
                shelter = Shelter(information_status=STATUS_UNVERIFIED,
                                  total_capacity=capacity, current_occupancy=0)
                db.session.add(shelter)
            shelter.shelter_name, shelter.address_text = name, address
            shelter.contact_phone, shelter.area_id = phone or None, area_id
            shelter.latitude, shelter.longitude = lat, lng
            if form.get("mark_verified"):
                shelter.information_status = STATUS_VERIFIED
                shelter.last_verified_at = utcnow()
            db.session.commit()
            flash("Shelter saved.", "success")
            return redirect(url_for("shelters.staff_list"))

    return render_template("shelters/staff_form.html", s=shelter, areas=areas, form=form)


@shelters_bp.route("/staff/shelters/<uuid:shelter_id>/facilities", methods=["GET", "POST"])
@staff_required
def staff_facilities(shelter_id):
    shelter = db.get_or_404(Shelter, shelter_id)
    facilities, by_key, _ = _facility_data([shelter])
    if request.method == "POST":
        now = utcnow()
        for facility in facilities:
            note = request.form.get(f"note_{facility.id}", "").strip()[:500]
            available = f"avail_{facility.id}" in request.form
            status = by_key.get((shelter.id, facility.id))
            if status is None:
                status = ShelterFacilityStatus(shelter_id=shelter.id, facility_id=facility.id)
                db.session.add(status)
            status.is_available, status.notes = available, note or None
            status.last_checked_at = now
        db.session.commit()
        flash("Facility information saved and marked as checked now.", "success")
        return redirect(url_for("shelters.staff_list"))
    return render_template("shelters/staff_facilities.html", s=shelter, facilities=facilities,
                           by_key=by_key)


# ---- CLI: flask --app app shelters seed ----------------------------------
SAMPLE_SHELTERS = [
    # name, upazila/address, district, lat, lng, phone, total capacity
    ("[SAMPLE] Kutubdia Cyclone Shelter", "Kutubdia Upazila", "Cox's Bazar", "21.819000", "91.861000", "01700-000001", 500),
    ("[SAMPLE] Teknaf Primary School Shelter", "Teknaf Sadar", "Cox's Bazar", "20.862600", "92.297900", "01700-000002", 300),
    ("[SAMPLE] Barguna Multipurpose Shelter", "Barguna Sadar", "Barguna", "22.159000", "90.126000", "01700-000003", 800),
    ("[SAMPLE] Kalapara Coastal Shelter", "Kalapara Upazila", "Patuakhali", "21.989000", "90.240000", "01700-000004", 400),
    ("[SAMPLE] Sandwip Cyclone Centre", "Sandwip Upazila", "Chattogram", "22.487000", "91.441000", "01700-000005", 600),
]


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


@shelters_bp.cli.command("seed")
@click.option("--sample-data", is_flag=True, help="Also add clearly-labelled [SAMPLE] shelters for demos.")
@click.option("--remove-sample", is_flag=True, help="Delete the [SAMPLE] shelters (and unused SAMPLE areas).")
def seed(sample_data, remove_sample):
    """Add the 5 standard facility types (safe to re-run). Optional demo data."""
    if remove_sample:
        victims = Shelter.query.filter(Shelter.shelter_name.like("[SAMPLE]%")).all()
        for s in victims:
            ShelterFacilityStatus.query.filter_by(shelter_id=s.id).delete()
            db.session.delete(s)
        db.session.flush()
        for area in AdministrativeArea.query.filter(AdministrativeArea.area_code.like("SAMPLE-%")).all():
            if not Shelter.query.filter_by(area_id=area.id).first():
                db.session.delete(area)
        db.session.commit()
        click.echo(f"Removed {len(victims)} sample shelter(s).")
        return

    added = 0
    for name, description in DEFAULT_FACILITIES:
        if not ShelterFacility.query.filter_by(facility_name=name).first():
            db.session.add(ShelterFacility(facility_name=name, description=description))
            added += 1
    db.session.commit()
    click.echo(f"Facility types added: {added} (others already existed).")

    if not sample_data:
        return
    click.echo("WARNING: the database may be shared with your whole team.")
    if not click.confirm("Add [SAMPLE] shelters and any missing districts to it?"):
        return
    facilities = ShelterFacility.query.order_by(ShelterFacility.id).all()
    now = utcnow()
    created = 0
    for i, (name, address, district, lat, lng, phone, capacity) in enumerate(SAMPLE_SHELTERS):
        if Shelter.query.filter_by(shelter_name=name).first():
            continue
        area = (AdministrativeArea.query
                .filter(AdministrativeArea.area_name.ilike(district)).first())
        if area is None:
            area = AdministrativeArea(area_name=district, area_type="district",
                                      area_code="SAMPLE-" + _slug(district), is_active=True,
                                      latitude=Decimal(lat), longitude=Decimal(lng))
            db.session.add(area)
            db.session.flush()
        shelter = Shelter(shelter_name=name, address_text=address, area_id=area.id,
                          contact_phone=phone, latitude=Decimal(lat), longitude=Decimal(lng),
                          total_capacity=capacity, current_occupancy=0,
                          information_status=STATUS_VERIFIED, last_verified_at=now)
        db.session.add(shelter)
        db.session.flush()
        for j, facility in enumerate(facilities):
            db.session.add(ShelterFacilityStatus(
                shelter_id=shelter.id, facility_id=facility.id,
                is_available=((i + j) % 3 != 0), last_checked_at=now,
                notes="Sample data" if j == 0 else None))
        created += 1
    db.session.commit()
    click.echo(f"Sample shelters added: {created}. Remove later with: flask --app app shelters seed --remove-sample")
