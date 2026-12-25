import hashlib
import os
import secrets
import uuid
from datetime import datetime, timezone

from flask import redirect, render_template, request, session, url_for
from google import genai
from sqlalchemy import Uuid

from extensions import db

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




def register_routes(app, assess_emergency_priority):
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
