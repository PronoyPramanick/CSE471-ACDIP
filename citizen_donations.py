"""Citizen in-kind donation offers and staff review."""
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from sqlalchemy import text

from damage import check_csrf, current_staff, staff_only
from extensions import db

bp = Blueprint("citizen_donations", __name__)
bp.before_request(check_csrf)


@bp.route("/donate", methods=["GET", "POST"])
def offer():
    if session.get("user_role") != "citizen" or not session.get("user_id"):
        return redirect(url_for("login"))

    user = db.session.execute(text(
        "SELECT name, email, phone FROM users WHERE id = :id AND role = 'citizen'"
    ), {"id": session["user_id"]}).mappings().first()
    if not user:
        return redirect(url_for("login"))

    if request.method == "POST":
        item_type = request.form.get("item_type", "").strip()
        unit_name = request.form.get("unit_name", "").strip()
        donor_contact = request.form.get("donor_contact", "").strip()
        notes = request.form.get("notes", "").strip()
        try:
            quantity = Decimal(request.form.get("quantity", "0"))
            available_date = date.fromisoformat(request.form.get("available_date", ""))
            if (not item_type or len(item_type) > 150 or not unit_name
                    or len(unit_name) > 40 or not donor_contact
                    or len(donor_contact) > 100 or not quantity.is_finite()
                    or quantity <= 0):
                raise ValueError
        except (ValueError, TypeError, InvalidOperation):
            flash("Enter an item, a positive quantity, availability date, and contact detail.", "error")
            return redirect(url_for("citizen_donations.offer"))

        db.session.execute(text("""
            INSERT INTO donation_offers
                (id, donor_user_id, item_type, quantity, unit_name, available_date,
                 donor_name, donor_contact, notes, status)
            VALUES
                (CAST(:id AS uuid), :user_id, :item_type, :quantity, :unit_name,
                 :available_date, :donor_name, :donor_contact, :notes, 'PENDING')
        """), {
            "id": str(uuid4()), "user_id": session["user_id"],
            "item_type": item_type, "quantity": quantity, "unit_name": unit_name,
            "available_date": available_date, "donor_name": user["name"],
            "donor_contact": donor_contact, "notes": notes or None,
        })
        db.session.commit()
        flash("Your donation offer was sent to staff for review.", "success")
        return redirect(url_for("citizen_donations.offer"))

    offers = db.session.execute(text("""
        SELECT item_type, quantity, unit_name, available_date, status,
               staff_notes, created_at
        FROM donation_offers
        WHERE donor_user_id = :user_id
        ORDER BY created_at DESC
    """), {"user_id": session["user_id"]}).mappings().all()
    return render_template("donation_offer.html", user=user, offers=offers,
                           today=date.today().isoformat())


@bp.route("/admin/donation-offers")
@staff_only
def review_queue():
    offers = db.session.execute(text("""
        SELECT id, donor_name, donor_contact, item_type, quantity, unit_name,
               available_date, notes, status, staff_notes, created_at
        FROM donation_offers
        ORDER BY CASE status WHEN 'PENDING' THEN 0 ELSE 1 END, created_at DESC
    """)).mappings().all()
    return render_template("donation_offers_admin.html", offers=offers)


@bp.route("/admin/donation-offers/<uuid:offer_id>/review", methods=["POST"])
@staff_only
def review(offer_id):
    status = request.form.get("status", "").strip().upper()
    staff_notes = request.form.get("staff_notes", "").strip()[:2000]
    if status not in {"ACCEPTED", "DECLINED"}:
        flash("Choose whether to accept or decline this offer.", "error")
        return redirect(url_for("citizen_donations.review_queue"))
    staff = current_staff()
    result = db.session.execute(text("""
        UPDATE donation_offers
        SET status = :status, staff_notes = :notes,
            reviewed_by = CAST(:staff_id AS uuid), reviewed_at = :reviewed_at
        WHERE id = CAST(:id AS uuid) AND status = 'PENDING'
    """), {"status": status, "notes": staff_notes or None,
           "staff_id": str(staff.id), "reviewed_at": datetime.now(timezone.utc),
           "id": str(offer_id)})
    db.session.commit()
    flash("Donation offer reviewed." if result.rowcount else "This offer was already reviewed.",
          "success" if result.rowcount else "error")
    return redirect(url_for("citizen_donations.review_queue"))
