# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Unit tests for configuration and engine setup. No AWS credentials, network or cluster are
needed: creating an engine does not open a connection. Run from the project root with:

    pytest test/test_config.py
"""

import pytest

from src import db


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("CLUSTER_ENDPOINT", "CLUSTER_USER", "CLUSTER_SCHEMA"):
        monkeypatch.delenv(name, raising=False)


# ----------------------------- schema selection ------------------------------ #
def test_admin_uses_the_public_schema():
    assert db.resolve_schema("admin") == "public"


def test_non_admin_defaults_to_the_grocery_schema():
    assert db.resolve_schema("grocery_app") == "grocery"


def test_cluster_schema_overrides_the_default_for_both_kinds_of_user(monkeypatch):
    monkeypatch.setenv("CLUSTER_SCHEMA", "custom_schema")
    assert db.resolve_schema("grocery_app") == "custom_schema"
    assert db.resolve_schema("admin") == "custom_schema"


def test_empty_cluster_schema_falls_back_to_the_default(monkeypatch):
    monkeypatch.setenv("CLUSTER_SCHEMA", "")
    assert db.resolve_schema("grocery_app") == "grocery"
    assert db.resolve_schema("admin") == "public"


def test_mixed_case_schema_names_are_allowed(monkeypatch):
    monkeypatch.setenv("CLUSTER_SCHEMA", "GroceryCase")
    assert db.resolve_schema("grocery_app") == "GroceryCase"


@pytest.mark.parametrize(
    "bad",
    ["bad; DROP TABLE product;", "1abc", "a-b", "a b", 'a"b', "public.grocery", "a;b", "x' OR '1'='1"],
)
def test_invalid_schema_names_are_rejected(monkeypatch, bad):
    """CLUSTER_SCHEMA is interpolated into SQL, so anything but a plain identifier is refused."""
    monkeypatch.setenv("CLUSTER_SCHEMA", bad)
    with pytest.raises(ValueError, match="Invalid schema name"):
        db.resolve_schema("grocery_app")


@pytest.mark.parametrize("value", [None, ""])
def test_missing_required_variable_names_the_variable(monkeypatch, value):
    if value is not None:
        monkeypatch.setenv("CLUSTER_USER", value)
    with pytest.raises(RuntimeError, match="CLUSTER_USER"):
        db.get_required_env("CLUSTER_USER")


def test_required_variable_is_returned_when_set(monkeypatch):
    monkeypatch.setenv("CLUSTER_USER", "admin")
    assert db.get_required_env("CLUSTER_USER") == "admin"


# ----------------------------- engine setup ---------------------------------- #
def test_engine_is_built_without_connecting():
    engine = db.create_dsql_engine("abc123.dsql.us-east-1.on.aws", "admin", "public")
    try:
        assert engine.dialect.name == "postgresql"
        assert engine.dialect.driver == "psycopg"
        assert engine.pool.size() == 10
    finally:
        engine.dispose()


def test_engine_rejects_an_invalid_schema_before_building_anything():
    with pytest.raises(ValueError, match="Invalid schema name"):
        db.create_dsql_engine("abc123.dsql.us-east-1.on.aws", "admin", "bad;name")


def test_engine_needs_an_endpoint_and_a_user():
    with pytest.raises(RuntimeError, match="CLUSTER_ENDPOINT"):
        db.create_dsql_engine(user="admin")
    with pytest.raises(RuntimeError, match="CLUSTER_USER"):
        db.create_dsql_engine("abc123.dsql.us-east-1.on.aws")


def test_transaction_engine_runs_real_transactions_on_the_same_pool():
    engine = db.create_dsql_engine("abc123.dsql.us-east-1.on.aws", "admin", "public")
    try:
        transactional = db.transaction_engine(engine)
        assert transactional.get_execution_options()["isolation_level"] == "REPEATABLE READ"
        assert transactional.pool is engine.pool
        assert "isolation_level" not in engine.get_execution_options()  # the base engine stays AUTOCOMMIT
    finally:
        engine.dispose()


# ----------------------------- the search_path hook --------------------------- #
class RecordingCursor:
    def __init__(self):
        self.statements = []
        self.closed = False

    def execute(self, statement):
        self.statements.append(statement.as_string(None))

    def close(self):
        self.closed = True


class RecordingConnection:
    def __init__(self):
        self.recorded = RecordingCursor()

    def cursor(self):
        return self.recorded


@pytest.mark.parametrize("schema, expected", [
    ("grocery", 'SET search_path TO "grocery"'),
    ("GroceryCase", 'SET search_path TO "GroceryCase"'),
    ("public", 'SET search_path TO "public"'),
])
def test_every_new_connection_sets_a_quoted_search_path(schema, expected):
    """The pool runs this hook for each new connection. The schema is quoted as an identifier."""
    engine = db.create_dsql_engine("abc123.dsql.us-east-1.on.aws", "admin", schema)
    try:
        # Call only our hook: SQLAlchemy registers its own connect hooks too, and they need a real driver.
        hooks = [fn for fn in engine.pool.dispatch.connect if getattr(fn, "__name__", "") == "set_search_path"]
        assert len(hooks) == 1
        connection = RecordingConnection()
        hooks[0](connection, None)
        assert connection.recorded.statements == [expected]
        assert connection.recorded.closed
    finally:
        engine.dispose()


# ----------------------------- engine settings -------------------------------- #
def test_engine_connects_through_the_connector_with_autocommit(monkeypatch):
    """The creator hands the host, user and autocommit=True to the connector, which makes the IAM token."""
    import aurora_dsql_psycopg as dsql

    seen = {}

    class StopHere(Exception):
        pass

    def fake_connect(**kwargs):
        seen.update(kwargs)
        raise StopHere

    monkeypatch.setattr(dsql, "connect", fake_connect)
    engine = db.create_dsql_engine("abc123.dsql.us-east-1.on.aws", "grocery_app", "grocery")
    try:
        with pytest.raises(StopHere):
            engine.raw_connection()
    finally:
        engine.dispose()
    assert seen == {"host": "abc123.dsql.us-east-1.on.aws", "user": "grocery_app", "autocommit": True}


def test_pool_settings_match_what_the_documentation_promises():
    """README: connections are recycled before the 60-minute limit; idle ones are checked; the pool never overflows."""
    engine = db.create_dsql_engine("abc123.dsql.us-east-1.on.aws", "admin", "public")
    try:
        pool = engine.pool
        assert pool._recycle == 3300 and pool._recycle < 3600  # seconds; the connection limit is 60 minutes
        assert pool._pre_ping is True
        assert pool._max_overflow == 0
        assert pool.size() == 10
    finally:
        engine.dispose()
