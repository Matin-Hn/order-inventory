from datetime import timedelta
from decimal import Decimal
from uuid import UUID
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from catalog.models import Product
from common.exceptions import ConflictDomainError, NotFoundDomainError, ValidationDomainError
from common.services import enqueue_notification_event
from inventory import services as inventory_services
from orders.models import Order, OrderItem, OrderStatus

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


def _transition_order_status(order: Order, target_status: str) -> None:
    allowed = ALLOWED_ORDER_TRANSITIONS.get(order.status, set())
    if target_status not in allowed:
        raise ConflictDomainError(
            f"Invalid order transition from '{order.status}' to '{target_status}'."
        )
    order.status = target_status


@transaction.atomic
def create_order(*, customer_id: str, raw_items: list[dict]) -> Order:
    customer_id = customer_id.strip()
    if not customer_id:
        raise ValidationDomainError("customer_id is required.")
    if not raw_items:
        raise ValidationDomainError("Order must contain at least one item.")

    seen_products: set[UUID] = set()
    normalized_items: list[tuple[UUID, int]] = []
    for entry in raw_items:
        product_id: UUID = entry["product_id"]
        quantity: int = entry["quantity"]
        if quantity <= 0:
            raise ValidationDomainError("Item quantity must be greater than zero.")
        if product_id in seen_products:
            raise ValidationDomainError(f"Duplicate product '{product_id}' in order items.")
        seen_products.add(product_id)
        normalized_items.append((product_id, quantity))

    products = {
        p.id: p
        for p in Product.objects.filter(id__in=seen_products)
    }

    if len(products) != len(seen_products):
        raise NotFoundDomainError("One or more requested products do not exist.")

    total_amount = Decimal("0.00")
    order_items_to_create: list[OrderItem] = []

    for product_id, quantity in normalized_items:
        product = products[product_id]
        if not product.is_active:
            raise ValidationDomainError(f"Product '{product.sku}' is inactive and cannot be ordered.")

        unit_price = product.price
        line_total = unit_price * quantity
        total_amount += line_total
        order_items_to_create.append(
            OrderItem(
                product=product,
                quantity=quantity,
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

    for item in order_items_to_create:
        item.order = order
    OrderItem.objects.bulk_create(order_items_to_create)

    # Reserve stock atomically with deadlock-safe lock ordering
    inventory_services.reserve_items(order_id=order.id, items=normalized_items)
    return order


@transaction.atomic
def cancel_order(*, order_id: UUID, reason: str = "Cancelled by customer") -> Order:
    try:
        order = Order.objects.select_for_update().get(id=order_id)
    except Order.DoesNotExist as exc:
        raise NotFoundDomainError("Order not found.") from exc

    # If reservation already passed TTL before cancellation arrived, expire it cleanly
    if (
        order.status == OrderStatus.PENDING_PAYMENT
        and order.reservation_expires_at <= timezone.now()
    ):
        _expire_locked_order(order)
        raise ConflictDomainError("Order reservation has already expired and cannot be cancelled.")

    _transition_order_status(order, OrderStatus.CANCELLED)
    order.cancelled_at = timezone.now()
    order.cancellation_reason = reason
    order.save(update_fields=["status", "cancelled_at", "cancellation_reason", "updated_at"])

    item_pairs = list(order.items.values_list("product_id", "quantity"))
    inventory_services.release_items(
        order_id=order.id,
        items=item_pairs,
        reason=f"Order cancelled: {reason}",
    )

    enqueue_notification_event(
        order=order,
        event_type="ORDER_CANCELLED",
        payload={
            "order_id": str(order.id),
            "customer_id": order.customer_id,
            "reason": reason,
        },
    )
    return order


def _expire_locked_order(order: Order) -> bool:
    """Helper expecting `order` to already be locked via select_for_update()."""
    if order.status != OrderStatus.PENDING_PAYMENT:
        return False

    _transition_order_status(order, OrderStatus.EXPIRED)
    order.save(update_fields=["status", "updated_at"])

    item_pairs = list(order.items.values_list("product_id", "quantity"))
    inventory_services.release_items(
        order_id=order.id,
        items=item_pairs,
        reason="Reservation TTL expired",
    )
    return True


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
            if order and order.reservation_expires_at <= timezone.now():
                if _expire_locked_order(order):
                    expired_count += 1
    return expired_count