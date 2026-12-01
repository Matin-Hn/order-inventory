# **Order & Inventory System — Requirements Clarification & DB Design Decisions**

# **1\. Scope Assumptions & Core Invariants**

## **1.1 Architectural & Operational Assumptions**

* **Architecture:** Modular Monolith (`Django` \+ `DRF` \+ `PostgreSQL`) with domain logic isolated in service and selector layers.  
* **Identity & Pricing:** Simplified auth using a client-provided `customer_id`; all line and order totals are computed server-side from authoritative `PRODUCT.price` values.  
* **Reservation Expiry:** Configurable via `RESERVATION_TTL_SECONDS` (`reservation_expires_at = created_at + TTL`) and enforced via a management command (`release_expired_reservations`) and an operational endpoint (`POST /api/v1/operations/expire-reservations/`).  
* **Payments & Notifications:** In-process simulated payment gateway; notifications persisted via the Transactional Outbox pattern and dispatched via a mock/log adapter.

## **1.2 Core Business Invariants**

1. **Authoritative Pricing:** Client prices are ignored; `ORDER_ITEM.unit_price` snapshots active `PRODUCT.price` at checkout.  
2. **Valid Line Items:** Orders require at least one active product with `quantity > 0`.  
3. **Non-Negative Stock:** `available_quantity >= 0` and `reserved_quantity >= 0` enforced in code and PostgreSQL `CheckConstraint` rules.  
4. **No Overselling:** Concurrent orders cannot reserve more units than `available_quantity`.  
5. **Single Stock Release:** Reserved stock can be released at most once across cancellation, payment failure, and TTL expiry.  
6. **Strict State Transitions:** Only valid transitions from `PENDING_PAYMENT` (`CONFIRMED`, `PAYMENT_FAILED`, `CANCELLED`, `EXPIRED`) are allowed; terminal states are immutable.  
7. **Idempotency:** Retrying a mutating request with the same `(scope, Idempotency-Key)` replays the original response without duplicating side effects.

---

# **2\. Database Design Decisions & Rationale**

* **PRODUCT (Catalog):** Uses UUID primary keys to prevent enumeration and `is_active` soft deactivation to preserve referential integrity with historical orders. Enforces unique `sku` and `price >= 0`.  
* **STOCK (Separated from PRODUCT):** Isolates row-level checkout locks (`SELECT FOR UPDATE`) and high-frequency PostgreSQL MVCC tuple updates from read-heavy catalog queries. Tracks `available_quantity` and `reserved_quantity` separately with non-negative `CheckConstraint` rules.  
* **STOCK\_MOVEMENT (Immutable Ledger):** Append-only audit log (`RECEIVE`, `ADJUST`, `RESERVE`, `RELEASE`, `COMMIT`) storing post-change snapshots (`available_after`, `reserved_after`) and business references. A partial unique constraint on order-scoped movements serves as a database-level defense-in-depth guardrail against duplicate stock mutations.  
* **ORDER & ORDER\_ITEM:** Snapshots `unit_price` and `line_total` on `ORDER_ITEM` so catalog price changes never alter past orders. Uses composite indexes on `(customer_id, created_at)` for paginated history and `(status, reservation_expires_at)` for fast expiry sweeps, plus `UNIQUE(order_id, product_id)`.  
* **PAYMENT\_ATTEMPT:** Models payment attempts as a 1-to-many child entity to preserve full audit history across retries. Uses a nullable `UNIQUE` `provider_reference` so pre-gateway failures can store `NULL` without violating uniqueness.  
* **IDEMPOTENCY\_KEY:** Enforces `UNIQUE(scope, key)` for safe retries and stores `request_hash` to reject conflicting payloads (`409`/`422`) reusing the same key.  
* **NOTIFICATION\_EVENT (Transactional Outbox):** Persists `ORDER_CONFIRMED` and `ORDER_CANCELLED` events synchronously inside the order-transition transaction, while dispatching to the mock/log adapter after commit—preventing lost events on crashes or rollbacks from external notification failures.

# **3\. Concurrency & Failure-Handling Principles**

* **Deadlock-Free Reservation:** Order items are sorted by `product_id` before acquiring `SELECT FOR UPDATE` locks on `STOCK` inside `transaction.atomic()`, preventing circular waits and overselling.  
* **Split-Transaction Payment Flow:** External payment simulation runs outside database locks—(1) reserve stock in `PENDING_PAYMENT`, (2) call simulated gateway, (3) lock `ORDER` with `SELECT FOR UPDATE` to commit or release stock.  
* **Single-Release Guard:** Cancellation, payment failure, and expiry flows all lock `ORDER` (`SELECT FOR UPDATE`) and verify `status == PENDING_PAYMENT` before releasing stock; competing flows see a terminal state and exit safely as a no-op.

