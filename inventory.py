"""Relief Resource Inventory (feature 3).

Authorised staff record relief items (food, water, medicine, blankets, tents...),
keep stock per storage location, update stock, and see low-stock warnings based
on a configurable threshold per item.

Maps onto ERD tables that ALREADY exist in the shared Neon database
(relief_items, inventory_locations, inventory_balances, inventory_transactions).
NO migration is needed: do NOT run `flask db migrate` expecting to create them.

Rules from the schema document that this module enforces:
  * a stock balance is never negative;
  * a transaction quantity is always positive (direction is the transaction type);
  * the balance change and its transaction row are saved in ONE database transaction.

Relief Distribution Management (feature 4) should import ReliefItem,
InventoryLocation and `apply_stock_change` from here, so that distributions deduct
stock with exactly the same rules instead of re-implementing them.
"""
import secrets
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import wraps

import click
from flask import (Blueprint, abort, flash, g, redirect, render_template,
                   request, session, url_for)
from sqlalchemy import CheckConstraint, Uuid
from sqlalchemy.exc import IntegrityError

from damage import Area, current_staff
from extensions import db

inventory_bp = Blueprint("inventory", __name__)

# ---- Settings you may want to tweak -------------------------------------
STAFF_ROLE = "admin"
TYPE_IN = "stock_in"      # the live DB's allowed transaction_type values are not
TYPE_OUT = "stock_out"    # in the schema PDF: change them HERE if the DB disagrees.
TYPE_LABELS = {TYPE_IN: "Stock added", TYPE_OUT: "Stock removed"}
MAX_QTY = Decimal("99999999999.999")   # NUMERIC(14,3)
HISTORY_LIMIT = 200

DEFAULT_ITEMS = [  # name, unit, low-stock threshold, description
    ("Food packs", "packs", "100", "Ready-to-eat dry food packs"),
    ("Drinking water", "litres", "500", "Bottled or purified drinking water"),
    ("Medicine kits", "kits", "50", "First-aid and basic medicine kits"),
    ("Blankets", "pieces", "100", "Blankets for shelters"),
    ("Tents", "pieces", "20", "Emergency tents"),
]
SAMPLE_LOCATIONS = [  # name, address, {item: quantity}
    ("[SAMPLE] Central Relief Warehouse", "Sample address, central warehouse",
     {"Food packs": "850", "Drinking water": "2400", "Medicine kits": "35",
      "Blankets": "400", "Tents": "60"}),
    ("[SAMPLE] Coastal Storage Hub", "Sample address, coastal hub",
     {"Food packs": "70", "Drinking water": "180.5", "Medicine kits": "0",
      "Blankets": "150", "Tents": "12"}),
]


# ---- Models ----------------------------------------------------------------
def _now():
    return datetime.now(timezone.utc)


class ReliefItem(db.Model):
    __tablename__ = "relief_items"
    __table_args__ = (CheckConstraint("low_stock_threshold >= 0", name="ck_relief_items_threshold"),)

    id = db.Column(Uuid, primary_key=True, default=uuid.uuid4)
    item_name = db.Column(db.String(150), nullable=False, unique=True)
    unit_name = db.Column(db.String(40), nullable=False)
    low_stock_threshold = db.Column(db.Numeric(14, 3), nullable=False, default=0)
    description = db.Column(db.Text)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now)


class InventoryLocation(db.Model):
    __tablename__ = "inventory_locations"

    id = db.Column(Uuid, primary_key=True, default=uuid.uuid4)
    location_name = db.Column(db.String(200), nullable=False)
    address_text = db.Column(db.Text)
    area_id = db.Column(Uuid, db.ForeignKey("administrative_areas.id"))
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now)

    area = db.relationship(Area)


class InventoryBalance(db.Model):
    __tablename__ = "inventory_balances"
    __table_args__ = (CheckConstraint("quantity >= 0", name="ck_inventory_balances_qty"),)

    inventory_location_id = db.Column(Uuid, db.ForeignKey("inventory_locations.id"), primary_key=True)
    relief_item_id = db.Column(Uuid, db.ForeignKey("relief_items.id"), primary_key=True)
    quantity = db.Column(db.Numeric(14, 3), nullable=False, default=0)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now)

    location = db.relationship(InventoryLocation)
    item = db.relationship(ReliefItem)


class InventoryTransaction(db.Model):
    __tablename__ = "inventory_transactions"
    __table_args__ = (CheckConstraint("quantity > 0", name="ck_inventory_transactions_qty"),)

    id = db.Column(Uuid, primary_key=True, default=uuid.uuid4)
    inventory_location_id = db.Column(Uuid, db.ForeignKey("inventory_locations.id"), nullable=False)
    relief_item_id = db.Column(Uuid, db.ForeignKey("relief_items.id"), nullable=False)
    transaction_type = db.Column(db.String(20), nullable=False)
    quantity = db.Column(db.Numeric(14, 3), nullable=False)
    reference_text = db.Column(db.String(100))
    notes = db.Column(db.Text)
    performed_by = db.Column(Uuid, db.ForeignKey("staff_users.id"), nullable=False)
    occurred_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now)

    location = db.relationship(InventoryLocation)
    item = db.relationship(ReliefItem)


# ---- Helpers ------------------------------------------------------------------
class StockError(ValueError):
    """A stock change that must be refused (message is safe to show to staff)."""


def _aware(ts):
    if ts is not None and ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc)
    return ts


@inventory_bp.app_template_filter("inv_dt")
def inv_dt(ts):
    ts = _aware(ts)
    return ts.strftime("%d %b %Y, %I:%M %p UTC") if ts else "Never"


@inventory_bp.app_template_filter("inv_qty")
def inv_qty(value):
    """12.500 -> 12.5, 100.000 -> 100 (and thousands separators)."""
    if value is None:
        return "-"
    text = f"{Decimal(value):,.3f}".rstrip("0").rstrip(".")
    return text or "0"


def stock_status(quantity, threshold):
    """'out' (nothing left), 'low' (at or below the threshold) or 'ok'."""
    quantity, threshold = Decimal(quantity), Decimal(threshold or 0)
    if quantity <= 0:
        return "out"
    if threshold > 0 and quantity <= threshold:
        return "low"
    return "ok"


STATUS_LABELS = {"ok": "In stock", "low": "Low stock", "out": "Out of stock"}


def parse_quantity(raw, field="Quantity", allow_zero=False):
    """Decimal with at most 3 decimal places, > 0 (or >= 0), inside NUMERIC(14,3)."""
    try:
        value = Decimal((raw or "").strip())
    except (InvalidOperation, AttributeError):
        raise StockError(f"{field} must be a number.")
    if not value.is_finite():
        raise StockError(f"{field} must be a number.")
    if value < 0 or (value == 0 and not allow_zero):
        raise StockError(f"{field} must be greater than zero." if not allow_zero
                         else f"{field} cannot be negative.")
    if value.as_tuple().exponent < -3:
        raise StockError(f"{field} can have at most 3 decimal places.")
    if value > MAX_QTY:
        raise StockError(f"{field} is too large.")
    return value


def apply_stock_change(location_id, item_id, signed_quantity, transaction_type,
                       performed_by=None, reference_text=None, notes=None):
    """Change one balance and record the transaction. Does NOT commit.

    The caller commits (or rolls back), so feature 4 can put a whole distribution
    plus all its stock deductions into a single database transaction.
    Raises StockError if the result would be negative or too large.
    """
    signed_quantity = Decimal(signed_quantity)
    if signed_quantity == 0:
        raise StockError("Quantity must be greater than zero.")
    balance = (InventoryBalance.query
               .filter_by(inventory_location_id=location_id, relief_item_id=item_id)
               .with_for_update().first())          # row lock: no lost updates
    current = Decimal(balance.quantity) if balance else Decimal(0)
    new_total = current + signed_quantity
    if new_total < 0:
        raise StockError(f"Not enough stock: only {inv_qty(current)} available here.")
    if new_total > MAX_QTY:
        raise StockError("The resulting stock level is too large.")
    now = _now()
    if balance is None:
        db.session.add(InventoryBalance(inventory_location_id=location_id, relief_item_id=item_id,
                                        quantity=new_total, updated_at=now))
    else:
        balance.quantity = new_total
        balance.updated_at = now
    db.session.add(InventoryTransaction(
        inventory_location_id=location_id, relief_item_id=item_id,
        transaction_type=transaction_type, quantity=abs(signed_quantity),
        reference_text=reference_text or None, notes=notes or None,
        performed_by=performed_by, occurred_at=now))
    return new_total


def _parse_uuid(value):
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


def _csrf_token():
    if "inventory_csrf" not in session:
        session["inventory_csrf"] = secrets.token_urlsafe(24)
    return session["inventory_csrf"]


inventory_bp.add_app_template_global(_csrf_token, "inventory_csrf_token")


def staff_required(view):
    """Staff-only pages (the app's existing 'admin' login role) with CSRF on POST."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            flash("Sign in as staff to manage relief inventory.", "error")
            return redirect(url_for("login"))
        staff = current_staff() if session.get("user_role") == STAFF_ROLE else None
        if staff is None:
            flash("Only authorised staff can manage relief inventory.", "error")
            return redirect(url_for("dashboard"))
        if request.method == "POST":
            sent = request.form.get("csrf_token", "")
            if not sent or not secrets.compare_digest(sent, session.get("inventory_csrf", "")):
                abort(400, "Invalid or missing form token. Reload the page and try again.")
        g.staff = staff
        return view(*args, **kwargs)
    return wrapped


def _active_items():
    return ReliefItem.query.filter_by(is_active=True).order_by(ReliefItem.item_name).all()


def _active_locations():
    return InventoryLocation.query.filter_by(is_active=True).order_by(InventoryLocation.location_name).all()


def _areas():
    return Area.query.filter_by(is_active=True).order_by(Area.area_name).all()


# ---- Stock dashboard ---------------------------------------------------------
@inventory_bp.route("/staff/inventory")
@staff_required
def stock_list():
    location_id = _parse_uuid(request.args.get("location"))
    item_id = _parse_uuid(request.args.get("item"))
    status = request.args.get("status", "")
    if status not in STATUS_LABELS and status != "attention":
        status = ""
    query = (InventoryBalance.query.join(ReliefItem).join(InventoryLocation)
             .filter(ReliefItem.is_active.is_(True), InventoryLocation.is_active.is_(True))
             .order_by(InventoryLocation.location_name, ReliefItem.item_name))
    if location_id:
        query = query.filter(InventoryBalance.inventory_location_id == location_id)
    if item_id:
        query = query.filter(InventoryBalance.relief_item_id == item_id)
    rows = []
    counts = {"ok": 0, "low": 0, "out": 0}
    for b in query.all():
        state = stock_status(b.quantity, b.item.low_stock_threshold)
        counts[state] += 1
        if status == "attention" and state == "ok":
            continue
        if status in STATUS_LABELS and state != status:
            continue
        rows.append({"b": b, "status": state})
    return render_template("inventory/stock.html", rows=rows, counts=counts, status=status,
                           items=_active_items(), locations=_active_locations(),
                           sel_item=str(item_id or ""), sel_location=str(location_id or ""),
                           labels=STATUS_LABELS)


# ---- Stock update --------------------------------------------------------------
@inventory_bp.route("/staff/inventory/stock", methods=["GET", "POST"])
@staff_required
def stock_update():
    items, locations = _active_items(), _active_locations()
    form = request.form if request.method == "POST" else request.args
    if request.method == "POST":
        item = db.session.get(ReliefItem, _parse_uuid(form.get("item_id")) or uuid.UUID(int=0))
        loc = db.session.get(InventoryLocation, _parse_uuid(form.get("location_id")) or uuid.UUID(int=0))
        action = form.get("action")
        error = None
        try:
            if not item or not item.is_active:
                raise StockError("Choose a relief item.")
            if not loc or not loc.is_active:
                raise StockError("Choose a storage location.")
            if action not in ("add", "remove"):
                raise StockError("Choose whether you are adding or removing stock.")
            qty = parse_quantity(form.get("quantity"))
            reference = (form.get("reference_text") or "").strip()[:100]
            notes = (form.get("notes") or "").strip()[:1000]
            if action == "add":
                new_total = apply_stock_change(loc.id, item.id, qty, TYPE_IN, g.staff.id, reference, notes)
            else:
                new_total = apply_stock_change(loc.id, item.id, -qty, TYPE_OUT, g.staff.id, reference, notes)
            db.session.commit()
        except StockError as exc:
            db.session.rollback()
            error = str(exc)
        except IntegrityError:          # e.g. two people created the same balance at once
            db.session.rollback()
            error = "Someone else changed this stock at the same moment. Please try again."
        if error:
            flash(error, "error")
        else:
            state = stock_status(new_total, item.low_stock_threshold)
            warn = "" if state == "ok" else f" Warning: {STATUS_LABELS[state].lower()}."
            flash(f"Saved. {item.item_name} at {loc.location_name}: {inv_qty(new_total)} {item.unit_name}.{warn}",
                  "success" if state == "ok" else "error")
            return redirect(url_for("inventory.stock_list"))
    return render_template("inventory/stock_update.html", items=items, locations=locations, form=form)


# ---- History ------------------------------------------------------------------------
@inventory_bp.route("/staff/inventory/history")
@staff_required
def history():
    location_id = _parse_uuid(request.args.get("location"))
    item_id = _parse_uuid(request.args.get("item"))
    query = InventoryTransaction.query.order_by(InventoryTransaction.occurred_at.desc())
    if location_id:
        query = query.filter(InventoryTransaction.inventory_location_id == location_id)
    if item_id:
        query = query.filter(InventoryTransaction.relief_item_id == item_id)
    return render_template("inventory/history.html", rows=query.limit(HISTORY_LIMIT).all(),
                           items=ReliefItem.query.order_by(ReliefItem.item_name).all(),
                           locations=InventoryLocation.query.order_by(InventoryLocation.location_name).all(),
                           sel_item=str(item_id or ""), sel_location=str(location_id or ""),
                           limit=HISTORY_LIMIT, labels=TYPE_LABELS)


# ---- Relief items (catalogue) -----------------------------------------------------------
@inventory_bp.route("/staff/inventory/items")
@staff_required
def item_list():
    return render_template("inventory/items.html",
                           items=ReliefItem.query.order_by(ReliefItem.item_name).all())


@inventory_bp.route("/staff/inventory/items/new", methods=["GET", "POST"])
@inventory_bp.route("/staff/inventory/items/<item_id>/edit", methods=["GET", "POST"])
@staff_required
def item_form(item_id=None):
    item = None
    if item_id:
        item = db.session.get(ReliefItem, _parse_uuid(item_id) or uuid.UUID(int=0)) or abort(404)
    errors = []
    if request.method == "POST":
        f = request.form
        name = (f.get("item_name") or "").strip()
        unit = (f.get("unit_name") or "").strip()
        description = (f.get("description") or "").strip()
        if not name or len(name) > 150:
            errors.append("Item name is required (150 characters at most).")
        if not unit or len(unit) > 40:
            errors.append("Unit is required, for example packs, litres or pieces (40 characters at most).")
        try:
            threshold = parse_quantity(f.get("low_stock_threshold") or "0", "Low-stock threshold", allow_zero=True)
        except StockError as exc:
            errors.append(str(exc))
        if name:
            clash = ReliefItem.query.filter(db.func.lower(ReliefItem.item_name) == name.lower())
            if item:
                clash = clash.filter(ReliefItem.id != item.id)
            if clash.first():
                errors.append("A relief item with this name already exists.")
        if not errors:
            if item is None:
                item = ReliefItem()
                db.session.add(item)
            item.item_name, item.unit_name, item.low_stock_threshold = name, unit, threshold
            item.description = description or None
            item.is_active = bool(f.get("is_active")) if item_id else True
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                errors.append("Could not save: that item name is already in use.")
            else:
                flash(f"Saved relief item: {name}.", "success")
                return redirect(url_for("inventory.item_list"))
        for e in errors:
            flash(e, "error")
    return render_template("inventory/item_form.html", item=item,
                           form=request.form if request.method == "POST" else None)


# ---- Storage locations ------------------------------------------------------------------------
@inventory_bp.route("/staff/inventory/locations")
@staff_required
def location_list():
    return render_template("inventory/locations.html",
                           locations=InventoryLocation.query.order_by(InventoryLocation.location_name).all())


@inventory_bp.route("/staff/inventory/locations/new", methods=["GET", "POST"])
@inventory_bp.route("/staff/inventory/locations/<location_id>/edit", methods=["GET", "POST"])
@staff_required
def location_form(location_id=None):
    loc = None
    if location_id:
        loc = db.session.get(InventoryLocation, _parse_uuid(location_id) or uuid.UUID(int=0)) or abort(404)
    errors = []
    if request.method == "POST":
        f = request.form
        name = (f.get("location_name") or "").strip()
        address = (f.get("address_text") or "").strip()
        area_id = _parse_uuid(f.get("area_id"))
        if not name or len(name) > 200:
            errors.append("Location name is required (200 characters at most).")
        if not address:
            errors.append("Address is required.")
        if area_id is None or not db.session.get(Area, area_id):
            errors.append("Choose a district / area.")
        if not errors:
            if loc is None:
                loc = InventoryLocation()
                db.session.add(loc)
            loc.location_name, loc.address_text, loc.area_id = name, address, area_id
            loc.is_active = bool(f.get("is_active")) if location_id else True
            db.session.commit()
            flash(f"Saved storage location: {name}.", "success")
            return redirect(url_for("inventory.location_list"))
        for e in errors:
            flash(e, "error")
    return render_template("inventory/location_form.html", loc=loc, areas=_areas(),
                           form=request.form if request.method == "POST" else None)


def _seed_staff():
    """A staff_users row to credit sample stock to (mirrors the admin login if needed)."""
    from damage import Staff
    staff = Staff.query.filter_by(is_active=True).order_by(Staff.created_at).first()
    if staff:
        return staff
    admin = db.session.execute(db.text(
        "SELECT name, email, password_hash FROM users WHERE role = 'admin' ORDER BY id LIMIT 1")).first()
    if not admin:
        return None
    staff = Staff(full_name=admin.name, email=admin.email, password_hash=admin.password_hash)
    db.session.add(staff)
    db.session.flush()
    return staff


# ---- CLI: flask --app app inventory seed ---------------------------------------------------------
@inventory_bp.cli.command("seed")
@click.option("--sample-data", is_flag=True, help="Also add clearly-labelled [SAMPLE] locations and stock for demos.")
@click.option("--remove-sample", is_flag=True, help="Delete the [SAMPLE] locations, their stock and history.")
def seed(sample_data, remove_sample):
    """Add the 5 standard relief items (safe to re-run). Optional demo data."""
    if remove_sample:
        locations = InventoryLocation.query.filter(InventoryLocation.location_name.like("[SAMPLE]%")).all()
        try:
            for loc in locations:
                InventoryTransaction.query.filter_by(inventory_location_id=loc.id).delete()
                InventoryBalance.query.filter_by(inventory_location_id=loc.id).delete()
                db.session.delete(loc)
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            click.echo("Cannot remove them yet: some distributions use these locations. "
                       "Run first: flask --app app distribution seed --remove-sample")
            return
        click.echo(f"Removed {len(locations)} sample location(s) with their stock and history.")
        return

    added = 0
    for name, unit, threshold, description in DEFAULT_ITEMS:
        if not ReliefItem.query.filter(db.func.lower(ReliefItem.item_name) == name.lower()).first():
            db.session.add(ReliefItem(item_name=name, unit_name=unit, description=description,
                                      low_stock_threshold=Decimal(threshold), is_active=True))
            added += 1
    db.session.commit()
    click.echo(f"Relief items added: {added} (others already existed).")
    if not sample_data:
        return

    click.echo("WARNING: the database may be shared with your whole team.")
    if not click.confirm("Add [SAMPLE] storage locations with demo stock to it?"):
        return
    area = Area.query.filter_by(is_active=True).order_by(Area.area_name).first()
    if area is None:
        click.echo("No active administrative area exists yet, so sample locations cannot be added. "
                   "Run 'flask --app app shelters seed --sample-data' first or ask the team to add areas.")
        return
    staff = _seed_staff()
    if staff is None:
        click.echo("No staff record found (stock history must name who did it). "
                   "Sign in to the app once as the admin, then run this command again.")
        return
    created = 0
    for name, address, stock in SAMPLE_LOCATIONS:
        if InventoryLocation.query.filter_by(location_name=name).first():
            continue
        loc = InventoryLocation(location_name=name, address_text=address, area_id=area.id, is_active=True)
        db.session.add(loc)
        db.session.flush()
        for item_name, qty in stock.items():
            item = ReliefItem.query.filter(db.func.lower(ReliefItem.item_name) == item_name.lower()).first()
            if item is None:
                continue
            if Decimal(qty) == 0:       # a balance of 0 shows the "Out of stock" state
                db.session.add(InventoryBalance(inventory_location_id=loc.id, relief_item_id=item.id,
                                                quantity=Decimal(0), updated_at=_now()))
                continue
            apply_stock_change(loc.id, item.id, Decimal(qty), TYPE_IN,
                               staff.id, "SAMPLE-OPENING", "Sample data")
            db.session.flush()
        created += 1
    db.session.commit()
    click.echo(f"Sample locations added: {created}. Remove later with: "
               "flask --app app inventory seed --remove-sample")
