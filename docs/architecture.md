# System Architecture — Order & Inventory Management System

## 1. Architectural Style & High-Level Overview

The system is designed as a **Modular Monolith** built with **Django**, **Django REST Framework (DRF)**, and **PostgreSQL**. This architecture keeps operational overhead minimal while enforcing strict domain boundaries, ACID transaction guarantees, and straightforward testability without distributed-system complexity.

### Layered Structure Inside Each Module
- **API Layer (`views.py`, `serializers.py`):** Handles HTTP request parsing, input schema validation, idempotency header extraction, and HTTP status mapping. Contains zero business logic.
- **Service Layer (`services.py`):** Owns all write operations, state transitions, transaction boundaries (`transaction.atomic()`), and pessimistic row locking (`select_for_update()`).
- **Selector Layer (`selectors.py`):** Owns read-only queries, filtering, and pagination optimizations (`select_related`, `prefetch_related`).
- **Domain Models (`models.py`):** Defines persistence schemas, relational integrity, database indexes, and PostgreSQL `CheckConstraint` / `UniqueConstraint` invariants.

---

## 2. Component & Module Dependency Diagram

```mermaid
flowchart TB
    Client["HTTP Clients / Swagger UI"] -->|"REST JSON + Idempotency-Key"| API["DRF API Layer (Views & Serializers)"]

    subgraph Monolith["Django Modular Monolith"]
        API --> Common["common\n(Idempotency, Exceptions, Logging)"]
        API --> CatalogSvc["catalog\n(Product Management)"]
        API --> InventorySvc["inventory\n(Stock & Ledger)"]
        API --> OrdersSvc["orders\n(Checkout, State Machine, Expiry)"]
        API --> PaymentsSvc["payments\n(Payment Orchestration)"]

        OrdersSvc -->|"Read active prices"| CatalogSvc
        OrdersSvc -->|"Reserve / Release / Commit stock"| InventorySvc
        PaymentsSvc -->|"Confirm / Fail order"| OrdersSvc
        OrdersSvc -->|"Persist Outbox event"| Common
    end

    CatalogSvc --> DB[("PostgreSQL\nACID, Row Locks, Constraints")]
    InventorySvc --> DB
    OrdersSvc --> DB
    PaymentsSvc --> DB
    Common --> DB

    PaymentsSvc -.->|"In-process call (outside DB lock)"| Gateway["Simulated Payment Gateway"]
    Common -.->|"Post-commit dispatch"| Notifier["Mock Notification Dispatcher"]
    Scheduler["Management Command / Ops Endpoint"] -->|"Sweep expired orders"| OrdersSvc
```

### Module Boundaries & Dependency Rules
1. **`catalog`:** Manages product lifecycle (`SKU`, pricing, active/inactive status). Has no dependency on `orders` or `payments`.
2. **`inventory`:** Manages `STOCK` (`available_quantity`, `reserved_quantity`) and the immutable `STOCK_MOVEMENT` ledger. Exposes atomic domain operations (`receive_stock`, `adjust_stock`, `reserve_items`, `release_items`, `commit_items`).
3. **`orders`:** Orchestrates order creation, server-side total calculation, order state transitions, cancellation, and reservation expiry.
4. **`payments`:** Executes simulated payment attempts and delegates order confirmation or failure handling back to `orders`.
5. **`common`:** Provides cross-cutting infrastructure: `Idempotency-Key` storage/replay, `NOTIFICATION_EVENT` transactional outbox dispatcher, structured logging, and standardized error responses.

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
    participant DB as PostgreSQL
    participant Gateway as Simulated Payment Gateway
    participant Outbox as Notification Dispatcher

    Client->>API: POST /api/v1/orders (Idempotency-Key)
    API->>DB: Lock/Check IDEMPOTENCY_KEY
    API->>OrderSvc: create_order(customer_id, items)
    rect rgb(240, 248, 255)
        Note over OrderSvc,DB: Transaction 1: Atomic Stock Reservation
        OrderSvc->>DB: BEGIN TRANSACTION
        OrderSvc->>InvSvc: reserve_items(sorted by product_id)
        InvSvc->>DB: SELECT ... FROM stock WHERE product_id IN (...) ORDER BY product_id FOR UPDATE
        InvSvc->>DB: Validate available >= qty, move available -> reserved, insert STOCK_MOVEMENT
        OrderSvc->>DB: Insert ORDER (PENDING_PAYMENT) & ORDER_ITEM (price snapshot)
        OrderSvc->>DB: Save response in IDEMPOTENCY_KEY & COMMIT
    end
    API-->>Client: 201 Created (PENDING_PAYMENT)

    Client->>API: POST /api/v1/orders/{id}/payments (Idempotency-Key)
    API->>Gateway: simulate_charge(order_id, amount) [Outside DB Lock]
    Gateway-->>API: Result (SUCCEEDED / FAILED + provider_ref)

    rect rgb(245, 255, 245)
        Note over OrderSvc,DB: Transaction 2: Atomic Settlement & Outbox
        API->>OrderSvc: settle_payment(order_id, gateway_result)
        OrderSvc->>DB: BEGIN TRANSACTION
        OrderSvc->>DB: SELECT * FROM order WHERE id = :id FOR UPDATE
        OrderSvc->>DB: Verify status == PENDING_PAYMENT & record PAYMENT_ATTEMPT
        alt Payment Succeeded
            OrderSvc->>InvSvc: commit_items(order) [decrease reserved_quantity]
            OrderSvc->>DB: Transition ORDER -> CONFIRMED & insert NOTIFICATION_EVENT
        else Payment Failed
            OrderSvc->>InvSvc: release_items(order) [reserved -> available]
            OrderSvc->>DB: Transition ORDER -> PAYMENT_FAILED
        end
        OrderSvc->>DB: COMMIT
    end
    OrderSvc-)Outbox: Dispatch ORDER_CONFIRMED log/mock after commit
    API-->>Client: 200 OK (Final Order State)
```

---

## 4. Order State Machine

All order status updates pass through a single transition guard in `orders.services`. Any transition not explicitly listed below raises a domain error (`409 Conflict`).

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

- **Concurrent Checkout Deadlocks:** Multi-item orders sort line items by `product_id` ascending before executing `SELECT ... FOR UPDATE` on `STOCK`, guaranteeing a global lock acquisition order.
- **Race Between Cancellation and Expiry:** Both flows lock the `ORDER` row with `SELECT ... FOR UPDATE` first and assert `status == PENDING_PAYMENT`. The winning transaction transitions the order and releases stock; the losing transaction observes a terminal state and exits cleanly without double-releasing stock.
- **Notification Failure Isolation:** Events are persisted inside `Transaction 2` (`NOTIFICATION_EVENT`), while mock/log dispatch runs in `transaction.on_commit()`. A failure in the notification adapter never rolls back a confirmed order.
- **Known Trade-Offs & Future Scale:**
  - *Synchronous Payment Endpoint:* Payment simulation runs synchronously within the HTTP request for simplicity; under high traffic, this would shift to an asynchronous webhook + background worker model.
  - *Periodic Expiry Sweep:* Expiry relies on a scheduled management command (`release_expired_reservations`) or operational endpoint rather than per-order delayed queues; high-volume deployments would pair this with Celery/Redis or PostgreSQL partitioning.
