import threading
import uuid
from datetime import timedelta
from django.core.management import call_command
from django.db import close_old_connections
from django.test import SimpleTestCase, TransactionTestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase
from catalog.services import create_product, deactivate_product, update_product
from common.exceptions import ConflictDomainError
from common.models import NotificationEvent
from inventory.models import Stock, StockMovement
from inventory.services import receive_stock
from orders.models import Order, OrderStatus
from orders.services import (
    ALLOWED_ORDER_TRANSITIONS,
    OrderLineInput,
    cancel_order,
    create_order,
    expire_overdue_reservations,
    fail_order_payment,
    transition_order_status,
)


class OrderStateMachineUnitTest(SimpleTestCase):
    def test_valid_transitions_from_pending_payment(self):
        for target in (
            OrderStatus.CONFIRMED,
            OrderStatus.PAYMENT_FAILED,
            OrderStatus.CANCELLED,
            OrderStatus.EXPIRED,
        ):
            order = Order(status=OrderStatus.PENDING_PAYMENT)
            transition_order_status(order, target)
            self.assertEqual(order.status, target)

    def test_terminal_states_forbid_all_transitions(self):
        terminal_states = (
            OrderStatus.CONFIRMED,
            OrderStatus.PAYMENT_FAILED,
            OrderStatus.CANCELLED,
            OrderStatus.EXPIRED,
        )
        for terminal in terminal_states:
            self.assertEqual(ALLOWED_ORDER_TRANSITIONS[terminal], set())
            for target in OrderStatus.values:
                order = Order(status=terminal)
                with self.assertRaises(ConflictDomainError):
                    transition_order_status(order, target)


class OrderServiceAndAPITestCase(APITestCase):
    def setUp(self):
        self.prod_a = create_product(sku="PROD-A", name="Laptop Stand", price=500000)
        self.prod_b = create_product(sku="PROD-B", name="USB-C Hub", price=300000)
        receive_stock(product_id=self.prod_a.id, quantity=10)
        receive_stock(product_id=self.prod_b.id, quantity=2)

    def test_create_order_uses_server_side_price_and_snapshots_total(self):
        # Client attempts to spoof unit_price and total_amount; backend must ignore them.
        resp = self.client.post(
            "/api/v1/orders/",
            {
                "customer_id": "cust-100",
                "total_amount": 1,
                "items": [
                    {"product_id": str(self.prod_a.id), "quantity": 2, "unit_price": 1},
                    {"product_id": str(self.prod_b.id), "quantity": 1, "unit_price": 1},
                ],
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="order-create-001",
        )
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        order_id = resp.data["id"]
        self.assertEqual(resp.data["status"], OrderStatus.PENDING_PAYMENT)
        self.assertEqual(resp.data["total_amount"], 1300000)  # 2*500k + 1*300k

        stock_a = Stock.objects.get(product=self.prod_a)
        stock_b = Stock.objects.get(product=self.prod_b)
        self.assertEqual((stock_a.available_quantity, stock_a.reserved_quantity), (8, 2))
        self.assertEqual((stock_b.available_quantity, stock_b.reserved_quantity), (1, 1))

        # Updating catalog price later must NOT change the stored order total or line price.
        update_product(product_id=self.prod_a.id, price=999000)
        get_resp = self.client.get(f"/api/v1/orders/{order_id}/")
        self.assertEqual(get_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(get_resp.data["total_amount"], 1300000)
        prices_by_sku = {item["sku"]: item["unit_price"] for item in get_resp.data["items"]}
        self.assertEqual(prices_by_sku["PROD-A"], 500000)

    def test_insufficient_stock_rejects_atomically_without_partial_reservation(self):
        # prod_a has 10 available, prod_b has only 2 available; requesting 3 of prod_b must fail atomically.
        resp = self.client.post(
            "/api/v1/orders/",
            {
                "customer_id": "cust-atomic",
                "items": [
                    {"product_id": str(self.prod_a.id), "quantity": 4},
                    {"product_id": str(self.prod_b.id), "quantity": 3},
                ],
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="order-insufficient-001",
        )
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(Order.objects.count(), 0)

        stock_a = Stock.objects.get(product=self.prod_a)
        stock_b = Stock.objects.get(product=self.prod_b)
        self.assertEqual((stock_a.available_quantity, stock_a.reserved_quantity), (10, 0))
        self.assertEqual((stock_b.available_quantity, stock_b.reserved_quantity), (2, 0))

    def test_order_validation_rules(self):
        # Empty items list
        resp = self.client.post(
            "/api/v1/orders/",
            {"customer_id": "cust-1", "items": []},
            format="json",
            HTTP_IDEMPOTENCY_KEY="bad-empty",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

        # Non-positive quantity
        resp = self.client.post(
            "/api/v1/orders/",
            {
                "customer_id": "cust-1",
                "items": [{"product_id": str(self.prod_a.id), "quantity": 0}],
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="bad-qty",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

        # Duplicate product in same order
        resp = self.client.post(
            "/api/v1/orders/",
            {
                "customer_id": "cust-1",
                "items": [
                    {"product_id": str(self.prod_a.id), "quantity": 1},
                    {"product_id": str(self.prod_a.id), "quantity": 2},
                ],
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="bad-dup",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

        # Inactive product cannot be ordered
        deactivate_product(product_id=self.prod_b.id)
        resp = self.client.post(
            "/api/v1/orders/",
            {
                "customer_id": "cust-1",
                "items": [{"product_id": str(self.prod_b.id), "quantity": 1}],
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="bad-inactive",
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

        # Non-existent product returns 404
        resp = self.client.post(
            "/api/v1/orders/",
            {
                "customer_id": "cust-1",
                "items": [{"product_id": str(uuid.uuid4()), "quantity": 1}],
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="bad-missing",
        )
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_list_customer_orders_with_filtering_and_pagination(self):
        for i in range(3):
            create_order(
                customer_id="cust-alpha",
                items=[OrderLineInput(product_id=self.prod_a.id, quantity=1)],
            )
        create_order(
            customer_id="cust-beta",
            items=[OrderLineInput(product_id=self.prod_a.id, quantity=1)],
        )

        resp = self.client.get("/api/v1/orders/?customer_id=cust-alpha&page_size=2&page=1")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["count"], 3)
        self.assertEqual(len(resp.data["results"]), 2)
        self.assertIsNotNone(resp.data["next"])
        self.assertTrue(all(o["customer_id"] == "cust-alpha" for o in resp.data["results"]))

    def test_cancel_order_releases_stock_once_and_persists_notification(self):
        order = create_order(
            customer_id="cust-cancel",
            items=[OrderLineInput(product_id=self.prod_a.id, quantity=3)],
        )

        with self.captureOnCommitCallbacks(execute=True):
            cancel_resp = self.client.post(
                f"/api/v1/orders/{order.id}/cancel/",
                {"reason": "Changed mind"},
                format="json",
            )
        self.assertEqual(cancel_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(cancel_resp.data["status"], OrderStatus.CANCELLED)

        stock_a = Stock.objects.get(product=self.prod_a)
        self.assertEqual((stock_a.available_quantity, stock_a.reserved_quantity), (10, 0))

        # Notification persisted and marked SENT after commit
        event = NotificationEvent.objects.get(
            aggregate_type="ORDER",
            aggregate_id=order.id,
            event_type=NotificationEvent.EventType.ORDER_CANCELLED,
        )
        self.assertEqual(event.status, NotificationEvent.Status.SENT)

        # Second cancellation must fail without releasing stock again
        second_cancel = self.client.post(
            f"/api/v1/orders/{order.id}/cancel/",
            {"reason": "Retry cancel"},
            format="json",
        )
        self.assertEqual(second_cancel.status_code, status.HTTP_409_CONFLICT)
        stock_a.refresh_from_db()
        self.assertEqual((stock_a.available_quantity, stock_a.reserved_quantity), (10, 0))

    def test_cancel_on_overdue_order_commits_expiry_and_releases_stock(self):
        order = create_order(
            customer_id="cust-late-cancel",
            items=[OrderLineInput(product_id=self.prod_a.id, quantity=4)],
        )
        Order.objects.filter(id=order.id).update(
            reservation_expires_at=timezone.now() - timedelta(minutes=5)
        )

        resp = self.client.post(f"/api/v1/orders/{order.id}/cancel/", {}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_409_CONFLICT)

        # Expiry and stock release MUST be committed, not rolled back!
        order.refresh_from_db()
        self.assertEqual(order.status, OrderStatus.EXPIRED)
        stock_a = Stock.objects.get(product=self.prod_a)
        self.assertEqual((stock_a.available_quantity, stock_a.reserved_quantity), (10, 0))

    def test_expire_reservations_endpoint_and_management_command(self):
        order_1 = create_order(
            customer_id="cust-exp-1",
            items=[OrderLineInput(product_id=self.prod_a.id, quantity=2)],
        )
        order_2 = create_order(
            customer_id="cust-exp-2",
            items=[OrderLineInput(product_id=self.prod_a.id, quantity=3)],
        )
        Order.objects.filter(id=order_1.id).update(
            reservation_expires_at=timezone.now() - timedelta(seconds=30)
        )

        # Endpoint expires order_1 only
        resp = self.client.post("/api/v1/operations/expire-reservations/")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["expired_count"], 1)

        order_1.refresh_from_db()
        order_2.refresh_from_db()
        self.assertEqual(order_1.status, OrderStatus.EXPIRED)
        self.assertEqual(order_2.status, OrderStatus.PENDING_PAYMENT)

        # Expire order_2 via Django management command
        Order.objects.filter(id=order_2.id).update(
            reservation_expires_at=timezone.now() - timedelta(seconds=30)
        )
        call_command("release_expired_reservations")
        order_2.refresh_from_db()
        self.assertEqual(order_2.status, OrderStatus.EXPIRED)

        stock_a = Stock.objects.get(product=self.prod_a)
        self.assertEqual((stock_a.available_quantity, stock_a.reserved_quantity), (10, 0))

        # Repeated sweep is a safe no-op
        resp_again = self.client.post("/api/v1/operations/expire-reservations/")
        self.assertEqual(resp_again.data["expired_count"], 0)


class OrderConcurrencyTestCase(TransactionTestCase):
    def test_concurrent_orders_cannot_oversell_last_unit(self):
        product = create_product(sku="LIMITED-01", name="Limited Edition GPU", price=50000000)
        receive_stock(product_id=product.id, quantity=1)

        worker_count = 5
        barrier = threading.Barrier(worker_count)
        results: list[tuple[str, object]] = []
        results_lock = threading.Lock()

        def worker(idx: int) -> None:
            close_old_connections()
            try:
                barrier.wait()
                order = create_order(
                    customer_id=f"racer-{idx}",
                    items=[OrderLineInput(product_id=product.id, quantity=1)],
                )
                with results_lock:
                    results.append(("ok", order.id))
            except ConflictDomainError as exc:
                with results_lock:
                    results.append(("conflict", exc.message))
            except Exception as exc:  # pragma: no cover
                with results_lock:
                    results.append(("error", repr(exc)))
            finally:
                close_old_connections()

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(worker_count)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        successes = [r for r in results if r[0] == "ok"]
        conflicts = [r for r in results if r[0] == "conflict"]
        errors = [r for r in results if r[0] == "error"]

        self.assertEqual(errors, [])
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(conflicts), worker_count - 1)
        self.assertEqual(Order.objects.count(), 1)

        stock = Stock.objects.get(product=product)
        self.assertEqual(stock.available_quantity, 0)
        self.assertEqual(stock.reserved_quantity, 1)

    def test_concurrent_multi_item_orders_in_opposite_order_do_not_deadlock(self):
        prod_1 = create_product(sku="LOCK-1", name="Item 1", price=100000)
        prod_2 = create_product(sku="LOCK-2", name="Item 2", price=200000)
        receive_stock(product_id=prod_1.id, quantity=10)
        receive_stock(product_id=prod_2.id, quantity=10)

        barrier = threading.Barrier(2)
        errors: list[Exception] = []

        def place(items: list[OrderLineInput], customer_id: str) -> None:
            close_old_connections()
            try:
                barrier.wait()
                create_order(customer_id=customer_id, items=items)
            except Exception as exc:  # pragma: no cover
                errors.append(exc)
            finally:
                close_old_connections()

        t1 = threading.Thread(
            target=place,
            args=([OrderLineInput(prod_1.id, 3), OrderLineInput(prod_2.id, 4)], "cust-1"),
        )
        t2 = threading.Thread(
            target=place,
            args=([OrderLineInput(prod_2.id, 2), OrderLineInput(prod_1.id, 5)], "cust-2"),
        )
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        self.assertEqual(errors, [])
        self.assertEqual(Order.objects.count(), 2)
        s1 = Stock.objects.get(product=prod_1)
        s2 = Stock.objects.get(product=prod_2)
        self.assertEqual((s1.available_quantity, s1.reserved_quantity), (2, 8))
        self.assertEqual((s2.available_quantity, s2.reserved_quantity), (4, 6))

    def test_overlapping_cancel_expiry_and_payment_failure_release_stock_once(self):
        product = create_product(sku="RACE-REL", name="Headphones", price=1200000)
        receive_stock(product_id=product.id, quantity=5)
        order = create_order(
            customer_id="cust-race",
            items=[OrderLineInput(product_id=product.id, quantity=2)],
        )
        Order.objects.filter(id=order.id).update(
            reservation_expires_at=timezone.now() - timedelta(minutes=1)
        )

        barrier = threading.Barrier(3)
        unexpected_errors: list[Exception] = []

        def run_cancel():
            close_old_connections()
            try:
                barrier.wait()
                try:
                    cancel_order(order_id=order.id, reason="Race cancel")
                except ConflictDomainError:
                    pass
            except Exception as exc:  # pragma: no cover
                unexpected_errors.append(exc)
            finally:
                close_old_connections()

        def run_expire():
            close_old_connections()
            try:
                barrier.wait()
                expire_overdue_reservations()
            except Exception as exc:  # pragma: no cover
                unexpected_errors.append(exc)
            finally:
                close_old_connections()

        def run_fail_payment():
            close_old_connections()
            try:
                barrier.wait()
                fail_order_payment(order_id=order.id, failure_reason="Declined")
            except Exception as exc:  # pragma: no cover
                unexpected_errors.append(exc)
            finally:
                close_old_connections()

        threads = [
            threading.Thread(target=run_cancel),
            threading.Thread(target=run_expire),
            threading.Thread(target=run_fail_payment),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(unexpected_errors, [])

        order.refresh_from_db()
        self.assertIn(order.status, {OrderStatus.EXPIRED, OrderStatus.CANCELLED, OrderStatus.PAYMENT_FAILED})

        stock = Stock.objects.get(product=product)
        self.assertEqual(stock.available_quantity, 5)
        self.assertEqual(stock.reserved_quantity, 0)

        release_movements = StockMovement.objects.filter(
            reference_type=StockMovement.ReferenceType.ORDER,
            reference_id=str(order.id),
            movement_type=StockMovement.MovementType.RELEASE,
        )
        self.assertEqual(release_movements.count(), 1)
