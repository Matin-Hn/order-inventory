# Sequence Diagrams — Order & Inventory Management System

This document illustrates the runtime object interactions, PostgreSQL transaction boundaries, pessimistic row locks (`SELECT ... FOR UPDATE`), split-transaction payment orchestration, and concurrency conflict resolution across modules.

> **PlantUML Source:** See [`plantuml/sequence-diagram.puml`](plantuml/sequence-diagram.puml).

---

## 1. End-to-End Order Placement & Split-Transaction Payment Sequence

Traces [`OrderListCreateView.post()`](../../src/orders/views.py#L42-L55), [`orders.services.create_order()`](../../src/orders/services.py#L99-L168), [`inventory.services.reserve_items()`](../../src/inventory/services.py#L145-L178), [`OrderPaymentListSubmitView.post()`](../../src/payments/views.py#L30-L38), and [`payments.services.submit_payment()`](../../src/payments/services.py#L17-L135).

```mermaid
sequenceDiagram
    autonumber
    actor Client
    participant API as DRF View + @idempotent_endpoint
    participant Idem as common.idempotency_service
    participant OrderSvc as orders.services
    participant CatSel as catalog.selectors
    participant InvSvc as inventory.services
    participant PaySvc as payments.services
    participant Gateway as SimulatedPaymentGateway
    participant DB as PostgreSQL
    participant Outbox as common.outbox (Dispatcher)

    %% === PHASE 1: ORDER CREATION & STOCK RESERVATION ===
    Note over Client,Outbox: Phase 1 — Idempotent Order Placement & Atomic Stock Reservation
    Client->>API: POST /api/v1/orders/ (Idempotency-Key, items)
    API->>Idem: compute_request_hash() & claim_idempotency_key("orders:create", key)
    Idem->>DB: INSERT IdempotencyKey (status=IN_PROGRESS)

    alt Existing key found (not claimed)
        Idem-->>API: (existing_record, False)
        alt request_hash mismatch
            API-->>Client: 409 Conflict (idempotency_key_conflict)
        else status == IN_PROGRESS
            API-->>Client: 409 Conflict (idempotency_key_in_progress)
        else status == COMPLETED
            API-->>Client: Cached status/body (X-Idempotent-Replay: true)
        end
    else Claimed successfully
        Idem-->>API: (record, True)
        API->>OrderSvc: create_order(customer_id, items)

        rect rgb(238, 246, 255)
            Note over OrderSvc,DB: Transaction 1 — Atomic Checkout & Deadlock-Safe Reservation
            OrderSvc->>DB: BEGIN TRANSACTION
            OrderSvc->>CatSel: get_products_by_ids(product_ids)
            CatSel->>DB: SELECT * FROM product WHERE id IN (...)
            DB-->>CatSel: Product rows (validate active & IRT prices)
            CatSel-->>OrderSvc: dict[UUID, Product]
            OrderSvc->>DB: INSERT Order (PENDING_PAYMENT, total_amount, expires_at)
            OrderSvc->>DB: BULK INSERT OrderItem (unit_price & line_total snapshots)
            OrderSvc->>InvSvc: reserve_items(order_id, items)
            InvSvc->>DB: SELECT * FROM stock WHERE product_id IN (...) ORDER BY product_id ASC FOR UPDATE
            DB-->>InvSvc: Locked Stock rows
            alt All items have available_quantity >= qty
                InvSvc->>DB: UPDATE stock (available -= qty, reserved += qty)
                InvSvc->>DB: INSERT StockMovement (RESERVE, ref=ORDER)
                InvSvc-->>OrderSvc: Reserved OK
                OrderSvc->>DB: COMMIT
            else Any item has insufficient stock
                InvSvc-->>OrderSvc: raise ConflictDomainError
                OrderSvc->>DB: ROLLBACK (zero partial reservations)
            end
        end

        OrderSvc-->>API: Order (PENDING_PAYMENT)
        API->>Idem: complete_idempotency_key(record_id, 201, body)
        Idem->>DB: UPDATE IdempotencyKey (status=COMPLETED)
        API-->>Client: 201 Created (Order payload)
    end

    %% === PHASE 2: SPLIT-TRANSACTION PAYMENT ===
    Note over Client,Outbox: Phase 2 — Split-Transaction Payment & Partial Failure Protection
    Client->>API: POST /api/v1/orders/{id}/payments/ (Idempotency-Key, simulate_outcome)
    API->>Idem: claim_idempotency_key("payments:submit", key)
    Idem->>DB: INSERT IdempotencyKey (status=IN_PROGRESS)
    Idem-->>API: (record, True)

    API->>PaySvc: submit_payment(order_id, simulate_outcome)
    PaySvc->>OrderSvc: prepare_order_for_payment(order_id)
    OrderSvc->>DB: SELECT * FROM order WHERE id = order_id (no lock held)
    opt Order is PENDING_PAYMENT and reservation_expires_at <= now()
        OrderSvc->>DB: BEGIN / SELECT order FOR UPDATE / EXPIRED + release_items() / COMMIT
        OrderSvc-->>PaySvc: raise ConflictDomainError ("Order reservation has expired.")
    end
    OrderSvc-->>PaySvc: OrderPaymentContext(order_id, total_amount, currency)

    PaySvc->>DB: INSERT PaymentAttempt (status=PENDING)
    PaySvc->>Gateway: charge(order_id, amount, currency, simulate_outcome) [Outside DB Lock]
    Gateway-->>PaySvc: GatewayChargeResult(succeeded, provider_reference, failure_reason)

    rect rgb(240, 253, 244)
        Note over OrderSvc,Outbox: Transaction 2 — Atomic Order Settlement & Post-Commit Outbox
        alt Gateway Succeeded
            PaySvc->>OrderSvc: confirm_order_payment(order_id, provider_reference)
            OrderSvc->>DB: BEGIN & SELECT * FROM order WHERE id = order_id FOR UPDATE
            alt status == PENDING_PAYMENT and now() < reservation_expires_at
                OrderSvc->>InvSvc: commit_items(order_id, items)
                InvSvc->>DB: Lock Stock ASC / UPDATE reserved -= qty / INSERT StockMovement(COMMIT)
                OrderSvc->>DB: UPDATE Order (CONFIRMED, confirmed_at)
                OrderSvc->>Outbox: enqueue_notification_event("ORDER", order_id, ORDER_CONFIRMED)
                Outbox->>DB: INSERT NotificationEvent (PENDING)
                OrderSvc->>DB: COMMIT
                OrderSvc-)Outbox: transaction.on_commit() -> LoggingNotificationDispatcher.dispatch()
                Outbox->>DB: UPDATE NotificationEvent (SENT or FAILED)
                OrderSvc-->>PaySvc: OrderSettlementResult(settled=True, CONFIRMED)
                PaySvc->>DB: UPDATE PaymentAttempt (SUCCEEDED, provider_reference)
                PaySvc-->>API: PaymentAttempt (SUCCEEDED)
                API->>Idem: complete_idempotency_key(record_id, 200, body)
                API-->>Client: 200 OK (PaymentAttempt SUCCEEDED)
            else Expired or Cancelled Mid-Flight (Partial Failure)
                opt Overdue PENDING_PAYMENT
                    OrderSvc->>InvSvc: release_items(order_id, items)
                    OrderSvc->>DB: UPDATE Order (EXPIRED)
                end
                OrderSvc->>DB: COMMIT
                OrderSvc-->>PaySvc: OrderSettlementResult(settled=False, order_status, reason)
                PaySvc->>DB: UPDATE PaymentAttempt (REQUIRES_REFUND, provider_reference, reason)
                PaySvc-->>API: raise ConflictDomainError (payment_settlement_conflict)
                API->>Idem: complete_idempotency_key(record_id, 409, error_body)
                API-->>Client: 409 Conflict (REQUIRES_REFUND recorded)
            end
        else Gateway Declined
            PaySvc->>OrderSvc: fail_order_payment(order_id, failure_reason)
            OrderSvc->>DB: BEGIN & SELECT * FROM order FOR UPDATE
            OrderSvc->>InvSvc: release_items(order_id, items, reason)
            InvSvc->>DB: Lock Stock ASC / reserved -> available / INSERT StockMovement(RELEASE)
            OrderSvc->>DB: UPDATE Order (PAYMENT_FAILED) & COMMIT
            OrderSvc-->>PaySvc: OrderSettlementResult(settled=True, PAYMENT_FAILED)
            PaySvc->>DB: UPDATE PaymentAttempt (FAILED, failure_reason)
            PaySvc-->>API: PaymentAttempt (FAILED)
            API->>Idem: complete_idempotency_key(record_id, 200, body)
            API-->>Client: 200 OK (PaymentAttempt FAILED)
        end
    end
```

---

## 2. Concurrent Cancellation vs. Expiry Sweep (Single-Release Guarantee)

Demonstrates how [`orders.services.cancel_order()`](../../src/orders/services.py#L171-L216) and [`orders.services.expire_overdue_reservations()`](../../src/orders/services.py#L358-L383) serialize on the `Order` row lock so reserved stock is released **at most once**, even when both arrive concurrently.

```mermaid
sequenceDiagram
    autonumber
    actor Customer
    actor Scheduler as Scheduler / Ops Admin
    participant OrderSvc as orders.services
    participant InvSvc as inventory.services
    participant DB as PostgreSQL
    participant Outbox as common.outbox

    par Concurrent Requests on Same Overdue / Pending Order
        Customer->>OrderSvc: cancel_order(order_id, reason)
        OrderSvc->>DB: Tx A: BEGIN & SELECT * FROM order WHERE id = order_id FOR UPDATE
    and
        Scheduler->>OrderSvc: expire_overdue_reservations()
        OrderSvc->>DB: SELECT id FROM order WHERE status='PENDING_PAYMENT' AND expires_at <= now()
        DB-->>OrderSvc: [order_id]
        OrderSvc->>DB: Tx B: BEGIN & SELECT * FROM order WHERE id = order_id FOR UPDATE (blocks on Tx A)
    end

    Note over OrderSvc,DB: Tx A acquires Order row lock first
    alt Reservation NOT yet overdue
        OrderSvc->>DB: Tx A: UPDATE order SET status='CANCELLED', cancelled_at=now()
        OrderSvc->>InvSvc: release_items(order_id, items, "Order cancelled")
        InvSvc->>DB: Lock Stock ASC / reserved -> available / INSERT StockMovement(RELEASE)
        OrderSvc->>Outbox: enqueue_notification_event("ORDER", order_id, ORDER_CANCELLED)
        Outbox->>DB: INSERT NotificationEvent (PENDING)
        OrderSvc->>DB: Tx A: COMMIT
        OrderSvc-)Outbox: on_commit() dispatch ORDER_CANCELLED -> SENT
        OrderSvc-->>Customer: 200 OK (Order CANCELLED)
    else Reservation ALREADY overdue (Commit-Before-Raise Lazy Expiry)
        OrderSvc->>DB: Tx A: UPDATE order SET status='EXPIRED'
        OrderSvc->>InvSvc: release_items(order_id, items, "Reservation TTL expired")
        InvSvc->>DB: Lock Stock ASC / reserved -> available / INSERT StockMovement(RELEASE)
        OrderSvc->>DB: Tx A: COMMIT (expiry durably persisted)
        OrderSvc-->>Customer: 409 Conflict ("Order reservation has already expired...")
    end

    Note over OrderSvc,DB: Tx B unblocks and reads committed terminal Order status
    DB-->>OrderSvc: Locked Order (status is CANCELLED or EXPIRED)
    OrderSvc->>OrderSvc: _is_reservation_overdue(order) == False
    OrderSvc->>DB: Tx B: COMMIT (no-op, zero duplicate release)
    OrderSvc-->>Scheduler: expired_count = 0
```
