# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Live tests against an Aurora DSQL cluster. They skip unless CLUSTER_ENDPOINT and
CLUSTER_USER are set.

Unlike the other test files, these connect to a LIVE cluster and exercise the real workflow
end to end: main(), foreign keys, async indexes, relationships, concurrent writers, and what
SQLModel's create_all() does. They skip automatically without the variables below, so a plain
`pytest` stays green offline and in CI without credentials.

    export CLUSTER_ENDPOINT="<cluster-id>.dsql.<region>.on.aws"
    export CLUSTER_USER="admin"          # or your least-privilege role
    pytest test/test_integration.py

As admin, everything runs in scratch schemas named grocery_it_<random>, which are dropped at
the end, so nothing you already have in the cluster is touched. As another role the tests
use CLUSTER_SCHEMA (default 'grocery'), which must already exist with the tables empty or absent.
"""

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from sqlalchemy.exc import DBAPIError
from sqlmodel import Session, SQLModel, select

from src import services
from src.app import main
from src.db import (
    ADMIN_USER, create_dsql_engine, drop_tables, ensure_schema, resolve_schema, transaction_engine,
)
from src.models import Customer, InventoryTransaction, Order, Product, Supplier
from src.retry import RetryStats, run_in_transaction

pytestmark = pytest.mark.skipif(
    not (os.environ.get("CLUSTER_ENDPOINT") and os.environ.get("CLUSTER_USER")),
    reason="needs CLUSTER_ENDPOINT and CLUSTER_USER (a live Aurora DSQL cluster)",
)

IS_ADMIN = os.environ.get("CLUSTER_USER") == ADMIN_USER
needs_admin = pytest.mark.skipif(not IS_ADMIN, reason="creates scratch schemas, which needs admin")


def sqlstate(exc: BaseException) -> str:
    return str(getattr(getattr(exc, "orig", exc), "sqlstate", None))


def drop_schema_quietly(engine, schema: str) -> None:
    try:
        drop_tables(engine)
        with engine.connect() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}"')
    except Exception as exc:  # noqa: BLE001  cleanup must never hide the test result
        print(f"cleanup of schema {schema} needs a look: {str(exc)[:160]}")


@pytest.fixture(scope="module")
def schema():
    """Scratch schema for admin, the configured schema otherwise. main() reads CLUSTER_SCHEMA."""
    name = f"grocery_it_{uuid.uuid4().hex[:8]}" if IS_ADMIN else resolve_schema(os.environ["CLUSTER_USER"])
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("CLUSTER_SCHEMA", name)
        yield name


@pytest.fixture(scope="module")
def demo(schema):
    """Run the whole demo once. Later tests read what it left behind."""
    if IS_ADMIN:
        bootstrap = create_dsql_engine(schema=schema)
        ensure_schema(bootstrap, schema)
        bootstrap.dispose()
    exit_code = main()
    engine = create_dsql_engine(schema=schema)
    yield {"exit_code": exit_code, "engine": engine, "txn_engine": transaction_engine(engine)}
    if IS_ADMIN:
        drop_schema_quietly(engine, schema)
    engine.dispose()


# --------------------------------------------------------------------------- #
def test_connectivity(schema):
    """Fails first and clearly when credentials, the endpoint or the network are the problem."""
    engine = create_dsql_engine(schema=schema)
    try:
        with engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT 1").scalar() == 1
    finally:
        engine.dispose()


def test_main_runs_the_whole_demo(demo):
    """Without this, nothing in the suite executes the application itself."""
    assert demo["exit_code"] == 0


def test_demo_leaves_consistent_data(demo):
    with Session(demo["txn_engine"]) as session:
        eggs = session.exec(select(Product).where(Product.sku == "DRY-EGG-001")).one()
        sold = [o.quantity for o in session.exec(select(Order).where(Order.product_id == eggs.id))]
        assert sum(sold) == 8  # 8 units, 30 shoppers: all sold, none oversold
        assert eggs.stock_quantity == 24  # then a delivery of 24 arrives (the restock step)
        assert eggs.price == Decimal("7.49") and eggs.reorder_level == 30  # the update step
        assert session.exec(select(Customer)).all()
        ledger = session.exec(
            select(InventoryTransaction).where(InventoryTransaction.product_id == eggs.id)
        ).all()
        by_type = {}
        for row in ledger:
            by_type[row.transaction_type] = by_type.get(row.transaction_type, 0) + row.quantity_change
        # opening stock 8 + delivery 24 = 32 restocked, 8 sold: the ledger adds up to the stock on hand
        assert by_type == {"restock": 32, "sale": -8}
        assert sum(by_type.values()) == eggs.stock_quantity


FOREIGN_KEYS = [
    "product_supplier_id_fkey",
    "customer_order_customer_id_fkey",
    "customer_order_product_id_fkey",
    "inventory_transaction_product_id_fkey",
    "inventory_transaction_order_id_fkey",
]


def insert_for(constraint: str, parents: dict, parent_id):
    """An INSERT that uses parent_id for the column the named foreign key covers and real parents
    for every other column. Pass a missing id to break exactly that foreign key."""
    new_id = uuid.uuid4()
    if constraint == "product_supplier_id_fkey":
        return (
            "INSERT INTO product (id, name, category, sku, price, cost, stock_quantity, reorder_level, "
            "is_available, supplier_id, created_at, updated_at) "
            "VALUES (%s, 'FK test', 'pantry', %s, 2.00, 1.00, 0, 0, true, %s, now(), now())",
            (new_id, f"FK-{uuid.uuid4().hex[:8]}", parent_id),
        )
    if constraint in ("customer_order_customer_id_fkey", "customer_order_product_id_fkey"):
        customer = parent_id if constraint == "customer_order_customer_id_fkey" else parents["customer"]
        product = parent_id if constraint == "customer_order_product_id_fkey" else parents["product"]
        return (
            "INSERT INTO customer_order (id, customer_id, product_id, quantity, unit_price, total_amount, "
            "status, created_at) VALUES (%s, %s, %s, 1, 1.00, 1.00, 'completed', now())",
            (new_id, customer, product),
        )
    if constraint == "inventory_transaction_product_id_fkey":
        return (
            "INSERT INTO inventory_transaction (id, product_id, transaction_type, quantity_change, order_id, "
            "created_at) VALUES (%s, %s, 'restock', 1, NULL, now())",
            (new_id, parent_id),
        )
    return (  # inventory_transaction_order_id_fkey
        "INSERT INTO inventory_transaction (id, product_id, transaction_type, quantity_change, order_id, "
        "created_at) VALUES (%s, %s, 'sale', -1, %s, now())",
        (new_id, parents["product"], parent_id),
    )


@pytest.mark.parametrize("constraint", FOREIGN_KEYS)
def test_each_foreign_key_is_enforced_on_its_own(demo, constraint):
    """Each INSERT breaks exactly one foreign key, because every other parent exists. A single
    random id for several columns would only show that whichever key is checked first works."""
    with demo["engine"].connect() as conn:
        parents = {
            "supplier": conn.exec_driver_sql("SELECT id FROM supplier LIMIT 1").scalar(),
            "customer": conn.exec_driver_sql("SELECT id FROM customer LIMIT 1").scalar(),
            "product": conn.exec_driver_sql("SELECT id FROM product LIMIT 1").scalar(),
            "order": conn.exec_driver_sql("SELECT id FROM customer_order LIMIT 1").scalar(),
        }
        assert all(parents.values()), "the demo should have left rows in every parent table"
        sql, params = insert_for(constraint, parents, uuid.uuid4())
        with pytest.raises(DBAPIError) as caught:
            conn.exec_driver_sql(sql, params)
    assert sqlstate(caught.value) == "23503"
    assert constraint in str(caught.value.orig)


def test_foreign_key_blocks_deleting_a_product_that_has_orders(demo):
    with demo["engine"].connect() as conn:
        product_id = conn.exec_driver_sql("SELECT product_id FROM customer_order LIMIT 1").scalar()
        assert product_id is not None
        with pytest.raises(DBAPIError) as caught:
            conn.exec_driver_sql("DELETE FROM product WHERE id = %s", (product_id,))
    assert sqlstate(caught.value) == "23503"


def test_async_indexes_were_built(demo):
    with demo["engine"].connect() as conn:
        names = {r[0] for r in conn.exec_driver_sql(
            "SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")}
    assert {"ix_product_expiration_date", "ix_product_supplier_id", "ix_customer_order_customer_id",
            "ix_customer_order_product_id", "ix_inventory_transaction_product_id"} <= names


def test_relationships_load(demo):
    with Session(demo["txn_engine"]) as session:
        product = session.exec(select(Product).where(Product.sku == "DRY-MLK-001")).one()
        assert product.supplier is not None
        supplier = session.exec(select(Supplier).where(Supplier.id == product.supplier_id)).one()
        assert product.sku in {p.sku for p in supplier.products}
        customer = session.exec(select(Customer)).first()
        assert isinstance(customer.orders, list)


def test_concurrent_writers_to_one_row_lose_no_update(demo):
    """20 writers add one unit each to the same product row. OCC conflicts are retried, none are lost."""
    txn_engine = demo["txn_engine"]
    with Session(txn_engine) as session:
        product_id = session.exec(select(Product).where(Product.sku == "BEV-SPK-001")).one().id
        before = session.get(Product, product_id).stock_quantity

    stats, failures, lock = RetryStats(), [], threading.Lock()

    def restock(_):
        try:
            run_in_transaction(
                txn_engine, lambda s: services.restock_product(s, product_id, 1, "integration test"),
                max_retries=10, stats=stats,
            )
        except Exception as exc:  # noqa: BLE001
            with lock:
                failures.append(repr(exc)[:120])

    with ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(restock, range(20)))

    with Session(txn_engine) as session:
        after = session.get(Product, product_id).stock_quantity
    assert after == before + 20 - len(failures), failures
    assert not failures, failures


# --------------------------------------------------------------------------- #
# create_all(): what SQLModel's own table creation does on Aurora DSQL
# --------------------------------------------------------------------------- #
@pytest.fixture()
def scratch(schema):
    """A throwaway engine in a child schema of the module's scratch schema (admin only)."""
    created = []

    def build(suffix: str):
        name = f"{schema}_{suffix}"
        engine = create_dsql_engine(schema=name)
        ensure_schema(engine, name)
        engine = create_dsql_engine(schema=name)
        created.append((engine, name))
        return engine

    yield build
    for engine, name in created:
        drop_schema_quietly(engine, name)
        engine.dispose()


@needs_admin
def test_create_all_is_rejected_in_a_transaction(scratch):
    engine = scratch("txn")
    with pytest.raises(DBAPIError) as caught:
        SQLModel.metadata.create_all(transaction_engine(engine))
    assert sqlstate(caught.value) == "0A000"  # multiple DDL statements in one transaction


@needs_admin
def test_create_all_is_rejected_when_models_declare_plain_indexes(scratch):
    engine = scratch("idx")
    with pytest.raises(DBAPIError) as caught:
        SQLModel.metadata.create_all(engine)  # AUTOCOMMIT engine, but CREATE INDEX is not ASYNC
    assert sqlstate(caught.value) == "0A000"


@needs_admin
def test_create_all_works_on_autocommit_when_there_are_no_indexes(scratch):
    engine = scratch("noidx")
    stripped = type(SQLModel.metadata)()
    for table in SQLModel.metadata.sorted_tables:
        clone = table.to_metadata(stripped)
        for index in list(clone.indexes):
            clone.indexes.discard(index)
    stripped.create_all(engine)
    with engine.connect() as conn:
        count = conn.exec_driver_sql(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'"
        ).scalar()
    assert count == len(stripped.sorted_tables)
