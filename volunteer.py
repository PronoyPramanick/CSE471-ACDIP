"""Module 2: Volunteer application, approval, notification and volunteer access."""
import base64, json, os, secrets, uuid

import click
from email.message import EmailMessage
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from flask import Blueprint, current_app, flash, redirect, render_template, request, session, send_from_directory, url_for
from itsdangerous import BadData, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from damage import Area, Report, Col, Str, Time, check_csrf, current_staff, fk, now, pk, staff_only
from extensions import db

bp = Blueprint("volunteer", __name__)
bp.before_request(check_csrf)


class Application(db.Model):
    __tablename__ = "volunteer_applications"
    id = pk()
    reference_code = Col(Str(30), unique=True, nullable=False)
    full_name, email, phone = Col(Str(150)), Col(Str(255)), Col(Str(30))
    address_text, area_id = Col(db.Text), fk("administrative_areas.id")
    relevant_skills, areas_of_interest = Col(db.Text), Col(db.Text)
    identification_type = Col(Str(30))
    identification_pdf = Col(Str(255))
    profile_photo = Col(Str(255))
    application_status = Col(Str(20), default="PENDING", nullable=False)
    reviewer_notes = Col(db.Text)
    reviewed_by, reviewed_at = fk("staff_users.id"), Col(Time)
    submitted_at, updated_at = Col(Time, default=now), Col(Time, default=now, onupdate=now)


class Account(db.Model):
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
    sent_at, created_at = Col(Time), Col(Time, default=now)


def signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="volunteer-password")


def gmail_send(to, subject, body):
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
        mail.set_content(body)
        payload = json.dumps({"raw": base64.urlsafe_b64encode(mail.as_bytes()).decode()}).encode()
        req = Request("https://gmail.googleapis.com/gmail/v1/users/me/messages/send", payload,
                      {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        with urlopen(req, timeout=10) as res:
            return "SENT", json.load(res)["id"], ""
    except HTTPError as err:
        return "FAILED", None, f"Google replied: {err.read().decode(errors='replace')[:200]}"
    except (OSError, KeyError, ValueError) as err:
        return "FAILED", None, f"{type(err).__name__}: {err}"


@bp.cli.command("gmail-test")
@click.argument("to")
def gmail_test(to):
    """Send a test email: python -m flask --app app volunteer gmail-test you@gmail.com"""
    status, _, detail = gmail_send(to, "SURAKSHA test email", "The Gmail API is working.")
    click.echo(f"{status} {detail}")


@bp.before_app_request
def block_self_registration():
    if request.endpoint == "register" and request.form.get("role") == "volunteer":
        flash("Volunteers need approval. Please send an application.")
        return redirect(url_for("volunteer.apply"))


@bp.route("/volunteer/apply", methods=["GET", "POST"])
def apply():
    areas = Area.query.filter_by(is_active=True).order_by(Area.area_name).all()
    error = None
    if request.method == "POST":
        f = {k: v.strip() for k, v in request.form.items()}
        limits = dict(full_name=150, email=255, phone=30, address_text=500,
                      relevant_skills=1000, areas_of_interest=1000)
        area = next((a for a in areas if str(a.id) == f.get("area_id")), None)
        email = f.get("email", "").lower()
        id_type = f.get("identification_type", "")
        id_pdf = request.files.get("identification_pdf")
        photo = request.files.get("profile_photo")
        if (any(not f.get(k) or len(f[k]) > n for k, n in limits.items()) or not area
                or "@" not in email or id_type not in {"passport", "nid", "birth_certificate"}
                or not id_pdf or not id_pdf.filename or not photo or not photo.filename):
            error = "Fill in every field with a valid value."
        elif not _valid_upload(id_pdf, {"pdf"}, b"%PDF-"):
            error = "Identification document must be a PDF file (maximum 5 MB)."
        elif not _valid_image(photo):
            error = "Upload a JPG, PNG, or WebP volunteer photo (maximum 5 MB)."
        elif Application.query.filter(Application.email == email,
                                      Application.application_status != "REJECTED").first():
            error = "An application with this email is already pending or approved."
        else:
            id_name = _save_private_upload(id_pdf, "identification")
            photo_name = _save_private_upload(photo, "photo")
            item = Application(reference_code=f"VOL-{secrets.token_hex(5).upper()}", area_id=area.id,
                               **{k: f[k] for k in limits if k != "email"}, email=email,
                               identification_type=id_type, identification_pdf=id_name,
                               profile_photo=photo_name)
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
            return redirect(url_for("volunteer.apply"))
    return render_template("volunteer/apply.html", areas=areas, error=error)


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
    filename = {"identification": item.identification_pdf, "photo": item.profile_photo}.get(kind)
    if not filename:
        return "File not found", 404
    return send_from_directory(os.path.join(current_app.instance_path, "private_volunteer_uploads"),
                               filename, as_attachment=(kind == "identification"))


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
    return render_template("volunteer/staff.html", items=items, status=status,
                           counts=counts, areas={a.id: a.area_name for a in Area.query})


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
    body = f"Dear {item.full_name},\n\nYour volunteer application {item.reference_code} was {item.application_status.lower()}."
    link = None
    if item.application_status == "APPROVED":
        account = Account.query.filter_by(application_id=item.id).first()
        if not account:
            account = Account(application_id=item.id,
                              password_hash=generate_password_hash(secrets.token_urlsafe(32)))
            db.session.add(account)
        path = url_for("volunteer.set_password",
                       token=signer().dumps([str(item.id), account.password_hash[-16:]]))
        base = os.getenv("BASE_URL", "").rstrip("/")
        link = base + path if base else request.host_url.rstrip("/") + path
        body += f"\n\nSet your password within 3 days:\n{link}"
    subject = "SURAKSHA volunteer application"
    status, message_id, detail = gmail_send(item.email, subject, body)
    # The password link is a secret, so it is not stored in the log.
    db.session.add(Notification(
        volunteer_application_id=item.id, recipient_name=item.full_name, recipient_email=item.email,
        channel="EMAIL", notification_type=f"VOLUNTEER_{item.application_status}", subject=subject,
        message_body=body.replace(link, "[password link]") if link else body,
        delivery_status=status, provider_message_id=message_id, sent_at=now() if status == "SENT" else None))
    db.session.commit()
    flash(f"{item.full_name}: {item.application_status.title()}. Email status: {status.title()}.")
    if status != "SENT":
        flash(f"Email was not sent ({detail}) Tell {item.email} yourself. {link or ''}")
    return redirect(url_for("volunteer.staff_list", status=item.application_status))


@bp.route("/volunteer/password/<token>", methods=["GET", "POST"])
def set_password(token):
    try:
        app_id, stamp = signer().loads(token, max_age=3 * 86400)
        account = Account.query.filter_by(application_id=uuid.UUID(app_id)).first()
    except (BadData, ValueError):
        account = None
    if not account or account.password_hash[-16:] != stamp:
        flash("This link has expired or was already used. Ask staff for a new one.")
        return redirect(url_for("volunteer.login"))
    if request.method == "POST":
        password = request.form.get("password", "")
        if len(password) >= 8:
            account.password_hash = generate_password_hash(password)
            db.session.commit()
            flash("Password saved. You can sign in now.")
            return redirect(url_for("volunteer.login"))
        flash("Use at least 8 characters.")
    return render_template("volunteer/login.html", setting=True)


def approved(email=None, account_id=None):
    query = db.session.query(Account, Application).join(
        Application, Account.application_id == Application.id).filter(
        Account.is_active.is_(True), Application.application_status == "APPROVED")
    return query.filter(Application.email == email if email else Account.id == account_id).first()


@bp.route("/volunteer/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        row = approved(email=request.form.get("email", "").strip().lower())
        if row and check_password_hash(row[0].password_hash, request.form.get("password", "")):
            session.clear()
            session["volunteer_id"] = str(row[0].id)
            row[0].last_login_at = now()
            db.session.commit()
            return redirect(url_for("volunteer.home"))
        flash("Wrong email or password, or the application is not approved.")
    return render_template("volunteer/login.html", setting=False)


@bp.route("/volunteer")
def home():
    vid = session.get("volunteer_id")
    row = approved(account_id=uuid.UUID(vid)) if vid else None
    if not row:
        return redirect(url_for("volunteer.login"))
    reports = Report.query.filter_by(area_id=row[1].area_id, report_status="VERIFIED")
    return render_template("volunteer/home.html", me=row[1], reports=reports)


@bp.route("/volunteer/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("volunteer.login"))
