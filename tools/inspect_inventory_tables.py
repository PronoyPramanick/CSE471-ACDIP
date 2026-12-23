"""Read-only report on the inventory and distribution tables in the real database.

Run from the repo root (with your venv active and .env in place):

    python tools/inspect_inventory_tables.py

It only runs SELECT queries on catalog views. It prints column rules (NOT NULL,
defaults), CHECK constraints, row counts and the transaction_type values already
in use, so inventory.py can be matched to what the live database really enforces.
It never prints the connection string or any password.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app, db  # noqa: E402

TABLES = ["relief_items", "inventory_locations", "inventory_balances", "inventory_transactions",
          "relief_organizations", "relief_distributions", "relief_distribution_items"]

with app.app_context():
    for table in TABLES:
        print(f"\n=== {table} ===")
        cols = db.session.execute(db.text(
            "SELECT column_name, data_type, is_nullable, column_default "
            "FROM information_schema.columns WHERE table_schema='public' AND table_name=:t "
            "ORDER BY ordinal_position"), {"t": table}).all()
        if not cols:
            print("  (table not found)")
            continue
        for name, kind, nullable, default in cols:
            print(f"  {name:24} {kind:28} {'NULL ok' if nullable == 'YES' else 'NOT NULL'}"
                  + (f"   default: {default}" if default else ""))
        print("  -- constraints")
        for name, ctype, definition in db.session.execute(db.text(
                "SELECT conname, contype, pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = CAST(:t AS regclass) ORDER BY contype, conname"), {"t": "public." + table}):
            print(f"  [{ctype}] {name}: {definition}")
        count = db.session.execute(db.text(f'SELECT count(*) FROM "{table}"')).scalar()
        print(f"  -- rows: {count}")

    print("\n=== transaction_type values already used ===")
    for value, n in db.session.execute(db.text(
            "SELECT transaction_type, count(*) FROM inventory_transactions GROUP BY 1 ORDER BY 2 DESC")):
        print(f"  {value}: {n}")
