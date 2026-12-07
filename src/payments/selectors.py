from uuid import UUID
from django.db.models import QuerySet
from orders.selectors import get_order_by_id
from payments.models import PaymentAttempt


def list_payment_attempts_for_order(*, order_id: UUID) -> QuerySet[PaymentAttempt]:
    get_order_by_id(order_id=order_id)
    return (
        PaymentAttempt.objects.select_related("order")
        .filter(order_id=order_id)
        .order_by("-created_at")
    )
