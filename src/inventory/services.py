import logging
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID
from django.db import IntegrityError, transaction
from catalog.selectors import get_product_by_id
from common.exceptions import ConflictDomainError, NotFoundDomainError, ValidationDomainError
from inventory.models import Stock, StockMovement

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StockLineItem:
    product_id: UUID
    quantity: int


def _ensure_and_lock_stock_for_product(product_id: UUID) -> Stock:
    """
    Verifies the product exists in catalog, ensures a 1-to-1 Stock row exists,
    and acquires a row-level FOR UPDATE lock. Must run inside transaction.atomic().
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("_ensure_and_lock_stock_for_product must run inside transaction.atomic().")

    product = get_product_by_id(product_id=product_id)
    stock = Stock.objects.select_for_update().select_related("product").filter(product_id=product.id).first()
    if stock is not None:
        return stock

    try:
        with transaction.atomic():
            Stock.objects.create(
                product_id=product.id,
                available_quantity=0,
                reserved_quantity=0,
            )
    except IntegrityError:
        pass

    return Stock.objects.select_for_update().select_related("product").get(product_id=product.id)


def _lock_stocks_in_order(items: Sequence[StockLineItem]) -> tuple[list[StockLineItem], dict[UUID, Stock]]:
    """
    Acquires FOR UPDATE locks on Stock rows in deterministic ascending product_id order
    to guarantee deadlock-free multi-item operations.
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Batch stock operations must be called inside transaction.atomic().")

    sorted_items = sorted(items, key=lambda item: str(item.product_id))
    product_ids = [item.product_id for item in sorted_items]

    locked_stocks = {
        stock.product_id: stock
        for stock in Stock.objects.select_for_update()
        .filter(product_id__in=product_ids)
        .order_by("product_id")
    }
    return sorted_items, locked_stocks


@transaction.atomic
def receive_stock(
    *,
    product_id: UUID,
    quantity: int,
    reference_id: str = "MANUAL",
    reason: str = "Stock received",
) -> Stock:
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
        raise ValidationDomainError("Received quantity must be greater than zero.")

    stock = _ensure_and_lock_stock_for_product(product_id)
    stock.available_quantity += quantity
    stock.save(update_fields=["available_quantity", "updated_at"])

    StockMovement.objects.create(
        stock=stock,
        movement_type=StockMovement.MovementType.RECEIVE,
        quantity_delta=quantity,
        available_after=stock.available_quantity,
        reserved_after=stock.reserved_quantity,
        reference_type=StockMovement.ReferenceType.MANUAL_RECEIPT,
        reference_id=reference_id,
        reason=reason,
    )
    logger.info(
        "Stock received",
        extra={
            "product_id": str(product_id),
            "quantity_delta": quantity,
            "available_after": stock.available_quantity,
            "reserved_after": stock.reserved_quantity,
        },
    )
    return stock


@transaction.atomic
def adjust_stock(
    *,
    product_id: UUID,
    quantity_delta: int,
    reference_id: str = "MANUAL",
    reason: str = "Manual stock adjustment",
) -> Stock:
    if isinstance(quantity_delta, bool) or not isinstance(quantity_delta, int) or quantity_delta == 0:
        raise ValidationDomainError("Adjustment delta cannot be zero.")

    stock = _ensure_and_lock_stock_for_product(product_id)
    new_available = stock.available_quantity + quantity_delta
    if new_available < 0:
        raise ConflictDomainError(
            f"Insufficient available stock for adjustment. Current: {stock.available_quantity}, delta: {quantity_delta}."
        )

    stock.available_quantity = new_available
    stock.save(update_fields=["available_quantity", "updated_at"])

    StockMovement.objects.create(
        stock=stock,
        movement_type=StockMovement.MovementType.ADJUST,
        quantity_delta=quantity_delta,
        available_after=stock.available_quantity,
        reserved_after=stock.reserved_quantity,
        reference_type=StockMovement.ReferenceType.MANUAL_ADJUSTMENT,
        reference_id=reference_id,
        reason=reason,
    )
    logger.info(
        "Stock adjusted",
        extra={
            "product_id": str(product_id),
            "quantity_delta": quantity_delta,
            "available_after": stock.available_quantity,
            "reserved_after": stock.reserved_quantity,
        },
    )
    return stock


def reserve_items(*, order_id: UUID, items: Sequence[StockLineItem]) -> None:
    """
    Must be called inside an active transaction.atomic().
    Sorts product IDs deterministically before acquiring FOR UPDATE locks to prevent deadlocks.
    """
    sorted_items, locked_stocks = _lock_stocks_in_order(items)

    for item in sorted_items:
        stock = locked_stocks.get(item.product_id)
        if stock is None or stock.available_quantity < item.quantity:
            available = 0 if stock is None else stock.available_quantity
            raise ConflictDomainError(
                f"Insufficient stock for product '{item.product_id}'. Available: {available}, requested: {item.quantity}."
            )

        stock.available_quantity -= item.quantity
        stock.reserved_quantity += item.quantity
        stock.save(update_fields=["available_quantity", "reserved_quantity", "updated_at"])

        StockMovement.objects.create(
            stock=stock,
            movement_type=StockMovement.MovementType.RESERVE,
            quantity_delta=-item.quantity,
            available_after=stock.available_quantity,
            reserved_after=stock.reserved_quantity,
            reference_type=StockMovement.ReferenceType.ORDER,
            reference_id=str(order_id),
            reason="Order stock reservation",
        )

    logger.info(
        "Stock reserved for order",
        extra={"order_id": str(order_id), "line_count": len(sorted_items)},
    )


def release_items(*, order_id: UUID, items: Sequence[StockLineItem], reason: str) -> None:
    """
    Must be called inside an active transaction.atomic() after locking the parent Order.
    Moves reserved_quantity back to available_quantity.
    """
    sorted_items, locked_stocks = _lock_stocks_in_order(items)

    for item in sorted_items:
        stock = locked_stocks.get(item.product_id)
        if stock is None:
            raise NotFoundDomainError(f"Stock record for product '{item.product_id}' not found.")
        if stock.reserved_quantity < item.quantity:
            raise ConflictDomainError(
                f"Corrupted reservation state for product '{item.product_id}': reserved={stock.reserved_quantity}, release={item.quantity}."
            )

        stock.reserved_quantity -= item.quantity
        stock.available_quantity += item.quantity
        stock.save(update_fields=["available_quantity", "reserved_quantity", "updated_at"])

        StockMovement.objects.create(
            stock=stock,
            movement_type=StockMovement.MovementType.RELEASE,
            quantity_delta=item.quantity,
            available_after=stock.available_quantity,
            reserved_after=stock.reserved_quantity,
            reference_type=StockMovement.ReferenceType.ORDER,
            reference_id=str(order_id),
            reason=reason,
        )

    logger.info(
        "Reserved stock released for order",
        extra={"order_id": str(order_id), "line_count": len(sorted_items), "reason": reason},
    )


def commit_items(*, order_id: UUID, items: Sequence[StockLineItem]) -> None:
    """
    Must be called inside an active transaction.atomic() upon payment confirmation.
    Permanently deducts reserved_quantity.
    """
    sorted_items, locked_stocks = _lock_stocks_in_order(items)

    for item in sorted_items:
        stock = locked_stocks.get(item.product_id)
        if stock is None:
            raise NotFoundDomainError(f"Stock record for product '{item.product_id}' not found.")
        if stock.reserved_quantity < item.quantity:
            raise ConflictDomainError(
                f"Corrupted reservation state for product '{item.product_id}': reserved={stock.reserved_quantity}, commit={item.quantity}."
            )

        stock.reserved_quantity -= item.quantity
        stock.save(update_fields=["reserved_quantity", "updated_at"])

        StockMovement.objects.create(
            stock=stock,
            movement_type=StockMovement.MovementType.COMMIT,
            quantity_delta=-item.quantity,
            available_after=stock.available_quantity,
            reserved_after=stock.reserved_quantity,
            reference_type=StockMovement.ReferenceType.ORDER,
            reference_id=str(order_id),
            reason="Order payment confirmed",
        )

    logger.info(
        "Reserved stock committed for order",
        extra={"order_id": str(order_id), "line_count": len(sorted_items)},
    )