import ast
import threading
from pathlib import Path
from django.db import close_old_connections, transaction
from django.test import SimpleTestCase, TransactionTestCase
from rest_framework import status
from rest_framework.test import APIClient, APITestCase
from catalog.services import create_product
from common.models import NotificationEvent
from common.outbox import enqueue_notification_event
from inventory.models import Stock
from inventory.services import receive_stock
from orders.models import Order, OrderStatus
from orders.services import OrderLineInput, create_order
from payments.models import PaymentAttempt


class FailingDispatcher:
    def dispatch(self, event: NotificationEvent) -> None:
        raise RuntimeError("Simulated notification provider outage")


class IdempotencyAndOutboxTestCase(APITestCase):
    def setUp(self):
        self.product = create_product(sku="IDEM-01", name="Desk Lamp", price=450000)
        receive_stock(product_id=self.product.id, quantity=10)

    def test_missing_idempotency_key_returns_400(self):
        resp = self.client.post(
            "/api/v1/orders/",
            {
                "customer_id": "cust-idem",
                "items": [{"product_id": str(self.product.id), "quantity": 1}],
            },
            format="json",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(resp.data["error"]["code"], "idempotency_key_required")

    def test_order_idempotency_replay_and_payload_conflict(self):
        payload = {
            "customer_id": "cust-idem",
            "items": [{"product_id": str(self.product.id), "quantity": 2}],
        }
        first = self.client.post(
            "/api/v1/orders/",
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="idem-order-key-1",
        )
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertNotIn("X-Idempotent-Replay", first)

        # Exact replay returns cached response with replay header and no duplicate order/stock reservation
        replay = self.client.post(
            "/api/v1/orders/",
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="idem-order-key-1",
        )
        self.assertEqual(replay.status_code, status.HTTP_201_CREATED)
        self.assertEqual(replay["X-Idempotent-Replay"], "true")
        self.assertEqual(replay.data["id"], first.data["id"])
        self.assertEqual(Order.objects.count(), 1)
        stock = Stock.objects.get(product=self.product)
        self.assertEqual((stock.available_quantity, stock.reserved_quantity), (8, 2))

        # Reusing key with different payload returns 409 Conflict
        conflict = self.client.post(
            "/api/v1/orders/",
            {
                "customer_id": "cust-idem",
                "items": [{"product_id": str(self.product.id), "quantity": 5}],
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="idem-order-key-1",
        )
        self.assertEqual(conflict.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(conflict.data["error"]["code"], "idempotency_key_conflict")

    def test_payment_idempotency_replay_does_not_create_duplicate_attempts(self):
        order = create_order(
            customer_id="cust-pay-idem",
            items=[OrderLineInput(product_id=self.product.id, quantity=1)],
        )
        first = self.client.post(
            f"/api/v1/orders/{order.id}/payments/",
            {"simulate_outcome": "SUCCEED"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="idem-pay-key-1",
        )
        self.assertEqual(first.status_code, status.HTTP_200_OK)

        replay = self.client.post(
            f"/api/v1/orders/{order.id}/payments/",
            {"simulate_outcome": "SUCCEED"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="idem-pay-key-1",
        )
        self.assertEqual(replay.status_code, status.HTTP_200_OK)
        self.assertEqual(replay["X-Idempotent-Replay"], "true")
        self.assertEqual(replay.data["id"], first.data["id"])
        self.assertEqual(PaymentAttempt.objects.filter(order=order).count(), 1)

    def test_notification_dispatcher_failure_does_not_roll_back_order_commit(self):
        order = create_order(
            customer_id="cust-outbox",
            items=[OrderLineInput(product_id=self.product.id, quantity=1)],
        )
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                Order.objects.filter(id=order.id).update(status=OrderStatus.CONFIRMED)
                event = enqueue_notification_event(
                    aggregate_type="ORDER",
                    aggregate_id=order.id,
                    event_type=NotificationEvent.EventType.ORDER_CONFIRMED,
                    payload={"order_id": str(order.id)},
                    dispatcher=FailingDispatcher(),
                )

        order.refresh_from_db()
        event.refresh_from_db()
        self.assertEqual(order.status, OrderStatus.CONFIRMED)
        self.assertEqual(event.status, NotificationEvent.Status.FAILED)


class IdempotencyConcurrencyTestCase(TransactionTestCase):
    def test_concurrent_duplicate_idempotent_requests_create_only_one_order(self):
        product = create_product(sku="IDEM-CONC", name="Webcam", price=900000)
        receive_stock(product_id=product.id, quantity=10)

        worker_count = 4
        barrier = threading.Barrier(worker_count)
        statuses: list[int] = []
        lock = threading.Lock()

        def worker():
            close_old_connections()
            client = APIClient()
            try:
                barrier.wait()
                resp = client.post(
                    "/api/v1/orders/",
                    {
                        "customer_id": "cust-conc",
                        "items": [{"product_id": str(product.id), "quantity": 2}],
                    },
                    format="json",
                    HTTP_IDEMPOTENCY_KEY="concurrent-shared-key",
                )
                with lock:
                    statuses.append(resp.status_code)
            finally:
                close_old_connections()

        threads = [threading.Thread(target=worker) for _ in range(worker_count)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(Order.objects.count(), 1)
        stock = Stock.objects.get(product=product)
        self.assertEqual((stock.available_quantity, stock.reserved_quantity), (8, 2))
        self.assertIn(status.HTTP_201_CREATED, statuses)
        self.assertTrue(
            all(code in {status.HTTP_201_CREATED, status.HTTP_409_CONFLICT} for code in statuses)
        )


class ModularArchitectureGuardTestCase(SimpleTestCase):
    """
    Automated architecture fitness test enforcing the strict acyclic modular monolith DAG:
        common <- catalog <- inventory <- orders <- payments
    """

    ALLOWED_INTERNAL_DEPS: dict[str, set[str]] = {
        "common": set(),
        "catalog": {"common"},
        "inventory": {"common", "catalog"},
        "orders": {"common", "catalog", "inventory"},
        "payments": {"common", "orders"},
    }

    def test_no_forbidden_cross_app_imports(self):
        src_root = Path(__file__).resolve().parent.parent
        local_apps = set(self.ALLOWED_INTERNAL_DEPS.keys())
        violations: list[str] = []

        for app, allowed in self.ALLOWED_INTERNAL_DEPS.items():
            app_dir = src_root / app
            for py_file in app_dir.rglob("*.py"):
                if "migrations" in py_file.parts or py_file.name == "tests.py":
                    continue
                tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
                for node in ast.walk(tree):
                    imported_roots: list[str] = []
                    if isinstance(node, ast.Import):
                        imported_roots = [alias.name.split(".")[0] for alias in node.names]
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        imported_roots = [node.module.split(".")[0]]

                    for root in imported_roots:
                        if root in local_apps and root != app and root not in allowed:
                            violations.append(
                                f"{py_file.relative_to(src_root)}:{node.lineno} imports forbidden app '{root}'"
                            )

        self.assertEqual(violations, [], f"Modular boundary violations detected: {violations}")
