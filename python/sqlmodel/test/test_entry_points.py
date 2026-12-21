# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Unit tests for the command-line entry points (src.app, src.cleanup, src.setup_tables,
src.test_connection) and the safety rules they carry: refuse to wipe tables that hold rows,
create schemas only as admin, skip table creation when the tables already exist. The cluster is
replaced by fakes, so no AWS credentials or network are needed. Run with:

    pytest test/test_entry_points.py
"""

from decimal import Decimal

import pytest
from sqlalchemy import update
from sqlmodel import Session, SQLModel, select

from src import app, cleanup, setup_tables, test_connection
from src.models import Customer, InventoryTransaction, Order, Product, Supplier

TABLES = ["supplier", "product", "customer", "customer_order", "inventory_transaction"]


class FakeResult:
    def __init__(self, rowcount):
        self.rowcount = rowcount


class FakeConnection:
    def __init__(self, rowcounts=()):
        self.rowcounts = list(rowcounts)
        self.sql = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def exec_driver_sql(self, sql, params=None):
        self.sql.append(sql)
        # A loop that never ends must fail the test with a clear message, not hang the run.
        assert len(self.sql) < 200, "deletion loop did not terminate"
        return FakeResult(self.rowcounts.pop(0) if self.rowcounts else 0)


class FakeEngine:
    def __init__(self, conn=None):
        self.conn = conn
        self.disposed = 0

    def connect(self):
        return self.conn

    def dispose(self):
        self.disposed += 1


# ----------------------------- src.cleanup ----------------------------------- #
def table_of(statement):
    return statement.split('"')[1]


def test_rows_are_deleted_children_first():
    conn = FakeConnection()  # every DELETE reports 0 rows, so each table needs one statement
    cleanup.delete_all_rows(FakeEngine(conn))
    order = [table_of(s) for s in conn.sql]
    assert order == [t.name for t in reversed(SQLModel.metadata.sorted_tables)]
    assert order.index("inventory_transaction") < order.index("customer_order") < order.index("product") < order.index("supplier")
    assert order.index("customer_order") < order.index("customer")


def test_deletion_repeats_a_table_until_a_batch_comes_back_short():
    first = [t.name for t in reversed(SQLModel.metadata.sorted_tables)][0]
    # first table: two full batches then a short one; every other table: nothing to delete
    conn = FakeConnection(rowcounts=[1000, 1000, 5])
    cleanup.delete_all_rows(FakeEngine(conn), batch_size=1000)
    assert [table_of(s) for s in conn.sql].count(first) == 3
    assert len(conn.sql) == 3 + (len(TABLES) - 1)


def test_each_delete_is_a_bounded_single_statement():
    conn = FakeConnection()
    cleanup.delete_all_rows(FakeEngine(conn), batch_size=250)
    for statement in conn.sql:
        assert statement.startswith("DELETE FROM ")
        assert "LIMIT 250" in statement  # stays under the 3,000-row transaction limit
        assert statement.count(";") == 0


def test_cleanup_keeps_the_tables_by_default(monkeypatch, capsys):
    calls = []
    engine = FakeEngine()
    monkeypatch.setattr(cleanup, "create_dsql_engine", lambda: engine)
    monkeypatch.setattr(cleanup, "delete_all_rows", lambda e: calls.append("delete"))
    monkeypatch.setattr(cleanup, "drop_tables", lambda e: calls.append("drop"))
    monkeypatch.setattr("sys.argv", ["cleanup"])
    cleanup.main()
    assert calls == ["delete"]
    assert "Deleted all demo rows" in capsys.readouterr().out
    assert engine.disposed == 1


def test_cleanup_drops_the_tables_only_when_asked_and_after_deleting(monkeypatch, capsys):
    calls = []
    engine = FakeEngine()
    monkeypatch.setattr(cleanup, "create_dsql_engine", lambda: engine)
    monkeypatch.setattr(cleanup, "delete_all_rows", lambda e: calls.append("delete"))
    monkeypatch.setattr(cleanup, "drop_tables", lambda e: calls.append("drop"))
    monkeypatch.setattr("sys.argv", ["cleanup", "--drop-tables"])
    cleanup.main()
    assert calls == ["delete", "drop"]
    assert "Dropped the demo tables" in capsys.readouterr().out


def test_cleanup_closes_the_engine_even_when_it_fails(monkeypatch):
    engine = FakeEngine()
    monkeypatch.setattr(cleanup, "create_dsql_engine", lambda: engine)
    monkeypatch.setattr(cleanup, "delete_all_rows", lambda e: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr("sys.argv", ["cleanup"])
    with pytest.raises(RuntimeError, match="boom"):
        cleanup.main()
    assert engine.disposed == 1


# ----------------------------- src.setup_tables ------------------------------ #
def test_setup_tables_refuses_to_run_as_a_non_admin_user(monkeypatch):
    monkeypatch.setenv("CLUSTER_USER", "grocery_app")
    monkeypatch.setattr(setup_tables, "create_dsql_engine", lambda: pytest.fail("must not connect"))
    with pytest.raises(SystemExit, match="Run this as admin"):
        setup_tables.main()


def test_setup_tables_creates_the_schema_then_the_tables_as_admin(monkeypatch):
    calls, engine = [], FakeEngine()
    monkeypatch.setenv("CLUSTER_USER", "admin")
    monkeypatch.setenv("CLUSTER_SCHEMA", "grocery")
    monkeypatch.setattr(setup_tables, "create_dsql_engine", lambda: engine)
    monkeypatch.setattr(setup_tables, "ensure_schema", lambda e, schema: calls.append(("schema", schema)))
    monkeypatch.setattr(setup_tables, "create_tables", lambda e: calls.append(("tables",)))
    setup_tables.main()
    assert calls == [("schema", "grocery"), ("tables",)]
    assert engine.disposed == 1


def test_setup_tables_closes_the_engine_when_creation_fails(monkeypatch):
    engine = FakeEngine()
    monkeypatch.setenv("CLUSTER_USER", "admin")
    monkeypatch.setattr(setup_tables, "create_dsql_engine", lambda: engine)
    monkeypatch.setattr(setup_tables, "ensure_schema", lambda e, schema: None)
    monkeypatch.setattr(setup_tables, "create_tables", lambda e: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        setup_tables.main()
    assert engine.disposed == 1


# ----------------------------- src.test_connection --------------------------- #
def info(demo_rows=None, tables=None):
    return {
        "user": "grocery_app", "schema": "grocery", "schemas": ["grocery", "public"],
        "tables": tables if tables is not None else [f"grocery.{t}" for t in TABLES],
        "demo_rows": demo_rows if demo_rows is not None else {},
    }


def run_test_connection(monkeypatch, result):
    engine = FakeEngine()
    monkeypatch.setattr(test_connection, "create_dsql_engine", lambda: engine)
    monkeypatch.setattr(test_connection, "inspect_target", lambda e: result)
    return test_connection.main(), engine


def test_connection_check_reports_the_target_and_exits_zero_when_it_is_safe(monkeypatch, capsys):
    code, engine = run_test_connection(monkeypatch, info(demo_rows={t: 0 for t in TABLES}))
    out = capsys.readouterr().out
    assert code == 0
    assert "connected as : grocery_app" in out and "target schema: grocery" in out
    assert "grocery.product" in out and "Safe to run src.app" in out
    assert engine.disposed == 1


def test_connection_check_exits_two_and_warns_when_demo_rows_would_be_deleted(monkeypatch, capsys):
    code, _ = run_test_connection(monkeypatch, info(demo_rows={"product": 7, "supplier": 0}))
    out = capsys.readouterr().out
    assert code == 2
    assert "product: 7" in out and "src.app would delete these rows" in out
    assert "supplier: 0" not in out  # empty tables are not a risk


def test_connection_check_handles_an_empty_cluster(monkeypatch, capsys):
    code, _ = run_test_connection(monkeypatch, info(tables=[]))
    assert code == 0
    assert "tables       : (none)" in capsys.readouterr().out


# ----------------------------- src.app safety rules -------------------------- #
class StopDemo(Exception):
    """Raised by a fake to end main() right after the decisions this section tests."""


@pytest.fixture()
def demo(monkeypatch):
    """Fake out everything main() touches, and record the decisions it makes."""
    record = {"calls": [], "rows": {t: 0 for t in TABLES}, "engine": FakeEngine()}
    monkeypatch.delenv("GROCERY_ALLOW_RESET", raising=False)
    monkeypatch.delenv("CLUSTER_SCHEMA", raising=False)
    monkeypatch.setattr(app, "create_dsql_engine", lambda: record["engine"])
    monkeypatch.setattr(app, "transaction_engine", lambda e: e)
    monkeypatch.setattr(app, "inspect_target", lambda e: {"demo_rows": record["rows"]})
    monkeypatch.setattr(app, "ensure_schema", lambda e, schema: record["calls"].append(("ensure_schema", schema)))
    monkeypatch.setattr(app, "create_tables", lambda e: record["calls"].append(("create_tables",)))

    def stop(engine):
        record["calls"].append(("delete_all_rows",))
        raise StopDemo

    monkeypatch.setattr(app, "delete_all_rows", stop)
    return record


def test_demo_refuses_to_run_when_demo_tables_already_hold_rows(demo, monkeypatch, capsys):
    monkeypatch.setenv("CLUSTER_USER", "admin")
    demo["rows"]["product"] = 12
    assert app.main() == 2
    assert "Refusing to run" in capsys.readouterr().out
    assert ("delete_all_rows",) not in demo["calls"] and ("create_tables",) not in demo["calls"]
    assert demo["engine"].disposed == 1


def test_demo_runs_over_existing_rows_only_with_the_explicit_override(demo, monkeypatch):
    monkeypatch.setenv("CLUSTER_USER", "admin")
    monkeypatch.setenv("GROCERY_ALLOW_RESET", "1")
    demo["rows"]["product"] = 12
    with pytest.raises(StopDemo):
        app.main()
    assert ("delete_all_rows",) in demo["calls"]


@pytest.mark.parametrize("value", ["0", "true", "yes", ""])
def test_only_the_exact_override_value_unlocks_the_reset(demo, monkeypatch, value):
    monkeypatch.setenv("CLUSTER_USER", "admin")
    monkeypatch.setenv("GROCERY_ALLOW_RESET", value)
    demo["rows"]["customer"] = 3
    assert app.main() == 2


def test_empty_tables_do_not_trigger_the_refusal(demo, monkeypatch):
    monkeypatch.setenv("CLUSTER_USER", "admin")
    with pytest.raises(StopDemo):
        app.main()


def test_admin_creates_the_schema_and_the_tables(demo, monkeypatch):
    monkeypatch.setenv("CLUSTER_USER", "admin")
    monkeypatch.setenv("CLUSTER_SCHEMA", "grocery_test")
    with pytest.raises(StopDemo):
        app.main()
    assert demo["calls"] == [("ensure_schema", "grocery_test"), ("create_tables",), ("delete_all_rows",)]


def test_admin_always_runs_the_idempotent_table_creation(demo, monkeypatch):
    monkeypatch.setenv("CLUSTER_USER", "admin")
    with pytest.raises(StopDemo):
        app.main()  # tables already exist (every table is in rows), and admin still runs the DDL
    assert ("create_tables",) in demo["calls"]


def test_non_admin_never_creates_a_schema_and_skips_existing_tables(demo, monkeypatch, capsys):
    monkeypatch.setenv("CLUSTER_USER", "grocery_app")
    with pytest.raises(StopDemo):
        app.main()
    assert [c[0] for c in demo["calls"]] == ["delete_all_rows"]  # no ensure_schema, no create_tables
    assert "Tables already exist, skipping table creation" in capsys.readouterr().out


def test_non_admin_creates_tables_that_are_missing(demo, monkeypatch):
    monkeypatch.setenv("CLUSTER_USER", "grocery_app")
    del demo["rows"]["supplier"]  # one table is missing from the target schema
    with pytest.raises(StopDemo):
        app.main()
    assert ("create_tables",) in demo["calls"] and not any(c[0] == "ensure_schema" for c in demo["calls"])


def test_demo_needs_a_cluster_user(demo, monkeypatch):
    monkeypatch.delenv("CLUSTER_USER", raising=False)
    with pytest.raises(RuntimeError, match="CLUSTER_USER"):
        app.main()


def test_demo_closes_the_engine_and_reports_the_error_when_it_fails(demo, monkeypatch, capsys):
    monkeypatch.setenv("CLUSTER_USER", "admin")
    with pytest.raises(StopDemo):
        app.main()
    assert demo["engine"].disposed == 1
    assert "Error:" in capsys.readouterr().out


# ----------------------------- the restock and update demo step --------------- #
@pytest.fixture()
def sold_out_eggs(engine):
    """The demo's seed data, with the eggs sold out as they are after the contention step."""
    app.seed(engine)
    with Session(engine) as session:
        eggs = session.exec(select(Product).where(Product.sku == "DRY-EGG-001")).one()
        session.execute(update(Product).where(Product.id == eggs.id).values(stock_quantity=0))
        session.commit()
        return eggs.id


def test_restock_and_update_step_changes_stock_price_and_reorder_level(engine, sold_out_eggs, capsys):
    app.show_restock_and_update(engine, sold_out_eggs)
    with Session(engine) as session:
        eggs = session.get(Product, sold_out_eggs)
        assert eggs.stock_quantity == 24
        assert eggs.price == Decimal("7.49") and eggs.reorder_level == 30
    out = capsys.readouterr().out
    assert "- Restock: a delivery arrives for the product that just sold out" in out
    assert "- Update: change a product, and re-check the rules" in out
    assert "Free-Range Eggs: 0 -> 24 units" in out
    assert "price 6.99 -> 7.49, reorder level 20 -> 30" in out


def test_restock_step_writes_a_ledger_row(engine, sold_out_eggs):
    app.show_restock_and_update(engine, sold_out_eggs)
    with Session(engine) as session:
        deliveries = session.exec(
            select(InventoryTransaction).where(
                InventoryTransaction.product_id == sold_out_eggs, InventoryTransaction.notes == "supplier delivery"
            )
        ).all()
    assert [(d.transaction_type, d.quantity_change) for d in deliveries] == [("restock", 24)]


def test_update_step_refuses_a_price_below_cost_and_keeps_going(engine, sold_out_eggs, capsys):
    app.show_restock_and_update(engine, sold_out_eggs)
    out = capsys.readouterr().out
    assert "rejected: Value error, price must be greater than or equal to cost" in out
    with Session(engine) as session:
        assert session.get(Product, sold_out_eggs).price == Decimal("7.49")  # the valid update still applied, not 1.00


# ----------------------------- the demo steps and their order ----------------- #
def test_validation_step_shows_every_rejection_and_the_unchecked_constructor(capsys):
    import uuid

    app.show_validation(uuid.uuid4())
    out = capsys.readouterr().out
    assert "- Validation: the same model that maps the table rejects bad input" in out
    assert "rejected: category: Input should be 'produce'" in out
    assert "rejected: sku: String should have at least 3 characters" in out
    assert "rejected: stock_quantity: Input should be greater than or equal to 0" in out
    assert "rejected: Value error, price must be greater than or equal to cost" in out
    assert "Product(**bad) skips validation and holds stock_quantity=-3" in out


@pytest.fixture()
def whole_demo(monkeypatch, engine):
    """Run main() end to end on SQLite. The steps that need real concurrency or a cluster are replaced
    by recorders, so the test checks the order of the steps and that the demo finishes."""
    class Calls(list):
        arguments = {}

    calls = Calls()
    monkeypatch.setenv("CLUSTER_USER", "admin")
    monkeypatch.delenv("CLUSTER_SCHEMA", raising=False)
    monkeypatch.delenv("GROCERY_ALLOW_RESET", raising=False)
    monkeypatch.setattr(app, "create_dsql_engine", lambda: engine)
    # main() disposes its engine when it finishes, and that would erase an in-memory SQLite database
    monkeypatch.setattr(engine, "dispose", lambda *args, **kwargs: None)
    monkeypatch.setattr(app, "transaction_engine", lambda e: e)
    monkeypatch.setattr(app, "inspect_target", lambda e: {"demo_rows": {t: 0 for t in TABLES}})
    monkeypatch.setattr(app, "ensure_schema", lambda e, schema: None)
    monkeypatch.setattr(app, "create_tables", lambda e: calls.append("create_tables"))
    monkeypatch.setattr(app, "delete_all_rows", lambda e: calls.append("delete_all_rows"))

    real_seed = app.seed
    monkeypatch.setattr(app, "seed", lambda e: (calls.append("seed"), real_seed(e))[1])
    arguments = {}

    def recorder(name):
        def record(*args, **kwargs):
            calls.append(name)
            arguments[name] = (args, kwargs)

        return record

    for name in ("show_validation", "show_orders", "show_contention", "show_restock_and_update"):
        monkeypatch.setattr(app, name, recorder(name))
    monkeypatch.setattr(app.services, "expire_stock", lambda e: (calls.append("expire_stock"), 0)[1])
    calls.arguments = arguments
    return calls


def test_main_runs_every_step_in_order_and_finishes(whole_demo, engine, capsys):
    assert app.main() == 0
    assert whole_demo == [
        "create_tables", "delete_all_rows", "seed", "show_validation", "show_orders",
        "show_contention", "show_restock_and_update", "expire_stock",
    ]
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == lines[2] == "=" * 70 and "SQLModel + Aurora DSQL: grocery inventory demo" in lines[1]
    for heading in ("Creating tables and indexes from the SQLModel metadata", "Clearing old demo data and seeding",
                    "Low stock", "Expiry sweep, in bounded batches", "Inventory summary"):
        assert f"- {heading}" in out, heading
    assert "[OK] Demo completed successfully" in out
    assert "Free-Range Eggs: 8 left (reorder at 20)" in out

    # each step gets the right inputs: Fresh Farms for validation, Alice and the eggs for the 30-shopper race
    with Session(engine) as session:
        farms = session.exec(select(Supplier).where(Supplier.name == "Fresh Farms Co.")).one().id
        alice = session.exec(select(Customer).where(Customer.first_name == "Alice")).one().id
        eggs = session.exec(select(Product).where(Product.sku == "DRY-EGG-001")).one().id
    args = whole_demo.arguments
    assert args["show_validation"][0] == (farms,)
    assert args["show_orders"][0][1][0].first_name == "Alice" and len(args["show_orders"][0][1]) == 3
    assert len(args["show_orders"][0][2]) == 5
    contention_args, contention_kwargs = args["show_contention"]
    assert contention_args[1:] == (alice, eggs)
    assert contention_kwargs == {"stock": 8, "buyers": 30}
    assert args["show_restock_and_update"][0][1] == eggs


# ----------------------------- show_orders and show_contention ---------------- #
class SerialExecutor:
    """Runs the shoppers one after another: SQLite cannot take concurrent writers like Aurora DSQL."""

    def __init__(self, max_workers=None):
        del max_workers  # accepted so it can stand in for ThreadPoolExecutor(max_workers=...)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def map(self, function, items):
        return [function(item) for item in items]


@pytest.fixture()
def seeded(engine):
    app.seed(engine)
    with Session(engine) as session:
        customers = list(session.exec(select(Customer).order_by(Customer.first_name)))
        products = {p.sku: p.id for p in session.exec(select(Product))}
    return customers, products


def test_orders_step_buys_three_items_and_refuses_the_oversized_order(engine, seeded, capsys):
    customers, products = seeded
    app.show_orders(engine, customers, products)
    out = capsys.readouterr().out
    assert "- Orders: stock, ledger and loyalty points change in one transaction" in out
    assert "Alice: 2 x Whole Milk 1 Gallon = 9.98" in out
    assert "Bob: 12 x Organic Bananas = 29.88" in out
    assert "Carmen: 3 x Sparkling Water 12-Pack = 23.97" in out
    assert "refused: not enough stock of DRY-EGG-001 for 50 unit(s)" in out
    with Session(engine) as session:
        stock = {p.sku: p.stock_quantity for p in session.exec(select(Product))}
        points = {c.first_name: c.loyalty_points for c in session.exec(select(Customer))}
    assert stock["DRY-MLK-001"] == 78 and stock["PRD-BAN-001"] == 138 and stock["BEV-SPK-001"] == 97
    assert stock["DRY-EGG-001"] == 8  # the refused order changed nothing
    assert points == {"Alice": 9, "Bob": 29, "Carmen": 23}


def test_contention_step_sells_exactly_the_stock_and_refuses_the_rest(engine, seeded, monkeypatch, capsys):
    customers, products = seeded
    monkeypatch.setattr(app, "ThreadPoolExecutor", SerialExecutor)
    app.show_contention(engine, customers[0].id, products["DRY-EGG-001"], stock=8, buyers=30)
    out = capsys.readouterr().out
    assert "30 shoppers race for 8 units of one product" in out
    assert "sold=8 refused=22 failed=0 stock left=0" in out
    assert "stock never went negative and every unit is accounted for" in out
    with Session(engine) as session:
        assert session.get(Product, products["DRY-EGG-001"]).stock_quantity == 0
        assert len(session.exec(select(Order).where(Order.product_id == products["DRY-EGG-001"])).all()) == 8


def test_contention_step_fails_loudly_when_the_accounting_does_not_add_up(engine, seeded, monkeypatch):
    """Passing the wrong starting stock must raise, not be silently accepted (and not depend on assert)."""
    customers, products = seeded
    monkeypatch.setattr(app, "ThreadPoolExecutor", SerialExecutor)
    with pytest.raises(RuntimeError, match="stock accounting is off"):
        app.show_contention(engine, customers[0].id, products["DRY-EGG-001"], stock=9, buyers=30)


def test_contention_step_counts_a_shopper_whose_conflict_outlives_every_retry(engine, seeded, monkeypatch, capsys):
    customers, products = seeded
    monkeypatch.setattr(app, "ThreadPoolExecutor", SerialExecutor)

    def always_conflicts(*args, **kwargs):
        raise RuntimeError("conflict after the last retry")

    monkeypatch.setattr(app, "run_in_transaction", always_conflicts)
    app.show_contention(engine, customers[0].id, products["DRY-EGG-001"], stock=8, buyers=5)
    out = capsys.readouterr().out
    assert out.count("gave up: RuntimeError") == 5
    assert "sold=0 refused=0 failed=5 stock left=8" in out


# ----------------------------- details the mutation sweep found untested ------ #
def test_cleanup_deletes_in_batches_of_a_thousand_by_default():
    conn = FakeConnection()
    cleanup.delete_all_rows(FakeEngine(conn))
    assert all("LIMIT 1000" in statement for statement in conn.sql)


def test_connection_check_says_so_when_there_are_no_schemas(monkeypatch, capsys):
    result = info(tables=[])
    result["schemas"] = []
    run_test_connection(monkeypatch, result)
    assert "schemas      : (none)" in capsys.readouterr().out


def test_demo_data_matches_what_the_blog_describes(engine):
    """The blog and the README quote these numbers, so the seed must keep producing them."""
    from datetime import date, timedelta

    app.seed(engine)
    today = date.today()
    with Session(engine) as session:
        products = {p.sku: p for p in session.exec(select(Product))}
        assert len(products) == 5
        expected = {  # sku: (stock, reorder level, days until expiry)
            "PRD-BAN-001": (150, 30, 5),
            "DRY-MLK-001": (80, 20, 10),
            "DRY-EGG-001": (8, 20, 14),
            "BEV-SPK-001": (100, 25, None),
            "BKR-OLD-001": (12, 5, -2),
        }
        for sku, (stock, reorder, days) in expected.items():
            product = products[sku]
            assert (product.stock_quantity, product.reorder_level) == (stock, reorder), sku
            assert product.expiration_date == (None if days is None else today + timedelta(days=days)), sku
        assert {c.first_name: c.membership_tier for c in session.exec(select(Customer))} == {
            "Alice": "silver", "Bob": "basic", "Carmen": "gold"}
        assert len(session.exec(select(InventoryTransaction)).all()) == 5  # one opening-stock row per product
