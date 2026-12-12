
import os
import hashlib
import secrets
from datetime import datetime

from dotenv import load_dotenv
from flask import Flask, flash, redirect, render_template, request, session, url_for
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text
from werkzeug.security import check_password_hash, generate_password_hash
from google import genai

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "suraksha-local-development-key")

# Neon PostgreSQL configuration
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

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()

    result = db.session.execute(
        text("""
            SELECT id
            FROM chatbot_sessions
            WHERE session_token_hash = :token_hash
        """),
        {"token_hash": token_hash},
    ).first()

    if result:
        session_id = result[0]

        db.session.execute(
            text("""
                UPDATE chatbot_sessions
                SET last_activity_at = CURRENT_TIMESTAMP
                WHERE id = :session_id
            """),
            {"session_id": session_id},
        )
    else:
        session_id = db.session.execute(
            text("""
                INSERT INTO chatbot_sessions (session_token_hash, language)
                VALUES (:token_hash, :language)
                RETURNING id
            """),
            {"token_hash": token_hash, "language": "en"},
        ).scalar_one()

    db.session.commit()
    return session_id


# Login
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


# Registration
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
        elif volunteer_id and User.query.filter_by(volunteer_id=volunteer_id).first():
            flash("This volunteer ID is already linked to an account.", "error")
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

            flash("Your account was created. You can sign in now.", "success")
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


# Database connection test
@app.route("/db-test")
def db_test():
    try:
        db.session.execute(text("SELECT 1"))
        return "<h1>Neon PostgreSQL Connection Successful!</h1>"

    except Exception:
        db.session.rollback()
        app.logger.exception("Database connection failed")
        return "Database connection failed. Check your Neon DATABASE_URL.", 500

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

        db.session.commit()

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
