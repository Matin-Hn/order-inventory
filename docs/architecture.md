# System Architecture — Order & Inventory Management System

## 1. Architectural Style & High-Level Overview

The system is designed as a **Modular Monolith** built with **Django**, **Django REST Framework (DRF)**, and **PostgreSQL**. This architecture keeps operational overhead minimal while enforcing strict domain boundaries, ACID transaction guarantees, and straightforward testability without distributed-system complexity.

### Layered Structure Inside Each Module
- **API Layer (`views.py`, `serializers.py`):** Handles HTTP request parsing, input schema validation, idempotency header extraction, and HTTP status mapping. Contains zero business logic and zero raw ORM queries.
- **Service Layer (`services.py`):** Owns all write operations, state transitions, transaction boundaries (`transaction.atomic()`), and pessimistic row locking (`select_for_update()`).
- **Selector Layer (`selectors.py`):** Owns read-only queries, filtering, and query optimizations (`select_related`, `prefetch_related`).
- **Domain Models (`models.py`):** Defines persistence schemas, relational integrity, database indexes, and PostgreSQL `CheckConstraint` / `UniqueConstraint` invariants.

---

## 2. Component & Module Dependency Diagram

Dependencies form a strict acyclic DAG (`common` ← `catalog` ← `inventory` ← `orders` ← `payments`), verified automatically by `ModularArchitectureGuardTestCase` in `src/common/tests.py`.

```mermaid
flowchart TB
    Client["HTTP Clients / Swagger UI"] -->|"REST JSON + Idempotency-Key"| API["DRF API Layer (Views & Serializers)"]

    subgraph Monolith["Django Modular Monolith (Acyclic DAG)"]
        API --> Common["common\n(Idempotency, Outbox, Exceptions, JSON Logging)"]
        API --> CatalogSvc["catalog\n(Product Management)"]
        API --> InventorySvc["inventory\n(Stock & Audit Ledger)"]
        API --> OrdersSvc["orders\n(Checkout, State Machine, Settlement, Expiry)"]
        API --> PaymentsSvc["payments\n(Payment Orchestration & Attempt History)"]

        InventorySvc -->|"Validate product exists"| CatalogSvc
        OrdersSvc -->|"Read active IRT prices"| CatalogSvc
        OrdersSvc -->|"Reserve / Release / Commit stock"| InventorySvc
        PaymentsSvc -->|"Prepare / Confirm / Fail order"| OrdersSvc
        OrdersSvc -->|"Persist Outbox event"| Common
    end

    CatalogSvc --> DB[("PostgreSQL\nACID, Row Locks, Constraints")]
    InventorySvc --> DB
    OrdersSvc --> DB
    PaymentsSvc --> DB
    Common --> DB

    PaymentsSvc -.->|"PaymentGateway Protocol (outside DB lock)"| Gateway["Simulated Payment Gateway"]
    Common -.->|"Post-commit dispatch"| Notifier["Mock Notification Dispatcher"]
    Scheduler["manage.py release_expired_reservations / Ops Endpoint"] -->|"Sweep expired orders"| OrdersSvc
```

### Module Boundaries & Dependency Rules
1. **`common` (`C_e = 0`):** Cross-cutting infrastructure with zero domain-app dependencies: atomic `IdempotencyKey` claiming/replay, generic `(aggregate_type, aggregate_id)` `NotificationEvent` transactional outbox, structured JSON logging, pagination, and standardized error responses.
2. **`catalog` (→ `common`):** Manages product lifecycle (`SKU`, positive integer IRT pricing, active/inactive status). Zero dependency on `inventory`, `orders`, or `payments`.
3. **`inventory` (→ `common`, `catalog`):** Manages `Stock` (`available_quantity`, `reserved_quantity`) and immutable `StockMovement` ledger. Lazily initializes zero-balance stock records and exposes atomic domain operations (`receive_stock`, `adjust_stock`, `reserve_items`, `release_items`, `commit_items`).
4. **`orders` (→ `common`, `catalog`, `inventory`):** Owns the `Order` aggregate, server-side total calculation, state machine, cancellation, reservation expiry, and atomic payment settlement (`prepare_order_for_payment`, `confirm_order_payment`, `fail_order_payment`).
5. **`payments` (→ `common`, `orders`):** Persists `PaymentAttempt` records, calls `PaymentGateway` outside DB locks, delegates order confirmation/failure to `orders.services`, and flags partial failures as `REQUIRES_REFUND`. Never touches `inventory` or locks `Order` rows directly.

---

## 3. Critical Execution Flows (Split-Transaction & Concurrency)

External payment simulation is intentionally decoupled from inventory locks so slow or failing gateway calls never hold database row locks or leave partial reservations.

```mermaid
sequenceDiagram
    autonumber
    actor Client
    participant API as DRF API + Idempotency
    participant OrderSvc as orders.services
    participant InvSvc as inventory.services
    participant PaySvc as payments.services
    participant DB as PostgreSQL
    participant Gateway as Simulated Payment Gateway
    participant Outbox as Notification Dispatcher

    Client->>API: POST /api/v1/orders/ (Idempotency-Key)
    API->>DB: Atomically claim IN_PROGRESS IDEMPOTENCY_KEY
    API->>OrderSvc: create_order(customer_id, items)
    rect rgb(240, 248, 255)
        Note over OrderSvc,DB: Transaction 1: Atomic Stock Reservation
        OrderSvc->>DB: BEGIN TRANSACTION
        OrderSvc->>DB: Insert ORDER (PENDING_PAYMENT) & ORDER_ITEM (IRT price snapshot)
        OrderSvc->>InvSvc: reserve_items(sorted by product_id)
        InvSvc->>DB: SELECT ... FROM stock WHERE product_id IN (...) ORDER BY product_id FOR UPDATE
        InvSvc->>DB: Validate available >= qty, move available -> reserved, insert STOCK_MOVEMENT
        OrderSvc->>DB: COMMIT
    end
    API->>DB: Mark IDEMPOTENCY_KEY COMPLETED with cached response
    API-->>Client: 201 Created (PENDING_PAYMENT)

    Client->>API: POST /api/v1/orders/{id}/payments/ (Idempotency-Key)
    API->>DB: Atomically claim IN_PROGRESS IDEMPOTENCY_KEY
    API->>PaySvc: submit_payment(order_id, simulate_outcome)
    PaySvc->>OrderSvc: prepare_order_for_payment(order_id)
    PaySvc->>DB: Insert PAYMENT_ATTEMPT (PENDING)
    PaySvc->>Gateway: charge(order_id, amount, currency) [Outside DB Lock]
    Gateway-->>PaySvc: GatewayChargeResult (SUCCEEDED / FAILED + provider_ref)

    rect rgb(245, 255, 245)
        Note over OrderSvc,DB: Transaction 2: Atomic Order Settlement & Outbox
        alt Gateway Succeeded
            PaySvc->>OrderSvc: confirm_order_payment(order_id, provider_ref)
            OrderSvc->>DB: BEGIN TRANSACTION & SELECT * FROM order FOR UPDATE
            OrderSvc->>DB: Re-check status == PENDING_PAYMENT & TTL > now()
            alt Still Valid
                OrderSvc->>InvSvc: commit_items(order) [decrease reserved_quantity]
                OrderSvc->>DB: Transition ORDER -> CONFIRMED & insert NOTIFICATION_EVENT
                OrderSvc->>DB: COMMIT
                OrderSvc-)Outbox: Dispatch ORDER_CONFIRMED after commit
                PaySvc->>DB: Update PAYMENT_ATTEMPT -> SUCCEEDED
            else Expired or Cancelled Mid-Flight (Partial Failure)
                OrderSvc->>DB: Expire if overdue (release stock once) & COMMIT
                PaySvc->>DB: Update PAYMENT_ATTEMPT -> REQUIRES_REFUND (preserve provider_ref)
            end
        else Gateway Failed
            PaySvc->>OrderSvc: fail_order_payment(order_id, failure_reason)
            OrderSvc->>DB: Lock ORDER, release_items(order), transition -> PAYMENT_FAILED & COMMIT
            PaySvc->>DB: Update PAYMENT_ATTEMPT -> FAILED
        end
    end
    API-->>Client: 200 OK (Final Attempt) or 409 Conflict (Partial Failure)
```

---

## 4. Order State Machine

All order status updates pass through [`transition_order_status`](../src/orders/services.py) in `orders.services`. Any transition not explicitly listed below raises `ConflictDomainError` (`409 Conflict`).

```mermaid
stateDiagram-v2
    [*] --> PENDING_PAYMENT : Order Created (Stock Reserved)

    PENDING_PAYMENT --> CONFIRMED : Payment Succeeded\n[Commit Reserved Stock + Outbox Event]
    PENDING_PAYMENT --> PAYMENT_FAILED : Payment Failed\n[Release Reserved Stock]
    PENDING_PAYMENT --> CANCELLED : Customer Cancelled\n[Release Reserved Stock + Outbox Event]
    PENDING_PAYMENT --> EXPIRED : TTL Elapsed\n[Release Reserved Stock]

    CONFIRMED --> [*]
    PAYMENT_FAILED --> [*]
    CANCELLED --> [*]
    EXPIRED --> [*]
```

---

## 5. Failure Handling & Trade-Offs

- **Concurrent Checkout Deadlocks:** Multi-item orders sort line items by `product_id` ascending before executing `SELECT ... FOR UPDATE` on `Stock`, guaranteeing a global lock acquisition order.
- **Race Between Cancellation, Payment Failure, and Expiry:** All three flows lock the `Order` row with `SELECT ... FOR UPDATE` first and assert `status == PENDING_PAYMENT`. The winning transaction transitions the order and releases stock; losing transactions observe a terminal state and exit without double-releasing stock.
- **Partial Payment Failure Isolation:** If the external gateway succeeds while the order expires or is cancelled mid-flight, the `PaymentAttempt` is durably marked `REQUIRES_REFUND` with its `provider_reference` preserved for reconciliation rather than silently dropping the charge or violating order state invariants.
- **Notification Failure Isolation:** Events are persisted inside Transaction 2 (`NotificationEvent`), while mock/log dispatch runs in `transaction.on_commit()`. A failure in the notification adapter marks the event `FAILED` and never rolls back a confirmed or cancelled order.
- **Periodic Expiry Sweep:** Expiry relies on lazy checks plus `python src/manage.py release_expired_reservations` or `POST /api/v1/operations/expire-reservations/`; high-volume deployments would schedule this via Celery Beat/cron and pair it with an outbox relay worker.
