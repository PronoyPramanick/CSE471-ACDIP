
import os
import uuid
from datetime import datetime, timezone

from dotenv import load_dotenv
from flask import (
    Flask, flash, redirect, render_template,
    request, session, url_for
)
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text
from werkzeug.security import check_password_hash, generate_password_hash

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "suraksha-local-development-key")

# DATABASE CONFIGURATION
database_url = os.getenv("DATABASE_URL")

if not database_url:
    raise RuntimeError("DATABASE_URL is missing. Check your .env file.")

if database_url.startswith("postgres://"):
    database_url = database_url.replace(
        "postgres://", "postgresql+psycopg://", 1
    )
elif database_url.startswith("postgresql://"):
    database_url = database_url.replace(
        "postgresql://", "postgresql+psycopg://", 1
    )

app.config["SQLALCHEMY_DATABASE_URI"] = database_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True}
app.config["REMEMBER_COOKIE_HTTPONLY"] = True

db = SQLAlchemy(app)
migrate = Migrate(app, db)


# USER MODEL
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


# ADMINISTRATIVE AREA MODEL
class AdministrativeArea(db.Model):
    __tablename__ = "administrative_areas"

    id = db.Column(db.Uuid(as_uuid=True), primary_key=True)

    parent_area_id = db.Column(
        db.Uuid(as_uuid=True),
        db.ForeignKey("administrative_areas.id"),
        nullable=True
    )

    area_name = db.Column(db.String(150), nullable=False)
    area_type = db.Column(db.String(30), nullable=False)
    area_code = db.Column(db.String(50), unique=True, nullable=True)

    latitude = db.Column(db.Numeric(9, 6), nullable=True)
    longitude = db.Column(db.Numeric(9, 6), nullable=True)

    is_active = db.Column(db.Boolean, nullable=False, default=True)

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc)
    )


# RESCUE REQUEST MODEL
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


# LOGIN
@app.route("/", methods=["GET", "POST"])
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not email or not password:
            flash("Enter your email address and password to continue.", "error")
        else:
            user = User.query.filter_by(email=email).first()

            if user and check_password_hash(user.password_hash, password):
                session.clear()
                session["user_id"] = user.id
                session["user_name"] = user.name
                session["user_role"] = user.role
                session.permanent = request.form.get("remember") == "on"

                return redirect(url_for("dashboard"))

            flash("The email or password you entered is incorrect.", "error")

    return render_template("login.html")


# REGISTRATION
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
            if role == "volunteer" else None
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


# DASHBOARD
@app.route("/dashboard")
def dashboard():
    if "user_id" not in session:
        return redirect(url_for("login"))

    return render_template(
        "dashboard.html",
        name=session.get("user_name", "there"),
        role=session.get("user_role", "citizen")
    )


# LOGOUT
@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


# DATABASE CONNECTION TEST
@app.route("/db-test")
def db_test():
    try:
        db.session.execute(text("SELECT 1"))
        return "<h1>PostgreSQL Connection Successful!</h1>"
    except Exception:
        db.session.rollback()
        app.logger.exception("Database connection failed")
        return "Database connection failed. Check your DATABASE_URL.", 500
    finally:
        db.session.remove()


# DISPLAY RESCUE REQUEST FORM
@app.route("/rescue-request", methods=["GET"])
def rescue_request():
    areas = (
        AdministrativeArea.query
        .filter_by(is_active=True)
        .order_by(AdministrativeArea.area_name)
        .all()
    )

    return render_template("rescue_request.html", areas=areas)


# SUBMIT RESCUE REQUEST
@app.route("/submit-rescue-request", methods=["POST"])
def submit_rescue_request():
    contact_name = request.form.get("contact_name", "").strip()
    phone = request.form.get("phone", "").strip()
    contact_email = request.form.get("contact_email", "").strip()
    area_id_raw = request.form.get("area_id", "").strip()
    location_text = request.form.get("location_text", "").strip()
    disaster_type = request.form.get("disaster_type", "").strip()
    people_count_raw = request.form.get("people_count", "").strip()
    danger_level = request.form.get("danger_level", "").strip()
    description = request.form.get("description", "").strip()

    if not all([
        contact_name, phone, area_id_raw, location_text,
        disaster_type, people_count_raw, danger_level, description
    ]):
        flash("Please fill in all required fields.", "error")
        return redirect(url_for("rescue_request"))

    try:
        area_id = uuid.UUID(area_id_raw)
        people_count = int(people_count_raw)

        if not 1 <= people_count <= 10000:
            raise ValueError

    except ValueError:
        flash("Please enter a valid area and number of people.", "error")
        return redirect(url_for("rescue_request"))

    if (
        len(contact_name) > 150
        or len(phone) > 30
        or len(contact_email) > 255
        or len(location_text) > 500
    ):
        flash("One or more fields exceed the allowed length.", "error")
        return redirect(url_for("rescue_request"))

    if contact_email and (
        "@" not in contact_email
        or "." not in contact_email.split("@")[-1]
    ):
        flash("Please enter a valid email address.", "error")
        return redirect(url_for("rescue_request"))

    allowed_disasters = [
        "Flood", "Fire", "Earthquake", "Cyclone",
        "Landslide", "Building Collapse", "Other"
    ]

    allowed_danger = ["Low", "Medium", "High", "Critical"]

    if disaster_type not in allowed_disasters or danger_level not in allowed_danger:
        flash("Please select valid emergency and danger options.", "error")
        return redirect(url_for("rescue_request"))

    area = AdministrativeArea.query.filter_by(
        id=area_id,
        is_active=True
    ).first()

    if area is None:
        flash("Please select a valid active administrative area.", "error")
        return redirect(url_for("rescue_request"))

    reference_code = "SR-" + uuid.uuid4().hex[:12].upper()

    new_request = RescueRequest(
        reference_code=reference_code,
        contact_name=contact_name,
        contact_phone=phone,
        contact_email=contact_email or None,
        area_id=area_id,
        location_text=location_text,
        emergency_description=f"Emergency type: {disaster_type}\n\n{description}",
        people_affected=people_count,
        danger_details=f"Danger level: {danger_level}",
        request_status="PENDING"
    )

    try:
        db.session.add(new_request)
        db.session.commit()

        return render_template(
            "rescue_request.html",
            reference_code=reference_code
        )

    except Exception:
        db.session.rollback()
        app.logger.exception("Could not save rescue request")
        flash("Something went wrong. Please try again.", "error")
        return redirect(url_for("rescue_request"))


if __name__ == "__main__":
    app.run(debug=True)
