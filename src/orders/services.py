import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from catalog.selectors import get_products_by_ids
from common.exceptions import ConflictDomainError, NotFoundDomainError, ValidationDomainError
from common.models import NotificationEvent
from common.outbox import enqueue_notification_event
from inventory import services as inventory_services
from inventory.services import StockLineItem
from orders.models import Order, OrderItem, OrderStatus

logger = logging.getLogger(__name__)

ORDER_AGGREGATE_TYPE = "ORDER"

ALLOWED_ORDER_TRANSITIONS: dict[str, set[str]] = {
    OrderStatus.PENDING_PAYMENT: {
        OrderStatus.CONFIRMED,
        OrderStatus.PAYMENT_FAILED,
        OrderStatus.CANCELLED,
        OrderStatus.EXPIRED,
    },
    OrderStatus.CONFIRMED: set(),
    OrderStatus.PAYMENT_FAILED: set(),
    OrderStatus.CANCELLED: set(),
    OrderStatus.EXPIRED: set(),
}


@dataclass(frozen=True)
class OrderLineInput:
    product_id: UUID
    quantity: int


@dataclass(frozen=True)
class OrderPaymentContext:
    order_id: UUID
    customer_id: str
    total_amount: int
    currency: str


@dataclass(frozen=True)
class OrderSettlementResult:
    order_id: UUID
    order_status: str
    settled: bool
    reason: str = ""


def transition_order_status(order: Order, target_status: str) -> None:
    allowed = ALLOWED_ORDER_TRANSITIONS.get(order.status, set())
    if target_status not in allowed:
        raise ConflictDomainError(
            f"Invalid order transition from '{order.status}' to '{target_status}'."
        )
    order.status = target_status


def _is_reservation_overdue(order: Order) -> bool:
    return (
        order.status == OrderStatus.PENDING_PAYMENT
        and order.reservation_expires_at <= timezone.now()
    )


def _extract_stock_line_items(order: Order) -> list[StockLineItem]:
    return [
        StockLineItem(product_id=product_id, quantity=quantity)
        for product_id, quantity in order.items.values_list("product_id", "quantity")
    ]


def _expire_locked_order(order: Order) -> bool:
    """Helper expecting `order` to already be locked via select_for_update()."""
    if order.status != OrderStatus.PENDING_PAYMENT:
        return False

    transition_order_status(order, OrderStatus.EXPIRED)
    order.save(update_fields=["status", "updated_at"])

    stock_items = _extract_stock_line_items(order)
    inventory_services.release_items(
        order_id=order.id,
        items=stock_items,
        reason="Reservation TTL expired",
    )
    logger.info("Order reservation expired", extra={"order_id": str(order.id)})
    return True


@transaction.atomic
def create_order(*, customer_id: str, items: Sequence[OrderLineInput]) -> Order:
    customer_id = customer_id.strip()
    if not customer_id:
        raise ValidationDomainError("customer_id is required.")
    if not items:
        raise ValidationDomainError("Order must contain at least one item.")

    seen_products: set[UUID] = set()
    stock_items: list[StockLineItem] = []
    for entry in items:
        if isinstance(entry.quantity, bool) or not isinstance(entry.quantity, int) or entry.quantity <= 0:
            raise ValidationDomainError("Item quantity must be greater than zero.")
        if entry.product_id in seen_products:
            raise ValidationDomainError(f"Duplicate product '{entry.product_id}' in order items.")
        seen_products.add(entry.product_id)
        stock_items.append(StockLineItem(product_id=entry.product_id, quantity=entry.quantity))

    products = get_products_by_ids(product_ids=seen_products)
    if len(products) != len(seen_products):
        raise NotFoundDomainError("One or more requested products do not exist.")

    total_amount = 0
    order_items_to_create: list[OrderItem] = []

    for item in stock_items:
        product = products[item.product_id]
        if not product.is_active:
            raise ValidationDomainError(f"Product '{product.sku}' is inactive and cannot be ordered.")

        unit_price = product.price
        line_total = unit_price * item.quantity
        total_amount += line_total
        order_items_to_create.append(
            OrderItem(
                product=product,
                quantity=item.quantity,
                unit_price=unit_price,
                line_total=line_total,
            )
        )

    now = timezone.now()
    expires_at = now + timedelta(seconds=settings.RESERVATION_TTL_SECONDS)

    order = Order.objects.create(
        customer_id=customer_id,
        status=OrderStatus.PENDING_PAYMENT,
        total_amount=total_amount,
        currency=settings.DEFAULT_CURRENCY,
        reservation_expires_at=expires_at,
    )

    for order_item in order_items_to_create:
        order_item.order = order
    OrderItem.objects.bulk_create(order_items_to_create)

    # Reserve stock atomically with deadlock-safe lock ordering.
    inventory_services.reserve_items(order_id=order.id, items=stock_items)

    logger.info(
        "Order created with reserved stock",
        extra={
            "order_id": str(order.id),
            "customer_id": order.customer_id,
            "total_amount": order.total_amount,
            "currency": order.currency,
            "item_count": len(order_items_to_create),
        },
    )
    return order


def cancel_order(*, order_id: UUID, reason: str = "Cancelled by customer") -> Order:
    expired_before_cancel = False

    with transaction.atomic():
        try:
            order = Order.objects.select_for_update().get(id=order_id)
        except Order.DoesNotExist as exc:
            raise NotFoundDomainError("Order not found.") from exc

        # If reservation already passed TTL before cancellation arrived, expire and commit it
        # cleanly before raising ConflictDomainError outside the atomic block.
        if _is_reservation_overdue(order):
            _expire_locked_order(order)
            expired_before_cancel = True
        else:
            transition_order_status(order, OrderStatus.CANCELLED)
            order.cancelled_at = timezone.now()
            order.cancellation_reason = reason
            order.save(update_fields=["status", "cancelled_at", "cancellation_reason", "updated_at"])

            stock_items = _extract_stock_line_items(order)
            inventory_services.release_items(
                order_id=order.id,
                items=stock_items,
                reason=f"Order cancelled: {reason}",
            )

            enqueue_notification_event(
                aggregate_type=ORDER_AGGREGATE_TYPE,
                aggregate_id=order.id,
                event_type=NotificationEvent.EventType.ORDER_CANCELLED,
                payload={
                    "order_id": str(order.id),
                    "customer_id": order.customer_id,
                    "reason": reason,
                },
            )
            logger.info(
                "Order cancelled",
                extra={"order_id": str(order.id), "reason": reason},
            )

    if expired_before_cancel:
        raise ConflictDomainError("Order reservation has already expired and cannot be cancelled.")

    return order


def prepare_order_for_payment(*, order_id: UUID) -> OrderPaymentContext:
    """
    Validates that an order can accept a payment attempt before invoking an external gateway.
    No DB lock is held across the gateway call; overdue reservations are expired and committed.
    """
    order = Order.objects.filter(id=order_id).first()
    if order is None:
        raise NotFoundDomainError("Order not found.")

    if order.status != OrderStatus.PENDING_PAYMENT:
        raise ConflictDomainError(
            f"Cannot process payment for order in status '{order.status}'."
        )

    if _is_reservation_overdue(order):
        with transaction.atomic():
            locked_order = Order.objects.select_for_update().get(id=order_id)
            if _is_reservation_overdue(locked_order):
                _expire_locked_order(locked_order)
        raise ConflictDomainError("Order reservation has expired.")

    return OrderPaymentContext(
        order_id=order.id,
        customer_id=order.customer_id,
        total_amount=order.total_amount,
        currency=order.currency,
    )


def confirm_order_payment(*, order_id: UUID, provider_reference: str) -> OrderSettlementResult:
    """
    Atomically locks the order, verifies status and reservation TTL, commits reserved stock,
    transitions to CONFIRMED, and persists the ORDER_CONFIRMED outbox event.
    """
    with transaction.atomic():
        try:
            locked_order = Order.objects.select_for_update().get(id=order_id)
        except Order.DoesNotExist as exc:
            raise NotFoundDomainError("Order not found.") from exc

        if locked_order.status != OrderStatus.PENDING_PAYMENT:
            return OrderSettlementResult(
                order_id=locked_order.id,
                order_status=locked_order.status,
                settled=False,
                reason=f"Order transitioned to '{locked_order.status}' while payment was processing.",
            )

        if _is_reservation_overdue(locked_order):
            _expire_locked_order(locked_order)
            return OrderSettlementResult(
                order_id=locked_order.id,
                order_status=OrderStatus.EXPIRED,
                settled=False,
                reason="Order reservation expired while payment was processing.",
            )

        transition_order_status(locked_order, OrderStatus.CONFIRMED)
        locked_order.confirmed_at = timezone.now()
        locked_order.save(update_fields=["status", "confirmed_at", "updated_at"])

        stock_items = _extract_stock_line_items(locked_order)
        inventory_services.commit_items(order_id=locked_order.id, items=stock_items)

        enqueue_notification_event(
            aggregate_type=ORDER_AGGREGATE_TYPE,
            aggregate_id=locked_order.id,
            event_type=NotificationEvent.EventType.ORDER_CONFIRMED,
            payload={
                "order_id": str(locked_order.id),
                "customer_id": locked_order.customer_id,
                "total_amount": locked_order.total_amount,
                "currency": locked_order.currency,
                "provider_reference": provider_reference,
            },
        )
        logger.info(
            "Order confirmed after payment",
            extra={
                "order_id": str(locked_order.id),
                "provider_reference": provider_reference,
                "total_amount": locked_order.total_amount,
            },
        )
        return OrderSettlementResult(
            order_id=locked_order.id,
            order_status=OrderStatus.CONFIRMED,
            settled=True,
        )


def fail_order_payment(*, order_id: UUID, failure_reason: str) -> OrderSettlementResult:
    """
    Atomically locks the order, verifies status and TTL, releases reserved stock exactly once,
    and transitions the order to PAYMENT_FAILED.
    """
    with transaction.atomic():
        try:
            locked_order = Order.objects.select_for_update().get(id=order_id)
        except Order.DoesNotExist as exc:
            raise NotFoundDomainError("Order not found.") from exc

        if locked_order.status != OrderStatus.PENDING_PAYMENT:
            return OrderSettlementResult(
                order_id=locked_order.id,
                order_status=locked_order.status,
                settled=False,
                reason=f"Order transitioned to '{locked_order.status}' while payment was processing.",
            )

        if _is_reservation_overdue(locked_order):
            _expire_locked_order(locked_order)
            return OrderSettlementResult(
                order_id=locked_order.id,
                order_status=OrderStatus.EXPIRED,
                settled=False,
                reason="Order reservation expired while payment was processing.",
            )

        transition_order_status(locked_order, OrderStatus.PAYMENT_FAILED)
        locked_order.save(update_fields=["status", "updated_at"])

        stock_items = _extract_stock_line_items(locked_order)
        inventory_services.release_items(
            order_id=locked_order.id,
            items=stock_items,
            reason=f"Payment failed: {failure_reason}",
        )
        logger.info(
            "Order marked payment failed and stock released",
            extra={"order_id": str(locked_order.id), "failure_reason": failure_reason},
        )
        return OrderSettlementResult(
            order_id=locked_order.id,
            order_status=OrderStatus.PAYMENT_FAILED,
            settled=True,
        )


def expire_overdue_reservations() -> int:
    """
    Finds unpaid orders past reservation_expires_at and releases each one
    in its own atomic row-locked transaction so concurrent racers never double-release.
    """
    now = timezone.now()
    candidate_ids = list(
        Order.objects.filter(
            status=OrderStatus.PENDING_PAYMENT,
            reservation_expires_at__lte=now,
        ).values_list("id", flat=True)
    )

    expired_count = 0
    for order_id in candidate_ids:
        with transaction.atomic():
            order = Order.objects.select_for_update().filter(id=order_id).first()
            if order and _is_reservation_overdue(order):
                if _expire_locked_order(order):
                    expired_count += 1

    logger.info(
        "Expired reservation sweep completed",
        extra={"candidate_count": len(candidate_ids), "expired_count": expired_count},
    )
    return expired_count