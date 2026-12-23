from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from uuid import UUID

from flask import Blueprint, flash, redirect, render_template, request, url_for
from sqlalchemy import text

from extensions import db
from damage import check_csrf, staff_only, current_staff

bp = Blueprint("donation_ngo", __name__)
bp.before_request(check_csrf)


def get_areas():
    return db.session.execute(text("""
        SELECT id, area_name
        FROM administrative_areas
        WHERE is_active = TRUE AND area_type = 'DISTRICT'
        ORDER BY area_name
    """)).mappings().all()


def get_items():
    return db.session.execute(text("""
        SELECT id, item_name, unit_name
        FROM relief_items
        WHERE is_active = TRUE
        ORDER BY item_name
    """)).mappings().all()


def get_locations():
    return db.session.execute(text("""
        SELECT id, location_name
        FROM inventory_locations
        WHERE is_active = TRUE
        ORDER BY location_name
    """)).mappings().all()


@bp.route("/donations", methods=["GET", "POST"])
@staff_only
def donations():
    if request.method == "POST":
        item_id = request.form.get("relief_item_id", "").strip()
        location_id = request.form.get("inventory_location_id", "").strip()
        donor_name = request.form.get("donor_name", "").strip()
        donor_contact = request.form.get("donor_contact", "").strip()
        notes = request.form.get("notes", "").strip()

        try:
            quantity = Decimal(request.form.get("quantity", "0"))
            donation_date = date.fromisoformat(
                request.form.get("donation_date", "")
            )
            UUID(item_id)
            UUID(location_id)
            if not quantity.is_finite() or quantity <= 0:
                raise ValueError
        except (ValueError, TypeError, InvalidOperation):
            flash("Enter valid donation details.", "error")
            return redirect(url_for("donation_ngo.donations"))

        item = db.session.execute(text("""
            SELECT id FROM relief_items
            WHERE id = CAST(:id AS uuid) AND is_active = TRUE
        """), {"id": item_id}).first()

        location = db.session.execute(text("""
            SELECT id FROM inventory_locations
            WHERE id = CAST(:id AS uuid) AND is_active = TRUE
        """), {"id": location_id}).first()

        if not item or not location:
            flash("Please select a valid item and inventory location.", "error")
            return redirect(url_for("donation_ngo.donations"))

        staff = current_staff()
        if not staff:
            return redirect(url_for("login"))

        try:
            donation_id = db.session.execute(text("""
                INSERT INTO donations
                    (donor_name, donor_contact, donation_date, notes, recorded_by)
                VALUES
                    (:name, :contact, :donation_date, :notes,
                     CAST(:staff_id AS uuid))
                RETURNING id
            """), {
                "name": donor_name or None,
                "contact": donor_contact or None,
                "donation_date": donation_date,
                "notes": notes or None,
                "staff_id": str(staff.id)
            }).scalar_one()

            db.session.execute(text("""
                INSERT INTO donation_items
                    (donation_id, relief_item_id, quantity, inventory_location_id)
                VALUES
                    (CAST(:donation_id AS uuid),
                     CAST(:item_id AS uuid),
                     :quantity,
                     CAST(:location_id AS uuid))
            """), {
                "donation_id": str(donation_id),
                "item_id": item_id,
                "quantity": quantity,
                "location_id": location_id
            })

            db.session.commit()
            flash("Donation recorded successfully.", "success")
            return redirect(url_for("donation_ngo.donations"))

        except Exception:
            db.session.rollback()
            raise

    return render_template(
        "donations.html",
        items=get_items(),
        locations=get_locations()
    )


@bp.route("/ngos", methods=["GET", "POST"])
def ngos():
    if request.method == "POST":
        name = request.form.get("organization_name", "").strip()
        contact_person = request.form.get("contact_person", "").strip()
        phone = request.form.get("contact_phone", "").strip()
        email = request.form.get("contact_email", "").strip()
        website = request.form.get("website_url", "").strip()
        description = request.form.get("description", "").strip()
        area_ids = request.form.getlist("area_ids")
        public_permission = request.form.get("public_contact_allowed") == "on"

        if not name or not area_ids:
            flash("Organization name and at least one service district are required.", "error")
            return redirect(url_for("donation_ngo.ngos"))

        try:
            area_ids = list(dict.fromkeys(str(UUID(x)) for x in area_ids))
        except (ValueError, TypeError):
            flash("Invalid service area selected.", "error")
            return redirect(url_for("donation_ngo.ngos"))

        valid_areas = db.session.execute(text("""
            SELECT id FROM administrative_areas
            WHERE is_active = TRUE
              AND area_type = 'DISTRICT'
              AND id = ANY(CAST(:ids AS uuid[]))
        """), {"ids": area_ids}).scalars().all()

        if len(valid_areas) != len(area_ids):
            flash("One or more selected service districts are invalid.", "error")
            return redirect(url_for("donation_ngo.ngos"))

        try:
            organization_id = db.session.execute(text("""
                INSERT INTO relief_organizations
                    (organization_name, organization_type, description,
                     contact_person, contact_email, contact_phone, website_url,
                     public_contact_allowed, verification_status,
                     created_at, updated_at)
                VALUES
                    (:name, 'NGO', :description, :person, :email, :phone,
                     :website, :permission, 'PENDING', NOW(), NOW())
                RETURNING id
            """), {
                "name": name,
                "description": description or None,
                "person": contact_person or None,
                "email": email or None,
                "phone": phone or None,
                "website": website or None,
                "permission": public_permission
            }).scalar_one()

            for area_id in area_ids:
                db.session.execute(text("""
                    INSERT INTO organization_service_areas
                        (organization_id, area_id)
                    VALUES
                        (CAST(:org_id AS uuid), CAST(:area_id AS uuid))
                """), {
                    "org_id": str(organization_id),
                    "area_id": area_id
                })

            db.session.commit()
            flash("Organization submitted. It will be published after staff verification.", "success")
            return redirect(url_for("donation_ngo.ngos"))

        except Exception:
            db.session.rollback()
            raise

    organizations = db.session.execute(text("""
        SELECT o.*,
            (SELECT string_agg(a.area_name, ', ' ORDER BY a.area_name)
             FROM organization_service_areas osa
             JOIN administrative_areas a ON a.id = osa.area_id
             WHERE osa.organization_id = o.id) AS service_areas
        FROM relief_organizations o
        WHERE o.verification_status = 'VERIFIED'
        ORDER BY o.organization_name
    """)).mappings().all()

    return render_template(
        "ngos.html",
        ngos=organizations,
        areas=get_areas()
    )


@bp.route("/admin/donation-ngo")
@staff_only
def admin_records():
    donations = db.session.execute(text("""
        SELECT d.id, d.donor_name, d.donor_contact, d.donation_date,
               d.notes, ri.item_name, ri.unit_name, di.quantity,
               il.location_name
        FROM donations d
        JOIN donation_items di ON di.donation_id = d.id
        JOIN relief_items ri ON ri.id = di.relief_item_id
        JOIN inventory_locations il ON il.id = di.inventory_location_id
        ORDER BY d.created_at DESC
    """)).mappings().all()

    ngos = db.session.execute(text("""
        SELECT o.*,
            (SELECT string_agg(a.area_name, ', ' ORDER BY a.area_name)
             FROM organization_service_areas osa
             JOIN administrative_areas a ON a.id = osa.area_id
             WHERE osa.organization_id = o.id) AS service_areas
        FROM relief_organizations o
        ORDER BY o.created_at DESC
    """)).mappings().all()

    return render_template(
        "donation_ngo_admin.html",
        donations=donations,
        ngos=ngos
    )


@bp.route("/admin/donation-ngo/ngo/<uuid:ngo_id>/verify", methods=["POST"])
@staff_only
def verify_ngo(ngo_id):
    staff = current_staff()

    db.session.execute(text("""
        UPDATE relief_organizations
        SET verification_status = 'VERIFIED',
            verified_by = CAST(:staff_id AS uuid),
            verified_at = NOW(),
            updated_at = NOW()
        WHERE id = CAST(:id AS uuid)
    """), {"staff_id": str(staff.id), "id": str(ngo_id)})

    db.session.commit()
    flash("Organization verified and published.", "success")
    return redirect(url_for("donation_ngo.admin_records"))


@bp.route("/admin/donation-ngo/ngo/<uuid:ngo_id>/unverify", methods=["POST"])
@staff_only
def unverify_ngo(ngo_id):
    db.session.execute(text("""
        UPDATE relief_organizations
        SET verification_status = 'PENDING',
            verified_by = NULL,
            verified_at = NULL,
            updated_at = NOW()
        WHERE id = CAST(:id AS uuid)
    """), {"id": str(ngo_id)})

    db.session.commit()
    flash("Organization removed from the public directory.", "success")
    return redirect(url_for("donation_ngo.admin_records"))
