# Order & Inventory Management System

Backend API for an e-commerce order, inventory reservation, and simulated payment system, built as a **Modular Monolith** with **Django**, **Django REST Framework (DRF)**, and **PostgreSQL**.

## Documentation Map

- **System Architecture & Diagrams:** [docs/architecture.md](docs/architecture.md) ([architecture.png](docs/diagrams/architecture.png))
- **Database ER Diagram:** [docs/diagrams/erd.mmd](docs/diagrams/erd.mmd) ([erd.png](docs/diagrams/erd.png))
- **Technical Decisions & Trade-Offs:** [docs/technical-decisions.md](docs/technical-decisions.md)
- **Interactive OpenAPI Docs (when running):**
  - Swagger UI: `http://127.0.0.1:8000/api/docs/`
  - ReDoc: `http://127.0.0.1:8000/api/redoc/`
  - OpenAPI 3 Schema: `http://127.0.0.1:8000/api/schema/`

---

## Core Design Highlights

- **Strict Acyclic Modular Monolith:** Five Django apps (`common`, `catalog`, `inventory`, `orders`, `payments`) following a strict one-way dependency DAG (`common` ← `catalog` ← `inventory` ← `orders` ← `payments`), enforced by an automated AST architecture test.
- **No Overselling Under Concurrency:** Order placement sorts line items by `product_id` ascending before acquiring PostgreSQL `SELECT ... FOR UPDATE` row locks on `Stock`, preventing both overselling and multi-item deadlocks.
- **Single-Release Guarantee:** Cancellation, payment failure, and TTL expiry all lock the parent `Order` row with `SELECT ... FOR UPDATE` and verify `PENDING_PAYMENT` before releasing stock—backed by a PostgreSQL partial `UniqueConstraint` on `StockMovement`.
- **Atomic Idempotency:** Mutating checkout and payment endpoints claim an `IN_PROGRESS` key in `IdempotencyKey` *before* executing side effects, preventing concurrent duplicate orders or duplicate gateway charges.
- **Split-Transaction Payment & Partial Failure Handling:** External payment simulation runs outside DB locks; every attempt is persisted `PENDING` beforehand, and if an order expires or cancels mid-gateway-call, the charge is durably flagged `REQUIRES_REFUND` with its `provider_reference` preserved for reconciliation.
- **Transactional Outbox Notifications:** `ORDER_CONFIRMED` and `ORDER_CANCELLED` events are written inside the order state-transition transaction and dispatched to a structured-log mock adapter in `transaction.on_commit()`.
- **Monetary Precision (`IRT`):** Prices are stored as positive integers in Iranian Toman (`IRT`, zero-decimal currency) with 64-bit integer order/line/payment totals (`PositiveBigIntegerField`) to avoid floating-point rounding and 32-bit overflow.

---

## Scope & Assumptions

- **Authentication:** Simplified per assignment scope—clients identify themselves via a `customer_id` string on order creation and listing. Production deployment would replace this with JWT/session auth deriving `customer_id` from the authenticated principal and separating admin/staff permissions for catalog, inventory, and operations endpoints.
- **Simulated Payments:** Uses an in-process deterministic gateway (`SimulatedPaymentGateway`) behind a `PaymentGateway` `Protocol` supporting `SUCCEED` and `FAIL` outcomes.
- **Notifications:** Persisted in `NotificationEvent` and dispatched via a mock structured-logging adapter (`LoggingNotificationDispatcher`).
- **Reservation Expiry:** Controlled by `RESERVATION_TTL_SECONDS` (default `900` seconds = 15 minutes) and enforced via lazy expiry checks (on payment/cancel attempts), the operational endpoint `POST /api/v1/operations/expire-reservations/`, and the scheduled management command `release_expired_reservations`.

---

## Prerequisites

- Python **3.12+**
- Docker & Docker Compose (for PostgreSQL 18) — or a local PostgreSQL 15+ instance

---

## Setup & Run Instructions

### 1. Clone and create virtual environment

```bash
python3 -m venv src/.venv
source src/.venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure environment variables

Copy `.env.example` to `.env` and adjust values as needed:

```bash
cp .env.example .env
```

| Variable | Required | Default | Description |
| :--- | :---: | :--- | :--- |
| `POSTGRES_DB` | Yes | — | PostgreSQL database name |
| `POSTGRES_USER` | Yes | — | PostgreSQL user |
| `POSTGRES_PASSWORD` | Yes | — | PostgreSQL password |
| `POSTGRES_HOST` | Yes | `127.0.0.1` | PostgreSQL host |
| `POSTGRES_PORT` | Yes | `5432` | PostgreSQL port |
| `DJANGO_SECRET_KEY` | Prod | local dev fallback | Django signing secret |
| `DJANGO_DEBUG` | No | `True` | Enable debug mode (`False` in prod) |
| `DJANGO_ALLOWED_HOSTS` | No | `127.0.0.1,localhost` | Comma-separated allowed hosts |
| `RESERVATION_TTL_SECONDS` | No | `900` | Reservation expiry window in seconds |
| `DEFAULT_CURRENCY` | No | `IRT` | Default ISO/local currency code |
| `LOG_LEVEL` | No | `INFO` | Structured JSON log level |

### 3. Start PostgreSQL and run migrations

```bash
docker compose up -d
python src/manage.py migrate
```

### 4. Start the API server

```bash
python src/manage.py runserver
```

### 5. Run reservation expiry sweep (manual / cron)

```bash
python src/manage.py release_expired_reservations
```

---

## API Reference

### Endpoint Overview

| Capability | Method & Path | Notes |
| :--- | :--- | :--- |
| **Products** | `POST /api/v1/products/` | Create product (positive integer `price` in IRT) |
| | `GET /api/v1/products/?include_inactive=false` | Paginated product list |
| | `GET /api/v1/products/{product_id}/` | Retrieve product |
| | `PATCH /api/v1/products/{product_id}/` | Update product fields |
| | `DELETE /api/v1/products/{product_id}/` | Soft-deactivate product (`is_active=false`) |
| **Inventory** | `GET /api/v1/products/{product_id}/stock/` | View available & reserved stock |
| | `POST /api/v1/products/{product_id}/stock/receive/` | Receive positive stock quantity |
| | `POST /api/v1/products/{product_id}/stock/adjust/` | Adjust stock (`quantity_delta != 0`, non-negative result) |
| | `GET /api/v1/products/{product_id}/stock/movements/` | Paginated immutable stock audit ledger |
| **Orders** | `POST /api/v1/orders/` | Create order & reserve stock (`Idempotency-Key` required) |
| | `GET /api/v1/orders/?customer_id=...` | Paginated order list (optionally filtered by customer) |
| | `GET /api/v1/orders/{order_id}/` | Retrieve order & line items |
| | `POST /api/v1/orders/{order_id}/cancel/` | Cancel `PENDING_PAYMENT` order & release stock |
| **Payments** | `POST /api/v1/orders/{order_id}/payments/` | Submit simulated payment (`Idempotency-Key` required) |
| | `GET /api/v1/orders/{order_id}/payments/` | Paginated list of payment attempts for an order |
| **Operations** | `POST /api/v1/operations/expire-reservations/` | Sweep overdue unpaid reservations |

### Pagination & Error Conventions

- **Pagination:** All list endpoints use page-number pagination (`?page=1&page_size=20`, max `page_size=100`):
  ```json
  {
    "count": 42,
    "next": "http://127.0.0.1:8000/api/v1/orders/?page=2",
    "previous": null,
    "results": []
  }
  ```
- **Error Envelope:** All domain and validation errors return a uniform JSON envelope:
  ```json
  {
    "error": {
      "code": "conflict",
      "message": "Insufficient stock for product '...'. Available: 1, requested: 3."
    }
  }
  ```
- **HTTP Status Codes:** `200 OK`, `201 Created`, `400 Bad Request` (validation / missing `Idempotency-Key`), `404 Not Found`, `409 Conflict` (insufficient stock, duplicate SKU, invalid state transition, idempotency payload conflict or in-progress key, partial payment settlement conflict).
- **Idempotency Replay:** Replaying a completed request with the same `Idempotency-Key` and identical payload returns the original status code, body, and header `X-Idempotent-Replay: true`.

### Example API Workflow

#### 1. Create a product

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/products/ \
  -H "Content-Type: application/json" \
  -d '{
    "sku": "KB-MECH-01",
    "name": "Mechanical Keyboard",
    "description": "Hot-swappable tactile keyboard",
    "price": 3500000
  }'
```

Response (`201 Created`):
```json
{
  "id": "b7c0d2a8-8b2f-4d1a-9a6e-1234567890ab",
  "sku": "KB-MECH-01",
  "name": "Mechanical Keyboard",
  "description": "Hot-swappable tactile keyboard",
  "price": 3500000,
  "is_active": true,
  "created_at": "2026-12-07T07:30:00Z",
  "updated_at": "2026-12-07T07:30:00Z"
}
```

#### 2. Receive stock

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/products/<PRODUCT_ID>/stock/receive/ \
  -H "Content-Type: application/json" \
  -d '{
    "quantity": 10,
    "reference_id": "PO-2026-01",
    "reason": "Initial supplier receipt"
  }'
```

Response (`200 OK`):
```json
{
  "product_id": "b7c0d2a8-8b2f-4d1a-9a6e-1234567890ab",
  "sku": "KB-MECH-01",
  "product_name": "Mechanical Keyboard",
  "available_quantity": 10,
  "reserved_quantity": 0,
  "updated_at": "2026-12-07T07:31:00Z"
}
```

#### 3. Place an order (idempotent)

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/orders/ \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: checkout-order-0001" \
  -d '{
    "customer_id": "cust-42",
    "items": [
      {"product_id": "<PRODUCT_ID>", "quantity": 2}
    ]
  }'
```

Response (`201 Created`):
```json
{
  "id": "e1f2a3b4-c5d6-7890-abcd-ef1234567890",
  "customer_id": "cust-42",
  "status": "PENDING_PAYMENT",
  "total_amount": 7000000,
  "currency": "IRT",
  "reservation_expires_at": "2026-12-07T07:47:00Z",
  "confirmed_at": null,
  "cancelled_at": null,
  "cancellation_reason": "",
  "items": [
    {
      "id": "99887766-5544-3322-1100-aabbccddeeff",
      "product_id": "b7c0d2a8-8b2f-4d1a-9a6e-1234567890ab",
      "sku": "KB-MECH-01",
      "product_name": "Mechanical Keyboard",
      "quantity": 2,
      "unit_price": 3500000,
      "line_total": 7000000
    }
  ],
  "created_at": "2026-12-07T07:32:00Z",
  "updated_at": "2026-12-07T07:32:00Z"
}
```

#### 4. Submit simulated payment (idempotent)

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/orders/<ORDER_ID>/payments/ \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: pay-order-0001" \
  -d '{"simulate_outcome": "SUCCEED"}'
```

Response (`200 OK`):
```json
{
  "id": "11223344-5566-7788-99aa-bbccddeeff00",
  "order_id": "e1f2a3b4-c5d6-7890-abcd-ef1234567890",
  "order_status": "CONFIRMED",
  "amount": 7000000,
  "status": "SUCCEEDED",
  "provider_reference": "sim_pay_9f8e7d6c5b4a3210",
  "failure_reason": "",
  "created_at": "2026-12-07T07:33:00Z"
}
```

#### 5. Trigger reservation expiry sweep

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/operations/expire-reservations/
```

Response (`200 OK`):
```json
{
  "expired_count": 1
}
```

---

## Running Automated Tests

Ensure PostgreSQL is running and `.env` points to it, then execute from `src/`:

```bash
cd src
python manage.py test --verbosity=2
```

Or from the repository root by specifying app labels:

```bash
python src/manage.py test catalog inventory orders payments common --verbosity=2
```

Validate the OpenAPI schema for zero warnings:

```bash
python src/manage.py spectacular --validate --fail-on-warn --file /dev/null
```

### What the Test Suite Covers (34 Tests)

- **Catalog (`catalog.tests`):** Product CRUD, soft deactivation, duplicate SKU conflict, integer IRT price validation.
- **Inventory (`inventory.tests`):** Lazy stock initialization, receive/adjust movements, negative-stock rejection at API/service/DB-constraint levels, atomic transaction contract enforcement.
- **Orders (`orders.tests`):** Order state-machine unit tests, server-side pricing & price-change snapshot immutability, atomic multi-item insufficient-stock rollback, customer order pagination, cancellation & lazy-expiry commit behavior, expiry endpoint & management command.
- **Real PostgreSQL Concurrency (`orders.tests.OrderConcurrencyTestCase`):** Multi-threaded `TransactionTestCase` + `threading.Barrier` tests proving:
  - 5 concurrent orders competing for 1 final unit yield exactly 1 order and 4 conflicts (zero overselling).
  - Concurrent multi-item orders in opposite item orders (`[A, B]` vs `[B, A]`) complete without deadlocks.
  - Overlapping cancellation, expiry sweep, and payment failure release reserved stock **exactly once**.
- **Payments (`payments.tests`):** Payment success/failure flows, terminal-state rejection, and injected-gateway partial-failure tests proving mid-flight expiry/cancellation flags `PaymentAttempt` as `REQUIRES_REFUND` without double-releasing stock.
- **Common & Architecture (`common.tests`):** Missing/replayed/conflicting idempotency keys, concurrent duplicate idempotent requests, notification outbox failure isolation, and an AST-based modular architecture guard enforcing the acyclic DAG.