# Technical Decisions & Trade-Offs — Order & Inventory System

## 1. Architecture & Technology Rationale

### Why a Modular Monolith?
A single deployable **Modular Monolith** with five strictly bounded Django apps (`common`, `catalog`, `inventory`, `orders`, `payments`) gives us:
- **ACID transactionality across checkout boundaries:** Creating an `Order`, inserting `OrderItem` snapshots, reserving `Stock`, writing `StockMovement` ledger entries, and enqueuing `NotificationEvent` outbox rows all run in one PostgreSQL transaction—eliminating the distributed-saga overhead that microservices would require for this scope.
- **Clear domain boundaries without network hops:** Dependencies follow a strict one-way DAG (`common` ← `catalog` ← `inventory` ← `orders` ← `payments`), enforced by an automated AST test in `common/tests.py`. Each app cleanly separates `views.py`/`serializers.py` (HTTP transport), `services.py` (writes & transactions), `selectors.py` (read queries), and `models.py` (schema & invariants).

### Why Django + DRF + PostgreSQL?
- **PostgreSQL:** Provides true row-level pessimistic locking (`SELECT ... FOR UPDATE`), `CheckConstraint`s, partial `UniqueConstraint`s, and `JSONB` for idempotency responses and outbox payloads—allowing critical invariants to be enforced at *both* the application and database layers.
- **Django + DRF + `drf-spectacular`:** Rapid, mature ORM/migration tooling, first-class `transaction.atomic()` and `transaction.on_commit()` primitives, and auto-generated OpenAPI 3 / Swagger UI documentation kept in sync with serializer schemas.

---

## 2. Domain & Database Design Decisions

### Monetary Representation: Positive Integer Iranian Toman (`IRT`)
- **Decision:** Product unit prices use `PositiveIntegerField` (`price > 0`), while `Order.total_amount`, `OrderItem.line_total`, and `PaymentAttempt.amount` use `PositiveBigIntegerField` (`amount > 0`), defaulting to `IRT` (Iranian Toman).
- **Rationale:** Iranian Toman has no fractional subunits in standard e-commerce transactions. Storing integer minor/whole units avoids binary floating-point errors and decimal formatting drift. Using 64-bit integers (`BigInteger`) on computed totals and payment amounts prevents 32-bit signed integer overflow (`2,147,483,647`) on high-value or bulk multi-unit Toman orders.
- **Trade-off:** Supporting currencies with fractional subunits (e.g., USD cents) later would require storing amounts in minor units (cents) paired with a currency minor-unit exponent, rather than assuming 0 decimal places.

### Table & Invariant Choices
- **`PRODUCT` (`catalog`):** UUID primary keys prevent enumeration; `is_active` soft deactivation preserves foreign-key integrity with historical `OrderItem` rows. Has zero dependency on `inventory`.
- **`STOCK` (`inventory`, separated from `PRODUCT`):** Isolates high-contention `SELECT FOR UPDATE` checkout locks and frequent MVCC tuple writes from read-heavy catalog queries. Lazily initialized (`0/0`) on first stock read or receipt so `catalog` never imports `inventory`. Enforces `available_quantity >= 0` and `reserved_quantity >= 0` via PostgreSQL `CheckConstraint`s.
- **`STOCK_MOVEMENT` (Immutable Audit Ledger):** Append-only log (`RECEIVE`, `ADJUST`, `RESERVE`, `RELEASE`, `COMMIT`) recording `quantity_delta` and post-change snapshots (`available_after`, `reserved_after`). A PostgreSQL partial `UniqueConstraint` on `(stock, reference_type, reference_id, movement_type) WHERE reference_type = 'ORDER'` acts as a database-level defense-in-depth guardrail preventing duplicate order reservations, releases, or commits.
- **`ORDER` & `ORDER_ITEM` (`orders`):** Snapshots `unit_price` and `line_total` at checkout so future catalog price updates never mutate existing orders. Composite indexes on `(customer_id, -created_at)` optimize paginated customer order history, and `(status, reservation_expires_at)` optimizes expiry sweeps.
- **`PAYMENT_ATTEMPT` (`payments`):** 1-to-many child of `Order` preserving full attempt history across retries and failures. Uses nullable `UNIQUE` `provider_reference` so pre-gateway `PENDING` or failed attempts can store `NULL` without colliding. Models four explicit states: `PENDING`, `SUCCEEDED`, `FAILED`, and `REQUIRES_REFUND`.
- **`IDEMPOTENCY_KEY` (`common`):** Enforces `UNIQUE(scope, key)` with `status` (`IN_PROGRESS` / `COMPLETED`) and SHA-256 `request_hash` so conflicting payload reuse returns `409 Conflict`.
- **`NOTIFICATION_EVENT` (`common`, Transactional Outbox):** Decoupled from `orders.Order` via generic `(aggregate_type, aggregate_id)` columns (eliminating the `common` → `orders` circular dependency). Persisted synchronously inside the order transition transaction and dispatched via `transaction.on_commit()` so mock/external notification failures never roll back a confirmed or cancelled order.

---

## 3. Preventing Overselling & Handling Concurrency

1. **Pessimistic Row Locking (`SELECT ... FOR UPDATE`):** All stock reservations lock the target `Stock` rows inside `transaction.atomic()` before checking `available_quantity >= qty` and decrementing. Under simultaneous requests for the final unit, PostgreSQL serializes the competing transactions on the locked row; the winner commits `available_quantity = 0`, and all losing transactions observe `0` and fail cleanly with `409 Conflict`.
2. **Deadlock Prevention via Global Lock Ordering:** Multi-item orders sort requested items by `product_id` ascending before executing `Stock.objects.select_for_update().order_by("product_id")`. Because every checkout acquires stock locks in the exact same global order, circular waits (`[A, B]` vs `[B, A]`) cannot occur.
3. **Single-Release Guard Across Overlapping Flows:** Cancellation (`cancel_order`), payment failure (`fail_order_payment`), and expiry (`expire_overdue_reservations`) all acquire `SELECT ... FOR UPDATE` on the parent `Order` row first and verify `status == PENDING_PAYMENT`. Whichever transaction acquires the lock first transitions the order to a terminal state (`CANCELLED`, `PAYMENT_FAILED`, or `EXPIRED`) and releases stock once; any concurrent racer observes a terminal state and exits safely without releasing stock again.
4. **Commit-Before-Raise on Lazy Expiry:** When a cancellation or payment request arrives for an overdue `PENDING_PAYMENT` order, expiry and stock release execute in a dedicated `transaction.atomic()` block that commits *before* raising `409 Conflict` to the client—preventing exception-driven transaction rollbacks from leaving expired reservations stuck.

---

## 4. Idempotency & Partial Failure Handling

### Atomic Idempotency Claim
- **Problem with check-then-write:** Reading `IdempotencyKey`, running the handler, and inserting the key afterward leaves a race window where concurrent identical retries both execute side effects before hitting `IntegrityError`.
- **Solution:** `@idempotent_endpoint` atomically inserts an `IN_PROGRESS` row (`UNIQUE(scope, key)`) *before* executing the view:
  - **Winner:** Executes the operation; on `2xx`/`4xx` response, updates the record to `COMPLETED` with the serialized response; on `5xx` or uncaught exception, deletes the `IN_PROGRESS` row so transient errors can be retried.
  - **Concurrent duplicate:** Hits `IntegrityError`, sees `status == IN_PROGRESS`, and receives `409 Conflict` (`idempotency_key_in_progress`) without executing duplicate side effects.
  - **Sequential replay:** Sees `status == COMPLETED` and matching `request_hash`, returning the cached status/body with `X-Idempotent-Replay: true`.
  - **Payload mismatch:** Different `request_hash` on an existing key returns `409 Conflict` (`idempotency_key_conflict`).

### Split-Transaction Payments & Partial Failure Recovery
External payment gateways cannot share a PostgreSQL transaction with local inventory locks—holding DB locks during network I/O causes pool exhaustion and cascading timeouts. Our payment flow (`payments.services.submit_payment`) splits execution into four explicit steps:
1. **Pre-check (`orders.services.prepare_order_for_payment`):** Verifies the order is `PENDING_PAYMENT` and not expired (lazily expiring and committing if overdue). No lock is held afterward.
2. **Durable `PENDING` Audit Record:** Persists `PaymentAttempt(status=PENDING)` *before* invoking the gateway so even an abrupt process crash mid-call leaves a traceable record.
3. **External Gateway Call:** Executes `PaymentGateway.charge(...)` completely outside any DB transaction/lock. If the gateway raises an unexpected error, the attempt is marked `FAILED` and logged.
4. **Atomic Settlement (`confirm_order_payment` / `fail_order_payment`):** Re-acquires `Order` `SELECT ... FOR UPDATE` and re-verifies **both** `status == PENDING_PAYMENT` and `reservation_expires_at > now()`:
   - **Happy path (succeeded):** Commits reserved stock, transitions `Order` → `CONFIRMED`, enqueues `ORDER_CONFIRMED` outbox event, marks `PaymentAttempt` → `SUCCEEDED`.
   - **Declined path (failed):** Releases reserved stock once, transitions `Order` → `PAYMENT_FAILED`, marks `PaymentAttempt` → `FAILED`.
   - **Partial failure (gateway charged customer, but order expired or was cancelled during the gateway call):** `confirm_order_payment` refuses to confirm (and lazily expires if overdue), releasing stock at most once. `payments.services` marks `PaymentAttempt` → `REQUIRES_REFUND` while preserving `provider_reference` and emits a structured `ERROR` log so an operator or asynchronous refund job can refund the external charge safely without data loss.

---

## 5. Known Limitations & Next Improvements

1. **Authentication & Authorization:** `customer_id` is currently client-supplied. Next step: integrate JWT/OAuth authentication, derive `customer_id` from the token, and restrict catalog/inventory/operations endpoints to admin/staff roles.
2. **Asynchronous Payment & Refund Workers:** Simulated payments run synchronously in the HTTP request lifecycle, and `REQUIRES_REFUND` / stuck `PENDING` payment attempts rely on log alerts and manual/batch reconciliation. At scale, introduce a background worker (e.g., Celery/Dramatiq) to poll unresolved `PENDING` attempts with the gateway, execute automated refunds for `REQUIRES_REFUND` records, and handle async gateway webhooks.
3. **Scheduled Expiry & Outbox Delivery:** Reservation expiry relies on periodic invocation of `manage.py release_expired_reservations` (or the ops endpoint), and outbox dispatch runs in `transaction.on_commit()`. Production scale would add a periodic scheduler/beat worker for expiry sweeps, an outbox relay polling `PENDING`/`FAILED` `NotificationEvent` rows with exponential backoff, and a sweeper for stale `IN_PROGRESS` `IdempotencyKey` rows from crashed workers.
4. **Order Payment Retries vs. Terminal Failure:** Currently a failed payment transitions the order to terminal `PAYMENT_FAILED` and releases stock immediately (strictly matching the requirement that failed orders do not retain reserved stock). If business rules later require allowing multiple card retries within the same reservation TTL, introduce a `PAYMENT_RETRYABLE` policy bounded by `reservation_expires_at`.
5. **High-Volume Pagination & Indexing:** `PageNumberPagination` works well for small-to-medium datasets; very large `StockMovement` ledgers or order histories would benefit from keyset/cursor pagination and time-based table partitioning.
