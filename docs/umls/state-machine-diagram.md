# State Machine Diagrams — Order & Inventory Management System

This document defines the behavioral state machines enforced by the system across its core stateful entities:

1. **`Order`** ([`orders/models.py`](../../src/orders/models.py), [`orders/services.py`](../../src/orders/services.py))
2. **`PaymentAttempt`** ([`payments/models.py`](../../src/payments/models.py), [`payments/services.py`](../../src/payments/services.py))
3. **`IdempotencyKey`** & **`NotificationEvent`** ([`common/models.py`](../../src/common/models.py), [`common/idempotency_service.py`](../../src/common/idempotency_service.py), [`common/outbox.py`](../../src/common/outbox.py))

> **PlantUML Source:** See [`plantuml/state-machine-diagram.puml`](plantuml/state-machine-diagram.puml).

---

## 1. Order Lifecycle State Machine

All order status mutations pass through [`transition_order_status()`](../../src/orders/services.py#L57-L63) backed by `ALLOWED_ORDER_TRANSITIONS`. Every transition acquires a PostgreSQL row lock (`SELECT ... FOR UPDATE`) on the `Order` row first. Any transition not listed below raises `ConflictDomainError` (`409 Conflict`).

```mermaid
stateDiagram-v2
    [*] --> PENDING_PAYMENT : create_order()\n[active products & stock available]\n/ reserve_items(), set reservation_expires_at

    state PENDING_PAYMENT {
        [*] --> ReservationActive
        ReservationActive --> ReservationOverdue : reservation_expires_at <= now()
    }
    note right of PENDING_PAYMENT
        Stock held in reserved_quantity
        awaiting payment, cancel, or TTL expiry
    end note

    PENDING_PAYMENT --> CONFIRMED : confirm_order_payment()\n[status == PENDING_PAYMENT && now() < expires_at]\n/ commit_items(), set confirmed_at, enqueue ORDER_CONFIRMED

    PENDING_PAYMENT --> PAYMENT_FAILED : fail_order_payment()\n[status == PENDING_PAYMENT && now() < expires_at]\n/ release_items() once

    PENDING_PAYMENT --> CANCELLED : cancel_order()\n[status == PENDING_PAYMENT && now() < expires_at]\n/ set cancelled_at & reason, release_items() once, enqueue ORDER_CANCELLED

    PENDING_PAYMENT --> EXPIRED : expire_overdue_reservations() OR lazy expiry\n[status == PENDING_PAYMENT && now() >= expires_at]\n/ release_items() once

    CONFIRMED --> [*]
    PAYMENT_FAILED --> [*]
    CANCELLED --> [*]
    EXPIRED --> [*]

    note left of CONFIRMED
        Terminal state (stock permanently committed)
    end note
    note right of EXPIRED
        Terminal states (PAYMENT_FAILED, CANCELLED, EXPIRED)
        guarantee reserved stock is released exactly once
    end note
```

### Allowed Transitions Matrix (`ALLOWED_ORDER_TRANSITIONS`)

| From State | Event / Service Call | Guard Condition | To State | Inventory & Outbox Side Effects |
| :--- | :--- | :--- | :--- | :--- |
| `[*]` | `create_order()` | Valid items, active products, `available_quantity >= qty` | `PENDING_PAYMENT` | `reserve_items()` (`RESERVE` movement); sets `reservation_expires_at` |
| `PENDING_PAYMENT` | `confirm_order_payment()` | `status == PENDING_PAYMENT` and `now() < reservation_expires_at` | `CONFIRMED` | `commit_items()` (`COMMIT` movement); sets `confirmed_at`; enqueues `ORDER_CONFIRMED` |
| `PENDING_PAYMENT` | `fail_order_payment()` | `status == PENDING_PAYMENT` and `now() < reservation_expires_at` | `PAYMENT_FAILED` | `release_items()` (`RELEASE` movement) |
| `PENDING_PAYMENT` | `cancel_order()` | `status == PENDING_PAYMENT` and `now() < reservation_expires_at` | `CANCELLED` | `release_items()` (`RELEASE` movement); sets `cancelled_at` & `cancellation_reason`; enqueues `ORDER_CANCELLED` |
| `PENDING_PAYMENT` | `expire_overdue_reservations()` / lazy expiry | `status == PENDING_PAYMENT` and `now() >= reservation_expires_at` | `EXPIRED` | `release_items()` (`RELEASE` movement) |
| Any terminal state | Any transition attempt | — | *(Rejected)* | Raises `ConflictDomainError` (`409 Conflict`); zero stock mutations |

---

## 2. PaymentAttempt Lifecycle State Machine

Managed by [`payments.services.submit_payment()`](../../src/payments/services.py#L17-L135). A `PENDING` row is durably committed *before* invoking `PaymentGateway.charge()` outside DB locks so every external charge attempt is traceable even under crashes or partial failures.

```mermaid
stateDiagram-v2
    [*] --> PENDING : submit_payment()\n[prepare_order_for_payment() valid]\n/ persist PaymentAttempt before gateway call

    PENDING --> SUCCEEDED : gateway.charge() succeeded\n[confirm_order_payment().settled == True]\n/ store provider_reference

    PENDING --> REQUIRES_REFUND : gateway.charge() succeeded\n[confirm_order_payment().settled == False]\n/ preserve provider_reference & reason, log ERROR, raise 409

    PENDING --> FAILED : gateway.charge() declined\n/ fail_order_payment(), store failure_reason

    PENDING --> FAILED : gateway.charge() raised exception\n/ store failure_reason, log exception, re-raise

    SUCCEEDED --> [*]
    REQUIRES_REFUND --> [*]
    FAILED --> [*]
```

---

## 3. Infrastructure State Machines (`IdempotencyKey` & `NotificationEvent`)

### 3.1 `IdempotencyKey` State Machine

Enforced by [`@idempotent_endpoint`](../../src/common/idempotency.py#L26-L97) and [`common/idempotency_service.py`](../../src/common/idempotency_service.py).

```mermaid
stateDiagram-v2
    [*] --> IN_PROGRESS : claim_idempotency_key()\n[UNIQUE(scope, key) available]\n/ insert row with SHA-256 request_hash

    IN_PROGRESS --> IN_PROGRESS : concurrent retry with same key & hash\n/ reject with 409 (idempotency_key_in_progress)

    IN_PROGRESS --> COMPLETED : handler returns 2xx or 4xx\n/ complete_idempotency_key() caches status & JSON body

    IN_PROGRESS --> [*] : handler returns 5xx or raises BaseException\n/ release_idempotency_key() deletes row for safe retry

    COMPLETED --> COMPLETED : replay with same key & same hash\n/ return cached response + X-Idempotent-Replay header

    COMPLETED --> COMPLETED : reuse with same key & different hash\n/ reject with 409 (idempotency_key_conflict)
```

### 3.2 `NotificationEvent` Transactional Outbox State Machine

Enforced by [`enqueue_notification_event()`](../../src/common/outbox.py#L33-L75).

```mermaid
stateDiagram-v2
    [*] --> PENDING : enqueue_notification_event()\n[inside Order DB transaction]\n/ persist outbox row & register transaction.on_commit()

    PENDING --> SENT : post-commit dispatch succeeds\n[LoggingNotificationDispatcher.dispatch() ok]\n/ update status = SENT

    PENDING --> FAILED : post-commit dispatch raises Exception\n/ log exception, update status = FAILED (order remains committed)

    SENT --> [*]
    FAILED --> [*]
```
