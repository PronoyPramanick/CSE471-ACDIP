import click
from datetime import datetime
from flask import flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from extensions import db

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




def register_routes(app, VolunteerApplication):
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
