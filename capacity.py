"""Shelter Capacity Management (Module 3, Sadia Kader).

Uses the existing `shelters` table (model imported from shelters.py) and the
`shelter_capacity_history` table, which already exists in the shared database.
Do NOT run `flask db migrate` for it.
"""
import re
from datetime import timedelta

from flask import Blueprint, flash, redirect, render_template, request, url_for
from sqlalchemy import Uuid, func

from damage import current_staff
from extensions import db
from shelters import Shelter, _aware, staff_required, utcnow

capacity_bp = Blueprint("capacity", __name__)

# Occupancy changes fast in an emergency, so a figure is only called "current"
# for this long after staff last updated it.
CAPACITY_STALE_AFTER = timedelta(hours=12)
NEAR_FULL_PERCENT = 90
LOW_CAPACITY_PERCENT = 10
MAX_CAPACITY = 1_000_000


class CapacityHistory(db.Model):
    __tablename__ = "shelter_capacity_history"
    id = db.Column(db.BigInteger().with_variant(db.Integer(), "sqlite"), db.Identity(), primary_key=True)
    shelter_id = db.Column(Uuid, db.ForeignKey("shelters.id"), nullable=False)
    total_capacity = db.Column(db.Integer, nullable=False)
    occupancy = db.Column(db.Integer, nullable=False)
    updated_by = db.Column(Uuid, db.ForeignKey("staff_users.id"))
    recorded_at = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)


def _updated_times():
    """Latest staff update time per shelter, loaded once per request."""
    if not hasattr(request, "_capacity_times"):  # cached on the request, so it is never stale
        rows = db.session.query(CapacityHistory.shelter_id, func.max(CapacityHistory.recorded_at)).group_by(
            CapacityHistory.shelter_id)
        request._capacity_times = {sid: _aware(ts) for sid, ts in rows}
    return request._capacity_times


@capacity_bp.app_template_global("capacity_view")
def capacity_view(shelter):
    """Remaining places are calculated from the stored values, never typed in by hand."""
    total, occupied = shelter.total_capacity, shelter.current_occupancy
    updated = _updated_times().get(shelter.id)
    if updated is None:
        state = "unconfirmed"
    elif utcnow() - updated > CAPACITY_STALE_AFTER:
        state = "stale"
    else:
        state = "current"
    remaining = max(total - occupied, 0)
    percent = round(100 * occupied / total) if total else 0
    remaining_percent = 100 * remaining / total if total else 0
    full = total > 0 and remaining == 0
    near_full = total > 0 and not full and percent >= NEAR_FULL_PERCENT
    return {"total": total, "occupied": occupied, "remaining": remaining, "updated_at": updated,
            "state": state, "full": full, "near_full": near_full,
            "low_capacity": total > 0 and remaining_percent <= LOW_CAPACITY_PERCENT,
            "percent": percent, "remaining_percent": round(remaining_percent, 1)}


def _whole_number(raw, low, high):
    raw = (raw or "").strip()
    if not re.fullmatch(r"\d{1,7}", raw) or not low <= int(raw) <= high:
        return None
    return int(raw)


@capacity_bp.route("/staff/capacity")
@staff_required
def staff_overview():
    all_shelters = Shelter.query.order_by(Shelter.shelter_name).all()
    cards = []
    areas = {}
    alerts = []
    for shelter in all_shelters:
        capacity = capacity_view(shelter)
        cards.append((shelter, capacity))
        area_name = shelter.area.area_name if shelter.area else "Unassigned"
        area = areas.setdefault(area_name, {"name": area_name, "shelters": 0, "total": 0,
                                             "occupied": 0, "remaining": 0, "full": 0, "near_full": 0})
        area["shelters"] += 1
        area["total"] += capacity["total"]
        area["occupied"] += capacity["occupied"]
        area["remaining"] += capacity["remaining"]
        area["full"] += int(capacity["full"])
        area["near_full"] += int(capacity["near_full"])
        if capacity["low_capacity"]:
            alerts.append((shelter, capacity))

    totals = {"total": sum(c["total"] for _, c in cards),
              "occupied": sum(c["occupied"] for _, c in cards)}
    totals["remaining"] = totals["total"] - totals["occupied"]
    status = request.args.get("status", "all")
    if status not in {"all", "full", "near_full", "available"}:
        status = "all"
    filtered = [(s, c) for s, c in cards if status == "all"
                or (status == "full" and c["full"])
                or (status == "near_full" and c["near_full"])
                or (status == "available" and not c["full"] and not c["near_full"])]
    return render_template("shelters/capacity_staff.html", shelters=filtered, totals=totals,
                           areas=sorted(areas.values(), key=lambda a: a["name"].casefold()),
                           alerts=alerts, status=status)


@capacity_bp.route("/staff/capacity/<uuid:shelter_id>", methods=["GET", "POST"])
@staff_required
def staff_update(shelter_id):
    shelter = db.get_or_404(Shelter, shelter_id, with_for_update=True)
    form = {"total_capacity": shelter.total_capacity, "current_occupancy": shelter.current_occupancy}
    if request.method == "POST":
        form = {k: request.form.get(k, "").strip() for k in form}
        total = _whole_number(form["total_capacity"], 1, MAX_CAPACITY)
        occupied = _whole_number(form["current_occupancy"], 0, MAX_CAPACITY)
        if total is None:
            flash(f"Total capacity must be a whole number from 1 to {MAX_CAPACITY:,}.", "error")
        elif occupied is None:
            flash("Current occupancy must be a whole number, 0 or more.", "error")
        elif occupied > total:
            flash("Current occupancy cannot be more than the total capacity.", "error")
        else:
            staff = current_staff()
            shelter.total_capacity, shelter.current_occupancy = total, occupied
            db.session.add(CapacityHistory(shelter_id=shelter.id, total_capacity=total, occupancy=occupied,
                                           updated_by=staff.id if staff else None))
            db.session.commit()
            flash(f"Capacity saved: {total - occupied} of {total} places remaining.", "success")
            return redirect(url_for("capacity.staff_update", shelter_id=shelter.id))
        db.session.rollback()
    history = list(reversed(CapacityHistory.query.filter_by(shelter_id=shelter.id).order_by(
        CapacityHistory.recorded_at.desc(), CapacityHistory.id.desc()).limit(15).all()))
    return render_template("shelters/capacity_form.html", s=shelter, form=form, history=history)
