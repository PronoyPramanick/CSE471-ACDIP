"""Centralized HTTP error handling for the Flask application."""

from flask import jsonify, render_template, request
from werkzeug.exceptions import HTTPException


def register_error_handlers(app):
    """Register safe responses for common client and server errors."""

    @app.errorhandler(HTTPException)
    def handle_http_error(error):
        status_code = error.code or 500
        message = error.description

        if request.is_json or request.path.startswith("/api/"):
            return jsonify(error=message), status_code

        return render_template(
            "errors/error.html",
            status_code=status_code,
            message=message,
        ), status_code

    @app.errorhandler(Exception)
    def handle_unexpected_error(error):
        app.logger.exception("Unhandled application error")

        # Roll back an open transaction so the database session can be reused.
        try:
            from extensions import db

            db.session.rollback()
        except RuntimeError:
            # There may be no active database application context.
            pass

        status_code = 500
        message = "Something went wrong. Please try again later."
        if request.is_json or request.path.startswith("/api/"):
            return jsonify(error=message), status_code

        return render_template(
            "errors/error.html",
            status_code=status_code,
            message=message,
        ), status_code
