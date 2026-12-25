"""Module 2: Volunteer application, approval, notification and volunteer access."""
import base64, json, os, secrets, uuid
from datetime import datetime
from html import escape

import click
from email.message import EmailMessage
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from sqlalchemy.exc import IntegrityError
from sqlalchemy import inspect, select, update

from flask import Blueprint, current_app, flash, redirect, render_template, request, session, send_from_directory, url_for
from werkzeug.utils import secure_filename

from damage import Area, Report, Col, Str, Time, check_csrf, current_staff, fk, now, pk, staff_only
from extensions import db

bp = Blueprint("volunteer", __name__)
bp.before_request(check_csrf)


class Application(db.Model):
    __tablename__ = "volunteer_applications"
    id = pk()
    applicant_user_id = fk("users.id")
    reference_code = Col(Str(30), unique=True, nullable=False)
    full_name, email, phone = Col(Str(150)), Col(Str(255)), Col(Str(30))
    address_text, area_id = Col(db.Text), fk("administrative_areas.id")
    area = db.relationship(Area, foreign_keys=[area_id])
    relevant_skills, areas_of_interest = Col(db.Text), Col(db.Text)
    previous_experience = Col(db.Text)
    experience_proof_pdf = Col(Str(255))
    identification_type = Col(Str(30))
    identification_pdf = Col(Str(255))
    profile_photo = Col(Str(255))
    application_status = Col(Str(20), default="PENDING", nullable=False)
    volunteer_id = Col(Str(32), nullable=True, unique=True)
    reviewer_notes = Col(db.Text)
    reviewed_by, reviewed_at = fk("staff_users.id"), Col(Time)
    submitted_at, updated_at = Col(Time, default=now), Col(Time, default=now, onupdate=now)


class Account(db.Model):
    """Legacy volunteer credentials retained for existing database records."""
    __tablename__ = "volunteer_accounts"
    id = pk()
    application_id = fk("volunteer_applications.id", unique=True, nullable=False)
    password_hash = Col(db.Text, nullable=False)
    is_active = Col(db.Boolean, default=True)
    last_login_at, created_at = Col(Time), Col(Time, default=now)


class Notification(db.Model):
    __tablename__ = "notification_logs"
    id = pk()
    volunteer_application_id = fk("volunteer_applications.id")
    recipient_name, recipient_email = Col(Str(150)), Col(Str(255))
    channel, notification_type = Col(Str(20), nullable=False), Col(Str(80), nullable=False)
    subject, message_body = Col(Str(200)), Col(db.Text, nullable=False)
    delivery_status, provider_message_id = Col(Str(20), default="PENDING"), Col(Str(150))
    delivery_error = Col(db.Text)
    sent_at, created_at = Col(Time), Col(Time, default=now)


def gmail_send(to, subject, body, html_body=None):
    """Send through the Gmail API. Returns (status, message_id, detail)."""
    keys = [os.getenv(f"GMAIL_{k}") for k in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN")]
    if not all(keys):
        return "PENDING", None, "Gmail is not set up in .env yet."
    try:
        form = urlencode(dict(client_id=keys[0], client_secret=keys[1], refresh_token=keys[2],
                              grant_type="refresh_token")).encode()
        with urlopen("https://oauth2.googleapis.com/token", form, timeout=10) as res:
            token = json.load(res)["access_token"]
        mail = EmailMessage()
        mail["To"], mail["Subject"] = to, subject
        sender = os.getenv("GMAIL_SENDER_EMAIL", "").strip()
        if sender:
            mail["From"] = sender
        mail.set_content(body)
        if html_body:
            mail.add_alternative(html_body, subtype="html")
        payload = json.dumps({"raw": base64.urlsafe_b64encode(mail.as_bytes()).decode()}).encode()
        req = Request("https://gmail.googleapis.com/gmail/v1/users/me/messages/send", payload,
                      {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        with urlopen(req, timeout=10) as res:
            return "SENT", json.load(res)["id"], ""
    except HTTPError as err:
        return "FAILED", None, f"Google replied: {err.read().decode(errors='replace')[:200]}"
    except (OSError, KeyError, ValueError) as err:
        return "FAILED", None, f"{type(err).__name__}: {err}"


def _assign_volunteer_id(item):
    """Assign one database-unique ID; retry the vanishingly rare collision."""
    if item.volunteer_id:
        return item.volunteer_id
    year = datetime.now().year
    for _ in range(8):
        candidate = f"SUR-VOL-{year}-{secrets.token_hex(4).upper()}"
        if Application.query.filter_by(volunteer_id=candidate).first():
            continue
        try:
            # The caller has already flushed the approval state. Isolate the
            # candidate insert so a unique collision can be retried safely.
            with db.session.begin_nested():
                item.volunteer_id = candidate
                db.session.flush([item])
            return candidate
        except IntegrityError:
            item.volunteer_id = None
    raise RuntimeError("Could not allocate a unique volunteer ID after several attempts.")


@bp.cli.command("gmail-test")
@click.argument("to")
def gmail_test(to):
    """Send a test email: python -m flask --app app volunteer gmail-test you@gmail.com"""
    status, _, detail = gmail_send(to, "SURAKSHA test email", "The Gmail API is working.")
    click.echo(f"{status} {detail}")


@bp.route("/volunteer/apply", methods=["GET", "POST"])
def apply():
    areas = Area.query.filter_by(is_active=True).order_by(Area.area_name).all()
    error = None
    if request.method == "POST":
        f = {k: v.strip() for k, v in request.form.items()}
        limits = dict(full_name=150, email=255, phone=30, address_text=500,
                      relevant_skills=1000, areas_of_interest=1000,
                      previous_experience=2000)
        area = next((a for a in areas if str(a.id) == f.get("area_id")), None)
        email = f.get("email", "").lower()
        id_type = f.get("identification_type", "")
        id_pdf = request.files.get("identification_pdf")
        photo = request.files.get("profile_photo")
        experience_pdf = request.files.get("experience_proof_pdf")
        if (any(not f.get(k) or len(f[k]) > n for k, n in limits.items()
                if k != "previous_experience")
                or len(f.get("previous_experience", "")) > limits["previous_experience"] or not area
                or "@" not in email or id_type not in {"passport", "nid", "birth_certificate"}
                or not id_pdf or not id_pdf.filename or not photo or not photo.filename):
            error = "Fill in every field with a valid value."
        elif not _valid_upload(id_pdf, {"pdf"}, b"%PDF-"):
            error = "Identification document must be a PDF file (maximum 5 MB)."
        elif not _valid_image(photo):
            error = "Upload a JPG, PNG, or WebP volunteer photo (maximum 5 MB)."
        elif experience_pdf and experience_pdf.filename and not _valid_upload(experience_pdf, {"pdf"}, b"%PDF-"):
            error = "Previous experience proof must be a PDF file (maximum 5 MB)."
        elif Application.query.filter(Application.email == email,
                                      Application.application_status != "REJECTED").first():
            error = "An application with this email is already pending or approved."
        else:
            id_name = _save_private_upload(id_pdf, "identification")
            photo_name = _save_private_upload(photo, "photo")
            experience_name = (
                _save_private_upload(experience_pdf, "experience")
                if experience_pdf and experience_pdf.filename else None
            )
            item = Application(reference_code=f"VOL-{secrets.token_hex(5).upper()}", area_id=area.id,
                               applicant_user_id=session.get("user_id"),
                               **{k: f[k] for k in limits if k != "email"}, email=email,
                               identification_type=id_type, identification_pdf=id_name,
                               profile_photo=photo_name, experience_proof_pdf=experience_name)
            db.session.add(item)
            db.session.commit()
            subject = "SURAKSHA volunteer application received"
            body = (
                f"Dear {item.full_name},\n\n"
                "We received your volunteer application. It is now pending review.\n\n"
                f"Your application reference ID is: {item.reference_code}\n\n"
                "We will email you again after the review."
            )
            status, message_id, detail = gmail_send(item.email, subject, body)
            db.session.add(Notification(
                volunteer_application_id=item.id,
                recipient_name=item.full_name,
                recipient_email=item.email,
                channel="EMAIL",
                notification_type="VOLUNTEER_APPLICATION_RECEIVED",
                subject=subject,
                message_body=body,
                delivery_status=status,
                provider_message_id=message_id,
                sent_at=now() if status == "SENT" else None,
            ))
            db.session.commit()
            flash(f"Application sent. Status: Pending. Reference: {item.reference_code}")
            if status != "SENT":
                flash(f"Confirmation email was not sent ({detail}). Keep your reference ID.")
            if session.get("user_id"):
                return redirect(url_for("volunteer.my_application"))
            return redirect(url_for("volunteer.apply"))
    return render_template("volunteer/apply.html", areas=areas, error=error,
                           can_view_application=bool(session.get("user_id")))


def _application_for_user(user_id):
    users = db.metadata.tables.get("users")
    user = (
        db.session.execute(select(users).where(users.c.id == user_id)).mappings().first()
        if users is not None else None
    )
    if not user:
        return None

    item = Application.query.filter_by(applicant_user_id=user_id).order_by(
        Application.submitted_at.desc()
    ).first()
    if item or user["role"] != "volunteer" or not user["volunteer_id"]:
        return item

    # Approved applications submitted before volunteer registration may not
    # have had an account ID. Link the exact approved email and Volunteer ID.
    item = Application.query.filter_by(
        email=user["email"], volunteer_id=user["volunteer_id"],
        application_status="APPROVED",
    ).first()
    if item and item.applicant_user_id is None:
        item.applicant_user_id = user_id
        db.session.commit()
    return item if item and item.applicant_user_id == user_id else None


@bp.route("/volunteer/my-application")
def my_application():
    user_id = session.get("user_id")
    if not user_id:
        flash("Sign in to view your volunteer application.")
        return redirect(url_for("login"))
    item = _application_for_user(user_id)
    return render_template("volunteer/my_application.html", application=item)


@bp.route("/volunteer/my-application/edit", methods=["GET", "POST"])
def edit_my_application():
    user_id = session.get("user_id")
    if not user_id:
        flash("Sign in to edit your volunteer application.")
        return redirect(url_for("login"))
    item = _application_for_user(user_id)
    if not item:
        flash("No volunteer application is linked to this account.")
        return redirect(url_for("volunteer.apply"))
    if item.application_status not in {"PENDING", "APPROVED"}:
        flash("This application can no longer be edited.")
        return redirect(url_for("volunteer.my_application"))

    areas = Area.query.filter_by(is_active=True).order_by(Area.area_name).all()
    error = None
    if request.method == "POST":
        values = {key: request.form.get(key, "").strip() for key in (
            "full_name", "email", "phone", "address_text", "area_id",
            "relevant_skills", "areas_of_interest", "previous_experience",
            "identification_type",
        )}
        values["email"] = values["email"].lower()
        limits = {
            "full_name": 150, "email": 255, "phone": 30,
            "address_text": 500, "relevant_skills": 1000,
            "areas_of_interest": 1000, "previous_experience": 2000,
        }
        area = next((a for a in areas if str(a.id) == values["area_id"]), None)
        new_pdf = request.files.get("identification_pdf")
        new_photo = request.files.get("profile_photo")
        new_experience_pdf = request.files.get("experience_proof_pdf")
        has_pdf = bool(new_pdf and new_pdf.filename)
        has_photo = bool(new_photo and new_photo.filename)
        has_experience_pdf = bool(new_experience_pdf and new_experience_pdf.filename)
        users = db.metadata.tables.get("users")

        if (any(not values.get(key) or len(values[key]) > limit
                for key, limit in limits.items() if key != "previous_experience")
                or len(values["previous_experience"]) > limits["previous_experience"] or not area
                or "@" not in values["email"]
                or values["identification_type"] not in {"passport", "nid", "birth_certificate"}):
            error = "Check the required fields and enter valid information."
        elif Application.query.filter(
            Application.id != item.id,
            Application.email == values["email"],
            Application.application_status != "REJECTED",
        ).first():
            error = "Another active volunteer application already uses this email."
        elif users is None or db.session.execute(select(users.c.id).where(
            users.c.email == values["email"], users.c.id != user_id
        )).first():
            error = "Another account already uses this email address."
        elif has_pdf and not _valid_upload(new_pdf, {"pdf"}, b"%PDF-"):
            error = "Identification document must be a PDF file (maximum 5 MB)."
        elif has_photo and not _valid_image(new_photo):
            error = "Photo must be JPG, PNG, or WebP (maximum 5 MB)."
        elif has_experience_pdf and not _valid_upload(new_experience_pdf, {"pdf"}, b"%PDF-"):
            error = "Previous experience proof must be a PDF file (maximum 5 MB)."
        else:
            item.full_name = values["full_name"]
            item.email = values["email"]
            item.phone = values["phone"]
            item.address_text = values["address_text"]
            item.area_id = area.id
            item.relevant_skills = values["relevant_skills"]
            item.areas_of_interest = values["areas_of_interest"]
            item.previous_experience = values["previous_experience"]
            item.identification_type = values["identification_type"]
            if has_pdf:
                item.identification_pdf = _save_private_upload(new_pdf, "identification")
            if has_photo:
                item.profile_photo = _save_private_upload(new_photo, "photo")
            if has_experience_pdf:
                item.experience_proof_pdf = _save_private_upload(new_experience_pdf, "experience")
            db.session.execute(update(users).where(users.c.id == user_id).values(
                name=values["full_name"], email=values["email"], phone=values["phone"],
            ))
            session["user_name"] = values["full_name"]
            db.session.commit()
            flash("Your volunteer application information has been updated.")
            return redirect(url_for("volunteer.my_application"))

    private_folder = os.path.join(current_app.instance_path, "private_volunteer_uploads")
    stored_pdf_available = bool(
        item.identification_pdf
        and os.path.isfile(os.path.join(private_folder, item.identification_pdf))
    )
    stored_photo_available = bool(
        item.profile_photo
        and os.path.isfile(os.path.join(private_folder, item.profile_photo))
    )
    stored_experience_pdf_available = bool(
        item.experience_proof_pdf
        and os.path.isfile(os.path.join(private_folder, item.experience_proof_pdf))
    )
    return render_template(
        "volunteer/edit_application.html",
        application=item,
        areas=areas,
        error=error,
        stored_pdf_available=stored_pdf_available,
        stored_photo_available=stored_photo_available,
        stored_experience_pdf_available=stored_experience_pdf_available,
    )


def _upload_bytes(upload):
    upload.stream.seek(0, os.SEEK_END)
    size = upload.stream.tell()
    upload.stream.seek(0)
    return size


def _valid_upload(upload, extensions, signature):
    name = secure_filename(upload.filename or "")
    valid_name = name.rsplit(".", 1)[-1].lower() in extensions
    valid_size = _upload_bytes(upload) <= 5 * 1024 * 1024
    valid_signature = upload.stream.read(len(signature)) == signature
    upload.stream.seek(0)
    return valid_name and valid_size and valid_signature


def _valid_image(upload):
    name = secure_filename(upload.filename or "")
    extension = name.rsplit(".", 1)[-1].lower()
    if extension not in {"jpg", "jpeg", "png", "webp"} or _upload_bytes(upload) > 5 * 1024 * 1024:
        return False
    signature = upload.stream.read(12)
    upload.stream.seek(0)
    return (signature.startswith(b"\xff\xd8\xff") if extension in {"jpg", "jpeg"}
            else signature.startswith(b"\x89PNG\r\n\x1a\n") if extension == "png"
            else signature.startswith(b"RIFF") and signature[8:12] == b"WEBP")


def _save_private_upload(upload, prefix):
    ext = secure_filename(upload.filename).rsplit(".", 1)[-1].lower()
    filename = f"{prefix}-{uuid.uuid4().hex}.{ext}"
    folder = os.path.join(current_app.instance_path, "private_volunteer_uploads")
    os.makedirs(folder, exist_ok=True)
    upload.save(os.path.join(folder, filename))
    return filename


@bp.route("/staff/volunteers/<uuid:app_id>/files/<kind>")
@staff_only
def private_file(app_id, kind):
    item = db.get_or_404(Application, app_id)
    filename = {
        "identification": item.identification_pdf,
        "photo": item.profile_photo,
        "experience": item.experience_proof_pdf,
    }.get(kind)
    if not filename:
        return "File not found", 404
    folder = os.path.join(current_app.instance_path, "private_volunteer_uploads")
    if not os.path.isfile(os.path.join(folder, filename)):
        return (
            "The file is recorded in the application, but it is not available on this server. "
            "Ask the volunteer to sign in and upload it again from My Application > Edit Application.",
            404,
        )
    return send_from_directory(
        folder,
        filename,
        mimetype="application/pdf" if kind in {"identification", "experience"} else None,
        as_attachment=False,
    )


@bp.route("/volunteer/my-application/files/<kind>")
def my_private_file(kind):
    user_id = session.get("user_id")
    if not user_id:
        return redirect(url_for("login"))
    item = _application_for_user(user_id)
    if not item:
        return "Volunteer application not found", 404
    filename = {
        "identification": item.identification_pdf,
        "photo": item.profile_photo,
        "experience": item.experience_proof_pdf,
    }.get(kind)
    if not filename:
        return "File not found", 404
    folder = os.path.join(current_app.instance_path, "private_volunteer_uploads")
    if not os.path.isfile(os.path.join(folder, filename)):
        return "This file is not available on this server", 404
    return send_from_directory(
        folder,
        filename,
        mimetype="application/pdf" if kind in {"identification", "experience"} else None,
        as_attachment=False,
    )


@bp.route("/staff/volunteers")
@staff_only
def staff_list():
    status = request.args.get("status", "ALL").upper()
    if status not in {"ALL", "PENDING", "APPROVED", "REJECTED"}:
        status = "ALL"
    query = Application.query
    if status != "ALL":
        query = query.filter_by(application_status=status)
    items = query.order_by(Application.submitted_at.desc()).all()
    counts = {key: 0 for key in ("PENDING", "APPROVED", "REJECTED")}
    for application_status, count in db.session.query(
            Application.application_status, db.func.count(Application.id)
    ).group_by(Application.application_status):
        counts[application_status] = count
    counts["ALL"] = sum(counts.values())
    latest_emails = {}
    for item in items:
        latest_emails[item.id] = (
            Notification.query
            .filter_by(volunteer_application_id=item.id)
            .order_by(Notification.created_at.desc())
            .first()
        )
    return render_template("volunteer/staff.html", items=items, status=status,
                           counts=counts, areas={a.id: a.area_name for a in Area.query},
                           latest_emails=latest_emails)


@bp.route("/staff/volunteers/<uuid:app_id>/delete", methods=["POST"])
@staff_only
def delete_application(app_id):
    item = db.get_or_404(Application, app_id, with_for_update=True)
    reference_code = item.reference_code
    volunteer_id = item.volunteer_id
    email = item.email
    stored_files = [item.identification_pdf, item.profile_photo, item.experience_proof_pdf]
    private_folder = os.path.join(current_app.instance_path, "private_volunteer_uploads")

    try:
        users = db.metadata.tables.get("users")
        linked_user_id = item.applicant_user_id
        if users is not None and not linked_user_id and volunteer_id and email:
            linked_user_id = db.session.execute(select(users.c.id).where(
                users.c.email == email,
                users.c.volunteer_id == volunteer_id,
                users.c.role == "volunteer",
            )).scalar_one_or_none()
        if users is not None and linked_user_id:
            db.session.execute(update(users).where(
                users.c.id == linked_user_id,
                users.c.role == "volunteer",
            ).values(role="citizen", volunteer_id=None))

        Account.query.filter_by(application_id=item.id).delete(synchronize_session=False)
        Notification.query.filter_by(
            volunteer_application_id=item.id
        ).delete(synchronize_session=False)

        rescue_table = db.metadata.tables.get("rescue_requests")
        if rescue_table is not None:
            db_columns = {
                column["name"]
                for column in inspect(db.session.connection()).get_columns("rescue_requests")
            }
            if "assigned_volunteer_id" in db_columns:
                db.session.execute(update(rescue_table).where(
                    rescue_table.c.assigned_volunteer_id == item.id
                ).values(assigned_volunteer_id=None))

        db.session.delete(item)
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Volunteer application deletion failed")
        flash("Could not delete this volunteer application. Please try again.", "error")
        return redirect(url_for("volunteer.staff_list"))

    for filename in stored_files:
        if filename:
            path = os.path.join(private_folder, os.path.basename(filename))
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except OSError:
                current_app.logger.exception("Could not remove a private volunteer upload")

    flash(f"Volunteer application {reference_code} deleted.", "success")
    return redirect(url_for("volunteer.staff_list"))


@bp.route("/staff/volunteers/<uuid:app_id>", methods=["POST"])
@staff_only
def decide(app_id):
    item = db.get_or_404(Application, app_id, with_for_update=True)
    decision = request.form.get("decision")
    resend = decision == "RESEND" and item.application_status == "APPROVED"
    if not resend and (item.application_status != "PENDING" or decision not in ("APPROVED", "REJECTED")):
        flash("This application was already reviewed.")
        return redirect(url_for("volunteer.staff_list"))
    if not resend:
        item.application_status, item.reviewed_by, item.reviewed_at = decision, current_staff().id, now()
        item.reviewer_notes = request.form.get("note", "").strip()[:1000]
        if decision == "APPROVED":
            _assign_volunteer_id(item)
        # Persist the decision and stable Volunteer ID before contacting Gmail.
        db.session.commit()
    else:
        if not item.volunteer_id:
            db.session.flush()
            _assign_volunteer_id(item)
        db.session.commit()

    body = (
        f"Dear {item.full_name},\n\n"
        f"Your volunteer application {item.reference_code} was {item.application_status.lower()}."
    )
    if item.application_status == "APPROVED":
        body = (
            f"Dear {item.full_name},\n\n"
            "Congratulations! Your SURAKSHA volunteer application has been approved.\n\n"
            f"Your Volunteer ID: {item.volunteer_id}\n\n"
            "To create your volunteer account, choose Volunteer on the Register page and enter "
            "this ID together with the same email address used for your application. "
            "You will set your password during registration. Please keep this ID safe."
        )
    subject = (
        "SURAKSHA Volunteer Registration Approved"
        if item.application_status == "APPROVED"
        else "SURAKSHA Volunteer Application Update"
    )
    html_body = None
    if item.application_status == "APPROVED":
        html_body = (
            f"<p>Dear {escape(item.full_name)},</p>"
            "<p>Congratulations! Your SURAKSHA volunteer application has been approved.</p>"
            f"<p><strong>Your Volunteer ID: {escape(item.volunteer_id or '')}</strong></p>"
            "<p>To create your volunteer account, choose Volunteer on the Register page and enter this ID "
            "with the same email address used for your application. Set your password during registration.</p>"
            "<p>Please keep this ID safe.</p>"
            "<p>Thank you for supporting a safer Bangladesh.</p><p>SURAKSHA Team</p>"
        )
    status, message_id, detail = gmail_send(item.email, subject, body, html_body=html_body)
    db.session.add(Notification(
        volunteer_application_id=item.id, recipient_name=item.full_name, recipient_email=item.email,
        channel="EMAIL", notification_type=f"VOLUNTEER_{item.application_status}", subject=subject,
        message_body=body,
        delivery_status=status, provider_message_id=message_id,
        delivery_error=detail or None, sent_at=now() if status == "SENT" else None))
    db.session.commit()
    flash(f"{item.full_name}: {item.application_status.title()}. Email status: {status.title()}.")
    if status != "SENT":
        flash(f"Email was not sent ({detail}). Use Retry approval email after Gmail is available.")
    return redirect(url_for("volunteer.staff_list", status=item.application_status))


@bp.route("/volunteer/login", methods=["GET", "POST"])
def login():
    flash("Volunteer sign-in now uses your registered email and password.")
    return redirect(url_for("login", role="volunteer"))


@bp.route("/volunteer")
def home():
    if not session.get("user_id") or session.get("user_role") != "volunteer":
        return redirect(url_for("login"))
    users = db.metadata.tables.get("users")
    user = (
        db.session.execute(select(users).where(users.c.id == session["user_id"]))
        .mappings().first()
        if users is not None else None
    )
    item = Application.query.filter_by(
        email=user["email"] if user else None,
        volunteer_id=user["volunteer_id"] if user else None,
        application_status="APPROVED",
    ).first()
    if not user or not item:
        session.clear()
        flash("No approved volunteer application is linked to this account.")
        return redirect(url_for("login"))
    reports = Report.query.filter_by(area_id=item.area_id, report_status="VERIFIED")
    return render_template("volunteer/home.html", me=item, user_name=user["name"], reports=reports)


@bp.route("/volunteer/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))
