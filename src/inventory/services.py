from uuid import UUID
from django.db import transaction
from common.exceptions import ConflictDomainError, NotFoundDomainError, ValidationDomainError
from inventory.models import Stock, StockMovement


def _lock_stock_for_product(product_id: UUID) -> Stock:
    try:
        return Stock.objects.select_for_update().get(product_id=product_id)
    except Stock.DoesNotExist as exc:
        raise NotFoundDomainError(f"Stock record for product '{product_id}' not found.") from exc


def initialize_stock(*, product_id: UUID) -> Stock:
    """Creates the initial 1-to-1 stock record for a newly created product."""
    stock, _ = Stock.objects.get_or_create(
        product_id=product_id,
        defaults={"available_quantity": 0, "reserved_quantity": 0},
    )
    return stock


@transaction.atomic
def receive_stock(
    *,
    product_id: UUID,
    quantity: int,
    reference_id: str = "MANUAL",
    reason: str = "Stock received",
) -> Stock:
    if quantity <= 0:
        raise ValidationDomainError("Received quantity must be greater than zero.")

    stock = _lock_stock_for_product(product_id)
    stock.available_quantity += quantity
    stock.save(update_fields=["available_quantity", "updated_at"])

    StockMovement.objects.create(
        stock=stock,
        movement_type=StockMovement.MovementType.RECEIVE,
        quantity_delta=quantity,
        available_after=stock.available_quantity,
        reserved_after=stock.reserved_quantity,
        reference_type="MANUAL_RECEIPT",
        reference_id=reference_id,
        reason=reason,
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
    if quantity_delta == 0:
        raise ValidationDomainError("Adjustment delta cannot be zero.")

    stock = _lock_stock_for_product(product_id)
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
        reference_type="MANUAL_ADJUSTMENT",
        reference_id=reference_id,
        reason=reason,
    )
    return stock


def reserve_items(*, order_id: UUID, items: list[tuple[UUID, int]]) -> None:
    """
    Must be called inside an active transaction.atomic().
    Sorts product IDs deterministically before acquiring FOR UPDATE locks to prevent deadlocks.
    """
    sorted_items = sorted(items, key=lambda pair: str(pair[0]))
    product_ids = [pid for pid, _ in sorted_items]

    locked_stocks = {
        s.product_id: s
        for s in Stock.objects.select_for_update()
        .filter(product_id__in=product_ids)
        .order_by("product_id")
    }

    for product_id, qty in sorted_items:
        stock = locked_stocks.get(product_id)
        if stock is None:
            raise NotFoundDomainError(f"Stock record for product '{product_id}' not found.")
        if stock.available_quantity < qty:
            raise ConflictDomainError(
                f"Insufficient stock for product '{product_id}'. Available: {stock.available_quantity}, requested: {qty}."
            )

        stock.available_quantity -= qty
        stock.reserved_quantity += qty
        stock.save(update_fields=["available_quantity", "reserved_quantity", "updated_at"])

        StockMovement.objects.create(
            stock=stock,
            movement_type=StockMovement.MovementType.RESERVE,
            quantity_delta=-qty,
            available_after=stock.available_quantity,
            reserved_after=stock.reserved_quantity,
            reference_type="ORDER",
            reference_id=str(order_id),
            reason="Order stock reservation",
        )


def release_items(*, order_id: UUID, items: list[tuple[UUID, int]], reason: str) -> None:
    """
    Must be called inside an active transaction.atomic() after locking the parent Order.
    Moves reserved_quantity back to available_quantity.
    """
    sorted_items = sorted(items, key=lambda pair: str(pair[0]))
    product_ids = [pid for pid, _ in sorted_items]

    locked_stocks = {
        s.product_id: s
        for s in Stock.objects.select_for_update()
        .filter(product_id__in=product_ids)
        .order_by("product_id")
    }

    for product_id, qty in sorted_items:
        stock = locked_stocks[product_id]
        if stock.reserved_quantity < qty:
            raise ConflictDomainError(
                f"Corrupted reservation state for product '{product_id}': reserved={stock.reserved_quantity}, release={qty}."
            )

        stock.reserved_quantity -= qty
        stock.available_quantity += qty
        stock.save(update_fields=["available_quantity", "reserved_quantity", "updated_at"])

        StockMovement.objects.create(
            stock=stock,
            movement_type=StockMovement.MovementType.RELEASE,
            quantity_delta=qty,
            available_after=stock.available_quantity,
            reserved_after=stock.reserved_quantity,
            reference_type="ORDER",
            reference_id=str(order_id),
            reason=reason,
        )


def commit_items(*, order_id: UUID, items: list[tuple[UUID, int]]) -> None:
    """
    Must be called inside an active transaction.atomic() upon payment confirmation.
    Permanently deducts reserved_quantity.
    """
    sorted_items = sorted(items, key=lambda pair: str(pair[0]))
    product_ids = [pid for pid, _ in sorted_items]

    locked_stocks = {
        s.product_id: s
        for s in Stock.objects.select_for_update()
        .filter(product_id__in=product_ids)
        .order_by("product_id")
    }

    for product_id, qty in sorted_items:
        stock = locked_stocks[product_id]
        if stock.reserved_quantity < qty:
            raise ConflictDomainError(
                f"Corrupted reservation state for product '{product_id}': reserved={stock.reserved_quantity}, commit={qty}."
            )

        stock.reserved_quantity -= qty
        stock.save(update_fields=["reserved_quantity", "updated_at"])

        StockMovement.objects.create(
            stock=stock,
            movement_type=StockMovement.MovementType.COMMIT,
            quantity_delta=-qty,
            available_after=stock.available_quantity,
            reserved_after=stock.reserved_quantity,
            reference_type="ORDER",
            reference_id=str(order_id),
            reason="Order payment confirmed",
        )