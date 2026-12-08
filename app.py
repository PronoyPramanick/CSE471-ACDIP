
import os
import uuid
from datetime import datetime

from dotenv import load_dotenv
from flask import (
    Flask,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text
from werkzeug.security import check_password_hash, generate_password_hash


# Load environment variables from .env
load_dotenv()

app = Flask(__name__)

app.secret_key = os.getenv(
    "SECRET_KEY",
    "suraksha-local-development-key"
)

# Neon PostgreSQL database configuration
database_url = os.getenv("DATABASE_URL")

if not database_url:
    raise RuntimeError(
        "DATABASE_URL is missing. Please check your .env file."
    )

# Use the psycopg PostgreSQL driver
if database_url.startswith("postgres://"):
    database_url = database_url.replace(
        "postgres://",
        "postgresql+psycopg://",
        1
    )
elif database_url.startswith("postgresql://"):
    database_url = database_url.replace(
        "postgresql://",
        "postgresql+psycopg://",
        1
    )

app.config["SQLALCHEMY_DATABASE_URI"] = database_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
    "pool_pre_ping": True
}
app.config["REMEMBER_COOKIE_HTTPONLY"] = True

# Initialize database and migrations
db = SQLAlchemy(app)
migrate = Migrate(app, db)


# User database model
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
        db.UniqueConstraint(
            "volunteer_id",
            name="uq_users_volunteer_id"
        ),
    )


# Rescue request database model
class RescueRequest(db.Model):
    __tablename__ = "rescue_requests"

    id = db.Column(db.Integer, primary_key=True)
    tracking_code = db.Column(
        db.String(30),
        unique=True,
        nullable=False
    )
    contact_name = db.Column(db.String(100), nullable=False)
    phone = db.Column(db.String(30), nullable=False)
    location = db.Column(db.String(200), nullable=False)
    landmark = db.Column(db.String(200), nullable=True)
    disaster_type = db.Column(db.String(50), nullable=False)
    people_count = db.Column(db.Integer, nullable=False)
    danger_level = db.Column(db.String(20), nullable=False)
    description = db.Column(db.Text, nullable=False)
    status = db.Column(
        db.String(20),
        nullable=False,
        default="Pending"
    )
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


# Login
@app.route("/", methods=["GET", "POST"])
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not email or not password:
            flash(
                "Enter your email address and password to continue.",
                "error"
            )
        else:
            user = User.query.filter_by(email=email).first()

            if user and check_password_hash(
                user.password_hash,
                password
            ):
                session.clear()
                session["user_id"] = user.id
                session["user_name"] = user.name
                session["user_role"] = user.role
                session.permanent = (
                    request.form.get("remember") == "on"
                )

                return redirect(url_for("dashboard"))

            flash(
                "The email or password you entered is incorrect.",
                "error"
            )

    return render_template("login.html")


# Registration
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get(
            "confirm_password",
            ""
        )
        role = request.form.get("role", "citizen")

        volunteer_id = (
            request.form.get("volunteer_id", "").strip()
            if role == "volunteer"
            else None
        )

        if role not in {"citizen", "volunteer"}:
            flash(
                "Choose Citizen or Volunteer to create an account.",
                "error"
            )

        elif not name or not email or not phone or not password:
            flash(
                "Fill in all required fields to continue.",
                "error"
            )

        elif len(password) < 8:
            flash(
                "Use a password with at least 8 characters.",
                "error"
            )

        elif password != confirm_password:
            flash(
                "The passwords do not match.",
                "error"
            )

        elif role == "volunteer" and not volunteer_id:
            flash(
                "Enter your volunteer ID to register as a volunteer.",
                "error"
            )

        elif User.query.filter_by(email=email).first():
            flash(
                "An account with this email already exists. Please sign in.",
                "error"
            )

        elif (
            volunteer_id
            and User.query.filter_by(
                volunteer_id=volunteer_id
            ).first()
        ):
            flash(
                "This volunteer ID is already linked to an account.",
                "error"
            )

        else:
            user = User(
                name=name,
                email=email,
                phone=phone,
                password_hash=generate_password_hash(password),
                role=role,
                volunteer_id=volunteer_id,
            )

            db.session.add(user)
            db.session.commit()

            flash(
                "Your account was created. You can sign in now.",
                "success"
            )

            return redirect(url_for("login"))

    return render_template("register.html")


# Dashboard
@app.route("/dashboard")
def dashboard():
    if "user_id" not in session:
        return redirect(url_for("login"))

    return render_template(
        "dashboard.html",
        name=session.get("user_name", "there"),
        role=session.get("user_role", "citizen"),
    )


# Logout
@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


# Test Neon PostgreSQL connection
@app.route("/db-test")
def db_test():
    try:
        db.session.execute(text("SELECT 1"))

        return (
            "<h1>Neon PostgreSQL Connection Successful!</h1>"
        )

    except Exception:
        db.session.rollback()
        app.logger.exception("Database connection failed")

        return (
            "Database connection failed. "
            "Check your Neon DATABASE_URL."
        ), 500

    finally:
        db.session.remove()


# Display rescue request form
@app.route("/rescue-request", methods=["GET"])
def rescue_request():
    return render_template("rescue_request.html")


# Submit rescue request
@app.route("/submit-rescue-request", methods=["POST"])
def submit_rescue_request():
    contact_name = request.form.get(
        "contact_name", ""
    ).strip()

    phone = request.form.get("phone", "").strip()
    location = request.form.get("location", "").strip()
    landmark = request.form.get("landmark", "").strip()

    disaster_type = request.form.get(
        "disaster_type", ""
    ).strip()

    people_count = request.form.get(
        "people_count", ""
    ).strip()

    danger_level = request.form.get(
        "danger_level", ""
    ).strip()

    description = request.form.get(
        "description", ""
    ).strip()

    # Validate required fields
    if not all([
        contact_name,
        phone,
        location,
        disaster_type,
        people_count,
        danger_level,
        description
    ]):
        flash(
            "Please fill in all required fields.",
            "error"
        )
        return redirect(url_for("rescue_request"))

    # Validate number of people
    try:
        people_count = int(people_count)

        if people_count < 1 or people_count > 10000:
            raise ValueError

    except ValueError:
        flash(
            "Please enter a valid number of people (1–10000).",
            "error"
        )
        return redirect(url_for("rescue_request"))

    # Allowed disaster types
    allowed_disasters = [
        "Flood",
        "Fire",
        "Earthquake",
        "Cyclone",
        "Landslide",
        "Building Collapse",
        "Other"
    ]

    # Allowed danger levels
    allowed_danger = [
        "Low",
        "Medium",
        "High",
        "Critical"
    ]

    if (
        disaster_type not in allowed_disasters
        or danger_level not in allowed_danger
    ):
        flash(
            "Please select valid disaster and danger options.",
            "error"
        )
        return redirect(url_for("rescue_request"))

    # Generate unique tracking code
    tracking_code = "SR-" + uuid.uuid4().hex[:10].upper()

    # Create rescue request record
    new_request = RescueRequest(
        tracking_code=tracking_code,
        contact_name=contact_name,
        phone=phone,
        location=location,
        landmark=landmark or None,
        disaster_type=disaster_type,
        people_count=people_count,
        danger_level=danger_level,
        description=description
    )

    # Save request to database
    try:
        db.session.add(new_request)
        db.session.commit()

        return render_template(
            "rescue_request.html",
            tracking_code=tracking_code
        )

    except Exception:
        db.session.rollback()
        app.logger.exception(
            "Could not save rescue request"
        )

        flash(
            "Something went wrong. Please try again.",
            "error"
        )

        return redirect(url_for("rescue_request"))


if __name__ == "__main__":
    app.run(debug=True)
