# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Unit tests for the SQLModel classes: validation rules, and the shape of the tables they map to.
No AWS credentials, network or cluster are needed. Run with:

    pytest test/test_models.py
"""

import uuid
from decimal import Decimal

import pytest
from pydantic import ValidationError

from src.models import (
    Customer, InventoryTransaction, Order, OrderCreate, Product, ProductCreate, ProductUpdate, Supplier,
)

SUPPLIER_ID = uuid.uuid4()
VALID = dict(
    name="Milk", category="dairy", sku="DRY-001", price="4.99", cost="2.80",
    stock_quantity=5, supplier_id=SUPPLIER_ID,
)


def test_valid_product_validates_through_the_table_model():
    assert Product.model_validate(VALID).price == Decimal("4.99")


@pytest.mark.parametrize(
    "override",
    [
        {"stock_quantity": -1},
        {"category": "toys"},
        {"price": "1.00"},          # below cost
        {"name": "x" * 151},
        {"sku": "ab"},
    ],
)
def test_invalid_product_is_rejected(override):
    with pytest.raises(ValidationError):
        Product.model_validate({**VALID, **override})


def test_table_model_constructor_does_not_validate():
    """Documents SQLModel's behaviour: table=True models skip validation in __init__."""
    assert Product(**{**VALID, "stock_quantity": -1}).stock_quantity == -1


def test_create_schema_validates_on_construction():
    with pytest.raises(ValidationError):
        ProductCreate(**{**VALID, "stock_quantity": -1})


def test_email_pattern():
    with pytest.raises(ValidationError):
        Supplier.model_validate(dict(name="a", contact_email="nope", contact_phone="1"))
    with pytest.raises(ValidationError):
        Customer.model_validate(dict(first_name="a", last_name="b", email="x@y", phone="1"))


def test_order_quantity_bounds():
    ids = dict(customer_id=uuid.uuid4(), product_id=uuid.uuid4())
    for bad in (0, -1, 101):
        with pytest.raises(ValidationError):
            OrderCreate(quantity=bad, **ids)
    assert OrderCreate(quantity=1, **ids).quantity == 1


# ----------------------------- table structure -------------------------------- #
def tables():
    from sqlmodel import SQLModel

    return {t.name: t for t in SQLModel.metadata.sorted_tables}


def test_the_expected_tables_exist():
    assert set(tables()) == {"supplier", "product", "customer", "customer_order", "inventory_transaction"}


def test_every_table_has_a_single_uuid_primary_key_with_both_defaults():
    from sqlalchemy.dialects import postgresql

    for name, table in tables().items():
        keys = list(table.primary_key.columns)
        assert [k.name for k in keys] == ["id"], name
        assert str(keys[0].type.compile(dialect=postgresql.dialect())) == "UUID", name
        assert keys[0].default is not None, f"{name}: no client-side uuid default"
        assert "gen_random_uuid" in str(keys[0].server_default.arg), f"{name}: no server-side default"


def test_foreign_keys_point_at_the_right_parents():
    found = {
        (name, fk.parent.name): fk.target_fullname
        for name, table in tables().items()
        for fk in table.foreign_keys
    }
    assert found == {
        ("product", "supplier_id"): "supplier.id",
        ("customer_order", "customer_id"): "customer.id",
        ("customer_order", "product_id"): "product.id",
        ("inventory_transaction", "product_id"): "product.id",
        ("inventory_transaction", "order_id"): "customer_order.id",
    }


def test_no_foreign_key_cascades():
    """ON DELETE NO ACTION is the default and is deliberate: see the note in src/models.py."""
    for table in tables().values():
        for fk in table.foreign_keys:
            assert fk.ondelete is None and fk.onupdate is None, fk


def test_unique_columns():
    def unique_columns(table):
        return {c.name for c in table.columns if c.unique} | {
            c.name for con in table.constraints if con.__class__.__name__ == "UniqueConstraint" for c in con.columns
        }

    assert "sku" in unique_columns(tables()["product"])
    assert "email" in unique_columns(tables()["customer"])


def test_declared_indexes():
    names = {index.name for table in tables().values() for index in table.indexes}
    assert names == {
        "ix_product_expiration_date",
        "ix_product_supplier_id",
        "ix_customer_order_customer_id",
        "ix_customer_order_product_id",
        "ix_inventory_transaction_product_id",
    }


def test_no_column_uses_a_postgres_enum_type():
    from sqlalchemy import Enum

    for table in tables().values():
        for column in table.columns:
            assert not isinstance(column.type, Enum), f"{table.name}.{column.name}"


def test_timestamps_are_timezone_aware():
    for name, table in tables().items():
        for column in table.columns:
            if column.name in ("created_at", "updated_at"):
                assert column.type.timezone is True, f"{name}.{column.name}"


def test_relationships_are_registered():
    from sqlalchemy import inspect as sa_inspect

    from src.models import Customer, Order, Product, Supplier

    assert set(sa_inspect(Supplier).relationships.keys()) == {"products"}
    assert set(sa_inspect(Product).relationships.keys()) == {"supplier"}
    assert set(sa_inspect(Customer).relationships.keys()) == {"orders"}
    assert set(sa_inspect(Order).relationships.keys()) == {"customer", "product"}


def test_updates_cannot_change_stock_directly():
    """Stock moves only through restock, sale and expiry, so every change leaves a ledger row."""
    from src.models import ProductUpdate

    assert "stock_quantity" not in ProductUpdate.model_fields


# ----------------------------- field limits, both edges ------------------------- #
PARENT = uuid.uuid4()
SUPPLIER = dict(name="A", contact_email="a@b.co", contact_phone="1")
PRODUCT = dict(name="Milk", category="dairy", sku="DRY-001", price="4.99", cost="2.80", supplier_id=PARENT)
CUSTOMER = dict(first_name="A", last_name="B", email="a@b.co", phone="1")
ORDER = dict(customer_id=PARENT, product_id=PARENT, quantity=1, unit_price="1.00", total_amount="1.00")
LEDGER = dict(product_id=PARENT, transaction_type="sale", quantity_change=-1)


def email(length):
    return "a" * (length - len("@b.co")) + "@b.co"


# (model, valid example, field, values that must be accepted, values that must be rejected)
LIMITS = [
    (Supplier, SUPPLIER, "name", ["x", "x" * 150], ["", "x" * 151]),
    (Supplier, SUPPLIER, "contact_phone", ["x" * 20], ["x" * 21]),
    (Supplier, SUPPLIER, "contact_email", [email(150)], [email(151)]),
    (Product, PRODUCT, "name", ["x", "x" * 150], ["", "x" * 151]),
    (Product, PRODUCT, "sku", ["abc", "x" * 30], ["ab", "x" * 31]),
    (Product, PRODUCT, "price", ["4.99", "999999.99", "2.80"], ["0", "-1", "1000000.00", "4.999"]),
    (Product, PRODUCT, "cost", ["0.01", "2.80"], ["0", "-1", "1000000.00", "1.999"]),
    (Product, PRODUCT, "stock_quantity", [0, 1], [-1]),
    (Product, PRODUCT, "reorder_level", [0, 1], [-1]),
    (ProductUpdate, {}, "name", ["x", "x" * 150], ["", "x" * 151]),
    (ProductUpdate, {}, "price", ["0.01", "999999.99"], ["0", "-1", "1000000.00", "1.001"]),
    (ProductUpdate, {}, "reorder_level", [0, 1], [-1]),
    (Customer, CUSTOMER, "first_name", ["x", "x" * 100], ["", "x" * 101]),
    (Customer, CUSTOMER, "last_name", ["x", "x" * 100], ["", "x" * 101]),
    (Customer, CUSTOMER, "phone", ["x" * 20], ["x" * 21]),
    (Customer, CUSTOMER, "email", [email(150)], [email(151)]),
    (Customer, CUSTOMER, "loyalty_points", [0, 1], [-1]),
    (Order, ORDER, "quantity", [1, 100], [0, 101]),
    (Order, ORDER, "unit_price", ["0.01", "999999.99"], ["0", "1000000.00", "1.001"]),
    (Order, ORDER, "total_amount", ["0.01", "99999999.99"], ["0", "100000000.00", "1.001"]),
    (InventoryTransaction, LEDGER, "notes", ["", "x" * 500], ["x" * 501]),
]


@pytest.mark.parametrize("model, example, field, good, bad", LIMITS, ids=[f"{m.__name__}.{f}" for m, _, f, _, _ in LIMITS])
def test_each_field_accepts_its_limits_and_rejects_values_beyond_them(model, example, field, good, bad):
    for value in good:
        model.model_validate({**example, field: value})
    for value in bad:
        with pytest.raises(ValidationError):
            model.model_validate({**example, field: value})


def test_new_records_start_with_sensible_defaults():
    assert Supplier.model_validate(SUPPLIER).is_active is True
    assert Customer.model_validate(CUSTOMER).membership_tier == "basic"
    assert Customer.model_validate(CUSTOMER).loyalty_points == 0
    product = Product.model_validate(PRODUCT)
    assert (product.stock_quantity, product.reorder_level, product.is_available) == (0, 10, True)
    assert Order.model_validate(ORDER).status == "completed"


@pytest.mark.parametrize("field, value", [("membership_tier", "platinum")])
def test_literal_fields_reject_unknown_values(field, value):
    with pytest.raises(ValidationError):
        Customer.model_validate({**CUSTOMER, field: value})
