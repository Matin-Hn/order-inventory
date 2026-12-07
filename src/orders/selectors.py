from uuid import UUID
from django.db.models import QuerySet
from common.exceptions import NotFoundDomainError
from orders.models import Order


def list_orders(*, customer_id: str | None = None) -> QuerySet[Order]:
    qs = Order.objects.prefetch_related("items__product").order_by("-created_at")
    if customer_id:
        qs = qs.filter(customer_id=customer_id)
    return qs


def get_order_by_id(*, order_id: UUID) -> Order:
    order = Order.objects.prefetch_related("items__product").filter(id=order_id).first()
    if order is None:
        raise NotFoundDomainError("Order not found.")
    return order