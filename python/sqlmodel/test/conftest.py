# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Shared fixtures for the unit tests: an in-memory SQLite engine and a few seeded rows."""

import uuid
from decimal import Decimal

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from src import services
from src.models import CustomerCreate, ProductCreate, SupplierCreate


@pytest.fixture()
def engine():
    """In-memory SQLite stand-in. It tests the logic, not Aurora DSQL behaviour."""
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    # SQLite cannot parse the PostgreSQL server default, so build a copy without it.
    metadata = SQLModel.metadata
    copy = type(metadata)()
    for table in metadata.sorted_tables:
        clone = table.to_metadata(copy)
        for column in clone.columns:
            column.server_default = None
    copy.create_all(engine)
    return engine


@pytest.fixture()
def session(engine):
    with Session(engine, expire_on_commit=False) as session:
        yield session


@pytest.fixture()
def supplier(session):
    row = services.create_supplier(
        session,
        SupplierCreate(name="Fresh Farms", contact_email="a@farms.example.com", contact_phone="555-0100"),
    )
    session.commit()
    return row


@pytest.fixture()
def make_product():
    """Factory for ProductCreate objects, so tests do not import from this module."""

    def build(supplier_id, **overrides):
        data = dict(
            name="Whole Milk",
            category="dairy",
            sku=f"DRY-{uuid.uuid4().hex[:6]}",
            price=Decimal("4.99"),
            cost=Decimal("2.80"),
            stock_quantity=10,
            reorder_level=3,
            supplier_id=supplier_id,
        )
        data.update(overrides)
        return ProductCreate(**data)

    return build


@pytest.fixture()
def product(session, supplier, make_product):
    row = services.create_product(session, make_product(supplier.id))
    session.commit()
    return row


@pytest.fixture()
def customer(session):
    row = services.create_customer(
        session,
        CustomerCreate(first_name="Ana", last_name="Lee", email="ana@example.com", phone="555-0200"),
    )
    session.commit()
    return row
