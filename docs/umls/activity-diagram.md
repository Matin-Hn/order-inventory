# Activity Diagrams — Order & Inventory Management System

This document models the end-to-end control flow, swimlane responsibilities, decision guards, concurrency locking steps, parallel post-commit actions, and failure branches across the core workflows.

> **PlantUML Source:** For standards-compliant UML 2.5 swimlane Activity Diagrams (`start`/`stop`, `|Swimlane|`, `fork`/`join`), see [`plantuml/activity-diagram.puml`](plantuml/activity-diagram.puml).

---

## 1. Order Placement & Split-Transaction Payment Activity Diagram

Covers [`@idempotent_endpoint`](../../src/common/idempotency.py#L26-L97), [`create_order()`](../../src/orders/services.py#L99-L168), [`reserve_items()`](../../src/inventory/services.py#L145-L178), and [`submit_payment()`](../../src/payments/services.py#L17-L135).

```mermaid
flowchart TD
    Start((Start)) --> ReqOrder["Client sends POST /api/v1/orders/\nwith Idempotency-Key & items"]

    subgraph API_Idem["Swimlane: API & Idempotency Layer"]
        ReqOrder --> HasKey{"Idempotency-Key\nheader present?"}
        HasKey -- "No" --> Err400Key["Return 400 Bad Request\n(idempotency_key_required)"] --> EndErr((Stop))
        HasKey -- "Yes" --> HashClaim["Compute SHA-256 request_hash\n& call claim_idempotency_key()"]
        HashClaim --> Claimed{"Key claimed?"}
        Claimed -- "No (Hash mismatch)" --> Err409Hash["Return 409 Conflict\n(idempotency_key_conflict)"] --> EndErr
        Claimed -- "No (IN_PROGRESS)" --> Err409Prog["Return 409 Conflict\n(idempotency_key_in_progress)"] --> EndErr
        Claimed -- "No (COMPLETED)" --> Replay["Return cached response\n+ X-Idempotent-Replay: true"] --> EndReplay((Stop))
    end

    subgraph Order_Inv["Swimlane: Orders & Inventory Services (Transaction 1)"]
        Claimed -- "Yes" --> ValidateItems["Validate customer_id, non-empty items,\npositive qty, no duplicate product_ids"]
        ValidateItems --> LoadProds["Fetch products via catalog.selectors\nVerify all exist & is_active == True"]
        LoadProds --> ValidProds{"All products valid\n& active?"}
        ValidProds -- "No" --> ErrProd["Raise 400 / 404 DomainError\n(release or cache 4xx)"] --> EndErr
        ValidProds -- "Yes" --> ComputeIRT["Compute server-side IRT unit_price,\nline_total & total_amount;\nset reservation_expires_at = now + TTL"]
        ComputeIRT --> InsertOrder["BEGIN Tx 1: Insert Order (PENDING_PAYMENT)\n& bulk insert OrderItem snapshots"]
        InsertOrder --> SortLock["Sort items by product_id ASC;\nSELECT Stock FOR UPDATE ORDER BY product_id"]
        SortLock --> CheckStock{"available_quantity >= qty\nfor all items?"}
        CheckStock -- "No" --> Rollback1["ROLLBACK Tx 1 (zero partial reservations)\nReturn 409 Conflict (insufficient stock)"] --> EndErr
        CheckStock -- "Yes" --> MoveStock["Move available -> reserved;\ninsert StockMovement(RESERVE);\nCOMMIT Tx 1"]
        MoveStock --> CompleteOrderIdem["Mark IdempotencyKey COMPLETED;\nReturn 201 Created"]
    end

    subgraph Payment_Flow["Swimlane: Payments, Gateway & Settlement (Transaction 2)"]
        CompleteOrderIdem --> ReqPay["Client sends POST /api/v1/orders/{id}/payments/\nwith Idempotency-Key & simulate_outcome"]
        ReqPay --> ClaimPay["Atomically claim IdempotencyKey\n(scope = payments:submit)"]
        ClaimPay --> PrepOrder["Call prepare_order_for_payment(order_id)\n(no lock held across gateway)"]
        PrepOrder --> IsEligible{"Order PENDING_PAYMENT\n& TTL not elapsed?"}
        IsEligible -- "No (Expired)" --> LazyExpire["Atomic block: Lock Order FOR UPDATE,\nmark EXPIRED, release_items(), COMMIT;\nReturn 409 Conflict"] --> EndErr
        IsEligible -- "No (Terminal)" --> ErrTerminal["Return 409 Conflict\n(invalid order status)"] --> EndErr
        IsEligible -- "Yes" --> CreatePending["Insert PaymentAttempt (status = PENDING)"]
        CreatePending --> CallGW["Invoke PaymentGateway.charge()\nOUTSIDE DB transaction / locks"]
        CallGW --> GWOutcome{"Gateway result?"}

        GWOutcome -- "Unexpected Exception" --> MarkFailExc["Update PaymentAttempt -> FAILED;\nRelease IdempotencyKey;\nPropagate 500 error"] --> EndErr

        GWOutcome -- "Declined (FAILED)" --> TxFail["BEGIN Tx 2: Lock Order FOR UPDATE;\nCheck PENDING_PAYMENT & TTL;\nrelease_items() once; Order -> PAYMENT_FAILED;\nCOMMIT Tx 2"]
        TxFail --> UpdateFail["Update PaymentAttempt -> FAILED;\nComplete IdempotencyKey;\nReturn 200 OK (or 409 if already terminal)"] --> EndDone((Stop))

        GWOutcome -- "Succeeded" --> TxConfirm["BEGIN Tx 2: Lock Order FOR UPDATE;\nRe-check PENDING_PAYMENT & now() < expires_at"]
        TxConfirm --> StillValid{"Still PENDING_PAYMENT\n& within TTL?"}

        StillValid -- "No (Partial Failure)" --> PartialExp["If overdue: mark EXPIRED & release_items() once;\nCOMMIT Tx 2"]
        PartialExp --> FlagRefund["Update PaymentAttempt -> REQUIRES_REFUND\n(preserve provider_reference); log ERROR;\nReturn 409 Conflict (payment_settlement_conflict)"] --> EndErr

        StillValid -- "Yes" --> CommitStock["commit_items() (reserved -= qty, COMMIT movement);\nOrder -> CONFIRMED & confirmed_at;\nInsert NotificationEvent (PENDING);\nCOMMIT Tx 2"]
        CommitStock --> ForkBar[["Fork: Post-Commit Parallel Actions"]]
        ForkBar --> BranchPay["Update PaymentAttempt -> SUCCEEDED\n(store provider_reference);\nComplete IdempotencyKey; Return 200 OK"]
        ForkBar --> BranchOutbox["transaction.on_commit():\nLoggingNotificationDispatcher.dispatch(ORDER_CONFIRMED)"]
        BranchOutbox --> OutboxRes{"Dispatch succeeded?"}
        OutboxRes -- "Yes" --> MarkSent["Update NotificationEvent -> SENT"]
        OutboxRes -- "No" --> MarkNotifFail["Log exception;\nUpdate NotificationEvent -> FAILED\n(order stays CONFIRMED)"]
        BranchPay --> JoinBar[["Join"]]
        MarkSent --> JoinBar
        MarkNotifFail --> JoinBar
        JoinBar --> EndDone
    end
```

---

## 2. Reservation Expiry Sweep & Order Cancellation Activity Diagram

Covers [`expire_overdue_reservations()`](../../src/orders/services.py#L358-L383) (triggered by CLI `release_expired_reservations` or `POST /api/v1/operations/expire-reservations/`) and [`cancel_order()`](../../src/orders/services.py#L171-L216).

```mermaid
flowchart TD
    subgraph Sweep["Workflow A: Scheduled / Ops Reservation Expiry Sweep"]
        S0((Start)) --> S1["Query candidate order IDs:\nstatus = PENDING_PAYMENT AND reservation_expires_at <= now()"]
        S1 --> S2{"More candidate\norder IDs?"}
        S2 -- "No" --> S9["Log sweep summary &\nreturn expired_count"] --> SEnd((Stop))
        S2 -- "Yes" --> S3["Pop next order_id;\nBEGIN per-order transaction.atomic()"]
        S3 --> S4["SELECT * FROM order WHERE id = order_id FOR UPDATE"]
        S4 --> S5{"Still PENDING_PAYMENT\nAND overdue?"}
        S5 -- "No (already handled by racer)" --> S6["COMMIT no-op"] --> S2
        S5 -- "Yes" --> S7["transition_order_status -> EXPIRED;\nrelease_items() (StockMovement RELEASE);\nCOMMIT; expired_count += 1"] --> S2
    end

    subgraph Cancel["Workflow B: Customer Order Cancellation (Commit-Before-Raise)"]
        C0((Start)) --> C1["Receive POST /api/v1/orders/{id}/cancel/"]
        C1 --> C2["BEGIN transaction.atomic();\nSELECT * FROM order WHERE id = order_id FOR UPDATE"]
        C2 --> C3{"Order exists?"}
        C3 -- "No" --> C4["Raise 404 NotFoundDomainError"] --> CEnd((Stop))
        C3 -- "Yes" --> C5{"PENDING_PAYMENT AND\nreservation_expires_at <= now()?"}
        C5 -- "Yes (Overdue)" --> C6["Mark EXPIRED & release_items();\nCOMMIT transaction"]
        C6 --> C7["Raise 409 ConflictDomainError\n('Order reservation has already expired')"] --> CEnd
        C5 -- "No" --> C8{"status == PENDING_PAYMENT?"}
        C8 -- "No (Terminal)" --> C9["Raise 409 ConflictDomainError\n(invalid transition)"] --> CEnd
        C8 -- "Yes" --> C10["Transition -> CANCELLED;\nset cancelled_at & reason;\nrelease_items() once;\nenqueue ORDER_CANCELLED outbox;\nCOMMIT"]
        C10 --> C11["on_commit(): dispatch ORDER_CANCELLED;\nReturn 200 OK (Order CANCELLED)"] --> CEnd
    end
```
