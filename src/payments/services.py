from uuid import UUID
from django.db import transaction
from django.utils import timezone
from common.exceptions import ConflictDomainError, NotFoundDomainError
from common.services import enqueue_notification_event
from inventory import services as inventory_services
from orders.models import Order, OrderStatus
from orders.services import _expire_locked_order, _transition_order_status
from payments.gateway import SimulatedPaymentGateway
from payments.models import PaymentAttempt


def submit_payment(*, order_id: UUID, simulate_outcome: str = "SUCCEED") -> PaymentAttempt:
    # Step 1: Pre-check order state before calling external gateway (no DB lock held)
    order = Order.objects.filter(id=order_id).first()
    if order is None:
        raise NotFoundDomainError("Order not found.")

    if order.status != OrderStatus.PENDING_PAYMENT:
        raise ConflictDomainError(
            f"Cannot process payment for order in status '{order.status}'."
        )

    if order.reservation_expires_at <= timezone.now():
        with transaction.atomic():
            locked_order = Order.objects.select_for_update().get(id=order_id)
            _expire_locked_order(locked_order)
        raise ConflictDomainError("Order reservation has expired.")

    # Step 2: Execute simulated payment outside DB transaction
    gateway_result = SimulatedPaymentGateway.charge(
        order_id=order.id,
        amount=order.total_amount,
        simulate_outcome=simulate_outcome,
    )

    # Step 3: Settle order state and stock atomically under row lock
    with transaction.atomic():
        locked_order = Order.objects.select_for_update().get(id=order_id)

        # Re-verify status in case cancellation or expiry won the race during gateway execution
        if locked_order.status != OrderStatus.PENDING_PAYMENT:
            raise ConflictDomainError(
                f"Order transitioned to '{locked_order.status}' while payment was processing."
            )

        item_pairs = list(locked_order.items.values_list("product_id", "quantity"))

        if gateway_result.succeeded:
            attempt = PaymentAttempt.objects.create(
                order=locked_order,
                amount=locked_order.total_amount,
                status=PaymentAttempt.Status.SUCCEEDED,
                provider_reference=gateway_result.provider_reference,
            )
            _transition_order_status(locked_order, OrderStatus.CONFIRMED)
            locked_order.confirmed_at = timezone.now()
            locked_order.save(update_fields=["status", "confirmed_at", "updated_at"])

            inventory_services.commit_items(order_id=locked_order.id, items=item_pairs)

            enqueue_notification_event(
                order=locked_order,
                event_type="ORDER_CONFIRMED",
                payload={
                    "order_id": str(locked_order.id),
                    "customer_id": locked_order.customer_id,
                    "total_amount": str(locked_order.total_amount),
                    "currency": locked_order.currency,
                },
            )
            return attempt

        attempt = PaymentAttempt.objects.create(
            order=locked_order,
            amount=locked_order.total_amount,
            status=PaymentAttempt.Status.FAILED,
            provider_reference=gateway_result.provider_reference,
            failure_reason=gateway_result.failure_reason,
        )
        _transition_order_status(locked_order, OrderStatus.PAYMENT_FAILED)
        locked_order.save(update_fields=["status", "updated_at"])

        inventory_services.release_items(
            order_id=locked_order.id,
            items=item_pairs,
            reason=f"Payment failed: {gateway_result.failure_reason}",
        )
        return attempt