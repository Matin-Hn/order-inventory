from datetime import timedelta
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase
from catalog.services import create_product
from common.exceptions import ConflictDomainError
from common.models import NotificationEvent
from inventory.models import Stock, StockMovement
from inventory.services import receive_stock
from orders.models import Order, OrderStatus
from orders.services import OrderLineInput, cancel_order, create_order
from payments.gateway import GatewayChargeResult, PaymentSimulationOutcome
from payments.models import PaymentAttempt
from payments.services import submit_payment


class ExpiringDuringChargeGateway:
    """Test double simulating an order expiring while an external gateway call is in flight."""

    def charge(self, *, order_id, amount, currency, simulate_outcome):
        Order.objects.filter(id=order_id).update(
            reservation_expires_at=timezone.now() - timedelta(seconds=5)
        )
        return GatewayChargeResult(
            succeeded=True,
            provider_reference="sim_late_charge_001",
        )


class CancellingDuringChargeGateway:
    """Test double simulating customer cancellation winning while gateway charge is in flight."""

    def charge(self, *, order_id, amount, currency, simulate_outcome):
        cancel_order(order_id=order_id, reason="Cancelled mid-payment")
        return GatewayChargeResult(
            succeeded=True,
            provider_reference="sim_cancelled_charge_001",
        )


class PaymentServiceAndAPITestCase(APITestCase):
    def setUp(self):
        self.product = create_product(sku="MON-27", name="27-inch Monitor", price=12500000)
        receive_stock(product_id=self.product.id, quantity=5)

    def _create_pending_order(self, qty: int = 2) -> Order:
        return create_order(
            customer_id="cust-pay",
            items=[OrderLineInput(product_id=self.product.id, quantity=qty)],
        )

    def test_payment_success_commits_stock_confirms_order_and_dispatches_notification(self):
        order = self._create_pending_order(qty=2)

        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(
                f"/api/v1/orders/{order.id}/payments/",
                {"simulate_outcome": "SUCCEED"},
                format="json",
                HTTP_IDEMPOTENCY_KEY="pay-ok-001",
            )

        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["status"], PaymentAttempt.Status.SUCCEEDED)
        self.assertEqual(resp.data["order_status"], OrderStatus.CONFIRMED)
        self.assertEqual(resp.data["amount"], 25000000)
        self.assertIsNotNone(resp.data["provider_reference"])

        order.refresh_from_db()
        self.assertEqual(order.status, OrderStatus.CONFIRMED)
        self.assertIsNotNone(order.confirmed_at)

        # Reserved stock is committed permanently (available=3, reserved=0)
        stock = Stock.objects.get(product=self.product)
        self.assertEqual((stock.available_quantity, stock.reserved_quantity), (3, 0))
        self.assertEqual(
            StockMovement.objects.filter(
                reference_id=str(order.id),
                movement_type=StockMovement.MovementType.COMMIT,
            ).count(),
            1,
        )

        # ORDER_CONFIRMED outbox event dispatched
        event = NotificationEvent.objects.get(
            aggregate_type="ORDER",
            aggregate_id=order.id,
            event_type=NotificationEvent.EventType.ORDER_CONFIRMED,
        )
        self.assertEqual(event.status, NotificationEvent.Status.SENT)

        # Listing payment attempts via GET /api/v1/orders/{id}/payments/
        list_resp = self.client.get(f"/api/v1/orders/{order.id}/payments/")
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(list_resp.data["count"], 1)
        self.assertEqual(list_resp.data["results"][0]["status"], PaymentAttempt.Status.SUCCEEDED)

    def test_payment_failure_releases_stock_once_and_marks_order_failed(self):
        order = self._create_pending_order(qty=2)

        resp = self.client.post(
            f"/api/v1/orders/{order.id}/payments/",
            {"simulate_outcome": "FAIL"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="pay-fail-001",
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["status"], PaymentAttempt.Status.FAILED)
        self.assertEqual(resp.data["order_status"], OrderStatus.PAYMENT_FAILED)

        order.refresh_from_db()
        self.assertEqual(order.status, OrderStatus.PAYMENT_FAILED)

        stock = Stock.objects.get(product=self.product)
        self.assertEqual((stock.available_quantity, stock.reserved_quantity), (5, 0))
        self.assertEqual(
            StockMovement.objects.filter(
                reference_id=str(order.id),
                movement_type=StockMovement.MovementType.RELEASE,
            ).count(),
            1,
        )

        # Retrying payment with a new idempotency key on terminal PAYMENT_FAILED order is rejected
        retry_resp = self.client.post(
            f"/api/v1/orders/{order.id}/payments/",
            {"simulate_outcome": "SUCCEED"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="pay-fail-retry-002",
        )
        self.assertEqual(retry_resp.status_code, status.HTTP_409_CONFLICT)

    def test_cancelled_or_expired_order_cannot_be_paid_or_confirmed(self):
        cancelled = self._create_pending_order(qty=1)
        cancel_order(order_id=cancelled.id, reason="User cancelled")

        resp = self.client.post(
            f"/api/v1/orders/{cancelled.id}/payments/",
            {"simulate_outcome": "SUCCEED"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="pay-cancelled-001",
        )
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        cancelled.refresh_from_db()
        self.assertEqual(cancelled.status, OrderStatus.CANCELLED)

        # Overdue order expires on pre-check and releases stock
        overdue = self._create_pending_order(qty=2)
        Order.objects.filter(id=overdue.id).update(
            reservation_expires_at=timezone.now() - timedelta(minutes=2)
        )
        resp_exp = self.client.post(
            f"/api/v1/orders/{overdue.id}/payments/",
            {"simulate_outcome": "SUCCEED"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="pay-expired-001",
        )
        self.assertEqual(resp_exp.status_code, status.HTTP_409_CONFLICT)
        overdue.refresh_from_db()
        self.assertEqual(overdue.status, OrderStatus.EXPIRED)
        stock = Stock.objects.get(product=self.product)
        self.assertEqual((stock.available_quantity, stock.reserved_quantity), (5, 0))

    def test_partial_failure_when_order_expires_during_gateway_call(self):
        order = self._create_pending_order(qty=2)

        with self.assertRaises(ConflictDomainError) as ctx:
            submit_payment(
                order_id=order.id,
                simulate_outcome=PaymentSimulationOutcome.SUCCEED,
                gateway=ExpiringDuringChargeGateway(),
            )
        self.assertEqual(ctx.exception.code, "payment_settlement_conflict")

        # Order expired cleanly and stock released exactly once
        order.refresh_from_db()
        self.assertEqual(order.status, OrderStatus.EXPIRED)
        stock = Stock.objects.get(product=self.product)
        self.assertEqual((stock.available_quantity, stock.reserved_quantity), (5, 0))

        # Payment attempt is durably flagged REQUIRES_REFUND with provider_reference preserved
        attempt = PaymentAttempt.objects.get(order=order)
        self.assertEqual(attempt.status, PaymentAttempt.Status.REQUIRES_REFUND)
        self.assertEqual(attempt.provider_reference, "sim_late_charge_001")

    def test_partial_failure_when_order_cancelled_during_gateway_call(self):
        order = self._create_pending_order(qty=1)

        with self.assertRaises(ConflictDomainError):
            submit_payment(
                order_id=order.id,
                simulate_outcome=PaymentSimulationOutcome.SUCCEED,
                gateway=CancellingDuringChargeGateway(),
            )

        order.refresh_from_db()
        self.assertEqual(order.status, OrderStatus.CANCELLED)
        stock = Stock.objects.get(product=self.product)
        self.assertEqual((stock.available_quantity, stock.reserved_quantity), (5, 0))

        attempt = PaymentAttempt.objects.get(order=order)
        self.assertEqual(attempt.status, PaymentAttempt.Status.REQUIRES_REFUND)
        self.assertEqual(attempt.provider_reference, "sim_cancelled_charge_001")
