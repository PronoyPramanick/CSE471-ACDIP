"""Relief Distribution Management (feature 4).

Staff record a relief distribution event: the area served, the date, the
responsible organisation / team and one or more lines (item, storage location,
quantity). Saving a distribution deducts the stock from inventory.

Maps onto ERD tables that ALREADY exist in the shared Neon database
(relief_distributions, relief_distribution_items). NO migration is needed:
do NOT run `flask db migrate` expecting to create them.

Key rule (schema document): stock deductions and distribution recording run in
ONE database transaction, and stock can never go negative. Both come from
`inventory.apply_stock_change`, so this feature uses exactly the same rules as
Relief Resource Inventory instead of re-implementing them.
"""
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import click
from flask import (Blueprint, abort, flash, g, redirect, render_template,
                   request, url_for)
from sqlalchemy import CheckConstraint, Uuid, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from damage import Area, Staff
from extensions import db
from inventory import (TYPE_OUT, InventoryBalance, InventoryLocation, ReliefItem,
                       StockError, _parse_uuid, _seed_staff, apply_stock_change,
                       parse_quantity, staff_required)

distribution_bp = Blueprint("distribution", __name__)

LINE_COUNT = 5          # item lines on the "record distribution" form
HISTORY_LIMIT = 200

SAMPLE_PREFIX = "SAMPLE-DST-"
SAMPLE_DISTRIBUTIONS = [  # code, days ago, team, notes, [(location, item, qty)]
    ("SAMPLE-DST-001", 3, "[SAMPLE] Flood response team A", "Sample data",
     [("[SAMPLE] Central Relief Warehouse", "Food packs", "120"),
      ("[SAMPLE] Central Relief Warehouse", "Drinking water", "300")]),
    ("SAMPLE-DST-002", 1, "[SAMPLE] Coastal volunteers", "Sample data",
     [("[SAMPLE] Coastal Storage Hub", "Blankets", "30")]),
]


# ---- Models ----------------------------------------------------------------
def _now():
    return datetime.now(timezone.utc)


class ReliefOrganization(db.Model):
    """Read-only view of the organisation directory (owned by another module).

    Only the two columns we need are mapped; we never insert or update here.
    extend_existing lets the owning module declare the full table later.
    """
    __tablename__ = "relief_organizations"
    __table_args__ = {"extend_existing": True}

    id = db.Column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_name = db.Column(db.String(200), nullable=False)


class ReliefDistribution(db.Model):
    __tablename__ = "relief_distributions"

    id = db.Column(Uuid, primary_key=True, default=uuid.uuid4)
    distribution_code = db.Column(db.String(30), nullable=False, unique=True)
    area_id = db.Column(Uuid, db.ForeignKey("administrative_areas.id"), nullable=False)
    distribution_date = db.Column(db.DateTime(timezone=True), nullable=False)
    responsible_organization_id = db.Column(Uuid, db.ForeignKey("relief_organizations.id"))
    responsible_team = db.Column(db.String(200), nullable=False)
    notes = db.Column(db.Text)
    recorded_by = db.Column(Uuid, db.ForeignKey("staff_users.id"), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now)

    area = db.relationship(Area)
    organization = db.relationship(ReliefOrganization)
    recorder = db.relationship(Staff)
    lines = db.relationship("ReliefDistributionItem", back_populates="distribution",
                            cascade="all, delete-orphan")


class ReliefDistributionItem(db.Model):
    __tablename__ = "relief_distribution_items"
    __table_args__ = (CheckConstraint("quantity > 0", name="ck_relief_distribution_items_qty"),)

    id = db.Column(Uuid, primary_key=True, default=uuid.uuid4)
    distribution_id = db.Column(Uuid, db.ForeignKey("relief_distributions.id"), nullable=False)
    relief_item_id = db.Column(Uuid, db.ForeignKey("relief_items.id"), nullable=False)
    inventory_location_id = db.Column(Uuid, db.ForeignKey("inventory_locations.id"), nullable=False)
    quantity = db.Column(db.Numeric(14, 3), nullable=False)

    distribution = db.relationship(ReliefDistribution, back_populates="lines")
    item = db.relationship(ReliefItem)
    location = db.relationship(InventoryLocation)


# ---- Helpers ------------------------------------------------------------------
@distribution_bp.app_template_filter("dist_date")
def dist_date(ts):
    if ts is None:
        return "-"
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.strftime("%d %b %Y")


def _parse_date(raw):
    """'2026-12-20' -> midnight UTC, or None if it is not a valid date."""
    try:
        parsed = datetime.strptime((raw or "").strip(), "%Y-%m-%d")
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc)


def _today():
    return _now().date()


def new_code(when):
    """Short readable id such as DST-20261220-A3F09C (30 characters at most)."""
    return f"DST-{when:%Y%m%d}-{secrets.token_hex(3).upper()}"


def _areas():
    return Area.query.filter_by(is_active=True).order_by(Area.area_name).all()


def _organizations():
    return ReliefOrganization.query.order_by(ReliefOrganization.organization_name).all()


def create_distribution(*, area, when, team, organization_id, notes, wanted, staff_id, code=None):
    """Save one distribution and deduct its stock. Does NOT commit.

    wanted: {(location, item): Decimal quantity}, already validated and merged.
    Raises StockError (message names the item and location) if any line would
    take stock below zero. The caller rolls back, so nothing is half-saved.
    """
    dist = ReliefDistribution(
        distribution_code=code or new_code(when), area_id=area.id, distribution_date=when,
        responsible_organization_id=organization_id, responsible_team=team,
        notes=notes or None, recorded_by=staff_id)
    db.session.add(dist)
    db.session.flush()
    # Always lock stock rows in the same order, so two staff recording at once cannot deadlock.
    for (loc, item), qty in sorted(wanted.items(), key=lambda kv: (str(kv[0][0].id), str(kv[0][1].id))):
        try:
            apply_stock_change(loc.id, item.id, -qty, TYPE_OUT, staff_id,
                               dist.distribution_code, f"Distributed to {area.area_name}")
        except StockError as exc:
            raise StockError(f"{item.item_name} at {loc.location_name}: {exc}")
        db.session.add(ReliefDistributionItem(distribution_id=dist.id, relief_item_id=item.id,
                                              inventory_location_id=loc.id, quantity=qty))
    return dist


# ---- Record a distribution -------------------------------------------------------------
@distribution_bp.route("/staff/distributions/new", methods=["GET", "POST"])
@staff_required
def new():
    items = ReliefItem.query.filter_by(is_active=True).order_by(ReliefItem.item_name).all()
    locations = (InventoryLocation.query.filter_by(is_active=True)
                 .order_by(InventoryLocation.location_name).all())
    stock = {(b.inventory_location_id, b.relief_item_id): b.quantity
             for b in InventoryBalance.query.all()}
    form = request.form if request.method == "POST" else {}
    errors = []
    if request.method == "POST":
        area = db.session.get(Area, _parse_uuid(form.get("area_id")) or uuid.UUID(int=0))
        if area is None or not area.is_active:
            errors.append("Choose the area served.")
        when = _parse_date(form.get("distribution_date"))
        if when is None:
            errors.append("Enter the distribution date.")
        elif when.date() > _today() + timedelta(days=1):
            errors.append("The distribution date cannot be in the future.")
        team = (form.get("responsible_team") or "").strip()
        if not team or len(team) > 200:
            errors.append("Responsible team is required (200 characters at most).")
        org_id = None
        if form.get("organization_id"):
            org = db.session.get(ReliefOrganization, _parse_uuid(form.get("organization_id")) or uuid.UUID(int=0))
            if org is None:
                errors.append("Choose a valid responsible organisation, or leave it empty.")
            else:
                org_id = org.id
        notes = (form.get("notes") or "").strip()[:1000]

        wanted = {}
        for i in range(LINE_COUNT):
            raw_item, raw_loc, raw_qty = (form.get(f"{k}_{i}", "").strip() for k in ("item", "location", "quantity"))
            if not (raw_item or raw_loc or raw_qty):
                continue                                # empty line
            item = db.session.get(ReliefItem, _parse_uuid(raw_item) or uuid.UUID(int=0))
            loc = db.session.get(InventoryLocation, _parse_uuid(raw_loc) or uuid.UUID(int=0))
            if not item or not item.is_active or not loc or not loc.is_active:
                errors.append(f"Line {i + 1}: choose an item and a storage location.")
                continue
            try:
                qty = parse_quantity(raw_qty, f"Line {i + 1} quantity")
            except StockError as exc:
                errors.append(str(exc))
                continue
            wanted[(loc, item)] = wanted.get((loc, item), Decimal(0)) + qty   # same pair twice = added up
        if not wanted and not errors:
            errors.append("Add at least one item line.")

        if not errors:
            try:
                dist = create_distribution(area=area, when=when, team=team, organization_id=org_id,
                                           notes=notes, wanted=wanted, staff_id=g.staff.id)
                db.session.commit()                      # ONE commit: distribution + lines + stock
            except StockError as exc:
                db.session.rollback()
                errors.append(str(exc))
            except IntegrityError:
                db.session.rollback()
                errors.append("Could not save the distribution (it may clash with another one just "
                              "recorded). Please try again.")
            else:
                flash(f"Distribution {dist.distribution_code} recorded and stock updated.", "success")
                return redirect(url_for("distribution.detail", distribution_id=dist.id))
        for e in errors:
            flash(e, "error")
    return render_template("distribution/new.html", areas=_areas(), orgs=_organizations(),
                           items=items, locations=locations, stock=stock, form=form,
                           lines=range(LINE_COUNT), today=_today().isoformat())


# ---- History ---------------------------------------------------------------------------------
@distribution_bp.route("/staff/distributions")
@staff_required
def history():
    area_id = _parse_uuid(request.args.get("area"))
    item_id = _parse_uuid(request.args.get("item"))
    start = _parse_date(request.args.get("from"))
    end = _parse_date(request.args.get("to"))
    query = (ReliefDistribution.query
             .options(joinedload(ReliefDistribution.area), joinedload(ReliefDistribution.organization))
             .order_by(ReliefDistribution.distribution_date.desc(), ReliefDistribution.created_at.desc()))
    if area_id:
        query = query.filter(ReliefDistribution.area_id == area_id)
    if item_id:
        query = query.filter(ReliefDistribution.lines.any(ReliefDistributionItem.relief_item_id == item_id))
    if start:
        query = query.filter(ReliefDistribution.distribution_date >= start)
    if end:
        query = query.filter(ReliefDistribution.distribution_date < end + timedelta(days=1))
    return render_template("distribution/history.html", rows=query.limit(HISTORY_LIMIT).all(),
                           areas=Area.query.order_by(Area.area_name).all(),
                           items=ReliefItem.query.order_by(ReliefItem.item_name).all(),
                           sel_area=str(area_id or ""), sel_item=str(item_id or ""),
                           date_from=request.args.get("from", "") if start else "",
                           date_to=request.args.get("to", "") if end else "", limit=HISTORY_LIMIT)


@distribution_bp.route("/staff/distributions/<distribution_id>")
@staff_required
def detail(distribution_id):
    dist = db.session.get(ReliefDistribution, _parse_uuid(distribution_id) or uuid.UUID(int=0)) or abort(404)
    return render_template("distribution/detail.html", d=dist)


# ---- Compare inventory with distributions -----------------------------------------------------
@distribution_bp.route("/staff/distributions/compare")
@staff_required
def compare():
    area_id = _parse_uuid(request.args.get("area"))
    start = _parse_date(request.args.get("from"))
    end = _parse_date(request.args.get("to"))

    def period(query):
        if area_id:
            query = query.filter(ReliefDistribution.area_id == area_id)
        if start:
            query = query.filter(ReliefDistribution.distribution_date >= start)
        if end:
            query = query.filter(ReliefDistribution.distribution_date < end + timedelta(days=1))
        return query

    on_hand = dict(db.session.query(InventoryBalance.relief_item_id, func.sum(InventoryBalance.quantity))
                   .group_by(InventoryBalance.relief_item_id).all())
    base = (db.session.query(ReliefDistributionItem.relief_item_id, func.sum(ReliefDistributionItem.quantity))
            .join(ReliefDistribution))
    distributed = dict(period(base).group_by(ReliefDistributionItem.relief_item_id).all())
    all_time = dict(db.session.query(ReliefDistributionItem.relief_item_id,
                                     func.sum(ReliefDistributionItem.quantity))
                    .group_by(ReliefDistributionItem.relief_item_id).all())
    rows = []
    for item in ReliefItem.query.order_by(ReliefItem.item_name).all():
        have = Decimal(on_hand.get(item.id) or 0)
        given = Decimal(distributed.get(item.id) or 0)
        total_given = Decimal(all_time.get(item.id) or 0)
        if not item.is_active and not (have or given or total_given):
            continue
        share = (given / (given + have) * 100) if (given + have) > 0 else None
        rows.append({"item": item, "on_hand": have, "given": given, "all_time": total_given, "share": share})

    by_area = (period(db.session.query(Area.area_name, ReliefItem.item_name, ReliefItem.unit_name,
                                       func.sum(ReliefDistributionItem.quantity))
                      .select_from(ReliefDistributionItem)
                      .join(ReliefDistribution, ReliefDistributionItem.distribution_id == ReliefDistribution.id)
                      .join(Area, ReliefDistribution.area_id == Area.id)
                      .join(ReliefItem, ReliefDistributionItem.relief_item_id == ReliefItem.id))
               .group_by(Area.area_name, ReliefItem.item_name, ReliefItem.unit_name)
               .order_by(Area.area_name, ReliefItem.item_name).all())
    return render_template("distribution/compare.html", rows=rows, by_area=by_area,
                           areas=Area.query.order_by(Area.area_name).all(), sel_area=str(area_id or ""),
                           date_from=request.args.get("from", "") if start else "",
                           date_to=request.args.get("to", "") if end else "")


# ---- CLI: flask --app app distribution seed ----------------------------------------------------
@distribution_bp.cli.command("seed")
@click.option("--sample-data", is_flag=True, help="Add clearly-labelled [SAMPLE] distributions (deducts sample stock).")
@click.option("--remove-sample", is_flag=True, help="Delete the [SAMPLE] distributions (stock is NOT given back).")
def seed(sample_data, remove_sample):
    """Demo data for distributions. Needs the inventory sample data first."""
    if remove_sample:
        victims = ReliefDistribution.query.filter(
            ReliefDistribution.distribution_code.like(SAMPLE_PREFIX + "%")).all()
        for d in victims:
            db.session.delete(d)          # its lines go with it (cascade)
        db.session.commit()
        click.echo(f"Removed {len(victims)} sample distribution(s). "
                   "Now you can also run: flask --app app inventory seed --remove-sample")
        return
    if not sample_data:
        click.echo("Nothing to do. Use --sample-data or --remove-sample.")
        return
    click.echo("WARNING: the database may be shared with your whole team.")
    if not click.confirm("Add [SAMPLE] distributions (this deducts stock from the [SAMPLE] locations)?"):
        return
    staff = _seed_staff()
    if staff is None:
        click.echo("No staff record found. Sign in to the app once as the admin, then run this again.")
        return
    created = 0
    for code, days_ago, team, notes, lines in SAMPLE_DISTRIBUTIONS:
        if ReliefDistribution.query.filter_by(distribution_code=code).first():
            continue
        wanted, area = {}, None
        for loc_name, item_name, qty in lines:
            loc = InventoryLocation.query.filter_by(location_name=loc_name).first()
            item = ReliefItem.query.filter(func.lower(ReliefItem.item_name) == item_name.lower()).first()
            if not loc or not item:
                click.echo("Sample inventory not found. Run: flask --app app inventory seed --sample-data")
                return
            area = area or db.session.get(Area, loc.area_id)
            wanted[(loc, item)] = Decimal(qty)
        when = datetime.combine(_today() - timedelta(days=days_ago), datetime.min.time(), tzinfo=timezone.utc)
        try:
            create_distribution(area=area, when=when, team=team, organization_id=None,
                                       notes=notes, wanted=wanted, staff_id=staff.id, code=code)
        except StockError as exc:
            db.session.rollback()
            click.echo(f"Skipped {code}: {exc}")
            continue
        created += 1
        db.session.flush()
    db.session.commit()
    click.echo(f"Sample distributions added: {created}. Remove later with: "
               "flask --app app distribution seed --remove-sample")
