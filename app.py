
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


class DisasterAlertArea(db.Model):
    __tablename__ = "app_disaster_alert_areas"
    alert_id = db.Column(db.Integer, db.ForeignKey("app_disaster_alerts.id", ondelete="CASCADE"), primary_key=True)
    area_id = db.Column(Uuid(as_uuid=True), db.ForeignKey("administrative_areas.id", ondelete="RESTRICT"), primary_key=True)
    alert = db.relationship("DisasterAlert", back_populates="districts")
    area = db.relationship("Area")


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


# Register existing blueprints
app.register_blueprint(damage_bp)
app.register_blueprint(volunteer_bp)
app.register_blueprint(person_reports_bp)
app.register_blueprint(donation_ngo_bp)
app.register_blueprint(community_bp)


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
BD_TIMEZONE = timezone(timedelta(hours=6))


def parse_bd_datetime(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BD_TIMEZONE)
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


@app.template_filter("bd_datetime_input")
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


@app.route("/dashboard")
def dashboard():
    if "user_id" not in session:
        return redirect(url_for("login"))

    expire_due_alerts()
    active_alerts = DisasterAlert.query.filter_by(status="published", is_active=True)
    alert_category_filter = request.args.get("category", "").strip().lower()
    if alert_category_filter not in {"flood", "cyclone"}:
        alert_category_filter = ""
    if alert_category_filter:
        active_alerts = active_alerts.filter(DisasterAlert.category == alert_category_filter)

    recent_alerts = (
        active_alerts.order_by(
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


@app.route("/alerts-dashboard")
def alerts_dashboard():
    expire_due_alerts()
    active_alert_count = DisasterAlert.query.filter_by(status="published", is_active=True).count()
    show_history = request.args.get("history") == "1"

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


@app.route("/disaster-dashboard")
def disaster_dashboard():
    expire_due_alerts()
    news, available_news_sources = recent_disaster_news()

    areas = Area.query.filter(
        Area.latitude.is_not(None),
        Area.longitude.is_not(None)
    ).all()

    active_alerts = (
        DisasterAlert.query
        .filter_by(is_active=True)
        .order_by(DisasterAlert.created_at.desc())
        .limit(50)
        .all()
    )

    map_points = []

    for shelter in Shelter.query.filter(
        Shelter.latitude.is_not(None),
        Shelter.longitude.is_not(None)
    ).all():
        map_points.append({
            "kind": "shelter",
            "name": shelter.shelter_name,
            "area": shelter.area.area_name if shelter.area else "",
            "lat": float(shelter.latitude),
            "lng": float(shelter.longitude),
        })

    for alert in active_alerts:
        location = (alert.location or "").casefold()

        area = next(
            (
                a for a in areas
                if a.area_name and (
                    a.area_name.casefold() in location
                    or location in a.area_name.casefold()
                )
            ),
            None
        )

        if area:
            map_points.append({
                "kind": "alert",
                "name": alert.title,
                "area": area.area_name,
                "category": alert.category,
                "severity": alert.severity,
                "lat": float(area.latitude),
                "lng": float(area.longitude),
            })

    return render_template(
        "disaster_dashboard.html",
        news=news,
        available_news_sources=available_news_sources,
        historical=historical_dashboard_data(),
        map_points=map_points,
    )


@app.route("/alerts/<int:alert_id>")
def alert_detail(alert_id):
    expire_due_alerts()
    alert = db.get_or_404(DisasterAlert, alert_id)
    is_admin = session.get("user_role") == "admin" and bool(session.get("user_id"))
    if alert.status not in {"published", "expired", "cancelled"} and not is_admin:
        return redirect(url_for("alerts_dashboard"))
    return render_template("alert_detail.html", alert=alert, is_admin=is_admin)


@app.route("/alerts", methods=["POST"])
def create_alert():
    if not session.get("user_id"):
        return redirect(url_for("login"))
    if session.get("user_role") != "admin":
        flash("Only authorized staff can manage disaster alerts.", "error")
        return redirect(url_for("alerts_dashboard"))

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
    return redirect(url_for("alerts_dashboard"))


@app.route("/alerts/<int:alert_id>/resolve", methods=["POST"])
def resolve_alert(alert_id):
    if not session.get("user_id"):
        return redirect(url_for("login"))
    if session.get("user_role") != "admin":
        flash("Only authorized staff can cancel disaster alerts.", "error")
        return redirect(url_for("alerts_dashboard"))
    alert = db.get_or_404(DisasterAlert, alert_id)
    alert.is_active, alert.status = False, "cancelled"
    alert.resolved_at = datetime.utcnow()
    db.session.commit()
    flash("Alert cancelled.", "success")
    return redirect(url_for("alerts_dashboard", history=1))


@app.route("/alerts/<int:alert_id>/edit", methods=["POST"])
def edit_alert(alert_id):
    if not session.get("user_id"):
        return redirect(url_for("login"))
    if session.get("user_role") != "admin":
        flash("Only authorized staff can manage disaster alerts.", "error")
        return redirect(url_for("alerts_dashboard"))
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
    return redirect(url_for("alerts_dashboard", history=1))


@app.route("/alerts/<int:alert_id>/publish", methods=["POST"])
def publish_alert(alert_id):
    if not session.get("user_id") or session.get("user_role") != "admin":
        flash("Only authorized staff can publish alerts.", "error")
        return redirect(url_for("alerts_dashboard"))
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
    return redirect(url_for("alerts_dashboard"))


@app.route("/affected-areas", methods=["GET", "POST"])
def affected_areas():
    is_admin = session.get("user_role") == "admin" and bool(session.get("user_id"))
    if request.method == "POST":
        if not is_admin:
            flash("Only authorized staff can maintain affected-area records.", "error")
            return redirect(url_for("affected_areas"))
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
        return redirect(url_for("affected_areas"))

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


@app.route("/affected-areas/<int:record_id>/delete", methods=["POST"])
def delete_affected_area(record_id):
    if not session.get("user_id") or session.get("user_role") != "admin":
        flash("Only authorized staff can maintain affected-area records.", "error")
        return redirect(url_for("affected_areas"))
    record = db.get_or_404(AffectedAreaRecord, record_id)
    db.session.delete(record)
    db.session.commit()
    flash("Affected-area record removed.", "success")
    return redirect(url_for("affected_areas"))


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
