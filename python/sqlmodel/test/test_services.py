# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Unit tests for the inventory operations, on in-memory SQLite. They check the logic (stock,
ledger, loyalty points, expiry) and not Aurora DSQL behavior, which test/test_integration.py
covers. No AWS credentials, network or cluster are needed. Run with:

    pytest test/test_services.py
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlmodel import select

from src import services
from src.models import Customer, InventoryTransaction, Order, Product, ProductUpdate


def test_place_order_deducts_stock_and_writes_ledger(session, product, customer):
    order = services.place_order(session, customer.id, product.id, 3)
    session.commit()

    assert order.total_amount == Decimal("14.97")
    assert session.get(Product, product.id).stock_quantity == 7
    assert session.get(Customer, customer.id).loyalty_points == 14
    sale = session.exec(select(InventoryTransaction).where(InventoryTransaction.order_id == order.id)).one()
    assert sale.transaction_type == "sale"
    assert sale.quantity_change == -3
    assert sale.product_id == product.id


def test_oversell_is_refused_and_stock_is_unchanged(session, product, customer):
    with pytest.raises(services.InsufficientStock):
        services.place_order(session, customer.id, product.id, 11)
    session.rollback()
    assert session.get(Product, product.id).stock_quantity == 10
    assert session.exec(select(Order)).all() == []


def test_expired_or_unavailable_product_cannot_be_sold(session, supplier, customer, make_product):
    old = services.create_product(
        session, make_product(supplier.id, expiration_date=date.today() - timedelta(days=1))
    )
    with pytest.raises(services.ProductUnavailable):
        services.place_order(session, customer.id, old.id, 1)


def test_product_marked_unavailable_cannot_be_sold(session, supplier, customer, make_product):
    hidden = services.create_product(session, make_product(supplier.id, is_available=False))
    session.commit()
    with pytest.raises(services.ProductUnavailable):
        services.place_order(session, customer.id, hidden.id, 1)
    session.rollback()
    assert session.get(Product, hidden.id).stock_quantity == 10  # untouched


def test_get_product_by_sku(session, product):
    found = services.get_product_by_sku(session, product.sku)
    assert found.id == product.id
    with pytest.raises(services.NotFound, match="NO-SUCH-SKU"):
        services.get_product_by_sku(session, "NO-SUCH-SKU")


def test_unknown_ids(session, product, customer):
    import uuid

    with pytest.raises(services.NotFound):
        services.place_order(session, uuid.uuid4(), product.id, 1)
    with pytest.raises(services.NotFound):
        services.place_order(session, customer.id, uuid.uuid4(), 1)


def test_restock_adds_stock_and_ledger_entry(session, product):
    services.restock_product(session, product.id, 25, notes="delivery")
    session.commit()
    assert session.get(Product, product.id).stock_quantity == 35
    kinds = [t.transaction_type for t in session.exec(select(InventoryTransaction))]
    assert kinds.count("restock") == 2  # opening stock + delivery


def test_update_product_revalidates_price_against_cost(session, product):
    updated = services.update_product(session, product.id, ProductUpdate(price=Decimal("6.00")))
    assert updated.price == Decimal("6.00")
    with pytest.raises(Exception):
        services.update_product(session, product.id, ProductUpdate(price=Decimal("1.00")))


def test_low_stock_and_summary(session, supplier, make_product):
    services.create_product(session, make_product(supplier.id, stock_quantity=2, reorder_level=5))
    services.create_product(session, make_product(supplier.id, stock_quantity=50, reorder_level=5))
    session.commit()
    assert len(services.list_low_stock(session)) == 1
    summary = services.inventory_summary(session)
    assert summary["dairy"]["units"] == 52


def test_expire_stock_sweeps_only_expired_products_in_batches(engine, session, supplier, make_product):
    for _ in range(5):
        services.create_product(
            session, make_product(supplier.id, expiration_date=date.today() - timedelta(days=2))
        )
    not_yet_expired = services.create_product(
        session, make_product(supplier.id, expiration_date=date.today() + timedelta(days=10))
    )
    no_expiry = services.create_product(session, make_product(supplier.id))
    already_empty = services.create_product(
        session,
        make_product(supplier.id, stock_quantity=0, expiration_date=date.today() - timedelta(days=5)),
    )
    session.commit()

    assert services.expire_stock(engine, batch_size=2) == 5  # three batches: 2 + 2 + 1
    session.expire_all()

    assert session.get(Product, not_yet_expired.id).stock_quantity == 10
    assert session.get(Product, no_expiry.id).stock_quantity == 10
    expired = session.exec(
        select(InventoryTransaction).where(InventoryTransaction.transaction_type == "expired")
    ).all()
    assert len(expired) == 5
    assert all(row.quantity_change == -10 for row in expired)
    assert already_empty.id not in {row.product_id for row in expired}  # nothing left to write off
    assert services.expire_stock(engine, batch_size=2) == 0  # a second sweep finds nothing


def test_loyalty_points_and_restock_ledger(session, product, customer):
    services.place_order(session, customer.id, product.id, 2)  # 2 x 4.99 = 9.98 -> 9 points
    services.restock_product(session, product.id, 5)
    session.commit()
    assert session.get(Customer, customer.id).loyalty_points == 9
    ledger = [(t.transaction_type, t.quantity_change) for t in session.exec(select(InventoryTransaction))]
    assert ("restock", 5) in ledger and ("sale", -2) in ledger


def test_low_stock_boundary_is_inclusive(session, supplier, make_product):
    services.create_product(session, make_product(supplier.id, stock_quantity=5, reorder_level=5))
    services.create_product(session, make_product(supplier.id, stock_quantity=6, reorder_level=5))
    session.commit()
    assert [p.stock_quantity for p in services.list_low_stock(session)] == [5]


# ----------------------------- error paths ------------------------------------ #
def test_creating_a_product_for_an_unknown_supplier_is_refused(session, make_product):
    import uuid

    with pytest.raises(services.NotFound, match="supplier"):
        services.create_product(session, make_product(uuid.uuid4()))


def test_updating_an_unknown_product_is_refused(session):
    import uuid

    with pytest.raises(services.NotFound, match="product"):
        services.update_product(session, uuid.uuid4(), ProductUpdate(name="Ghost"))


@pytest.mark.parametrize("quantity", [0, -1, -50])
def test_restocking_needs_a_positive_quantity(session, product, quantity):
    with pytest.raises(ValueError, match="positive"):
        services.restock_product(session, product.id, quantity)
    session.rollback()
    assert session.get(Product, product.id).stock_quantity == 10  # nothing changed


def test_restocking_an_unknown_product_is_refused_and_writes_no_ledger_row(session):
    import uuid

    with pytest.raises(services.NotFound, match="product"):
        services.restock_product(session, uuid.uuid4(), 5)
    session.rollback()
    assert session.exec(select(InventoryTransaction)).all() == []


# ----------------------------- details the mutation sweep found untested ------ #
def test_create_functions_write_to_the_database_straight_away(session, supplier, make_product):
    """flush() sends the INSERT inside the transaction, so a constraint violation surfaces here and not at commit."""
    from src.models import CustomerCreate, SupplierCreate

    second = services.create_supplier(
        session, SupplierCreate(name="Second Farm", contact_email="b@farms.example.com", contact_phone="2")
    )
    assert second not in session.new  # flushed inside the call, not left pending until the commit
    product = services.create_product(session, make_product(supplier.id))
    assert product not in session.new
    customer = services.create_customer(
        session, CustomerCreate(first_name="Zed", last_name="Q", email="zed@example.com", phone="1")
    )
    assert customer not in session.new and not session.new


def test_update_product_writes_the_change_straight_away(session, product):
    services.update_product(session, product.id, ProductUpdate(name="Renamed"))
    assert not session.dirty  # flushed, not left pending


def test_inventory_summary_reports_the_stock_value(session, supplier, make_product):
    services.create_product(session, make_product(supplier.id, stock_quantity=2, price=Decimal("4.99"), cost=Decimal("1")))
    services.create_product(session, make_product(supplier.id, stock_quantity=50, price=Decimal("4.99"), cost=Decimal("1")))
    session.commit()
    row = services.inventory_summary(session)["dairy"]
    assert row["products"] == 2 and row["units"] == 52
    assert abs(row["value"] - Decimal("259.48")) < Decimal("0.001")  # 52 units x 4.99


def test_restock_returns_the_quantity_and_accepts_a_single_unit(session, product):
    assert services.restock_product(session, product.id, 1) == 1
    session.commit()
    assert session.get(Product, product.id).stock_quantity == 11


def test_the_expiry_batch_stays_inside_the_transaction_limit():
    """Two rows change per expired product (the product and its ledger row). The limit is 3,000 rows."""
    assert services.EXPIRY_BATCH_SIZE == 500
    assert services.EXPIRY_BATCH_SIZE * 2 < 3000


def test_the_last_unit_of_expired_stock_is_written_off(engine, session, supplier, make_product):
    services.create_product(
        session, make_product(supplier.id, stock_quantity=1, expiration_date=date.today() - timedelta(days=1))
    )
    session.commit()
    assert services.expire_stock(engine) == 1
