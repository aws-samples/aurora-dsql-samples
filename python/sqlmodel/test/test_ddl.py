# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Unit tests for the DDL compiled from the SQLModel metadata. Nothing is sent anywhere: the
statements are only compiled. Run with:

    pytest test/test_ddl.py
"""

import re

from src.db import ddl_statements


def statements():
    return ddl_statements()


def test_tables_come_before_indexes_and_parents_before_children():
    kinds = [kind for kind, _ in statements()]
    assert kinds == sorted(kinds, key=lambda k: k != "table")  # all tables first

    names = [re.search(r'CREATE TABLE IF NOT EXISTS (\w+)', sql).group(1) for kind, sql in statements() if kind == "table"]
    assert names.index("supplier") < names.index("product")
    assert names.index("product") < names.index("customer_order")
    assert names.index("customer") < names.index("customer_order")
    assert names.index("customer_order") < names.index("inventory_transaction")


def test_every_index_is_async():
    indexes = [sql for kind, sql in statements() if kind == "index"]
    assert indexes
    for sql in indexes:
        assert re.match(r"CREATE (UNIQUE )?INDEX ASYNC IF NOT EXISTS", sql), sql


def test_foreign_keys_and_defaults_are_generated_from_the_models():
    joined = "\n".join(sql for _, sql in statements())
    assert "REFERENCES supplier (id)" in joined
    assert "REFERENCES customer_order (id)" in joined
    assert "DEFAULT gen_random_uuid()" in joined


def test_one_statement_each_and_no_savepoint():
    for _, sql in statements():
        assert sql.count(";") <= 1
        assert "SAVEPOINT" not in sql.upper()


def test_no_postgres_enum_types():
    assert "CREATE TYPE" not in "\n".join(sql for _, sql in statements())


def test_ddl_is_complete_without_importing_models_first():
    """ddl_statements must register the tables itself, not rely on the caller."""
    import pathlib, subprocess, sys

    root = pathlib.Path(__file__).resolve().parent.parent
    code = "from src.db import ddl_statements; print(len(ddl_statements()))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=root)
    assert int(out.stdout) == 10


def test_email_columns_have_a_length():
    joined = "\n".join(sql for _, sql in statements())
    assert "email VARCHAR(150)" in joined
    assert "contact_email VARCHAR(150)" in joined


def test_no_percent_signs_in_raw_sql():
    """exec_driver_sql hands SQL to psycopg, which reads every % as a placeholder."""
    import inspect

    from src import db

    source = inspect.getsource(db.inspect_target) + inspect.getsource(db.ensure_schema)
    assert "LIKE" not in source and "%" not in source
    for _, sql in statements():
        assert "%" not in sql


def test_ddl_can_be_compiled_for_another_dialect():
    """The default is PostgreSQL, but a dialect can be passed in. The statements keep their shape."""
    from sqlalchemy.dialects import sqlite

    other = ddl_statements(sqlite.dialect())
    assert [kind for kind, _ in other] == [kind for kind, _ in statements()]
    assert all(sql.startswith("CREATE") for _, sql in other)


# ----------------------------- exact column definitions ------------------------ #
# The generated DDL, line by line. A changed size, type, default or constraint fails here, so the
# schema that the README and the blog describe cannot drift without a test noticing.
EXPECTED_COLUMNS = {
    "customer": [
        "first_name VARCHAR(100) NOT NULL",
        "last_name VARCHAR(100) NOT NULL",
        "email VARCHAR(150) NOT NULL",
        "phone VARCHAR(20) NOT NULL",
        "membership_tier VARCHAR(20) NOT NULL",
        "id UUID DEFAULT gen_random_uuid() NOT NULL",
        "loyalty_points INTEGER NOT NULL",
        "created_at TIMESTAMP WITH TIME ZONE NOT NULL",
        "updated_at TIMESTAMP WITH TIME ZONE NOT NULL",
        "PRIMARY KEY (id)",
        "UNIQUE (email)",
    ],
    "supplier": [
        "name VARCHAR(150) NOT NULL",
        "contact_email VARCHAR(150) NOT NULL",
        "contact_phone VARCHAR(20) NOT NULL",
        "is_active BOOLEAN NOT NULL",
        "id UUID DEFAULT gen_random_uuid() NOT NULL",
        "created_at TIMESTAMP WITH TIME ZONE NOT NULL",
        "PRIMARY KEY (id)",
    ],
    "product": [
        "name VARCHAR(150) NOT NULL",
        "category VARCHAR(20) NOT NULL",
        "sku VARCHAR(30) NOT NULL",
        "price NUMERIC(8, 2) NOT NULL",
        "cost NUMERIC(8, 2) NOT NULL",
        "stock_quantity INTEGER NOT NULL",
        "reorder_level INTEGER NOT NULL",
        "expiration_date DATE",
        "is_available BOOLEAN NOT NULL",
        "supplier_id UUID NOT NULL",
        "id UUID DEFAULT gen_random_uuid() NOT NULL",
        "created_at TIMESTAMP WITH TIME ZONE NOT NULL",
        "updated_at TIMESTAMP WITH TIME ZONE NOT NULL",
        "PRIMARY KEY (id)",
        "UNIQUE (sku)",
        "FOREIGN KEY(supplier_id) REFERENCES supplier (id)",
    ],
    "customer_order": [
        "id UUID DEFAULT gen_random_uuid() NOT NULL",
        "customer_id UUID NOT NULL",
        "product_id UUID NOT NULL",
        "quantity INTEGER NOT NULL",
        "unit_price NUMERIC(8, 2) NOT NULL",
        "total_amount NUMERIC(10, 2) NOT NULL",
        "status VARCHAR(20) NOT NULL",
        "created_at TIMESTAMP WITH TIME ZONE NOT NULL",
        "PRIMARY KEY (id)",
        "FOREIGN KEY(customer_id) REFERENCES customer (id)",
        "FOREIGN KEY(product_id) REFERENCES product (id)",
    ],
    "inventory_transaction": [
        "id UUID DEFAULT gen_random_uuid() NOT NULL",
        "product_id UUID NOT NULL",
        "transaction_type VARCHAR(20) NOT NULL",
        "quantity_change INTEGER NOT NULL",
        "order_id UUID",
        "notes VARCHAR(500)",
        "created_at TIMESTAMP WITH TIME ZONE NOT NULL",
        "PRIMARY KEY (id)",
        "FOREIGN KEY(product_id) REFERENCES product (id)",
        "FOREIGN KEY(order_id) REFERENCES customer_order (id)",
    ],
}


def table_lines(sql):
    import re

    body = sql[sql.index("(") + 1 : sql.rindex(")")]
    return [re.sub(r"\s+", " ", part).strip() for part in re.split(r",\s*\n", body.strip()) if part.strip()]


def test_every_table_has_exactly_the_expected_columns_and_constraints():
    import re

    actual = {}
    for kind, sql in statements():
        if kind == "table":
            actual[re.search(r"CREATE TABLE IF NOT EXISTS (\w+)", sql).group(1)] = table_lines(sql)
    assert actual == EXPECTED_COLUMNS


def test_the_default_dialect_is_postgresql():
    """Without an argument the DDL is PostgreSQL's: UUID and TIMESTAMP WITH TIME ZONE are not generic types."""
    joined = "\n".join(sql for _, sql in statements())
    assert "UUID" in joined and "TIMESTAMP WITH TIME ZONE" in joined
