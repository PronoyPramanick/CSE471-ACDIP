
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import click
from dotenv import load_dotenv
from flask import (
    Flask, flash, redirect, render_template,
    request, session, url_for
)
from flask_migrate import Migrate
from sqlalchemy import URL, case, func, or_, text
from werkzeug.security import check_password_hash, generate_password_hash
from google import genai

from damage import Area, bp as damage_bp, staff_only
from missing_found import bp as person_reports_bp
from volunteer import bp as volunteer_bp
from extensions import db
from disaster_intel import historical_dashboard_data, recent_disaster_news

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

app.register_blueprint(shelters_bp)

# Relief Resource Inventory (see inventory.py)
from inventory import inventory_bp  # noqa: E402

app.register_blueprint(inventory_bp)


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


# Chatbot session helper
def get_chatbot_session_id():
    token = session.get("chatbot_session_token")

    if not token:
        token = secrets.token_urlsafe(32)
        session["chatbot_session_token"] = token

    return token


# Disaster alerts model
class DisasterAlert(db.Model):
    __tablename__ = "app_disaster_alerts"

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(160), nullable=False)
    category = db.Column(db.String(40), nullable=False)
    severity = db.Column(db.String(20), nullable=False)
    location = db.Column(db.String(160), nullable=False)
    details = db.Column(db.Text, nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True)

    created_by_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    resolved_at = db.Column(db.DateTime, nullable=True)

    __table_args__ = (
        db.Index("ix_app_disaster_alerts_active_created", "is_active", "created_at"),
    )


# Register existing blueprints
app.register_blueprint(damage_bp)
app.register_blueprint(volunteer_bp)
app.register_blueprint(person_reports_bp)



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
    return render_template(
        "rescue_request.html",
        areas=areas,
        reference_code=None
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

        new_request = RescueRequest(
            reference_code=reference_code,
            contact_name=contact_name,
            contact_phone=phone,
            contact_email=contact_email or None,
            area_id=area_id,
            location_text=location_text,
            emergency_description=f"{disaster_type}: {description}",
            people_affected=people_count,
            danger_details=f"Danger level: {danger_level}",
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

        if not rescue or new_status not in allowed_statuses:
            flash("Invalid rescue request or status.", "error")
        else:
            rescue.request_status = new_status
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
        RescueRequest.submitted_at.desc()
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
            request.form.get("volunteer_id", "").strip()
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

            flash("Your account was created. You can sign in now.", "success")
            return redirect(url_for("login"))

    return render_template("register.html")


# Dashboard
@app.route("/dashboard")
def dashboard():
    if "user_id" not in session:
        return redirect(url_for("login"))

    active_alerts = DisasterAlert.query.filter_by(is_active=True)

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
        DisasterAlert.created_at >= datetime.utcnow() - timedelta(days=30)
    ).count()

    affected_locations = (
        db.session.query(func.count(func.distinct(DisasterAlert.location)))
        .filter(DisasterAlert.is_active.is_(True))
        .scalar()
    ) or 0

    return render_template(
        "dashboard.html",
        active_alert_count=active_alerts.count(),
        recent_disaster_count=recent_disaster_count,
        affected_locations=affected_locations,
        available_shelters=Shelter.query.count(),
        recent_alerts=recent_alerts,
    )


@app.route("/alerts-dashboard")
def alerts_dashboard():
    if "user_id" not in session:
        return redirect(url_for("login"))

    active_alert_count = DisasterAlert.query.filter_by(is_active=True).count()

    search = request.args.get("q", "").strip()[:120]
    severity = request.args.get("severity", "").lower()
    category = request.args.get("category", "").lower()

    if severity not in {"critical", "high", "moderate", "information"}:
        severity = ""

    if category not in {
        "cyclone", "flood", "fire", "landslide", "earthquake", "other"
    }:
        category = ""

    alerts_query = DisasterAlert.query.filter_by(is_active=True)

    if search:
        pattern = f"%{search}%"

        alerts_query = alerts_query.filter(or_(
            DisasterAlert.title.ilike(pattern),
            DisasterAlert.location.ilike(pattern),
            DisasterAlert.details.ilike(pattern),
        ))

    if severity:
        alerts_query = alerts_query.filter(
            DisasterAlert.severity == severity
        )

    if category:
        alerts_query = alerts_query.filter(
            DisasterAlert.category == category
        )

    result_count = alerts_query.count()

    alerts = (
        alerts_query
        .order_by(DisasterAlert.created_at.desc())
        .limit(30)
        .all()
    )

    return render_template(
        "alerts_dashboard.html",
        name=session.get("user_name", "there"),
        role=session.get("user_role", "citizen"),
        alerts=alerts,
        active_alert_count=active_alert_count,
        result_count=result_count,
        search=search,
        selected_severity=severity,
        selected_category=category,
    )


@app.route("/disaster-dashboard")
def disaster_dashboard():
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


@app.route("/alerts", methods=["POST"])
def create_alert():
    if "user_id" not in session:
        return redirect(url_for("login"))

    if session.get("user_role") != "admin":
        flash("Only administrators can publish disaster alerts.", "error")
        return redirect(url_for("alerts_dashboard"))

    title = request.form.get("title", "").strip()
    category = request.form.get("category", "").strip().lower()
    severity = request.form.get("severity", "").strip().lower()
    location = request.form.get("location", "").strip()
    details = request.form.get("details", "").strip()

    categories = {
        "cyclone", "flood", "fire", "landslide", "earthquake", "other"
    }

    severities = {"critical", "high", "moderate", "information"}

    if not title or not location or not details:
        flash("Add a title, location, and alert details.", "error")

    elif len(title) > 160 or len(location) > 160:
        flash("Keep the title and location to 160 characters or fewer.", "error")

    elif category not in categories or severity not in severities:
        flash("Choose a valid disaster type and severity.", "error")

    else:
        alert = DisasterAlert(
            title=title,
            category=category,
            severity=severity,
            location=location,
            details=details,
            created_by_id=session["user_id"],
        )

        db.session.add(alert)
        db.session.commit()

        flash("Disaster alert published to the dashboard.", "success")

    return redirect(url_for("alerts_dashboard"))


@app.route("/alerts/<int:alert_id>/resolve", methods=["POST"])
def resolve_alert(alert_id):
    if "user_id" not in session:
        return redirect(url_for("login"))

    if session.get("user_role") != "admin":
        flash("Only administrators can resolve disaster alerts.", "error")
        return redirect(url_for("alerts_dashboard"))

    alert = db.get_or_404(DisasterAlert, alert_id)

    alert.is_active = False
    alert.resolved_at = datetime.utcnow()

    db.session.commit()

    flash("Alert marked as resolved.", "success")

    return redirect(url_for("alerts_dashboard"))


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
        db.session.execute(
            text("""
                INSERT INTO chatbot_messages
                    (session_id, sender, message_text)
                VALUES
                    (:session_id, :sender, :message_text)
            """),
            {
                "session_id": session_id,
                "sender": "user",
                "message_text": user_message,
            },
        )

        db.session.commit()

        # Load recent conversation history
        history = db.session.execute(
            text("""
                SELECT sender, message_text
                FROM chatbot_messages
                WHERE session_id = :session_id
                ORDER BY created_at DESC
                LIMIT 12
            """),
            {"session_id": session_id},
        ).fetchall()

        history.reverse()

        conversation = "\n".join(
            f"{'User' if row.sender == 'user' else 'Assistant'}: {row.message_text}"
            for row in history
        )

        instructions = (
            "You are SURAKSHA, a disaster safety assistant. "
            "Give clear, simple, practical disaster preparedness "
            "and safety guidance. Prioritize life safety. "
            "For immediate danger, tell users to contact local "
            "emergency services and follow official instructions. "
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
        db.session.execute(
            text("""
                INSERT INTO chatbot_messages
                    (session_id, sender, message_text)
                VALUES
                    (:session_id, :sender, :message_text)
            """),
            {
                "session_id": session_id,
                "sender": "assistant",
                "message_text": reply,
            },
        )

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
