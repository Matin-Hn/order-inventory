# Class Diagram — Order & Inventory Management System

This document captures the static object-oriented structure of the codebase across all five bounded Django apps (`common`, `catalog`, `inventory`, `orders`, `payments`), respecting the strict acyclic dependency DAG (`common` ← `catalog` ← `inventory` ← `orders` ← `payments`).

> **PlantUML Source:** For full packaged UML 2.5 rendering, see [`plantuml/class-diagram.puml`](plantuml/class-diagram.puml).

---

## 1. Domain Model, Enums, Protocols & Exception Hierarchy

```mermaid
classDiagram
    direction TB

    namespace common {
        class TimeStampedUUIDModel {
            <<abstract>>
            +UUID id
            +DateTime created_at
            +DateTime updated_at
        }

        class IdempotencyKey {
            +UUID id
            +str scope
            +str key
            +str request_hash
            +IdempotencyStatus status
            +Optional~int~ response_status
            +Optional~JSON~ response_body
            +DateTime created_at
            +DateTime updated_at
        }

        class IdempotencyStatus {
            <<enumeration>>
            IN_PROGRESS
            COMPLETED
        }

        class NotificationEvent {
            +UUID id
            +str aggregate_type
            +UUID aggregate_id
            +NotificationEventType event_type
            +JSON payload
            +NotificationStatus status
            +DateTime created_at
        }

        class NotificationEventType {
            <<enumeration>>
            ORDER_CONFIRMED
            ORDER_CANCELLED
        }

        class NotificationStatus {
            <<enumeration>>
            PENDING
            SENT
            FAILED
        }

        class NotificationDispatcher {
            <<interface>>
            +dispatch(event: NotificationEvent) None
        }

        class LoggingNotificationDispatcher {
            +dispatch(event: NotificationEvent) None
        }

        class DomainError {
            +str default_code
            +str message
            +str code
        }

        class ValidationDomainError {
            +str default_code = "validation_error"
        }

        class NotFoundDomainError {
            +str default_code = "not_found"
        }

        class ConflictDomainError {
            +str default_code = "conflict"
        }
    }

    namespace catalog {
        class Product {
            +str sku
            +str name
            +str description
            +int price
            +bool is_active
        }
    }

    namespace inventory {
        class Stock {
            +int available_quantity
            +int reserved_quantity
        }

        class StockMovement {
            +UUID id
            +MovementType movement_type
            +int quantity_delta
            +int available_after
            +int reserved_after
            +ReferenceType reference_type
            +str reference_id
            +str reason
            +DateTime created_at
        }

        class MovementType {
            <<enumeration>>
            RECEIVE
            ADJUST
            RESERVE
            RELEASE
            COMMIT
        }

        class ReferenceType {
            <<enumeration>>
            ORDER
            MANUAL_RECEIPT
            MANUAL_ADJUSTMENT
        }

        class StockLineItem {
            <<dataclass>>
            +UUID product_id
            +int quantity
        }
    }

    namespace orders {
        class Order {
            +str customer_id
            +OrderStatus status
            +int total_amount
            +str currency
            +DateTime reservation_expires_at
            +Optional~DateTime~ confirmed_at
            +Optional~DateTime~ cancelled_at
            +str cancellation_reason
        }

        class OrderItem {
            +UUID id
            +int quantity
            +int unit_price
            +int line_total
        }

        class OrderStatus {
            <<enumeration>>
            PENDING_PAYMENT
            CONFIRMED
            PAYMENT_FAILED
            CANCELLED
            EXPIRED
        }

        class OrderLineInput {
            <<dataclass>>
            +UUID product_id
            +int quantity
        }

        class OrderPaymentContext {
            <<dataclass>>
            +UUID order_id
            +str customer_id
            +int total_amount
            +str currency
        }

        class OrderSettlementResult {
            <<dataclass>>
            +UUID order_id
            +str order_status
            +bool settled
            +str reason
        }
    }

    namespace payments {
        class PaymentAttempt {
            +int amount
            +PaymentAttemptStatus status
            +Optional~str~ provider_reference
            +str failure_reason
        }

        class PaymentAttemptStatus {
            <<enumeration>>
            PENDING
            SUCCEEDED
            FAILED
            REQUIRES_REFUND
        }

        class PaymentSimulationOutcome {
            <<enumeration>>
            SUCCEED
            FAIL
        }

        class GatewayChargeResult {
            <<dataclass>>
            +bool succeeded
            +Optional~str~ provider_reference
            +str failure_reason
        }

        class PaymentGateway {
            <<interface>>
            +charge(order_id: UUID, amount: int, currency: str, simulate_outcome: PaymentSimulationOutcome) GatewayChargeResult
        }

        class SimulatedPaymentGateway {
            +charge(order_id: UUID, amount: int, currency: str, simulate_outcome: PaymentSimulationOutcome) GatewayChargeResult
        }
    }

    %% Inheritance
    TimeStampedUUIDModel <|-- Product
    TimeStampedUUIDModel <|-- Stock
    TimeStampedUUIDModel <|-- Order
    TimeStampedUUIDModel <|-- PaymentAttempt

    DomainError <|-- ValidationDomainError
    DomainError <|-- NotFoundDomainError
    DomainError <|-- ConflictDomainError

    %% Interface Realizations
    NotificationDispatcher <|.. LoggingNotificationDispatcher
    PaymentGateway <|.. SimulatedPaymentGateway

    %% Associations & Compositions
    Product "1" -- "0..1" Stock : stock (OneToOne, PROTECT)
    Stock "1" *-- "0..*" StockMovement : movements (PROTECT)
    Order "1" *-- "1..*" OrderItem : items (CASCADE)
    Product "1" <-- "0..*" OrderItem : product (PROTECT)
    Order "1" -- "0..*" PaymentAttempt : payment_attempts (PROTECT)

    %% Enum & Value-Object Usages
    IdempotencyKey --> IdempotencyStatus
    NotificationEvent --> NotificationEventType
    NotificationEvent --> NotificationStatus
    NotificationDispatcher ..> NotificationEvent
    StockMovement --> MovementType
    StockMovement --> ReferenceType
    Order --> OrderStatus
    PaymentAttempt --> PaymentAttemptStatus
    PaymentGateway ..> PaymentSimulationOutcome
    PaymentGateway ..> GatewayChargeResult
```

---

## 2. Service, Selector & API View Layer Class Diagram

This view shows how DRF `APIView` endpoints delegate to read-only `selectors` and transactional `services` without violating the acyclic module DAG.

```mermaid
classDiagram
    direction LR

    class CatalogViews {
        <<APIView>>
        +ProductListCreateView
        +ProductDetailView
    }
    class CatalogServices {
        <<service>>
        +create_product(sku, name, price, description, is_active) Product
        +update_product(product_id, name, description, price, is_active) Product
        +deactivate_product(product_id) Product
    }
    class CatalogSelectors {
        <<selector>>
        +list_products(active_only) QuerySet~Product~
        +get_product_by_id(product_id) Product
        +get_products_by_ids(product_ids) dict~UUID, Product~
    }

    class InventoryViews {
        <<APIView>>
        +ProductStockDetailView
        +ProductStockReceiveView
        +ProductStockAdjustView
        +ProductStockMovementListView
    }
    class InventoryServices {
        <<service>>
        +receive_stock(product_id, quantity, reference_id, reason) Stock
        +adjust_stock(product_id, quantity_delta, reference_id, reason) Stock
        +reserve_items(order_id, items) None
        +release_items(order_id, items, reason) None
        +commit_items(order_id, items) None
        -_ensure_and_lock_stock_for_product(product_id) Stock
        -_lock_stocks_in_order(items) tuple
    }
    class InventorySelectors {
        <<selector>>
        +get_stock_for_product(product_id) Stock
        +list_stock_movements_for_product(product_id) QuerySet~StockMovement~
    }

    class OrderViews {
        <<APIView>>
        +OrderListCreateView
        +OrderDetailView
        +OrderCancelView
        +ExpireReservationsOperationView
    }
    class OrderServices {
        <<service>>
        +create_order(customer_id, items) Order
        +cancel_order(order_id, reason) Order
        +prepare_order_for_payment(order_id) OrderPaymentContext
        +confirm_order_payment(order_id, provider_reference) OrderSettlementResult
        +fail_order_payment(order_id, failure_reason) OrderSettlementResult
        +expire_overdue_reservations() int
        +transition_order_status(order, target_status) None
    }
    class OrderSelectors {
        <<selector>>
        +list_orders(customer_id) QuerySet~Order~
        +get_order_by_id(order_id) Order
    }

    class PaymentViews {
        <<APIView>>
        +OrderPaymentListSubmitView
    }
    class PaymentServices {
        <<service>>
        +submit_payment(order_id, simulate_outcome, gateway) PaymentAttempt
    }
    class PaymentSelectors {
        <<selector>>
        +list_payment_attempts_for_order(order_id) QuerySet~PaymentAttempt~
    }

    class CommonServices {
        <<infrastructure>>
        +idempotent_endpoint(scope, required) Decorator
        +claim_idempotency_key(scope, key, request_hash) tuple
        +complete_idempotency_key(record_id, response_status, response_body) None
        +release_idempotency_key(record_id) None
        +enqueue_notification_event(aggregate_type, aggregate_id, event_type, payload, dispatcher) NotificationEvent
        +custom_exception_handler(exc, context) Response
    }

    CatalogViews --> CatalogServices
    CatalogViews --> CatalogSelectors

    InventoryViews --> InventoryServices
    InventoryViews --> InventorySelectors
    InventoryServices --> CatalogSelectors : validates product exists
    InventorySelectors --> CatalogSelectors

    OrderViews --> OrderServices
    OrderViews --> OrderSelectors
    OrderViews --> CommonServices : @idempotent_endpoint
    OrderServices --> CatalogSelectors : reads active IRT prices
    OrderServices --> InventoryServices : reserve / release / commit
    OrderServices --> CommonServices : enqueue_notification_event

    PaymentViews --> PaymentServices
    PaymentViews --> PaymentSelectors
    PaymentViews --> CommonServices : @idempotent_endpoint
    PaymentServices --> OrderServices : prepare / confirm / fail
    PaymentSelectors --> OrderSelectors : verifies order exists
```

---

## Key Database Constraints Represented in the Model Layer

- **`Product`:** `UNIQUE(sku)`, `CHECK(price > 0)` (`chk_product_price_positive`).
- **`Stock`:** `UNIQUE(product_id)`, `CHECK(available_quantity >= 0)`, `CHECK(reserved_quantity >= 0)`.
- **`StockMovement`:** Partial `UNIQUE(stock, reference_type, reference_id, movement_type) WHERE reference_type = 'ORDER'` (`uq_order_stock_movement_once`) guaranteeing single reserve/release/commit per order and product.
- **`Order`:** `CHECK(total_amount > 0)` (`chk_order_total_positive`); composite indexes on `(customer_id, -created_at)` and `(status, reservation_expires_at)`.
- **`OrderItem`:** `UNIQUE(order, product)`, `CHECK(quantity > 0)`, `CHECK(unit_price > 0)`, `CHECK(line_total > 0)`.
- **`PaymentAttempt`:** Nullable `UNIQUE(provider_reference)`, `CHECK(amount > 0)`.
- **`IdempotencyKey`:** `UNIQUE(scope, key)` (`uq_idempotency_scope_key`).
- **`NotificationEvent`:** Generic decoupled correlation via `(aggregate_type, aggregate_id)` with zero FK to `orders.Order`.
