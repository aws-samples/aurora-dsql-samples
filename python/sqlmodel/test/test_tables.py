# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Unit tests for table creation, table removal and the read-only cluster inspection, run against
a fake connection. No AWS credentials, network or cluster are needed. Run with:

    pytest test/test_tables.py

These check what the code sends and in which order. That the cluster accepts those statements
is covered by test/test_integration.py.
"""

import pytest

from src import db
from src.db import ddl_statements


class Row(tuple):
    """A result row that also supports ._mapping, like SQLAlchemy's Row."""

    def __new__(cls, *values, **named):
        row = super().__new__(cls, values or tuple(named.values()))
        row._mapping = named or {str(i): v for i, v in enumerate(values)}
        return row


class FakeResult:
    def __init__(self, rows=(), returns_rows=False):
        self._rows = list(rows)
        self.returns_rows = returns_rows

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def scalar(self):
        row = self.fetchone()
        return row[0] if row else None

    def __iter__(self):
        return iter(self._rows)


class FakeConnection:
    """Records every statement. Behaves like the parts of Aurora DSQL the code depends on."""

    def __init__(self, schema="grocery", build_succeeds=True, fail_on=None):
        self.schema = schema
        self.build_succeeds = build_succeeds
        self.fail_on = fail_on  # a substring: raise when a statement contains it
        self.calls = []  # (sql, params)
        self.jobs = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def exec_driver_sql(self, sql, params=None):
        self.calls.append((sql, params))
        if self.fail_on and self.fail_on in sql:
            raise RuntimeError(f"boom: {sql}")
        if sql.startswith("SELECT current_schema()"):
            return FakeResult([(self.schema,)], returns_rows=True)
        if sql.startswith("CREATE INDEX ASYNC") or sql.startswith("CREATE UNIQUE INDEX ASYNC"):
            self.jobs += 1
            return FakeResult([(f"job-{self.jobs}",)], returns_rows=True)
        if sql.startswith("CALL sys.wait_for_job"):
            return FakeResult([Row(succeeded=self.build_succeeds)], returns_rows=True)
        return FakeResult()

    @property
    def sql(self):
        return [sql for sql, _ in self.calls]


class FakeEngine:
    def __init__(self, conn):
        self.conn = conn
        self.disposed = 0

    def connect(self):
        return self.conn

    def dispose(self):
        self.disposed += 1


# ----------------------------- create_tables --------------------------------- #
def test_every_generated_statement_runs_once_in_order():
    conn = FakeConnection()
    db.create_tables(FakeEngine(conn), verbose=False)
    ran = [s for s in conn.sql if s.startswith("CREATE")]
    assert ran == [sql for _, sql in ddl_statements()]


def test_all_tables_are_created_before_any_index():
    conn = FakeConnection()
    db.create_tables(FakeEngine(conn), verbose=False)
    creates = [s for s in conn.sql if s.startswith("CREATE")]
    last_table = max(i for i, s in enumerate(creates) if s.startswith("CREATE TABLE"))
    first_index = min(i for i, s in enumerate(creates) if "INDEX" in s)
    assert last_table < first_index


def test_each_index_build_is_awaited_with_its_own_job_id():
    conn = FakeConnection()
    db.create_tables(FakeEngine(conn), verbose=False)
    for position, (sql, _) in enumerate(conn.calls):
        if "INDEX ASYNC" in sql:
            wait_sql, params = conn.calls[position + 1]
            assert wait_sql == "CALL sys.wait_for_job(%s)"
            assert params == (f"job-{sum('INDEX ASYNC' in s for s in conn.sql[: position + 1])}",)
    assert sum("INDEX ASYNC" in s for s in conn.sql) == sum(k == "index" for k, _ in ddl_statements())


def test_tables_are_not_awaited():
    conn = FakeConnection()
    db.create_tables(FakeEngine(conn), verbose=False)
    for position, sql in enumerate(conn.sql):
        if sql.startswith("CREATE TABLE"):
            assert not conn.sql[position + 1].startswith("CALL")


def test_a_failed_index_build_stops_setup_and_says_what_to_do():
    conn = FakeConnection(build_succeeds=False)
    with pytest.raises(RuntimeError, match="Index build failed.*Drop the index"):
        db.create_tables(FakeEngine(conn), verbose=False)
    assert sum("INDEX ASYNC" in s for s in conn.sql) == 1  # nothing runs after the first failure


def test_a_failing_statement_propagates_and_stops_setup():
    conn = FakeConnection(fail_on="CREATE TABLE IF NOT EXISTS product")
    with pytest.raises(RuntimeError, match="boom"):
        db.create_tables(FakeEngine(conn), verbose=False)
    assert not any("customer_order" in s for s in conn.sql)


def test_a_missing_schema_is_reported_before_any_ddl_runs():
    conn = FakeConnection(schema=None)
    with pytest.raises(RuntimeError, match="schema does not exist"):
        db.create_tables(FakeEngine(conn), verbose=False)
    assert conn.sql == ["SELECT current_schema()"]


# ----------------------------- drop_tables ----------------------------------- #
def test_tables_are_dropped_children_first():
    conn = FakeConnection()
    db.drop_tables(FakeEngine(conn))
    order = [s.split('"')[1] for s in conn.sql]
    assert set(order) == {"supplier", "product", "customer", "customer_order", "inventory_transaction"}
    assert order.index("inventory_transaction") < order.index("customer_order") < order.index("product")
    assert order.index("product") < order.index("supplier")
    assert order.index("customer_order") < order.index("customer")
    assert all(s.startswith("DROP TABLE IF EXISTS ") for s in conn.sql)


# ----------------------------- ensure_schema --------------------------------- #
def test_public_needs_no_schema_to_be_created():
    conn = FakeConnection()
    engine = FakeEngine(conn)
    db.ensure_schema(engine, "public")
    assert conn.calls == [] and engine.disposed == 0


def test_other_schemas_are_created_quoted_and_the_pool_is_refreshed():
    conn = FakeConnection()
    engine = FakeEngine(conn)
    db.ensure_schema(engine, "grocery_test")
    assert conn.sql == ['CREATE SCHEMA IF NOT EXISTS "grocery_test"']
    assert engine.disposed == 1  # new connections must pick up the schema through search_path


@pytest.mark.parametrize("bad", ['x"; DROP SCHEMA public; --', "a b", "1x"])
def test_ensure_schema_refuses_unsafe_names_without_touching_the_database(bad):
    conn = FakeConnection()
    with pytest.raises(ValueError, match="Invalid schema name"):
        db.ensure_schema(FakeEngine(conn), bad)
    assert conn.calls == []


# ----------------------------- inspect_target -------------------------------- #
class InspectConnection(FakeConnection):
    """Answers the read-only queries inspect_target() sends."""

    def __init__(self, schema, tables, counts):
        super().__init__(schema=schema)
        self.tables = tables  # [(schema, table)]
        self.counts = counts  # {table: rows}

    def exec_driver_sql(self, sql, params=None):
        self.calls.append((sql, params))
        if sql == "SELECT current_user":
            return FakeResult([("admin",)], returns_rows=True)
        if sql.startswith("SELECT current_schema()"):
            return FakeResult([(self.schema,)], returns_rows=True)
        if "information_schema.schemata" in sql:
            return FakeResult([("grocery",), ("public",)], returns_rows=True)
        if "information_schema.tables" in sql:
            return FakeResult(self.tables, returns_rows=True)
        if sql.startswith("SELECT count(*)"):
            return FakeResult([(self.counts[sql.split('"')[1]],)], returns_rows=True)
        raise AssertionError(f"unexpected query: {sql}")


def test_inspect_reports_rows_only_for_demo_tables_in_the_current_schema():
    conn = InspectConnection(
        schema="grocery",
        tables=[("grocery", "product"), ("grocery", "supplier"), ("public", "customer"), ("public", "orders")],
        counts={"product": 7, "supplier": 0},
    )
    info = db.inspect_target(FakeEngine(conn))
    assert info["user"] == "admin" and info["schema"] == "grocery"
    assert info["demo_rows"] == {"product": 7, "supplier": 0}  # public.customer belongs to someone else
    assert info["tables"] == ["grocery.product", "grocery.supplier", "public.customer", "public.orders"]
    assert not any(sql.startswith("SELECT count(*)") and "orders" in sql for sql in conn.sql)


def test_inspect_with_no_target_schema_counts_nothing():
    conn = InspectConnection(schema=None, tables=[("public", "product")], counts={"product": 99})
    info = db.inspect_target(FakeEngine(conn))
    assert info["schema"] is None and info["demo_rows"] == {}


# ----------------------------- progress output and the no-job case ------------ #
def test_create_tables_prints_one_line_per_statement_when_verbose(capsys):
    db.create_tables(FakeEngine(FakeConnection()), verbose=True)
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == len(ddl_statements())
    assert lines[0].startswith("  table: CREATE TABLE IF NOT EXISTS ")
    assert any(line.startswith("  index: CREATE INDEX ASYNC IF NOT EXISTS ix_product_expiration_date") for line in lines)


def test_create_tables_is_silent_when_not_verbose(capsys):
    db.create_tables(FakeEngine(FakeConnection()), verbose=False)
    assert capsys.readouterr().out == ""


def test_an_index_statement_that_returns_no_job_is_not_awaited():
    """CREATE INDEX ASYNC IF NOT EXISTS on an index that exists returns no row, so there is no job to wait for."""

    class NoJobConnection(FakeConnection):
        def exec_driver_sql(self, sql, params=None):
            result = super().exec_driver_sql(sql, params)
            if "INDEX ASYNC" in sql:
                return FakeResult([], returns_rows=True)
            return result

    conn = NoJobConnection()
    db.create_tables(FakeEngine(conn), verbose=False)
    assert not any(s.startswith("CALL sys.wait_for_job") for s in conn.sql)
    assert sum("INDEX ASYNC" in s for s in conn.sql) == sum(k == "index" for k, _ in ddl_statements())


# ----------------------------- details the mutation sweep found untested ------ #
def test_create_tables_prints_progress_by_default(capsys):
    db.create_tables(FakeEngine(FakeConnection()))
    assert capsys.readouterr().out.startswith("  table: CREATE TABLE IF NOT EXISTS ")


def test_a_table_statement_is_never_awaited_even_if_it_returns_rows():
    class RowsForEverything(FakeConnection):
        def exec_driver_sql(self, sql, params=None):
            result = super().exec_driver_sql(sql, params)
            if sql.startswith("CREATE TABLE"):
                return FakeResult([("not-a-job",)], returns_rows=True)
            return result

    conn = RowsForEverything()
    db.create_tables(FakeEngine(conn), verbose=False)
    waits = [params for sql, params in conn.calls if sql.startswith("CALL sys.wait_for_job")]
    assert all(p[0].startswith("job-") for p in waits)  # only index jobs are awaited
    assert len(waits) == sum(k == "index" for k, _ in ddl_statements())
