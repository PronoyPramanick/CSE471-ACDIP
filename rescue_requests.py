import os
import secrets
import uuid
from datetime import datetime, timezone

from flask import flash, redirect, render_template, request, session, url_for
from sqlalchemy import case, func, select

from extensions import db

# Rescue Request model
class RescueRequest(db.Model):
    __tablename__ = "rescue_requests"

    id = db.Column(
        db.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4
    )

    reference_code = db.Column(
        db.String(30),
        unique=True,
        nullable=False
    )

    contact_name = db.Column(db.String(150), nullable=True)
    contact_phone = db.Column(db.String(30), nullable=True)
    contact_email = db.Column(db.String(255), nullable=True)

    area_id = db.Column(
        db.Uuid(as_uuid=True),
        db.ForeignKey("administrative_areas.id"),
        nullable=True
    )

    location_text = db.Column(db.String(500), nullable=False)
    latitude = db.Column(db.Numeric(9, 6), nullable=True)
    longitude = db.Column(db.Numeric(9, 6), nullable=True)

    emergency_description = db.Column(db.Text, nullable=False)
    people_affected = db.Column(db.Integer, nullable=True)
    danger_details = db.Column(db.Text, nullable=True)
    priority_level = db.Column(db.String(20), nullable=False, default="MEDIUM")
    assessment_score = db.Column(db.Integer, nullable=True)
    assessment_reasons = db.Column(db.Text, nullable=True)
    staff_priority_level = db.Column(db.String(20), nullable=True)

    request_status = db.Column(
        db.String(20),
        nullable=False,
        default="PENDING"
    )

    assigned_to = db.Column(db.Uuid(as_uuid=True), db.ForeignKey("staff_users.id"), nullable=True)
    assigned_volunteer_id = db.Column(
        db.Uuid(as_uuid=True),
        db.ForeignKey("volunteer_applications.id"),
        nullable=True,
    )

    submitted_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc)
    )

    resolved_at = db.Column(db.DateTime(timezone=True), nullable=True)
    latest_public_update = db.Column(db.Text, nullable=True)

    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc)
    )


def assess_emergency_priority(*, danger_level, people_affected, disaster_type="Other",
                              injured=False, trapped=False, immediate_threat=False,
                              vulnerable=False, medical_needed=False, worsening=False,
                              water_rising=False):
    """Return an explainable 0-100 triage score, band and factor contributions."""
    people = max(int(people_affected or 1), 1)
    factors = [
        ("Danger level", {"Low": 0, "Medium": 20, "High": 45, "Critical": 70}.get(danger_level, 20)),
        ("People affected", 25 if people >= 50 else 18 if people >= 25 else 12 if people >= 10 else 6 if people >= 5 else 0),
        ("Injury reported", 20 if injured else 0),
        ("People trapped", 20 if trapped else 0),
        ("Immediate threat to life", 25 if immediate_threat else 0),
        ("Children, older adults or people with disabilities at risk", 12 if vulnerable else 0),
        ("Medical assistance needed", 15 if medical_needed else 0),
        ("Situation worsening", 12 if worsening else 0),
        ("Flood water rising", 15 if water_rising and disaster_type == "Flood" else 0),
    ]
    breakdown = [{"factor": name, "contribution": points} for name, points in factors]
    score = min(sum(item["contribution"] for item in breakdown), 100)
    level = "CRITICAL" if score >= 70 else "HIGH" if score >= 45 else "MEDIUM" if score >= 20 else "LOW"
    return level, score, breakdown




def register_routes(app, Area, staff_only, VolunteerApplication, VolunteerNotification, gmail_send):
    @app.route("/rescue-track", methods=["GET", "POST"])
    def rescue_track():
        rescue_request = None
        error = None

        if request.method == "POST":
            reference_code = request.form.get("reference_code", "").strip()

            if reference_code:
                rescue_request = RescueRequest.query.filter_by(
                    reference_code=reference_code
                ).first()

                if not rescue_request:
                    error = "No rescue request found. Please check your reference code."
            else:
                error = "Please enter your reference code."

        return render_template(
            "rescue_track.html",
            rescue_request=rescue_request,
            error=error
        )

    @app.route("/rescue-request", methods=["GET"])
    def rescue_request():
        areas = Area.query.filter_by(is_active=True).order_by(Area.area_name).all()
        allowed = {"Flood", "Fire", "Cyclone", "Earthquake", "Other"}
        assessment = {
            key: request.args.get(key, "")
            for key in (
                "disaster_type", "danger_level", "people_count", "injured",
                "trapped", "immediate_threat", "vulnerable", "medical_needed",
                "worsening", "water_rising",
            )
        }
        if assessment["disaster_type"] not in allowed:
            assessment["disaster_type"] = ""
        if assessment["danger_level"] not in {"Low", "Medium", "High", "Critical"}:
            assessment["danger_level"] = ""
        if not assessment["people_count"].isdigit() or not 1 <= int(assessment["people_count"] or 0) <= 10000:
            assessment["people_count"] = ""
        for key in ("injured", "trapped", "immediate_threat", "vulnerable", "medical_needed", "worsening", "water_rising"):
            if assessment[key] not in {"yes", "no"}:
                assessment[key] = "no"
        return render_template(
            "rescue_request.html",
            areas=areas,
            reference_code=None,
            assessment=assessment,
        )


    @app.route("/submit-rescue-request", methods=["POST"])
    def submit_rescue_request():
        try:
            contact_name = request.form.get("contact_name", "").strip()
            phone = request.form.get("phone", "").strip()
            contact_email = request.form.get("contact_email", "").strip()
            area_id = uuid.UUID(request.form.get("area_id", ""))
            location_text = request.form.get("location_text", "").strip()
            disaster_type = request.form.get("disaster_type", "").strip()
            people_count = int(request.form.get("people_count", "0"))
            danger_level = request.form.get("danger_level", "").strip()
            description = request.form.get("description", "").strip()
            assessment_answers = {
                key: request.form.get(key) == "yes"
                for key in ("injured", "trapped", "immediate_threat", "vulnerable", "medical_needed", "worsening", "water_rising")
            }

            area = Area.query.filter_by(
                id=area_id,
                is_active=True
            ).first()

            if not area:
                flash("Please select a valid administrative area.", "error")
                return redirect(url_for("rescue_request"))

            if (
                not contact_name or not phone or not location_text
                or not disaster_type or not description
                or people_count < 1
                or danger_level not in ["Low", "Medium", "High", "Critical"]
            ):
                flash("Please complete all required fields correctly.", "error")
                return redirect(url_for("rescue_request"))

            reference_code = f"SR-{secrets.token_hex(5).upper()}"

            priority_level, assessment_score, _breakdown = assess_emergency_priority(
                danger_level=danger_level,
                people_affected=people_count,
                disaster_type=disaster_type,
                **assessment_answers,
            )

            new_request = RescueRequest(
                reference_code=reference_code,
                contact_name=contact_name,
                contact_phone=phone,
                contact_email=contact_email or None,
                area_id=area_id,
                location_text=location_text,
                emergency_description=f"{disaster_type}: {description}",
                people_affected=people_count,
                danger_details="; ".join(
                    [f"Danger level: {danger_level}"]
                    + [
                        f"{key.replace('_', ' ')}: {'yes' if value else 'no'}"
                        for key, value in assessment_answers.items()
                    ]
                ),
                priority_level=priority_level,
                assessment_score=assessment_score,
                assessment_reasons="; ".join(
                    f"{item['factor']} (+{item['contribution']})"
                    for item in _breakdown if item["contribution"]
                ),
                request_status="PENDING",
                latest_public_update="Your rescue request has been received and is awaiting review."
            )

            db.session.add(new_request)
            db.session.commit()

            return render_template(
                "rescue_request.html",
                areas=Area.query.filter_by(is_active=True).all(),
                reference_code=reference_code
            )

        except (ValueError, TypeError):
            db.session.rollback()
            flash("Please enter valid information in all fields.", "error")
            return redirect(url_for("rescue_request"))

        except Exception:
            db.session.rollback()
            app.logger.exception("Rescue request submission failed")
            flash("Unable to submit your request. Please try again.", "error")
            return redirect(url_for("rescue_request"))

    @app.route("/admin/rescue-requests", methods=["GET", "POST"])
    @staff_only
    def admin_rescue_requests():
        if request.method == "POST":
            reference_code = request.form.get("reference_code", "").strip()
            new_status = request.form.get("request_status", "").strip()
            assigned_volunteer_value = request.form.get("assigned_volunteer_id", "").strip()

            allowed_statuses = {"PENDING", "IN_PROGRESS", "FAILED", "RESOLVED"}
            rescue = RescueRequest.query.filter_by(reference_code=reference_code).first()
            staff_priority = request.form.get("staff_priority_level", "").strip()
            assigned_volunteer = None
            if assigned_volunteer_value:
                try:
                    assigned_volunteer_id = uuid.UUID(assigned_volunteer_value)
                except (ValueError, TypeError):
                    assigned_volunteer_id = None
                if assigned_volunteer_id:
                    assigned_volunteer = VolunteerApplication.query.filter_by(
                        id=assigned_volunteer_id, application_status="APPROVED"
                    ).first()

            if (
                not rescue
                or new_status not in allowed_statuses
                or staff_priority not in {"", "CRITICAL", "HIGH", "MEDIUM", "LOW"}
                or (assigned_volunteer_value and not assigned_volunteer)
            ):
                flash("Choose a valid rescue status, priority, and approved volunteer.", "error")
            else:
                previous_assigned_volunteer_id = rescue.assigned_volunteer_id
                rescue.request_status = new_status
                if staff_priority:
                    rescue.staff_priority_level = staff_priority
                rescue.assigned_volunteer_id = assigned_volunteer.id if assigned_volunteer else None
                rescue.resolved_at = datetime.now(timezone.utc) if new_status == "RESOLVED" else None
                rescue.latest_public_update = (
                    f"Your rescue request status is now "
                    f"{new_status.replace('_', ' ').title()}."
                )
                db.session.commit()
                flash("Rescue request status updated.", "success")

                if assigned_volunteer and previous_assigned_volunteer_id != assigned_volunteer.id:
                    subject = f"SURAKSHA rescue mission assigned: {rescue.reference_code}"
                    mission_url = f"{os.getenv('BASE_URL', 'http://127.0.0.1:5000').rstrip('/')}/volunteer/rescue-assignments"
                    body = (
                        f"Hello {assigned_volunteer.full_name or 'Volunteer'},\n\n"
                        "A rescue mission has been assigned to you. Please sign in to SURAKSHA "
                        "and review the mission details.\n\n"
                        f"Reference: {rescue.reference_code}\n"
                        f"Final priority: {rescue.staff_priority_level or rescue.priority_level}\n"
                        f"Situation: {rescue.emergency_description}\n"
                        f"Location: {rescue.location_text}\n"
                        f"People affected: {rescue.people_affected or 'Not provided'}\n"
                        f"Contact person: {rescue.contact_name or 'Not provided'}\n"
                        f"Contact phone: {rescue.contact_phone or 'Not provided'}\n"
                        f"Safety details: {rescue.danger_details or 'Not provided'}\n\n"
                        f"Open your assigned missions: {mission_url}\n"
                    )
                    delivery_status, provider_message_id, delivery_error = gmail_send(
                        assigned_volunteer.email, subject, body
                    )
                    db.session.add(VolunteerNotification(
                        volunteer_application_id=assigned_volunteer.id,
                        recipient_name=assigned_volunteer.full_name,
                        recipient_email=assigned_volunteer.email,
                        channel="EMAIL",
                        notification_type="RESCUE_ASSIGNMENT",
                        subject=subject,
                        message_body=body,
                        delivery_status=delivery_status,
                        provider_message_id=provider_message_id,
                        delivery_error=delivery_error or None,
                        sent_at=datetime.now(timezone.utc) if delivery_status == "SENT" else None,
                    ))
                    db.session.commit()
                    flash(
                        f"Mission assigned to {assigned_volunteer.full_name}. "
                        f"Email notification: {delivery_status.title()}.",
                        "success" if delivery_status == "SENT" else "warning",
                    )
                    if delivery_error:
                        app.logger.warning("Rescue assignment email not delivered: %s", delivery_error)
                elif previous_assigned_volunteer_id and not assigned_volunteer:
                    flash("Volunteer assignment cleared.", "success")

            return redirect(url_for("admin_rescue_requests"))

        requests_list = RescueRequest.query.order_by(
            case(
                (func.coalesce(RescueRequest.staff_priority_level, RescueRequest.priority_level) == "CRITICAL", 0),
                (func.coalesce(RescueRequest.staff_priority_level, RescueRequest.priority_level) == "HIGH", 1),
                (func.coalesce(RescueRequest.staff_priority_level, RescueRequest.priority_level) == "MEDIUM", 2),
                (func.coalesce(RescueRequest.staff_priority_level, RescueRequest.priority_level) == "LOW", 3),
                else_=4,
            ),
            RescueRequest.submitted_at.asc()
        ).all()
        approved_volunteers = VolunteerApplication.query.filter_by(
            application_status="APPROVED"
        ).order_by(VolunteerApplication.full_name.asc()).all()
        approved_volunteers_by_id = {volunteer.id: volunteer for volunteer in approved_volunteers}
        return render_template(
            "rescue_admin.html",
            requests_list=requests_list,
            approved_volunteers=approved_volunteers,
            approved_volunteers_by_id=approved_volunteers_by_id,
        )

    @app.route("/volunteer/rescue-assignments")
    def volunteer_rescue_assignments():
        if not session.get("user_id") or session.get("user_role") != "volunteer":
            return redirect(url_for("login"))

        users = db.metadata.tables.get("users")
        user = (
            db.session.execute(select(users).where(users.c.id == session["user_id"]))
            .mappings().first()
            if users is not None else None
        )
        volunteer = VolunteerApplication.query.filter_by(
            email=user["email"] if user else None,
            volunteer_id=user["volunteer_id"] if user else None,
            application_status="APPROVED",
        ).first()
        if not volunteer:
            flash("No approved volunteer application is linked to this account.", "error")
            return redirect(url_for("login"))

        assigned_requests = RescueRequest.query.filter_by(
            assigned_volunteer_id=volunteer.id
        ).order_by(RescueRequest.submitted_at.desc()).all()
        return render_template(
            "volunteer/rescue_assignments.html",
            me=volunteer,
            assigned_requests=assigned_requests,
        )
