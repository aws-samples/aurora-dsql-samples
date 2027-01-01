# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Grocery inventory operations. Every function takes a Session, so the caller decides the
transaction boundary (see src.retry.run_in_transaction).

Stock is never read, changed in Python and written back. It is changed with a single
conditional UPDATE, so the "enough stock?" check and the deduction are one atomic step
and stock cannot go negative even when many orders hit the same product at once.
"""

import uuid
from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional

from sqlalchemy import func, update
from sqlmodel import Session, col, select

from src.models import (
    Customer,
    CustomerCreate,
    InventoryTransaction,
    Order,
    OrderCreate,
    Product,
    ProductCreate,
    ProductUpdate,
    Supplier,
    SupplierCreate,
)


class GroceryError(Exception):
    """Base class for expected business errors. These are not retried."""


class NotFound(GroceryError):
    pass


class InsufficientStock(GroceryError):
    pass


class ProductUnavailable(GroceryError):
    pass


# --------------------------------------------------------------------------- #
# Create
# --------------------------------------------------------------------------- #
def create_supplier(session: Session, data: SupplierCreate) -> Supplier:
    supplier = Supplier.model_validate(data)  # validation runs here
    session.add(supplier)
    session.flush()
    return supplier


def create_product(session: Session, data: ProductCreate) -> Product:
    if session.get(Supplier, data.supplier_id) is None:
        raise NotFound(f"supplier {data.supplier_id} not found")
    product = Product.model_validate(data)
    session.add(product)
    session.flush()
    if product.stock_quantity:
        session.add(
            InventoryTransaction(
                product_id=product.id,
                transaction_type="restock",
                quantity_change=product.stock_quantity,
                notes="opening stock",
            )
        )
    return product


def create_customer(session: Session, data: CustomerCreate) -> Customer:
    customer = Customer.model_validate(data)
    session.add(customer)
    session.flush()
    return customer


# --------------------------------------------------------------------------- #
# Read
# --------------------------------------------------------------------------- #
def get_product_by_sku(session: Session, sku: str) -> Product:
    product = session.exec(select(Product).where(Product.sku == sku)).first()
    if product is None:
        raise NotFound(f"product {sku} not found")
    return product


def list_low_stock(session: Session) -> List[Product]:
    statement = (
        select(Product)
        .where(col(Product.stock_quantity) <= col(Product.reorder_level))
        .where(col(Product.is_available).is_(True))
        .order_by(col(Product.stock_quantity))
    )
    return list(session.exec(statement))


def inventory_summary(session: Session) -> Dict[str, Dict[str, object]]:
    """Units on hand and stock value (at selling price) per category."""
    statement = select(
        Product.category,
        func.count(),
        func.sum(Product.stock_quantity),
        func.sum(Product.stock_quantity * Product.price),
    ).group_by(Product.category)
    return {
        category: {"products": count, "units": int(units or 0), "value": Decimal(value or 0)}
        for category, count, units, value in session.exec(statement)
    }


# --------------------------------------------------------------------------- #
# Update
# --------------------------------------------------------------------------- #
def update_product(session: Session, product_id: uuid.UUID, changes: ProductUpdate) -> Product:
    product = session.get(Product, product_id)
    if product is None:
        raise NotFound(f"product {product_id} not found")
    values = changes.model_dump(exclude_unset=True)
    # Re-validate the merged result so the price >= cost rule still applies.
    merged = {**product.model_dump(), **values}
    Product.model_validate(merged)
    for field_name, value in values.items():
        setattr(product, field_name, value)
    session.add(product)
    session.flush()
    return product


def restock_product(session: Session, product_id: uuid.UUID, quantity: int, notes: str = "") -> int:
    if quantity <= 0:
        raise ValueError("restock quantity must be positive")
    result = session.execute(
        update(Product)
        .where(col(Product.id) == product_id)
        .values(stock_quantity=Product.stock_quantity + quantity)
    )
    if result.rowcount == 0:
        raise NotFound(f"product {product_id} not found")
    session.add(
        InventoryTransaction(
            product_id=product_id,
            transaction_type="restock",
            quantity_change=quantity,
            notes=notes or None,
        )
    )
    return quantity


def place_order(session: Session, customer_id: uuid.UUID, product_id: uuid.UUID, quantity: int) -> Order:
    """Deduct stock, record the order and the ledger entry, and award loyalty points."""
    request = OrderCreate(customer_id=customer_id, product_id=product_id, quantity=quantity)

    customer = session.get(Customer, request.customer_id)
    if customer is None:
        raise NotFound(f"customer {customer_id} not found")
    product = session.get(Product, request.product_id)
    if product is None:
        raise NotFound(f"product {product_id} not found")
    if not product.is_available or (product.expiration_date and product.expiration_date < date.today()):
        raise ProductUnavailable(f"{product.sku} is not available for sale")

    # One conditional UPDATE: the stock check and the deduction cannot be separated.
    deducted = session.execute(
        update(Product)
        .where(col(Product.id) == request.product_id, col(Product.stock_quantity) >= request.quantity)
        .values(stock_quantity=Product.stock_quantity - request.quantity)
    )
    if deducted.rowcount == 0:
        raise InsufficientStock(f"not enough stock of {product.sku} for {request.quantity} unit(s)")

    total = (product.price * request.quantity).quantize(Decimal("0.01"))
    order = Order(
        customer_id=request.customer_id,
        product_id=request.product_id,
        quantity=request.quantity,
        unit_price=product.price,
        total_amount=total,
    )
    session.add(order)
    session.flush()
    session.add(
        InventoryTransaction(
            product_id=request.product_id,
            transaction_type="sale",
            quantity_change=-request.quantity,
            order_id=order.id,
        )
    )
    session.execute(
        update(Customer)
        .where(col(Customer.id) == request.customer_id)
        .values(loyalty_points=Customer.loyalty_points + int(total))  # 1 point per dollar
    )
    return order


# --------------------------------------------------------------------------- #
# Expiry sweep
# --------------------------------------------------------------------------- #
# Aurora DSQL limits one transaction to 3,000 modified rows and 10 MiB. Each expired
# product changes two rows (the product and its ledger entry), so 500 stays well inside.
EXPIRY_BATCH_SIZE = 500


def expire_batch(session: Session, today: date, batch_size: int = EXPIRY_BATCH_SIZE) -> int:
    products = session.exec(
        select(Product)
        .where(col(Product.expiration_date) < today, col(Product.stock_quantity) > 0)
        .limit(batch_size)
    ).all()
    for product in products:
        session.add(
            InventoryTransaction(
                product_id=product.id,
                transaction_type="expired",
                quantity_change=-product.stock_quantity,
                notes=f"expired {product.expiration_date}",
            )
        )
        session.execute(
            update(Product).where(col(Product.id) == product.id).values(stock_quantity=0)
        )
    return len(products)


def expire_stock(engine, today: Optional[date] = None, batch_size: int = EXPIRY_BATCH_SIZE) -> int:
    """Zero out expired stock in bounded batches, each in its own transaction."""
    from src.retry import run_in_transaction

    today = today or date.today()
    total = 0
    while True:
        done = run_in_transaction(engine, lambda s: expire_batch(s, today, batch_size))
        total += done
        if done < batch_size:  # an empty or short batch means nothing is left
            return total
