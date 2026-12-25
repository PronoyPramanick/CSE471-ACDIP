"""Disaster alerts: models, publishing workflow, and public alert views."""
import uuid
from datetime import datetime, timedelta, timezone

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from sqlalchemy import Uuid, case, func, or_

from damage import Area
from disaster_weather import forecast_for_area
from extensions import db

bp = Blueprint("disaster_alerts", __name__)

# Disaster alerts model
class DisasterAlert(db.Model):
    __tablename__ = "app_disaster_alerts"

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(160), nullable=False)
    category = db.Column(db.String(40), nullable=False)
    severity = db.Column(db.String(20), nullable=False)
    location = db.Column(db.Text, nullable=False)
    details = db.Column(db.Text, nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True)

    created_by_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    resolved_at = db.Column(db.DateTime, nullable=True)
    status = db.Column(db.String(20), nullable=False, default="published")
    published_at = db.Column(db.DateTime, nullable=True, default=datetime.utcnow)
    source = db.Column(db.String(500), nullable=True)
    expires_at = db.Column(db.DateTime, nullable=True)
    verified_at = db.Column(db.DateTime, nullable=True)
    verified_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    districts = db.relationship("DisasterAlertArea", cascade="all, delete-orphan", back_populates="alert")

    __table_args__ = (
        db.Index("ix_app_disaster_alerts_active_created", "is_active", "created_at"),
        db.Index("ix_app_disaster_alerts_status_published", "status", "published_at"),
    )


class DisasterAlertArea(db.Model):
    __tablename__ = "app_disaster_alert_areas"
    alert_id = db.Column(db.Integer, db.ForeignKey("app_disaster_alerts.id", ondelete="CASCADE"), primary_key=True)
    area_id = db.Column(Uuid(as_uuid=True), db.ForeignKey("administrative_areas.id", ondelete="RESTRICT"), primary_key=True)
    alert = db.relationship("DisasterAlert", back_populates="districts")
    area = db.relationship("Area")

BD_TIMEZONE = timezone(timedelta(hours=6))


def parse_bd_datetime(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BD_TIMEZONE)
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


@bp.app_template_filter("bd_datetime_input")
def bd_datetime_input(value):
    if value is None:
        return ""
    return value.replace(tzinfo=timezone.utc).astimezone(BD_TIMEZONE).strftime("%Y-%m-%dT%H:%M")


def expire_due_alerts():
    due_alerts = DisasterAlert.query.filter(
        DisasterAlert.status == "published",
        DisasterAlert.expires_at.is_not(None),
        DisasterAlert.expires_at <= datetime.utcnow(),
    ).all()
    for alert in due_alerts:
        alert.status = "expired"
        alert.is_active = False
    if due_alerts:
        db.session.commit()

@bp.route("/alerts-dashboard")
def alerts_dashboard():
    expire_due_alerts()
    active_alert_count = DisasterAlert.query.filter_by(status="published", is_active=True).count()
    # Show saved past alerts by default so alerts remain visible after expiry.
    show_history = request.args.get("history", "1") == "1"

    search = request.args.get("q", "").strip()[:120]
    severity = request.args.get("severity", "").lower()
    category = request.args.get("category", "").lower()
    district_raw = request.args.get("district", "").strip()

    districts = Area.query.filter(
        or_(Area.area_type == "DISTRICT", Area.area_type.is_(None)),
        or_(Area.is_active.is_(True), Area.is_active.is_(None)),
    ).order_by(Area.area_name).all()
    selected_district = None
    if district_raw:
        try:
            candidate = db.session.get(Area, uuid.UUID(district_raw))
            if candidate and candidate in districts:
                selected_district = candidate
            else:
                district_raw = ""
        except (ValueError, TypeError):
            district_raw = ""

    if severity not in {"critical", "high", "moderate", "information"}:
        severity = ""

    if category not in {
        "cyclone", "flood", "fire", "landslide", "earthquake", "other"
    }:
        category = ""

    if session.get("user_role") == "admin":
        visible_statuses = ["verified", "published", "expired", "cancelled"] if show_history else ["verified", "published"]
    else:
        visible_statuses = ["published", "expired", "cancelled"] if show_history else ["published"]
    alerts_query = DisasterAlert.query.filter(DisasterAlert.status.in_(visible_statuses))

    if search:
        pattern = f"%{search}%"

        alerts_query = alerts_query.filter(or_(
            DisasterAlert.title.ilike(pattern),
            DisasterAlert.location.ilike(pattern),
            DisasterAlert.details.ilike(pattern),
            DisasterAlert.source.ilike(pattern),
        ))

    if severity:
        alerts_query = alerts_query.filter(
            DisasterAlert.severity == severity
        )

    if category:
        alerts_query = alerts_query.filter(
            DisasterAlert.category == category
        )

    if selected_district:
        alerts_query = alerts_query.filter(
            or_(DisasterAlert.location.ilike(f"%{selected_district.area_name}%"),
                DisasterAlert.id.in_(db.session.query(DisasterAlertArea.alert_id).filter(
                    DisasterAlertArea.area_id == selected_district.id)))
        )

    result_count = alerts_query.count()

    alerts = (
        alerts_query
        .order_by(DisasterAlert.created_at.desc())
        .limit(30)
        .all()
    )

    weather = None
    map_points = []
    if selected_district:
        weather = forecast_for_area(
            selected_district.area_name,
            float(selected_district.latitude) if selected_district.latitude is not None else None,
            float(selected_district.longitude) if selected_district.longitude is not None else None,
        )
        if not weather.get("error"):
            map_points.append({
                "kind": "weather", "name": selected_district.area_name,
                "lat": weather["latitude"], "lng": weather["longitude"],
                "summary": "OpenWeather forecast location",
            })

    for alert in alerts:
        location = (alert.location or "").casefold()
        alert_areas = [link.area for link in alert.districts if link.area]
        if not alert_areas:
            area = next((item for item in districts
                         if item.area_name and item.area_name.casefold() in location), None)
            alert_areas = [area] if area else []
        for area in alert_areas:
            latitude = float(area.latitude) if area.latitude is not None else None
            longitude = float(area.longitude) if area.longitude is not None else None
            if (selected_district and area.id == selected_district.id and weather
                    and not weather.get("error")):
                latitude, longitude = weather["latitude"], weather["longitude"]
            if latitude is not None and longitude is not None:
                map_points.append({
                    "kind": "alert", "name": alert.title, "area": area.area_name,
                    "category": alert.category, "severity": alert.severity,
                    "details": alert.details,
                    "updated": (alert.published_at or alert.created_at).strftime("%d %b %Y, %I:%M %p UTC"),
                    "lat": latitude, "lng": longitude,
                })

    return render_template(
        "alerts_dashboard.html",
        name=session.get("user_name", "there"),
        role=session.get("user_role", "citizen"),
        authenticated=bool(session.get("user_id")),
        show_history=show_history,
        alerts=alerts,
        active_alert_count=active_alert_count,
        result_count=result_count,
        search=search,
        selected_severity=severity,
        selected_category=category,
        districts=districts,
        selected_district=district_raw,
        selected_district_name=selected_district.area_name if selected_district else "",
        weather=weather,
        map_points=map_points,
    )


@bp.route("/alerts/<int:alert_id>")
def alert_detail(alert_id):
    expire_due_alerts()
    alert = db.get_or_404(DisasterAlert, alert_id)
    is_admin = session.get("user_role") == "admin" and bool(session.get("user_id"))
    if alert.status not in {"published", "expired", "cancelled"} and not is_admin:
        return redirect(url_for("disaster_alerts.alerts_dashboard"))
    return render_template("alert_detail.html", alert=alert, is_admin=is_admin)


@bp.route("/alerts", methods=["POST"])
def create_alert():
    if not session.get("user_id"):
        return redirect(url_for("login"))
    if session.get("user_role") != "admin":
        flash("Only authorized staff can manage disaster alerts.", "error")
        return redirect(url_for("disaster_alerts.alerts_dashboard"))

    title = request.form.get("title", "").strip()
    category = request.form.get("category", "").strip().lower()
    severity = request.form.get("severity", "").strip().lower()
    details = request.form.get("details", "").strip()
    source = request.form.get("source", "").strip()
    try:
        ids = list(dict.fromkeys(uuid.UUID(value) for value in request.form.getlist("district_ids")))
        expiry = parse_bd_datetime(request.form["expires_at"]) if request.form.get("expires_at") else None
    except (ValueError, TypeError):
        ids, expiry = [], None
    areas = Area.query.filter(Area.id.in_(ids)).all() if ids else []
    areas = [area for area in areas if area.area_type in (None, "DISTRICT")]
    categories = {"cyclone", "flood", "fire", "landslide", "earthquake", "other"}
    severities = {"critical", "high", "moderate", "information"}
    if (not title or len(title) > 160 or not details or not areas or not source or len(source) > 500 or not expiry
            or category not in categories or severity not in severities
            or (expiry and expiry <= datetime.utcnow())):
        flash("Add valid alert details, at least one district, and a future expiry time.", "error")
    else:
        alert = DisasterAlert(title=title, category=category, severity=severity,
                              location=", ".join(area.area_name for area in areas), details=details,
                              source=source, expires_at=expiry, created_by_id=session["user_id"],
                              status="published", is_active=True, published_at=datetime.utcnow(),
                              verified_at=datetime.utcnow(), verified_by_id=session["user_id"])
        alert.districts.extend(DisasterAlertArea(area=area) for area in areas)
        db.session.add(alert)
        db.session.commit()
        flash("Alert verified and published.", "success")
    return redirect(url_for("disaster_alerts.alerts_dashboard"))


@bp.route("/alerts/<int:alert_id>/resolve", methods=["POST"])
def resolve_alert(alert_id):
    if not session.get("user_id"):
        return redirect(url_for("login"))
    if session.get("user_role") != "admin":
        flash("Only authorized staff can cancel disaster alerts.", "error")
        return redirect(url_for("disaster_alerts.alerts_dashboard"))
    alert = db.get_or_404(DisasterAlert, alert_id)
    alert.is_active, alert.status = False, "cancelled"
    alert.resolved_at = datetime.utcnow()
    db.session.commit()
    flash("Alert cancelled.", "success")
    return redirect(url_for("disaster_alerts.alerts_dashboard", history=1))


@bp.route("/alerts/<int:alert_id>/edit", methods=["POST"])
def edit_alert(alert_id):
    if not session.get("user_id"):
        return redirect(url_for("login"))
    if session.get("user_role") != "admin":
        flash("Only authorized staff can manage disaster alerts.", "error")
        return redirect(url_for("disaster_alerts.alerts_dashboard"))
    alert = db.get_or_404(DisasterAlert, alert_id)
    title = request.form.get("title", "").strip()
    category = request.form.get("category", "").strip().lower()
    severity = request.form.get("severity", "").strip().lower()
    details = request.form.get("details", "").strip()
    source = request.form.get("source", "").strip()
    try:
        ids = list(dict.fromkeys(uuid.UUID(value) for value in request.form.getlist("district_ids")))
        expiry = parse_bd_datetime(request.form["expires_at"]) if request.form.get("expires_at") else None
    except (ValueError, TypeError):
        ids, expiry = [], None
    areas = Area.query.filter(Area.id.in_(ids)).all() if ids else []
    areas = [area for area in areas if area.area_type in (None, "DISTRICT")]
    if (not title or len(title) > 160 or not details or not areas or not source or len(source) > 500 or not expiry
            or category not in {"cyclone", "flood", "fire", "landslide", "earthquake", "other"}
            or severity not in {"critical", "high", "moderate", "information"}
            or (expiry and expiry <= datetime.utcnow())):
        flash("Review the alert fields and provide at least one district and a future expiry time.", "error")
    else:
        alert.title, alert.category, alert.severity = title, category, severity
        alert.details, alert.source, alert.expires_at = details, source, expiry
        alert.location = ", ".join(area.area_name for area in areas)
        alert.districts.clear()
        alert.districts.extend(DisasterAlertArea(area=area) for area in areas)
        # Changes are made by an authorized admin and immediately republished.
        alert.status, alert.is_active = "published", True
        alert.verified_at = datetime.utcnow()
        alert.verified_by_id = session["user_id"]
        alert.published_at = datetime.utcnow()
        alert.resolved_at = None
        db.session.commit()
        flash("Alert updated and published.", "success")
    return redirect(url_for("disaster_alerts.alerts_dashboard", history=1))


@bp.route("/alerts/<int:alert_id>/publish", methods=["POST"])
def publish_alert(alert_id):
    if not session.get("user_id") or session.get("user_role") != "admin":
        flash("Only authorized staff can publish alerts.", "error")
        return redirect(url_for("disaster_alerts.alerts_dashboard"))
    alert = db.get_or_404(DisasterAlert, alert_id)
    if alert.status != "verified" or not alert.verified_at:
        flash("This alert is not in a publishable verified state.", "error")
    elif not alert.source or not alert.expires_at:
        flash("This older alert is missing its source or expiry time. Open Edit alert, add both, then save to publish it.", "error")
    elif alert.expires_at and alert.expires_at <= datetime.utcnow():
        alert.status, alert.is_active = "expired", False
        db.session.commit()
        flash("This alert has passed its expiry time.", "error")
    else:
        alert.status, alert.is_active = "published", True
        alert.published_at = datetime.utcnow()
        db.session.commit()
        flash("Verified alert published.", "success")
    return redirect(url_for("disaster_alerts.alerts_dashboard"))
