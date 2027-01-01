# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Aurora DSQL engine and table creation for SQLModel.

Engine
    The Aurora DSQL connector for Python (psycopg flavour) mints and refreshes the IAM
    token for every new connection. The engine runs in AUTOCOMMIT because Aurora DSQL
    has no SAVEPOINT, which SQLAlchemy's psycopg dialect uses while initialising.

    AUTOCOMMIT means every statement commits on its own. A Session opened on this engine
    therefore gives you NO multi-statement atomicity. Use transaction_engine() for
    anything that must commit or roll back as a unit.

Tables
    The DDL is compiled from the SQLModel metadata, so the models stay the single
    source of truth. Aurora DSQL runs one DDL statement per transaction, so each
    statement is executed on its own. Indexes must be created with CREATE INDEX ASYNC.
"""

import os
import re
from typing import List, Optional, Tuple

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.schema import CreateIndex, CreateTable
from sqlmodel import SQLModel, create_engine

# Importing the models registers every table on SQLModel.metadata. ddl_statements()
# depends on that, so the import is intentional even though the name is never used here.
import src.models  # noqa: F401

ADMIN_USER = "admin"
DEFAULT_APP_SCHEMA = "grocery"
# Schema names end up inside SQL (SET search_path, CREATE SCHEMA), so only plain identifiers
# are accepted. This stops injection through the CLUSTER_SCHEMA environment variable.
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def get_required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable {name}")
    return value


def resolve_schema(user: str) -> str:
    """CLUSTER_SCHEMA wins. Otherwise admin uses 'public' and any other role uses 'grocery'."""
    default = "public" if user == ADMIN_USER else DEFAULT_APP_SCHEMA
    schema = os.environ.get("CLUSTER_SCHEMA") or default  # an empty value falls back to the default
    if not _IDENTIFIER.match(schema):
        raise ValueError(f"Invalid schema name: {schema!r}")
    return schema


def create_dsql_engine(
    endpoint: Optional[str] = None, user: Optional[str] = None, schema: Optional[str] = None
) -> Engine:
    """AUTOCOMMIT engine: right for DDL and single statements, wrong for multi-statement
    transactions. Wrap it with transaction_engine() for those."""
    # Imported here so the models, DDL generation and unit tests do not need the connector.
    import aurora_dsql_psycopg as dsql
    from psycopg import sql

    endpoint = endpoint or get_required_env("CLUSTER_ENDPOINT")
    user = user or get_required_env("CLUSTER_USER")
    schema = schema or resolve_schema(user)
    if not _IDENTIFIER.match(schema):
        raise ValueError(f"Invalid schema name: {schema!r}")

    engine = create_engine(
        "postgresql+psycopg://",
        creator=lambda: dsql.connect(host=endpoint, user=user, autocommit=True),
        isolation_level="AUTOCOMMIT",
        pool_pre_ping=True,  # replace a connection that Aurora DSQL closed while it sat idle
        pool_size=10,
        max_overflow=0,  # never open extra connections: each one costs a token and a TLS handshake
        pool_recycle=3300,  # recycle before the 60-minute connection limit
    )

    # Runs for every new connection, so any connection from the pool, not just the first,
    # resolves unqualified table names in the target schema. The name was validated above and
    # is quoted as an identifier here.
    @event.listens_for(engine, "connect")
    def set_search_path(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
        cursor.close()

    return engine


def transaction_engine(engine: Engine) -> Engine:
    """Same pool, but each checkout runs a real transaction instead of autocommit."""
    return engine.execution_options(isolation_level="REPEATABLE READ")


# --------------------------------------------------------------------------- #
# Table creation
# --------------------------------------------------------------------------- #
def ddl_statements(dialect=None) -> List[Tuple[str, str]]:
    """Return (kind, sql) pairs: every table in dependency order, then every index."""
    if dialect is None:
        from sqlalchemy.dialects import postgresql

        dialect = postgresql.dialect()

    tables, indexes = [], []
    for table in SQLModel.metadata.sorted_tables:  # parents before children
        tables.append(("table", str(CreateTable(table, if_not_exists=True).compile(dialect=dialect)).strip()))
        for index in sorted(table.indexes, key=lambda i: i.name or ""):
            stmt = str(CreateIndex(index, if_not_exists=True).compile(dialect=dialect)).strip()
            # Aurora DSQL only builds secondary indexes asynchronously.
            stmt = re.sub(r"^CREATE (UNIQUE )?INDEX", lambda m: f"CREATE {m.group(1) or ''}INDEX ASYNC", stmt)
            indexes.append(("index", stmt))
    return tables + indexes


def ensure_schema(engine: Engine, schema: str) -> None:
    """Create the target schema and make new connections use it. Admin only: other roles
    get their schema from setup_app_user.sql."""
    if not _IDENTIFIER.match(schema):
        raise ValueError(f"Invalid schema name: {schema!r}")
    if schema != "public":
        with engine.connect() as conn:
            conn.exec_driver_sql(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
        engine.dispose()  # new connections pick up the schema through search_path


def create_tables(engine: Engine, verbose: bool = True) -> None:
    """Create tables, then indexes, one statement at a time, waiting for each index build.

    Whoever runs this owns the tables it creates. A non-admin role that has CREATE on its
    schema therefore owns, and can alter or drop, the tables it creates itself. That is a
    convenience. For stricter least privilege, create the tables as admin with
    python -m src.setup_tables and give the role data access only.
    """
    with engine.connect() as conn:  # AUTOCOMMIT: every statement is its own transaction
        if conn.exec_driver_sql("SELECT current_schema()").scalar() is None:
            raise RuntimeError(
                "The target schema does not exist. Run src/setup_app_user.sql as admin first, "
                "or run as admin so the schema is created for you."
            )
        for kind, statement in ddl_statements():
            result = conn.exec_driver_sql(statement)
            if kind == "index" and result.returns_rows:
                row = result.fetchone()
                if row is not None:
                    job_id = row[0]
                    outcome = conn.exec_driver_sql("CALL sys.wait_for_job(%s)", (job_id,))
                    done = outcome.fetchone() if outcome.returns_rows else None
                    if done is not None and done._mapping.get("succeeded") is False:
                        raise RuntimeError(
                            f"Index build failed: {statement}. Drop the index and re-run."
                        )
            if verbose:
                print(f"  {kind}: {statement.splitlines()[0]}")


def drop_tables(engine: Engine) -> None:
    """Drop every demo table, children first. The cluster and the schema are untouched.
    Dropping needs the table owner, which is admin if admin created them."""
    with engine.connect() as conn:
        for table in reversed(SQLModel.metadata.sorted_tables):
            conn.exec_driver_sql(f'DROP TABLE IF EXISTS "{table.name}"')


def inspect_target(engine: Engine) -> dict:
    """Read-only. Who am I, where will tables go, what already exists, and what do the demo tables hold."""
    demo = [t.name for t in SQLModel.metadata.sorted_tables]
    with engine.connect() as conn:
        info = {
            "user": conn.exec_driver_sql("SELECT current_user").scalar(),
            "schema": conn.exec_driver_sql("SELECT current_schema()").scalar(),
            "schemas": [r[0] for r in conn.exec_driver_sql(
                "SELECT schema_name FROM information_schema.schemata "
                "WHERE left(schema_name, 3) <> 'pg_' AND schema_name NOT IN ('information_schema','sys') ORDER BY 1")],
            "tables": [f"{r[0]}.{r[1]}" for r in conn.exec_driver_sql(
                "SELECT table_schema, table_name FROM information_schema.tables "
                "WHERE left(table_schema, 3) <> 'pg_' AND table_schema NOT IN ('information_schema','sys') "
                "AND table_type='BASE TABLE' ORDER BY 1,2")],
            "demo_rows": {},
        }
        current = info["schema"]
        existing = {t.split(".", 1)[1] for t in info["tables"] if t.startswith(f"{current}.")}
        for name in demo:
            if name in existing:  # name comes from SQLModel.metadata, never from user input
                info["demo_rows"][name] = conn.exec_driver_sql(f'SELECT count(*) FROM "{name}"').scalar()
    return info
