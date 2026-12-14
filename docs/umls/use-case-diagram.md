# Use Case Diagram — Order & Inventory Management System

This document models the functional capabilities, actors, system boundary, and `<<include>>` / `<<extend>>` relationships of the **Order & Inventory Management System**, aligned with the REST API endpoints in [`src/config/urls.py`](../../src/config/urls.py) and the CLI job in [`release_expired_reservations.py`](../../src/orders/management/commands/release_expired_reservations.py).

> **PlantUML Source:** For standards-compliant UML 2.5 rendering (with stick-figure actors and oval use cases), see [`plantuml/use-case-diagram.puml`](plantuml/use-case-diagram.puml).

---

## System Use Case Diagram

```mermaid
flowchart LR
    %% Primary Actors
    Customer(["fa:fa-user Customer / Storefront Client"])
    Admin(["fa:fa-user-cog Store & Operations Admin"])
    Scheduler(["fa:fa-clock Task Scheduler / Cron"])

    %% Secondary / External Actors
    Gateway(["fa:fa-credit-card Simulated Payment Gateway"])
    Notifier(["fa:fa-bell Notification & Log Sink"])

    subgraph System["Order & Inventory Management System"]
        direction TB

        subgraph CatalogPkg["Catalog Module"]
            UC01(["UC-01: Browse & View Products"])
            UC02(["UC-02: Create Product"])
            UC03(["UC-03: Update Product"])
            UC04(["UC-04: Deactivate Product"])
        end

        subgraph InventoryPkg["Inventory Module"]
            UC05(["UC-05: View Product Stock"])
            UC06(["UC-06: Receive Stock"])
            UC07(["UC-07: Adjust Stock"])
            UC08(["UC-08: View Stock Movement Ledger"])
            UC16(["UC-16: Reserve / Release / Commit Stock & Log Movement"])
        end

        subgraph OrdersPkg["Orders & Operations Module"]
            UC09(["UC-09: Place Order & Reserve Stock"])
            UC10(["UC-10: List & Retrieve Orders"])
            UC11(["UC-11: Cancel Pending Order"])
            UC12(["UC-12: Sweep Expired Reservations"])
            UC17(["UC-17: Lazily Expire Overdue Reservation"])
        end

        subgraph PaymentsPkg["Payments Module"]
            UC13(["UC-13: Submit Order Payment"])
            UC14(["UC-14: View Payment Attempts"])
            UC19(["UC-19: Flag Payment as REQUIRES_REFUND"])
        end

        subgraph CommonPkg["Cross-Cutting Infrastructure"]
            UC15(["UC-15: Enforce Request Idempotency"])
            UC18(["UC-18: Enqueue & Dispatch Outbox Notification"])
            UC20(["UC-20: Inspect OpenAPI / Swagger Docs"])
        end
    end

    %% Customer Associations
    Customer --> UC01
    Customer --> UC09
    Customer --> UC10
    Customer --> UC11
    Customer --> UC13
    Customer --> UC14

    %% Admin Associations
    Admin --> UC01
    Admin --> UC02
    Admin --> UC03
    Admin --> UC04
    Admin --> UC05
    Admin --> UC06
    Admin --> UC07
    Admin --> UC08
    Admin --> UC10
    Admin --> UC12
    Admin --> UC14
    Admin --> UC20

    %% Scheduler Associations
    Scheduler --> UC12

    %% Include Relationships
    UC09 -.->|"<<include>>"| UC15
    UC09 -.->|"<<include>>"| UC16
    UC11 -.->|"<<include>>"| UC16
    UC11 -.->|"<<include>>"| UC18
    UC12 -.->|"<<include>>"| UC16
    UC13 -.->|"<<include>>"| UC15
    UC13 -.->|"<<include>>"| UC16

    %% Extend Relationships
    UC17 -.->|"<<extend>> [TTL elapsed]"| UC11
    UC17 -.->|"<<extend>> [TTL elapsed]"| UC13
    UC18 -.->|"<<extend>> [on confirmed]"| UC13
    UC19 -.->|"<<extend>> [expired/cancelled mid-flight]"| UC13

    %% Secondary Actor Associations
    UC13 --> Gateway
    UC18 --> Notifier
```

---

## Actors & Endpoint Traceability

| Actor | Role | Primary Interfaces |
| :--- | :--- | :--- |
| **Customer / Storefront Client** | Browses active products, places and cancels orders, submits payments, and tracks order/payment status (identified via `customer_id`). | `/api/v1/products/`, `/api/v1/orders/`, `/api/v1/orders/{id}/cancel/`, `/api/v1/orders/{id}/payments/` |
| **Store & Operations Admin** | Manages catalog lifecycle, receives/adjusts stock, audits `StockMovement` ledger, manually triggers reservation expiry sweeps, and views OpenAPI docs. | `/api/v1/products/*`, `/api/v1/products/{id}/stock/*`, `/api/v1/operations/expire-reservations/`, `/api/docs/` |
| **Task Scheduler / Cron** | Periodically executes reservation TTL expiry sweeps to release unpaid stock holds. | `python src/manage.py release_expired_reservations` |
| **Simulated Payment Gateway** | Secondary external actor implementing `PaymentGateway` protocol (`SimulatedPaymentGateway`) invoked outside DB locks. | `payments.gateway.PaymentGateway.charge()` |
| **Notification & Log Sink** | Secondary external actor implementing `NotificationDispatcher` (`LoggingNotificationDispatcher`) receiving post-commit `ORDER_CONFIRMED` and `ORDER_CANCELLED` outbox events. | `common.outbox.NotificationDispatcher.dispatch()` |

## Use Case Summary

| ID | Use Case | Endpoint / Trigger | Key Business Rules |
| :--- | :--- | :--- | :--- |
| **UC-01** | Browse & View Products | `GET /api/v1/products/`, `GET /api/v1/products/{id}/` | Paginated; hides inactive products unless `include_inactive=true`. |
| **UC-02** | Create Product | `POST /api/v1/products/` | Unique SKU (`409` on duplicate); positive integer IRT `price > 0`. |
| **UC-03** | Update Product | `PATCH /api/v1/products/{id}/` | Row-locked update; price changes do not affect existing order snapshots. |
| **UC-04** | Deactivate Product | `DELETE /api/v1/products/{id}/` | Soft-deactivates (`is_active=false`) to preserve historical `OrderItem` FKs. |
| **UC-05** | View Product Stock | `GET /api/v1/products/{id}/stock/` | Lazily initializes a `0/0` `Stock` record if none exists yet. |
| **UC-06** | Receive Stock | `POST /api/v1/products/{id}/stock/receive/` | Positive quantity only; writes `RECEIVE` `StockMovement` ledger entry. |
| **UC-07** | Adjust Stock | `POST /api/v1/products/{id}/stock/adjust/` | Non-zero delta; rejects adjustments resulting in `available_quantity < 0`. |
| **UC-08** | View Stock Movement Ledger | `GET /api/v1/products/{id}/stock/movements/` | Paginated immutable audit log ordered newest first. |
| **UC-09** | Place Order & Reserve Stock | `POST /api/v1/orders/` | Requires `Idempotency-Key`; server-side IRT pricing; deadlock-safe `FOR UPDATE` reservation. |
| **UC-10** | List & Retrieve Orders | `GET /api/v1/orders/?customer_id=...`, `GET /api/v1/orders/{id}/` | Paginated; prefetches `items__product`. |
| **UC-11** | Cancel Pending Order | `POST /api/v1/orders/{id}/cancel/` | Only `PENDING_PAYMENT` orders; releases stock once; enqueues `ORDER_CANCELLED`. |
| **UC-12** | Sweep Expired Reservations | `POST /api/v1/operations/expire-reservations/` or CLI | Locks each overdue `PENDING_PAYMENT` order individually; marks `EXPIRED` and releases stock once. |
| **UC-13** | Submit Order Payment | `POST /api/v1/orders/{id}/payments/` | Requires `Idempotency-Key`; split-transaction gateway call; confirms or fails order atomically. |
| **UC-14** | View Payment Attempts | `GET /api/v1/orders/{id}/payments/` | Paginated attempt history (`PENDING`, `SUCCEEDED`, `FAILED`, `REQUIRES_REFUND`). |
| **UC-15** | Enforce Request Idempotency | `@idempotent_endpoint` | Atomic `IN_PROGRESS` claim; replays `COMPLETED` with `X-Idempotent-Replay: true`; `409` on conflict or in-flight duplicate. |
| **UC-16** | Reserve / Release / Commit Stock | `inventory.services` | Deterministic `product_id` ascending lock ordering; protected by `uq_order_stock_movement_once`. |
| **UC-17** | Lazily Expire Overdue Reservation | `orders.services` | Commits `EXPIRED` + stock release before raising `409 Conflict`. |
| **UC-18** | Enqueue & Dispatch Outbox Notification | `common.outbox` | Persists `NotificationEvent(PENDING)` in transaction; dispatches in `transaction.on_commit()`. |
| **UC-19** | Flag Payment as `REQUIRES_REFUND` | `payments.services` | Preserves `provider_reference` when gateway charges an order that expired/cancelled mid-flight. |
| **UC-20** | Inspect OpenAPI / Swagger Docs | `/api/docs/`, `/api/redoc/`, `/api/schema/` | Auto-generated OpenAPI 3 specification via `drf-spectacular`. |
