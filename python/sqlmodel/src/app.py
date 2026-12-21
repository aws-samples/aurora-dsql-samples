# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Grocery inventory demo for SQLModel on Amazon Aurora DSQL.

    export CLUSTER_ENDPOINT=<cluster-id>.dsql.<region>.on.aws
    export CLUSTER_USER=admin          # or your least-privilege role, e.g. grocery_app
    python -m src.app

The demo clears the sample tables first. It refuses to run if they already hold rows, unless
GROCERY_ALLOW_RESET=1. Use CLUSTER_SCHEMA to keep the demo in its own schema, and
python -m src.test_connection to look at the cluster first (it changes nothing).
"""

import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal

from pydantic import ValidationError
from sqlmodel import Session, SQLModel, select

from src import services
from src.cleanup import delete_all_rows
from src.db import (
    ADMIN_USER, create_dsql_engine, create_tables, ensure_schema, get_required_env, inspect_target,
    resolve_schema, transaction_engine,
)
from src.models import Customer, CustomerCreate, Product, ProductCreate, ProductUpdate, Supplier, SupplierCreate
from src.retry import RetryStats, run_in_transaction


def heading(text: str) -> None:
    print(f"\n- {text}")


def seed(txn_engine):
    def work(session: Session):
        farms = services.create_supplier(
            session, SupplierCreate(name="Fresh Farms Co.", contact_email="orders@freshfarms.example.com", contact_phone="555-0401")
        )
        dairy = services.create_supplier(
            session, SupplierCreate(name="Pacific Dairy Group", contact_email="supply@pacificdairy.example.com", contact_phone="555-0402")
        )
        today = date.today()
        items = [
            ("Organic Bananas", "produce", "PRD-BAN-001", "2.49", "1.20", 150, 30, today + timedelta(days=5), farms),
            ("Whole Milk 1 Gallon", "dairy", "DRY-MLK-001", "4.99", "2.80", 80, 20, today + timedelta(days=10), dairy),
            ("Free-Range Eggs", "dairy", "DRY-EGG-001", "6.99", "3.50", 8, 20, today + timedelta(days=14), farms),
            ("Sparkling Water 12-Pack", "beverages", "BEV-SPK-001", "7.99", "4.00", 100, 25, None, farms),
            ("Day-Old Bread", "bakery", "BKR-OLD-001", "2.99", "1.00", 12, 5, today - timedelta(days=2), dairy),
        ]
        for name, category, sku, price, cost, stock, reorder, expires, supplier in items:
            services.create_product(
                session,
                ProductCreate(
                    name=name, category=category, sku=sku, price=Decimal(price), cost=Decimal(cost),
                    stock_quantity=stock, reorder_level=reorder, expiration_date=expires, supplier_id=supplier.id,
                ),
            )
        for first, last, tier in [("Alice", "Johnson", "silver"), ("Bob", "Williams", "basic"), ("Carmen", "Rodriguez", "gold")]:
            services.create_customer(
                session,
                CustomerCreate(first_name=first, last_name=last, email=f"{first.lower()}.{last.lower()}@example.com",
                               phone="555-0500", membership_tier=tier),
            )

    run_in_transaction(txn_engine, work)


def show_validation(farms_id):
    heading("Validation: the same model that maps the table rejects bad input")
    bad = {
        "name": "Mystery Box", "category": "toys", "sku": "X", "price": "1.00", "cost": "5.00",
        "stock_quantity": -3, "supplier_id": farms_id,
    }
    try:
        Product.model_validate(bad)
    except ValidationError as error:
        for item in error.errors():
            print(f"  rejected: {item['loc'][0] if item['loc'] else 'model'}: {item['msg']}")
    try:  # the cross-field rule runs once the individual fields are valid
        Product.model_validate({**bad, "category": "dairy", "sku": "DRY-BAD-1", "stock_quantity": 1})
    except ValidationError as error:
        print(f"  rejected: {error.errors()[0]['msg']}")
    unchecked = Product(**bad)
    print(f"  Product(**bad) skips validation and holds stock_quantity={unchecked.stock_quantity}; use model_validate()")


def show_orders(txn_engine, customers, products):
    heading("Orders: stock, ledger and loyalty points change in one transaction")
    for customer, sku, qty in [(customers[0], "DRY-MLK-001", 2), (customers[1], "PRD-BAN-001", 12), (customers[2], "BEV-SPK-001", 3)]:
        def work(session, customer=customer, sku=sku, qty=qty):
            product = services.get_product_by_sku(session, sku)
            order = services.place_order(session, customer.id, product.id, qty)
            return product.name, order
        name, order = run_in_transaction(txn_engine, work)
        print(f"  {customer.first_name}: {qty} x {name} = {order.total_amount}")

    try:
        run_in_transaction(
            txn_engine,
            lambda s: services.place_order(s, customers[0].id, products["DRY-EGG-001"], 50),
        )
    except services.InsufficientStock as error:
        print(f"  refused: {error}")


def show_contention(txn_engine, customer_id, product_id, stock, buyers):
    heading(f"Contention: {buyers} shoppers race for {stock} units of one product")
    stats = RetryStats()
    outcome = {"sold": 0, "refused": 0, "failed": 0}

    def shopper(_):
        try:
            run_in_transaction(
                txn_engine, lambda s: services.place_order(s, customer_id, product_id, 1),
                max_retries=8, stats=stats,
            )
            return "sold"
        except services.InsufficientStock:
            return "refused"
        except Exception as error:  # a conflict that outlived every retry
            print(f"  gave up: {type(error).__name__}")
            return "failed"

    with ThreadPoolExecutor(max_workers=10) as pool:
        for result in pool.map(shopper, range(buyers)):
            outcome[result] += 1

    with Session(txn_engine) as session:
        remaining = session.get(Product, product_id).stock_quantity
    print(f"  sold={outcome['sold']} refused={outcome['refused']} failed={outcome['failed']} "
          f"stock left={remaining} OCC retries={stats.retries}")
    if remaining < 0 or outcome["sold"] + remaining != stock:  # an explicit check: assert is stripped by python -O
        raise RuntimeError(f"stock accounting is off: sold={outcome['sold']} left={remaining} started with {stock}")
    print("  stock never went negative and every unit is accounted for")


def show_restock_and_update(txn_engine, product_id):
    def current(session):
        product = session.get(Product, product_id)
        return product.name, product.stock_quantity, product.price, product.reorder_level

    with Session(txn_engine) as session:
        name, stock_before, price_before, reorder_before = current(session)

    heading("Restock: a delivery arrives for the product that just sold out")
    run_in_transaction(
        txn_engine, lambda s: services.restock_product(s, product_id, 24, notes="supplier delivery")
    )
    with Session(txn_engine) as session:
        stock_after = current(session)[1]
    print(f"  {name}: {stock_before} -> {stock_after} units")

    heading("Update: change a product, and re-check the rules")
    try:  # a price below cost is refused, the same rule as when a product is created
        run_in_transaction(
            txn_engine, lambda s: services.update_product(s, product_id, ProductUpdate(price=Decimal("1.00")))
        )
    except ValidationError as error:
        print(f"  rejected: {error.errors()[0]['msg']}")
    run_in_transaction(
        txn_engine,
        lambda s: services.update_product(s, product_id, ProductUpdate(price=Decimal("7.49"), reorder_level=30)),
    )
    with Session(txn_engine) as session:
        _, _, price_after, reorder_after = current(session)
    print(f"  {name}: price {price_before} -> {price_after}, reorder level {reorder_before} -> {reorder_after}")


def main() -> int:
    print("=" * 70)
    print("  SQLModel + Aurora DSQL: grocery inventory demo")
    print("=" * 70)

    user = get_required_env("CLUSTER_USER")
    engine = create_dsql_engine()
    if user == ADMIN_USER:  # other roles get their schema from setup_app_user.sql
        ensure_schema(engine, resolve_schema(user))
    txn_engine = transaction_engine(engine)

    try:
        rows = inspect_target(engine)["demo_rows"]
        existing = {name: count for name, count in rows.items() if count}
        if existing and os.environ.get("GROCERY_ALLOW_RESET") != "1":
            print(f"\nRefusing to run: these tables already hold rows {existing}.")
            print("Use an empty CLUSTER_SCHEMA, or set GROCERY_ALLOW_RESET=1 to wipe them.")
            return 2

        # Admin always runs the idempotent DDL. A least-privilege role only creates tables that
        # are missing, because it does not own tables that admin created.
        if user == ADMIN_USER or len(rows) < len(SQLModel.metadata.tables):
            heading("Creating tables and indexes from the SQLModel metadata")
            create_tables(engine)
        else:
            heading("Tables already exist, skipping table creation")

        heading("Clearing old demo data and seeding")
        delete_all_rows(engine)
        seed(txn_engine)

        with Session(txn_engine) as session:
            customers = list(session.exec(select(Customer).order_by(Customer.first_name)))
            farms_id = session.exec(select(Supplier).where(Supplier.name == "Fresh Farms Co.")).one().id
            products = {p.sku: p.id for p in session.exec(select(Product))}

        show_validation(farms_id)
        show_orders(txn_engine, customers, products)

        heading("Low stock")
        with Session(txn_engine) as session:
            for product in services.list_low_stock(session):
                print(f"  {product.name}: {product.stock_quantity} left (reorder at {product.reorder_level})")

        show_contention(txn_engine, customers[0].id, products["DRY-EGG-001"], stock=_stock(txn_engine, products["DRY-EGG-001"]), buyers=30)

        show_restock_and_update(txn_engine, products["DRY-EGG-001"])

        heading("Expiry sweep, in bounded batches")
        print(f"  expired {services.expire_stock(txn_engine)} product(s)")

        heading("Inventory summary")
        with Session(txn_engine) as session:
            for category, row in sorted(services.inventory_summary(session).items()):
                print(f"  {category:<10} products={row['products']} units={row['units']} value={row['value']:.2f}")

        print("\n[OK] Demo completed successfully")
        return 0
    except Exception as error:
        print(f"Error: {error}")
        raise
    finally:
        engine.dispose()


def _stock(engine, product_id) -> int:
    with Session(engine) as session:
        return session.get(Product, product_id).stock_quantity


if __name__ == "__main__":
    sys.exit(main())
