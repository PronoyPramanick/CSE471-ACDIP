
import os

from dotenv import load_dotenv
from flask import Flask
from flask_migrate import Migrate
from sqlalchemy import URL
from damage import Area, bp as damage_bp, staff_only
from community import bp as community_bp
from disaster_weather import forecast_for_area
from missing_found import bp as person_reports_bp
from volunteer import (
    Application as VolunteerApplication,
    Notification as VolunteerNotification,
    bp as volunteer_bp,
    gmail_send,
)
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


from disaster_alerts import (bp as disaster_alerts_bp, DisasterAlert, DisasterAlertArea, expire_due_alerts)
from affected_areas import (bp as affected_area_info_bp, AffectedAreaRecord, AffectedAreaHistory)
from disaster_news import bp as disaster_news_bp

# Register existing blueprints
app.register_blueprint(damage_bp)
app.register_blueprint(community_bp)
app.register_blueprint(volunteer_bp)
app.register_blueprint(person_reports_bp)
app.register_blueprint(donation_ngo_bp)
app.register_blueprint(citizen_donations_bp)
app.register_blueprint(recovery_bp)
app.register_blueprint(disaster_alerts_bp)
app.register_blueprint(affected_area_info_bp)
app.register_blueprint(disaster_news_bp)


from auth import User, register_routes as register_auth_routes
from dashboard import register_routes as register_dashboard_routes
from weather_api import register_routes as register_weather_routes
from user_session import register_routes as register_user_session_routes
from health import register_routes as register_health_routes
from rescue_requests import (
    RescueRequest,
    assess_emergency_priority,
    register_routes as register_rescue_routes,
)
from rescue_tracking import register_routes as register_rescue_tracking_routes
from chatbot import (
    ChatbotMessage,
    ChatbotSession,
    register_routes as register_chatbot_routes,
)

register_auth_routes(app, VolunteerApplication)
register_dashboard_routes(app, DisasterAlert, AffectedAreaRecord, Shelter, expire_due_alerts)
register_weather_routes(app, Area, forecast_for_area)
register_user_session_routes(app)
register_health_routes(app, db)
register_rescue_routes(
    app, Area, staff_only, VolunteerApplication, VolunteerNotification, gmail_send,
)
register_rescue_tracking_routes(app)
register_chatbot_routes(app, assess_emergency_priority)
if __name__ == "__main__":
    app.run(debug=True)
