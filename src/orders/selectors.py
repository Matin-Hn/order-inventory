from orders.models import Order

def list_orders(*, customer_id: str | None = None):
    qs = (
        Order.objects.prefetch_related("items__product", "payment_attempts")
        .order_by("-created_at")
    )
    if customer_id:
        qs = qs.filter(customer_id=customer_id)
    return qs