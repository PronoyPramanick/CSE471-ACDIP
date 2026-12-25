
import os
import hashlib
import math
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import click
from dotenv import load_dotenv
from flask import (
    Flask, flash, jsonify, redirect, render_template,
    request, session, url_for
)
from flask_migrate import Migrate
from sqlalchemy import URL, Uuid, case, func, or_, text
from werkzeug.security import check_password_hash, generate_password_hash
from google import genai

from damage import Area, bp as damage_bp, staff_only
from community import bp as community_bp
from disaster_weather import forecast_for_area
from missing_found import bp as person_reports_bp
from volunteer import Application as VolunteerApplication, bp as volunteer_bp
from extensions import db
from disaster_intel import historical_dashboard_data, recent_disaster_news
from donation_ngo import bp as donation_ngo_bp
from citizen_donations import bp as citizen_donations_bp
from recovery import bp as recovery_bp
load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "suraksha-local-development-key")

# PostgreSQL database configuration using psycopg 3
database_url = os.getenv("DATABASE_URL")

if database_url:
    if database_url.startswith("postgres://"):
        database_url = "postgresql+psycopg://" + database_url[len("postgres://"):]
    elif database_url.startswith("postgresql://"):
        database_url = "postgresql+psycopg://" + database_url[len("postgresql://"):]

    app.config["SQLALCHEMY_DATABASE_URI"] = database_url

else:
    app.config["SQLALCHEMY_DATABASE_URI"] = URL.create(
        "postgresql+psycopg",
        username=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD", ""),
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "5432")),
        database=os.getenv("DB_NAME", "suraksha_db"),
    )

app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True}
app.config["REMEMBER_COOKIE_HTTPONLY"] = True
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

db.init_app(app)
migrate = Migrate(app, db)

# Shelter Locator + Shelter Facilities Information
from shelters import Shelter, shelters_bp  # noqa: E402
from capacity import capacity_bp  # noqa: E402

app.register_blueprint(shelters_bp)
app.register_blueprint(capacity_bp)

# Relief Resource Inventory (see inventory.py)
from inventory import inventory_bp  # noqa: E402

app.register_blueprint(inventory_bp)

# Relief Distribution Management (see distribution.py)
from distribution import distribution_bp  # noqa: E402

app.register_blueprint(distribution_bp)


# Existing users table
class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), nullable=False, unique=True)
    phone = db.Column(db.String(30), nullable=True)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="citizen")
    volunteer_id = db.Column(db.String(80), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    __table_args__ = (
        db.UniqueConstraint("volunteer_id", name="uq_users_volunteer_id"),
    )


# Chatbot persistence follows the corrected ERD's session/message tables.
class ChatbotSession(db.Model):
    __tablename__ = "chatbot_sessions"

    id = db.Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_token_hash = db.Column(db.Text, nullable=False, unique=True)
    language = db.Column(db.String(10), nullable=False, default="en")
    started_at = db.Column(db.DateTime(timezone=True), nullable=False,
                            default=lambda: datetime.now(timezone.utc))
    last_activity_at = db.Column(db.DateTime(timezone=True), nullable=False,
                                 default=lambda: datetime.now(timezone.utc))


class ChatbotMessage(db.Model):
    __tablename__ = "chatbot_messages"

    id = db.Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_id = db.Column(Uuid(as_uuid=True), db.ForeignKey("chatbot_sessions.id"), nullable=False)
    sender = db.Column(db.String(10), nullable=False)
    message_text = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False,
                           default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        db.Index("ix_chatbot_messages_session_created", "session_id", "created_at"),
    )


# Store only a hash of the signed Flask session token in the database.
def get_chatbot_session_id():
    token = session.get("chatbot_session_token")

    if not token:
        token = secrets.token_urlsafe(32)
        session["chatbot_session_token"] = token

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    chatbot_session = ChatbotSession.query.filter_by(session_token_hash=token_hash).first()
    current_time = datetime.now(timezone.utc)

    if chatbot_session is None:
        chatbot_session = ChatbotSession(
            session_token_hash=token_hash,
            language=request.accept_languages.best_match(["bn", "en"]) or "en",
            started_at=current_time,
            last_activity_at=current_time,
        )
        db.session.add(chatbot_session)
    else:
        chatbot_session.last_activity_at = current_time

    db.session.commit()
    return chatbot_session.id


from disaster_alerts import (bp as disaster_alerts_bp, DisasterAlert, DisasterAlertArea, expire_due_alerts)
from affected_areas import (bp as affected_area_info_bp, AffectedAreaRecord, AffectedAreaHistory)
from disaster_news import bp as disaster_news_bp

# Register existing blueprints
app.register_blueprint(damage_bp)
app.register_blueprint(volunteer_bp)
app.register_blueprint(person_reports_bp)
app.register_blueprint(donation_ngo_bp)
app.register_blueprint(citizen_donations_bp)
app.register_blueprint(recovery_bp)
app.register_blueprint(disaster_alerts_bp)
app.register_blueprint(affected_area_info_bp)
app.register_blueprint(disaster_news_bp)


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

    assigned_to = db.Column(db.Uuid(as_uuid=True), nullable=True)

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

        allowed_statuses = {
            "PENDING", "IN_PROGRESS", "FAILED", "RESOLVED"
        }

        rescue = RescueRequest.query.filter_by(
            reference_code=reference_code
        ).first()

        staff_priority = request.form.get("staff_priority_level", "").strip()
        if not rescue or new_status not in allowed_statuses or staff_priority not in {"", "CRITICAL", "HIGH", "MEDIUM", "LOW"}:
            flash("Invalid rescue request or status.", "error")
        else:
            rescue.request_status = new_status
            if staff_priority:
                rescue.staff_priority_level = staff_priority
            rescue.resolved_at = (
                datetime.now(timezone.utc)
                if new_status == "RESOLVED" else None
            )
            rescue.latest_public_update = (
                f"Your rescue request status is now "
                f"{new_status.replace('_', ' ').title()}."
            )
            db.session.commit()
            flash("Rescue request status updated.", "success")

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

    return render_template(
        "rescue_admin.html",
        requests_list=requests_list
      )

# LOGIN
@app.route("/", methods=["GET", "POST"])
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        selected_role = request.form.get("role", "citizen").strip().lower()

        if selected_role not in {"citizen", "volunteer", "admin"}:
            flash("Choose a valid account type to continue.", "error")

        elif not email or not password:
            flash("Enter your email address and password to continue.", "error")

        else:
            user = User.query.filter_by(email=email).first()

            if (
                user
                and user.role == selected_role
                and check_password_hash(user.password_hash, password)
            ):
                session.clear()
                session["user_id"] = user.id
                session["user_name"] = user.name
                session["user_role"] = user.role
                if user.role == "volunteer":
                    session["volunteer_id"] = user.volunteer_id
                session.permanent = request.form.get("remember") == "on"
                return redirect(url_for("dashboard"))

            flash("The email, password, or account type is incorrect.", "error")

    return render_template("login.html")


@app.cli.command("create-admin")
def create_admin():
    """Create an administrator account from a trusted command line."""
    name = click.prompt("Administrator name").strip()
    email = click.prompt("Administrator email").strip().lower()

    password = click.prompt(
        "Administrator password",
        hide_input=True,
        confirmation_prompt=True
    )

    if not name or not email:
        raise click.ClickException("Name and email are required.")

    if len(password) < 8:
        raise click.ClickException("Use a password with at least 8 characters.")

    if User.query.filter_by(email=email).first():
        raise click.ClickException("An account with that email already exists.")

    admin = User(
        name=name,
        email=email,
        password_hash=generate_password_hash(password),
        role="admin",
    )

    db.session.add(admin)
    db.session.commit()

    click.echo(f"Administrator account created for {email}.")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        role = request.form.get("role", "citizen")

        volunteer_id = (
            request.form.get("volunteer_id", "").strip().upper()
            if role == "volunteer"
            else None
        )

        if role not in {"citizen", "volunteer"}:
            flash("Choose Citizen or Volunteer to create an account.", "error")

        elif not name or not email or not phone or not password:
            flash("Fill in all required fields to continue.", "error")

        elif len(password) < 8:
            flash("Use a password with at least 8 characters.", "error")

        elif password != confirm_password:
            flash("The passwords do not match.", "error")

        elif role == "volunteer" and not volunteer_id:
            flash("Enter your volunteer ID to register as a volunteer.", "error")

        elif role == "volunteer" and not VolunteerApplication.query.filter_by(
            volunteer_id=volunteer_id, email=email,
            application_status="APPROVED",
        ).first():
            flash("This Volunteer ID is not approved for this email address.", "error")

        elif User.query.filter_by(email=email).first():
            flash("An account with this email already exists. Please sign in.", "error")

        elif (
            volunteer_id
            and User.query.filter_by(volunteer_id=volunteer_id).first()
        ):
            flash("This volunteer ID is already linked to an account.", "error")

        else:
            user = User(
                name=name,
                email=email,
                phone=phone,
                password_hash=generate_password_hash(password),
                role=role,
                volunteer_id=volunteer_id
            )

            db.session.add(user)
            db.session.commit()

            message = (
                "Volunteer account created and Volunteer ID linked. You can sign in now."
                if role == "volunteer"
                else "Your account was created. You can sign in now."
            )
            flash(message, "success")
            return redirect(url_for("login", role=role))

    return render_template("register.html")


# Dashboard
@app.route("/dashboard")
def dashboard():
    if "user_id" not in session:
        return redirect(url_for("login"))

    expire_due_alerts()
    active_alerts = DisasterAlert.query.filter_by(status="published", is_active=True)
    dashboard_alerts = DisasterAlert.query.filter(
        DisasterAlert.status.in_(["published", "expired", "cancelled"])
    )
    alert_category_filter = request.args.get("category", "").strip().lower()
    if alert_category_filter not in {"flood", "cyclone"}:
        alert_category_filter = ""
    if alert_category_filter:
        active_alerts = active_alerts.filter(DisasterAlert.category == alert_category_filter)
        dashboard_alerts = dashboard_alerts.filter(
            DisasterAlert.category == alert_category_filter
        )

    recent_alerts = (
        dashboard_alerts.order_by(
            case(
                (DisasterAlert.status == "published", 0),
                (DisasterAlert.status == "expired", 1),
                else_=2,
            ),
            case(
                (DisasterAlert.severity == "critical", 0),
                (DisasterAlert.severity == "high", 1),
                else_=2
            ),
            DisasterAlert.created_at.desc(),
        )
        .limit(5)
        .all()
    )

    recent_disaster_count = DisasterAlert.query.filter(
        DisasterAlert.status == "published",
        DisasterAlert.published_at >= datetime.utcnow() - timedelta(days=30)
    ).count()

    # This dashboard metric represents maintained district situation reports,
    # independently of whether an official alert is currently published.
    affected_locations = AffectedAreaRecord.query.count()

    situation_map_points = []
    for record in AffectedAreaRecord.query.order_by(AffectedAreaRecord.updated_at.desc()).limit(100).all():
        latitude = record.latitude if record.latitude is not None else (float(record.area.latitude) if record.area and record.area.latitude is not None else None)
        longitude = record.longitude if record.longitude is not None else (float(record.area.longitude) if record.area and record.area.longitude is not None else None)
        if latitude is not None and longitude is not None:
            situation_map_points.append({
                "name": record.area_name or (record.area.area_name if record.area else "Affected area"),
                "district": record.area.area_name if record.area else "",
                "type": record.disaster_type, "severity": record.severity,
                "description": record.description, "upazilas": record.upazilas or "",
                "population": record.affected_population, "disruptions": record.disruptions or "",
                "updated": record.updated_at.strftime("%d %b %Y, %I:%M %p UTC"),
                "is_demo": bool(record.area_name and record.area_name.startswith("[DEMO]")),
                "lat": latitude, "lng": longitude,
            })

    return render_template(
        "dashboard.html",
        active_alert_count=active_alerts.count(),
        recent_disaster_count=recent_disaster_count,
        affected_locations=affected_locations,
        available_shelters=Shelter.query.count(),
        recent_alerts=recent_alerts,
        situation_map_points=situation_map_points,
        alert_category_filter=alert_category_filter,
    )


@app.route("/api/weather/location")
def district_weather_api():
    location = request.args.get("location", "").strip()[:300].casefold()
    if not location:
        return jsonify({"error": "Add a district or location to request weather."}), 400
    area = next((candidate for candidate in Area.query.filter(
        or_(Area.area_type == "DISTRICT", Area.area_type.is_(None)),
        or_(Area.is_active.is_(True), Area.is_active.is_(None)),
    ).order_by(func.length(Area.area_name).desc()).all()
                 if candidate.area_name and candidate.area_name.casefold() in location), None)
    if area:
        weather = forecast_for_area(
            area.area_name,
            float(area.latitude) if area.latitude is not None else None,
            float(area.longitude) if area.longitude is not None else None,
        )
    else:
        weather = forecast_for_area(location)
    return jsonify(weather)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


# Database connection test
@app.route("/db-test")
def db_test():
    try:
        db.session.execute(text("SELECT 1"))
        return "<h1>PostgreSQL Connection Successful!</h1>"

    except Exception:
        db.session.rollback()
        app.logger.exception("Database connection failed")

        return (
            "Database connection failed. "
            "Check your PostgreSQL service and .env settings.",
            500
        )

    finally:
        db.session.remove()


# Chatbot page
@app.route("/chatbot", methods=["GET"])
def chatbot():
    if "user_id" not in session:
        return redirect(url_for("login"))

    try:
        get_chatbot_session_id()
        return render_template("chatbot.html")

    except Exception:
        db.session.rollback()
        app.logger.exception("Could not create chatbot session")

        return "Chatbot session could not be started. Please try again.", 500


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


@app.route("/chatbot/assess", methods=["POST"])
def chatbot_assess_emergency():
    if "user_id" not in session:
        return {"error": "Please log in first."}, 401
    data = request.get_json(silent=True) or {}
    danger = data.get("danger_level")
    if danger not in {"Low", "Medium", "High", "Critical"}:
        return {"error": "Choose a valid danger level."}, 400
    try:
        people = int(data.get("people_affected", 0))
    except (TypeError, ValueError):
        return {"error": "Enter a valid number of people."}, 400
    if not 1 <= people <= 10000:
        return {"error": "People affected must be between 1 and 10,000."}, 400
    disaster_type = data.get("disaster_type")
    if disaster_type not in {"Flood", "Fire", "Cyclone", "Earthquake", "Other"}:
        return {"error": "Choose a valid disaster type."}, 400
    for key in ("injured", "trapped", "immediate_threat", "vulnerable", "medical_needed", "worsening", "water_rising"):
        if not isinstance(data.get(key), bool):
            return {"error": "Complete each safety question."}, 400
    priority, score, breakdown = assess_emergency_priority(
        danger_level=danger, people_affected=people, disaster_type=disaster_type,
        **{key: data[key] for key in ("injured", "trapped", "immediate_threat", "vulnerable", "medical_needed", "worsening", "water_rising")},
    )
    return {
        "priority": priority,
        "score": score,
        "breakdown": breakdown,
        "guidance": (
            "Call 999 now and move to safety if possible. Tell responders if anyone is trapped or injured."
            if priority == "CRITICAL" else
            "Contact 999 promptly if conditions worsen; share your exact location and keep your phone available."
            if priority == "HIGH" else
            "Move away from hazards, monitor official updates, and request help if your situation worsens."
        ),
        "rescue_url": url_for("rescue_request"),
        "assessment": {
            "disaster_type": disaster_type, "danger_level": danger, "people_count": people,
            **{key: "yes" if data[key] else "no" for key in ("injured", "trapped", "immediate_threat", "vulnerable", "medical_needed", "worsening", "water_rising")},
        },
        "disclaimer": "This is an automated aid for prioritization, not a diagnosis or guarantee of rescue. Staff must verify each report.",
    }


# Send a chatbot question
@app.route("/chatbot/ask", methods=["POST"])
def chatbot_ask():
    if "user_id" not in session:
        return {"error": "Please log in first."}, 401

    data = request.get_json(silent=True) or {}
    user_message = data.get("message", "")

    if not isinstance(user_message, str):
        return {"error": "Invalid question."}, 400

    user_message = user_message.strip()

    if not user_message:
        return {"error": "Please enter a question."}, 400

    if len(user_message) > 1000:
        return {"error": "Your question is too long."}, 400

    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key:
        return {"error": "Chatbot API key is not configured."}, 500

    try:
        session_id = get_chatbot_session_id()

        # Save the user's question
        db.session.add(ChatbotMessage(
            session_id=session_id,
            sender="user",
            message_text=user_message,
        ))
        db.session.commit()

        # Load recent conversation history
        history = (
            ChatbotMessage.query
            .filter_by(session_id=session_id)
            .order_by(ChatbotMessage.created_at.desc())
            .limit(12)
            .all()
        )
        history.reverse()

        conversation = "\n".join(
            f"{'User' if row.sender == 'user' else 'Assistant'}: {row.message_text}"
            for row in history
        )

        instructions = (
            "You are SURAKSHA, a disaster safety assistant. "
            "Give clear, simple, practical disaster preparedness "
            "and safety guidance. Prioritize life safety. "
            "Reply in the same language as the user, using simple English or Bangla. "
            "For immediate danger, tell users to contact local "
            "emergency services and follow official instructions. "
            "When a user describes an active emergency, ask a brief clarifying question about changing danger, injuries, and people trapped, and invite them to open the Emergency Priority Assessment on this page. "
            "Do not claim to know live weather, alerts, or rescue availability. "
            "Keep answers concise."
        )

        client = genai.Client(api_key=api_key)

        response = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=f"{instructions}\n\nConversation history:\n{conversation}",
        )

        reply = response.text

        if not reply:
            return {
                "error": "The chatbot could not generate a response. Please try again."
            }, 503

        # Save Gemini's reply
        db.session.add(ChatbotMessage(
            session_id=session_id,
            sender="assistant",
            message_text=reply,
        ))
        db.session.commit()

        return {"reply": reply}

    except Exception:
        db.session.rollback()
        app.logger.exception("Gemini chatbot request failed")

        return {
            "error": "Sorry, the chatbot is temporarily unavailable. Please try again."
        }, 503


if __name__ == "__main__":
    app.run(debug=True)
