```mermaid
erDiagram
    PRODUCT ||--|| STOCK : "has inventory"
    STOCK ||--o{ STOCK_MOVEMENT : "logs changes"
    PRODUCT ||--o{ ORDER_ITEM : "referenced in"
    ORDER ||--|{ ORDER_ITEM : "contains"
    ORDER ||--o{ PAYMENT_ATTEMPT : "has attempts"
    ORDER ||--o{ NOTIFICATION_EVENT : "triggers"

    PRODUCT {
        uuid id PK
        varchar sku UK
        varchar name
        text description
        decimal price
        boolean is_active
        timestamptz created_at
        timestamptz updated_at
    }

    STOCK {
        uuid id PK
        uuid product_id FK, UK
        int available_quantity
        int reserved_quantity
        timestamptz updated_at
    }

    STOCK_MOVEMENT {
        uuid id PK
        uuid stock_id FK
        varchar movement_type
        int quantity_delta
        int available_after
        int reserved_after
        varchar reference_type
        varchar reference_id
        varchar reason
        timestamptz created_at
    }

    ORDER {
        uuid id PK
        varchar customer_id
        varchar status
        decimal total_amount
        varchar currency
        timestamptz reservation_expires_at
        timestamptz confirmed_at
        timestamptz cancelled_at
        varchar cancellation_reason
        timestamptz created_at
        timestamptz updated_at
    }

    ORDER_ITEM {
        uuid id PK
        uuid order_id FK
        uuid product_id FK
        int quantity
        decimal unit_price
        decimal line_total
    }

    PAYMENT_ATTEMPT {
        uuid id PK
        uuid order_id FK
        decimal amount
        varchar status
        varchar provider_reference UK
        varchar failure_reason
        timestamptz created_at
        timestamptz updated_at
    }

    IDEMPOTENCY_KEY {
        uuid id PK
        varchar scope
        varchar key
        varchar request_hash
        smallint response_status
        jsonb response_body
        timestamptz created_at
    }

    NOTIFICATION_EVENT {
        uuid id PK
        uuid order_id FK
        varchar event_type
        jsonb payload
        varchar status
        timestamptz created_at
    }
```