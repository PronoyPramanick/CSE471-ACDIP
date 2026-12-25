"""Affected-area and severity information: models and staff-maintained views."""
import math
import uuid
from datetime import datetime

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from sqlalchemy import Uuid, or_

from damage import Area
from disaster_weather import forecast_for_area
from extensions import db

bp = Blueprint("affected_area_info", __name__)

class AffectedAreaRecord(db.Model):
    __tablename__ = "affected_area_records"

    id = db.Column(db.Integer, primary_key=True)
    area_id = db.Column(Uuid(as_uuid=True), db.ForeignKey("administrative_areas.id", ondelete="RESTRICT"), nullable=True)
    area_name = db.Column(db.String(160), nullable=True)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    disaster_type = db.Column(db.String(40), nullable=False)
    severity = db.Column(db.String(20), nullable=False)
    description = db.Column(db.Text, nullable=False)
    upazilas = db.Column(db.Text, nullable=True)
    affected_population = db.Column(db.Integer, nullable=True)
    disruptions = db.Column(db.Text, nullable=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    area = db.relationship("Area")
    history = db.relationship("AffectedAreaHistory", cascade="all, delete-orphan", order_by="AffectedAreaHistory.recorded_at.desc()")
    __table_args__ = (db.Index("ix_affected_area_records_area_type", "area_id", "disaster_type"),)


class AffectedAreaHistory(db.Model):
    __tablename__ = "affected_area_history"
    id = db.Column(db.Integer, primary_key=True)
    affected_area_id = db.Column(db.Integer, db.ForeignKey("affected_area_records.id", ondelete="CASCADE"), nullable=False)
    severity = db.Column(db.String(20), nullable=False)
    description = db.Column(db.Text, nullable=False)
    upazilas = db.Column(db.Text, nullable=True)
    affected_population = db.Column(db.Integer, nullable=True)
    disruptions = db.Column(db.Text, nullable=True)
    recorded_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    recorded_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    __table_args__ = (db.Index("ix_affected_area_history_recorded", "affected_area_id", "recorded_at"),)

@bp.route("/affected-areas", methods=["GET", "POST"])
def affected_areas():
    is_admin = session.get("user_role") == "admin" and bool(session.get("user_id"))
    if request.method == "POST":
        if not is_admin:
            flash("Only authorized staff can maintain affected-area records.", "error")
            return redirect(url_for("affected_area_info.affected_areas"))
        area_raw = request.form.get("area_id", "")
        area_name = request.form.get("area_name", "").strip()
        disaster_type = request.form.get("disaster_type", "").strip().lower()
        severity = request.form.get("severity", "").strip().lower()
        description = request.form.get("description", "").strip()
        upazilas = request.form.get("upazilas", "").strip()[:2000]
        disruptions = request.form.get("disruptions", "").strip()[:2000]
        population_raw = request.form.get("affected_population", "").strip()
        try:
            affected_population = int(population_raw) if population_raw else None
        except ValueError:
            affected_population = -1
        try:
            latitude = float(request.form.get("latitude", ""))
            longitude = float(request.form.get("longitude", ""))
        except (ValueError, TypeError):
            latitude = longitude = None
        try:
            area_id = uuid.UUID(area_raw)
            area = db.session.get(Area, area_id)
        except (ValueError, TypeError):
            area = None
        if (not area or area.area_type not in (None, "DISTRICT") or not area_name or len(area_name) > 160
                or latitude is None or longitude is None or not math.isfinite(latitude) or not math.isfinite(longitude)
                or not -90 <= latitude <= 90 or not -180 <= longitude <= 180
                or disaster_type not in {"cyclone", "flood", "fire", "landslide", "earthquake", "other"}
                or severity not in {"critical", "high", "moderate", "low"} or not description or len(description) > 2000
                or (affected_population is not None and affected_population < 0)):
            flash("Enter an area name, valid district coordinates, disaster type, staff-verified severity, and description.", "error")
        else:
            record_id = request.form.get("record_id", "").strip()
            record = db.session.get(AffectedAreaRecord, int(record_id)) if record_id.isdigit() else None
            if record is None:
                record = AffectedAreaRecord.query.filter_by(area_id=area.id, area_name=area_name, disaster_type=disaster_type).first()
                if record is None:
                    record = AffectedAreaRecord(area_id=area.id, updated_by_id=session["user_id"])
                    db.session.add(record)
            record.area_id, record.disaster_type = area.id, disaster_type
            record.area_name, record.latitude, record.longitude = area_name, latitude, longitude
            record.severity, record.description = severity, description
            record.upazilas, record.affected_population, record.disruptions = upazilas, affected_population, disruptions
            record.updated_by_id = session["user_id"]
            record.updated_at = datetime.utcnow()
            record.history.append(AffectedAreaHistory(
                severity=severity, description=description, upazilas=upazilas or None,
                affected_population=affected_population, disruptions=disruptions or None,
                recorded_at=record.updated_at, recorded_by_id=session["user_id"],
            ))
            db.session.commit()
            flash("District situation saved. The update was added to its history.", "success")
        return redirect(url_for("affected_area_info.affected_areas"))

    districts = Area.query.filter(or_(Area.area_type == "DISTRICT", Area.area_type.is_(None)), or_(Area.is_active.is_(True), Area.is_active.is_(None))).order_by(Area.area_name).all()
    query = AffectedAreaRecord.query.join(Area)
    district_raw = request.args.get("district", "")
    disaster_type = request.args.get("type", "").lower()
    severity_filter = request.args.get("severity", "").lower()
    selected_area = None
    if district_raw:
        try:
            selected_area = db.session.get(Area, uuid.UUID(district_raw))
        except (ValueError, TypeError):
            selected_area = None
        if selected_area:
            query = query.filter(AffectedAreaRecord.area_id == selected_area.id)
    valid_types = {"cyclone", "flood", "fire", "landslide", "earthquake", "other"}
    if disaster_type in valid_types:
        query = query.filter(AffectedAreaRecord.disaster_type == disaster_type)
    else:
        disaster_type = ""
    if severity_filter in {"low", "moderate", "high", "critical"}:
        query = query.filter(AffectedAreaRecord.severity == severity_filter)
    else:
        severity_filter = ""
    records = query.order_by(AffectedAreaRecord.updated_at.desc()).all()
    edit_raw = request.args.get("edit", "")
    edit_record = db.session.get(AffectedAreaRecord, int(edit_raw)) if edit_raw.isdigit() and is_admin else None
    map_points = []
    for record in records:
        latitude = record.latitude if record.latitude is not None else (float(record.area.latitude) if record.area and record.area.latitude is not None else None)
        longitude = record.longitude if record.longitude is not None else (float(record.area.longitude) if record.area and record.area.longitude is not None else None)
        if latitude is not None and longitude is not None:
            map_points.append({"name": record.area_name or (record.area.area_name if record.area else "Affected area"),
                               "district": record.area.area_name if record.area else "", "lat": latitude, "lng": longitude,
                               "type": record.disaster_type, "severity": record.severity,
                               "is_demo": bool(record.area_name and record.area_name.startswith("[DEMO]")),
                               "description": record.description,
                               "updated": record.updated_at.strftime("%d %b %Y, %I:%M %p UTC")})
    weather = forecast_for_area(selected_area.area_name,
                                float(selected_area.latitude) if selected_area.latitude is not None else None,
                                float(selected_area.longitude) if selected_area.longitude is not None else None) if selected_area else None
    return render_template("affected_areas.html", records=records, districts=districts, is_admin=is_admin,
                           selected_district=district_raw if selected_area else "", selected_type=disaster_type,
                           selected_severity=severity_filter, weather=weather,
                           edit_id=edit_raw, edit_record=edit_record, map_points=map_points,
                           name=session.get("user_name", "Guest"))


@bp.route("/affected-areas/<int:record_id>/delete", methods=["POST"])
def delete_affected_area(record_id):
    if not session.get("user_id") or session.get("user_role") != "admin":
        flash("Only authorized staff can maintain affected-area records.", "error")
        return redirect(url_for("affected_area_info.affected_areas"))
    record = db.get_or_404(AffectedAreaRecord, record_id)
    db.session.delete(record)
    db.session.commit()
    flash("Affected-area record removed.", "success")
    return redirect(url_for("affected_area_info.affected_areas"))
