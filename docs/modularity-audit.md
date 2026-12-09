# Modularity Audit Report — Order & Inventory Management System

## Executive Summary

Inspection of [`INSTALLED_APPS`](../src/config/settings.py#L37-L51) identifies **5 internal Django apps**: `common`, `catalog`, `inventory`, `orders`, and `payments` (with [`config`](../src/config/urls.py#L1-L58) acting as the composition root and excluded from inter-app $C_a$/$C_e$ counts).

Although [`docs/architecture.md`](./architecture.md#L5-L50) describes an acyclic Modular Monolith with strict domain boundaries, the actual codebase contains:

- **3 direct 2-app circular dependencies:** `common` ↔ `orders`, `catalog` ↔ `inventory`, and `orders` ↔ `payments`.
- **1 five-app Strongly Connected Component (SCC):** every local app can reach every other local app through imports and ORM references.
- **3 Stable Dependencies Principle (SDP) violations:** more stable apps depend on more volatile apps ($I_{\text{provider}} > I_{\text{consumer}}$).
- **Severe cross-app boundary bypasses:** [`payments/services.py`](../src/payments/services.py#L7-L89) acquires `select_for_update()` locks on `Order`, mutates `Order` fields directly, invokes `Order.save()`, imports private `_` helpers from `orders.services`, and calls `inventory.services` directly.

On the positive side, **zero Django signals** exist across the codebase, avoiding implicit signal-driven control flow.

---

## 1. Modularity Scorecard

### Measurement Methodology

- **Coupling ($C_a$, $C_e$):** Unique internal app dependencies traced across Python `import` statements **and** Django ORM cross-references (`ForeignKey`, `OneToOneField`, `select_related`, `prefetch_related`, serializer `source=` traversals). Standard library, third-party packages (`django`, `rest_framework`, `drf_spectacular`), migrations, empty scaffolds (`admin.py`, `tests.py`, `apps.py`), and `config` composition wiring are excluded.
- **Instability:** $I = \frac{C_e}{C_a + C_e}$ (`0.00` = maximally stable, `1.00` = maximally unstable).
- **Abstractness ($A$):** Ratio of abstract abstractions (abstract base models, custom base classes, ABCs, `Protocol`s, frozen dataclass DTOs, explicit domain event schemas) to total top-level classes and module-level functions per app.
- **Distance from the Main Sequence:** $D = |A + I - 1|$.

| App | $C_a$ | $C_e$ | Instability ($I$) | Abstractness ($A$) | Distance ($D$) | Cohesion Rating | Primary Risk |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **`common`** | 4 | 1 | `0.20` | `0.14` (2/14) | `0.66` | **Low** | **Zone of Pain** + catch-all bucket; FK to `orders.Order` creates root cycle & SDP violation |
| **`inventory`** | 3 | 2 | `0.40` | `0.00` (0/17) | `0.60` | **High** | **Zone of Pain**; zero DTO/interface abstractions; cycle with `catalog`; missing `selectors.py` |
| **`catalog`** | 2 | 2 | `0.50` | `0.00` (0/10) | `0.50` | **Med** | Borderline Zone of Pain; cycle with `inventory`; `PositiveIntegerField` vs `Decimal` price drift |
| **`orders`** | 2 | 4 | `0.67` | `0.00` (0/19) | `0.33` | **Med** | Coupling magnet ($C_e = 4$, depends on every other app); fractured state-machine ownership |
| **`payments`** | 1 | 3 | `0.75` | `0.14` (1/7) | `0.11` | **Low** | Severe boundary violator (masked by low $D$); directly locks/writes `Order` & bypasses `orders` |

### Cohesion, LCOM & Layer Leakage Breakdown

- **`common` ($A = 2/14 = 0.14$, Low Cohesion):**
  - *Abstract elements (2):* [`TimeStampedUUIDModel`](../src/common/models.py#L7-L13) (`Meta.abstract = True`) and [`DomainError`](../src/common/exceptions.py#L1-L8) (base exception class).
  - *Functional Cohesion / LCOM:* Bundles 5 unrelated concerns: UUID model mixin, DRF pagination, DRF exception handler, idempotency decorator/storage, and order-specific notification outbox. [`common/services.py`](../src/common/services.py#L11-L68) has **LCOM4 = 2**: Cluster A ([`compute_request_hash`](../src/common/services.py#L11-L13), [`get_idempotency_record`](../src/common/services.py#L16-L17), [`save_idempotency_record`](../src/common/services.py#L20-L34)) operates only on [`IdempotencyKey`](../src/common/models.py#L16-L31), whereas Cluster B ([`enqueue_notification_event`](../src/common/services.py#L37-L68)) operates only on [`NotificationEvent`](../src/common/models.py#L34-L58) and `orders.Order`.
  - *Layer Leakage:* [`idempotent_endpoint`](../src/common/idempotency.py#L13-L89) mixes HTTP transport concerns with database persistence, `IntegrityError` handling ([`idempotency.py:56-84`](../src/common/idempotency.py#L56-L84)), and hand-crafted JSON error envelopes ([`idempotency.py:20-28`](../src/common/idempotency.py#L20-L28), [`L38-46`](../src/common/idempotency.py#L38-L46), [`L70-78`](../src/common/idempotency.py#L70-L78)) instead of raising `DomainError` subclasses through [`custom_exception_handler`](../src/common/exception_handler.py#L12-L41).
- **`inventory` ($A = 0/17 = 0.00$, High Cohesion):**
  - *Functional Cohesion / LCOM:* Cohesive bounded context (`Stock` + `StockMovement`), with all 7 functions in [`inventory/services.py`](../src/inventory/services.py#L7-L197) operating tightly on the same two models.
  - *Layer Leakage:* Missing `selectors.py` (despite [`docs/architecture.md:10`](./architecture.md#L10)), forcing raw ORM queries inside [`ProductStockDetailView.get`](../src/inventory/views.py#L19-L23) and [`ProductStockMovementListView.get`](../src/inventory/views.py#L57-L63). [`StockAdjustSerializer.validate_quantity_delta`](../src/inventory/serializers.py#L34-L37) duplicates the zero-delta domain guard in [`adjust_stock`](../src/inventory/services.py#L59-L60).
- **`catalog` ($A = 0/10 = 0.00$, Med Cohesion):**
  - *Layer Leakage:* [`ProductDetailView._get_product`](../src/catalog/views.py#L51-L55) executes `Product.objects.select_related("stock")` directly instead of using [`catalog/selectors.py`](../src/catalog/selectors.py#L3-L7). Price validation diverges across layers: [`Product.price`](../src/catalog/models.py#L12) is `PositiveIntegerField()` with a `Decimal("0.00")` check constraint ([`models.py:17-20`](../src/catalog/models.py#L17-L20)), [`ProductCreateSerializer`](../src/catalog/serializers.py#L30) and [`ProductUpdateSerializer`](../src/catalog/serializers.py#L37-L39) declare `DecimalField(..., min_value=1)`, while [`create_product`](../src/catalog/services.py#L18) and [`update_product`](../src/catalog/services.py#L51) allow `price >= Decimal("0.00")`.
- **`orders` ($A = 0/19 = 0.00$, Med Cohesion):**
  - *Fractured Ownership & Layer Leakage:* Defines [`ALLOWED_ORDER_TRANSITIONS`](../src/orders/services.py#L13-L24) and [`_transition_order_status`](../src/orders/services.py#L27-L33), yet never implements `confirm_order` or `fail_order_payment` (those transitions live inside `payments`). Direct `Order.objects.prefetch_related("items__product", "payment_attempts")` queries are repeated in [`OrderListCreateView.post`](../src/orders/views.py#L49), [`OrderDetailView.get`](../src/orders/views.py#L56-L60), and [`OrderCancelView.post`](../src/orders/views.py#L76) instead of delegating to [`orders/selectors.py`](../src/orders/selectors.py#L3-L10).
- **`payments` ($A = 1/7 = 0.14$, Low Cohesion):**
  - *Abstract elements (1):* [`GatewayChargeResult`](../src/payments/gateway.py#L6-L10) (`@dataclass(frozen=True)`). [`SimulatedPaymentGateway`](../src/payments/gateway.py#L13-L31) has no `Protocol` or `ABC` interface.
  - *God Function & Layer Leakage:* [`submit_payment`](../src/payments/services.py#L13-L89) orchestrates 4 apps (`payments`, `orders`, `inventory`, `common`). Additionally, [`IDEMPOTENCY_HEADER_PARAM`](../src/payments/views.py#L8-L14) defines shared OpenAPI header metadata inside `payments/views.py`, causing `orders/views.py` to import from `payments`.

---

## 2. Dependency Graph & Boundary Violations

### Actual Internal Dependency Graph (All 12 Directed Edges)

```mermaid
flowchart LR
    common["common (I=0.20, A=0.14, D=0.66)"]
    inventory["inventory (I=0.40, A=0.00, D=0.60)"]
    catalog["catalog (I=0.50, A=0.00, D=0.50)"]
    orders["orders (I=0.67, A=0.00, D=0.33)"]
    payments["payments (I=0.75, A=0.14, D=0.11)"]

    catalog -->|"imports"| common
    inventory -->|"imports"| common
    orders -->|"imports"| common
    payments -->|"imports"| common

    common -.->|"FK: orders.Order (SDP VIOLATION)"| orders

    catalog -.->|"import initialize_stock + select_related stock"| inventory
    inventory -.->|"OneToOne: catalog.Product (SDP VIOLATION)"| catalog

    orders -->|"FK + import Product"| catalog
    orders -->|"import inventory.services"| inventory
    orders -.->|"imports serializer and header param (SDP VIOLATION)"| payments

    payments -->|"FK + private helpers + direct Order lock/save"| orders
    payments -->|"import inventory.services (undocumented)"| inventory
```

### Circular Dependencies (3 Direct Cycles → 1 Five-App SCC)

1. **`common` ↔ `orders`**
   - `orders` → `common`: [`orders/models.py:6`](../src/orders/models.py#L6), [`orders/services.py:8-9`](../src/orders/services.py#L8-L9), [`orders/views.py:5-7`](../src/orders/views.py#L5-L7).
   - `common` → `orders`: [`NotificationEvent.order`](../src/common/models.py#L41-L45) (`ForeignKey("orders.Order", on_delete=models.CASCADE, related_name="notification_events")`) and [`enqueue_notification_event`](../src/common/services.py#L37-L54) (`order.id`). This also forces [`common/migrations/0001_initial.py:13`](../src/common/migrations/0001_initial.py#L13) to depend on `('orders', '0001_initial')`.
2. **`catalog` ↔ `inventory`**
   - `inventory` → `catalog`: [`Stock.product`](../src/inventory/models.py#L9-L13) (`OneToOneField("catalog.Product", on_delete=models.PROTECT, related_name="stock")`), [`ProductStockDetailView.get`](../src/inventory/views.py#L20) (`select_related("product")`), [`StockOutputSerializer`](../src/inventory/serializers.py#L7-L9).
   - `catalog` → `inventory`: [`catalog/services.py:6,32`](../src/catalog/services.py#L6-L32) (`from inventory.services import initialize_stock`), [`list_products`](../src/catalog/selectors.py#L4) (`select_related("stock")`), [`ProductDetailView._get_product`](../src/catalog/views.py#L52), and [`ProductOutputSerializer`](../src/catalog/serializers.py#L7-L8) (`source="stock.available_quantity"` / `source="stock.reserved_quantity"`).
3. **`orders` ↔ `payments`**
   - `payments` → `orders`: [`PaymentAttempt.order`](../src/payments/models.py#L14-L18), [`payments/services.py:7-8`](../src/payments/services.py#L7-L8), [`PaymentAttemptOutputSerializer`](../src/payments/serializers.py#L14-L15).
   - `orders` → `payments`: [`orders/serializers.py:3,40`](../src/orders/serializers.py#L3-L40) (`PaymentAttemptOutputSerializer`), [`orders/views.py:16,36`](../src/orders/views.py#L16-L36) (`from payments.views import IDEMPOTENCY_HEADER_PARAM`), and `prefetch_related(..., "payment_attempts")` in [`orders/selectors.py:5`](../src/orders/selectors.py#L5) and [`orders/views.py:49,57,76`](../src/orders/views.py#L49-L76).

### Stable Dependencies Principle (SDP) Violations ($I_{\text{provider}} > I_{\text{consumer}}$)

| Consumer ($I$) | Provider ($I$) | $\Delta I$ | Evidence |
| :--- | :--- | :---: | :--- |
| **`common`** (`0.20`) | **`orders`** (`0.67`) | `+0.47` | [`NotificationEvent.order`](../src/common/models.py#L41-L45) binds shared infrastructure to a volatile domain aggregate. |
| **`inventory`** (`0.40`) | **`catalog`** (`0.50`) | `+0.10` | [`Stock.product`](../src/inventory/models.py#L9-L13) + [`StockOutputSerializer`](../src/inventory/serializers.py#L7-L9), compounded by the reverse dependency from `catalog` to `inventory`. |
| **`orders`** (`0.67`) | **`payments`** (`0.75`) | `+0.08` | [`orders/serializers.py:3`](../src/orders/serializers.py#L3) and [`orders/views.py:16`](../src/orders/views.py#L16) pull the least stable app into `orders`. |

### Cross-App ORM Bypasses & Schema Coupling

1. **Direct Cross-App Row Locks, Writes & Private Symbol Imports (`payments` → `orders`):**
   - [`payments/services.py:7-8`](../src/payments/services.py#L7-L8) imports `Order`, `OrderStatus`, and private helpers `_expire_locked_order` and `_transition_order_status` directly from `orders.services`.
   - [`submit_payment`](../src/payments/services.py#L15-L89) reads `Order` directly ([`L15`](../src/payments/services.py#L15)), acquires `Order.objects.select_for_update()` locks in two transactions ([`L26`](../src/payments/services.py#L26), [`L39`](../src/payments/services.py#L39)), queries `locked_order.items` ([`L47`](../src/payments/services.py#L47)), mutates `locked_order.confirmed_at` and executes `locked_order.save(...)` ([`L56-58`](../src/payments/services.py#L56-L58), [`L81-82`](../src/payments/services.py#L81-L82)), and calls `inventory_services.commit_items`/`release_items` directly ([`L60`](../src/payments/services.py#L60), [`L84`](../src/payments/services.py#L84))—contradicting [`docs/architecture.md:30,49,89-99`](./architecture.md#L30-L49).
2. **Direct Cross-App ORM Read (`orders` → `catalog`):**
   - [`orders/services.py:7,56-59`](../src/orders/services.py#L56-L59) executes `Product.objects.filter(id__in=seen_products)` directly instead of calling a `catalog` selector.
3. **Cross-App Schema Foreign Keys (4 total; 0 `ManyToManyField`):**
   - [`common.NotificationEvent.order`](../src/common/models.py#L41-L45) → `orders.Order`
   - [`inventory.Stock.product`](../src/inventory/models.py#L9-L13) → `catalog.Product`
   - [`orders.OrderItem.product`](../src/orders/models.py#L51-L55) → `catalog.Product`
   - [`payments.PaymentAttempt.order`](../src/payments/models.py#L14-L18) → `orders.Order`

### Signal-Driven Side Effects

- **None detected (0 signal receivers across all apps).** All `apps.py` files are minimal `AppConfig` subclasses with no `ready()` registrations. While avoiding signals preserves explicit control flow, [`create_product`](../src/catalog/services.py#L32) traded implicit signals for a direct circular import into `inventory`.

---

## 3. Top Connascence Hotspots (Ranked by Strength & Locality)

| Rank | Type (Strength) | Locality | Description & Evidence |
| :---: | :--- | :--- | :--- |
| **1** | **Dynamic: Connascence of Timing / Transaction** | Cross-App (`orders`, `payments`, `inventory`, `common`) | [`reserve_items`](../src/inventory/services.py#L85-L98), [`release_items`](../src/inventory/services.py#L125-L138), and [`commit_items`](../src/inventory/services.py#L163-L176) omit `@transaction.atomic` and require callers to hold an open transaction and acquire locks in global order (`Order` row lock first → `Stock` rows sorted ascending by `product_id`). Calling outside `transaction.atomic()` raises `TransactionManagementError`; violating lock order causes deadlocks. [`enqueue_notification_event`](../src/common/services.py#L37-L68) similarly relies on the caller's transaction scope for `transaction.on_commit()` outbox semantics. |
| **2** | **Dynamic: Connascence of Execution (CoE)** | Cross-App (`payments` ↔ `orders` ↔ `inventory`) | [`submit_payment`](../src/payments/services.py#L25-L89) invokes private [`_expire_locked_order`](../src/orders/services.py#L143-L157) (requires pre-locked `Order`) and [`_transition_order_status`](../src/orders/services.py#L27-L33) (mutates `order.status` in memory without saving), forcing `payments` to coordinate the exact sequence: lock → transition → set `confirmed_at` → `save()` → `commit_items()`/`release_items()` → enqueue notification. Separately, [`idempotent_endpoint`](../src/common/idempotency.py#L35-L66) runs `view_func` *before* saving `IdempotencyKey` outside the service transaction, creating a race window where concurrent duplicate requests execute side effects twice before hitting `IntegrityError`. |
| **3** | **Static: Connascence of Algorithm (CoA)** | Cross-App (`orders` & `payments`) | Order TTL expiry detection (`status == PENDING_PAYMENT and reservation_expires_at <= now()`) and line-item extraction (`list(order.items.values_list("product_id", "quantity"))`) are duplicated across [`cancel_order`](../src/orders/services.py#L112-L124), [`_expire_locked_order`](../src/orders/services.py#L151), [`expire_overdue_reservations`](../src/orders/services.py#L166-L179), and [`submit_payment`](../src/payments/services.py#L24-L47). **Bug caused by CoA drift:** Step 3 of [`submit_payment`](../src/payments/services.py#L42-L45) re-checks `locked_order.status` under lock, but **omits re-checking `locked_order.reservation_expires_at <= timezone.now()`**, allowing an order that expires mid-gateway-call to be confirmed. |
| **4** | **Static: Connascence of Meaning (CoM)** | Cross-App (`orders`, `payments`, `common`, `inventory`) | Uncentralized magic strings across modules: (a) `"ORDER_CANCELLED"` ([`orders/services.py:133`](../src/orders/services.py#L133)) & `"ORDER_CONFIRMED"` ([`payments/services.py:64`](../src/payments/services.py#L64)) passed into untyped [`NotificationEvent.event_type`](../src/common/models.py#L46) with ad-hoc `dict` payloads; (b) `"ORDER"` in [`StockMovement.Meta.constraints`](../src/inventory/models.py#L60-L63) must exactly match `"ORDER"` in [`inventory/services.py:119,157,194`](../src/inventory/services.py#L119-L194) or the DB uniqueness constraint silently stops triggering; (c) `"SUCCEED"` / `"FAIL"` duplicated across [`PaymentSubmitSerializer`](../src/payments/serializers.py#L7-L9), [`submit_payment`](../src/payments/services.py#L13), and [`SimulatedPaymentGateway.charge`](../src/payments/gateway.py#L20-L22). |
| **5** | **Static: Connascence of Position (CoP)** | Cross-App (`orders`, `payments`, `inventory`) | Batch inventory APIs ([`reserve_items`](../src/inventory/services.py#L85), [`release_items`](../src/inventory/services.py#L125), [`commit_items`](../src/inventory/services.py#L163)) accept `items: list[tuple[UUID, int]]`, coupling callers ([`orders/services.py:54,124,151`](../src/orders/services.py#L54-L151), [`payments/services.py:47`](../src/payments/services.py#L47)) to positional `(product_id, quantity)` tuple ordering (`pair[0]` at [`L90,130,168`](../src/inventory/services.py#L90-L168)). Also [`_transition_order_status(order, target_status)`](../src/orders/services.py#L27) and [`get_idempotency_record(scope, key)`](../src/common/services.py#L16) take positional arguments. |
| **6** | **Static: Connascence of Algorithm & Type (CoA / CoT)** | Intra-App Across Layers (`catalog`) | Conflicting price rules across layers: [`Product.price`](../src/catalog/models.py#L12) is `PositiveIntegerField()` with a `Decimal("0.00")` [`CheckConstraint`](../src/catalog/models.py#L18), [`ProductCreateSerializer.price`](../src/catalog/serializers.py#L30) / [`ProductUpdateSerializer.price`](../src/catalog/serializers.py#L37-L39) use `DecimalField(max_digits=12, decimal_places=2, min_value=1)`, while [`create_product`](../src/catalog/services.py#L14-L19) / [`update_product`](../src/catalog/services.py#L42-L52) allow `price >= Decimal("0.00")`. [`Product.description`](../src/catalog/models.py#L11) defaults to magic sentinel `"-1"` while serializer/service default to `""`. |
| **7** | **Dynamic: Connascence of Execution (CoE) + Cross-App Schema Coupling** | Cross-App (`catalog` ↔ `inventory`) | [`create_product`](../src/catalog/services.py#L32) must call [`initialize_stock`](../src/inventory/services.py#L14-L20) immediately; any `Product` created outside that function breaks [`list_products`](../src/catalog/selectors.py#L4), [`ProductOutputSerializer`](../src/catalog/serializers.py#L7-L8) (hardcoding `stock.available_quantity` / `stock.reserved_quantity`), and [`reserve_items`](../src/inventory/services.py#L102-L103). |

---

## 4. Prioritized Refactoring Plan

Ordered by **impact-to-effort ratio** in incremental phases.

### Phase 1 — Quick Wins (High Impact, Low Effort)

1. **Remove Transport Coupling & Fix Price/Expiry Bugs**
   - Move [`IDEMPOTENCY_HEADER_PARAM`](../src/payments/views.py#L8-L14) to `common/idempotency.py`, eliminating the `orders` → `payments` import in [`orders/views.py:16`](../src/orders/views.py#L16).
   - Migrate [`Product.price`](../src/catalog/models.py#L12) from `PositiveIntegerField` to `DecimalField(max_digits=12, decimal_places=2)`, align `min_value=Decimal("0.00")` in [`catalog/serializers.py`](../src/catalog/serializers.py#L30-L39), and change [`Product.description`](../src/catalog/models.py#L11) default from `"-1"` to `""`.
   - Add the missing `locked_order.reservation_expires_at <= timezone.now()` re-check inside Transaction 2 of [`submit_payment`](../src/payments/services.py#L38-L46) (prior to moving settlement into `orders` in Phase 2).
2. **Replace Magic Strings & Positional Tuples with Enums & Typed DTOs**
   - Define `StockMovement.ReferenceType(models.TextChoices)` (`ORDER`, `MANUAL_RECEIPT`, `MANUAL_ADJUSTMENT`) in [`inventory/models.py`](../src/inventory/models.py#L30-L65) and use `ReferenceType.ORDER` in both the `UniqueConstraint` and [`inventory/services.py`](../src/inventory/services.py#L44-L194).
   - Define `PaymentSimulationOutcome(StrEnum)` (`SUCCEED`, `FAIL`) in [`payments/gateway.py`](../src/payments/gateway.py) and reuse it in [`payments/serializers.py`](../src/payments/serializers.py#L6-L10) and [`payments/services.py`](../src/payments/services.py#L13).
   - Introduce frozen dataclass DTOs: `StockLineItem(product_id: UUID, quantity: int)` in `inventory`, `OrderLineInput(product_id: UUID, quantity: int)` in `orders`, and `NotificationEventType(TextChoices)` + typed outbox payload schemas.
3. **Complete Selector Layer Coverage**
   - Add `src/inventory/selectors.py` (`get_stock_for_product`, `list_stock_movements_for_product`) and remove direct ORM calls from [`inventory/views.py`](../src/inventory/views.py#L19-L63).
   - Add `get_product_by_id` and `get_products_by_ids` to [`catalog/selectors.py`](../src/catalog/selectors.py) so [`catalog/views.py:52`](../src/catalog/views.py#L52) and [`orders/services.py:58`](../src/orders/services.py#L58) stop querying `Product` directly.
   - Add `get_order_by_id` to [`orders/selectors.py`](../src/orders/selectors.py) and replace the 3 duplicated `Order.objects.prefetch_related(...)` calls in [`orders/views.py`](../src/orders/views.py#L49-L76).

### Phase 2 — Break All 3 Cycles & Restore Service Boundaries (Highest Architectural Impact)

4. **Decouple `common` from `orders` (Eliminates Cycle 1 & Root SDP Violation)**
   - Replace [`NotificationEvent.order`](../src/common/models.py#L41-L45) (`ForeignKey("orders.Order")`) with generic correlation columns (`aggregate_type = CharField`, `aggregate_id = UUIDField`, indexed) or extract a dedicated `notifications` app above `common`.
   - Split [`common/services.py`](../src/common/services.py) into focused modules (`common/idempotency_service.py` and `common/outbox.py` or `notifications/services.py`).
   - *Target metric effect:* `common` drops from $C_e = 1, I = 0.20$ to **$C_e = 0, I = 0.00$**.
5. **Re-Encapsulate Order Settlement Inside `orders` (Eliminates Cycle 3 & Biggest Boundary Violation)**
   - Add explicit public service APIs to [`orders/services.py`](../src/orders/services.py):
     - `prepare_order_for_payment(*, order_id: UUID) -> OrderPaymentContext` (validates status, lazily expires overdue order under lock, returns immutable `order_id`/`total_amount`/`currency` DTO).
     - `confirm_order_payment(*, order_id: UUID, provider_reference: str)` and `fail_order_payment(*, order_id: UUID, failure_reason: str)` (each owns `Order.objects.select_for_update()`, re-checks status + TTL, transitions state, calls `inventory_services.commit_items`/`release_items`, and enqueues outbox events).
   - Remove all `Order` locks/writes, `_expire_locked_order`/`_transition_order_status` imports, and `inventory` imports from [`payments/services.py`](../src/payments/services.py#L6-L89).
   - Remove the `orders` → `payments` serializer import ([`orders/serializers.py:3`](../src/orders/serializers.py#L3)) by serving payment attempts from a `payments` endpoint (`GET /api/v1/orders/{id}/payments/`) or composing read models at the API/BFF boundary.
6. **Break the `catalog` ↔ `inventory` Cycle (Eliminates Cycle 2)**
   - Standardize on **`inventory` → `catalog`** (matching [`Stock.product`](../src/inventory/models.py#L9-L13)):
     - Remove `from inventory.services import initialize_stock` from [`catalog/services.py:6,32`](../src/catalog/services.py#L6-L32). Have `inventory` lazily `get_or_create` zero-balance stock records or subscribe via a domain event handler wired at the composition root.
     - Remove `select_related("stock")` from [`catalog/selectors.py:4`](../src/catalog/selectors.py#L4) / [`catalog/views.py:52`](../src/catalog/views.py#L52) and drop `available_quantity`/`reserved_quantity` from [`ProductOutputSerializer`](../src/catalog/serializers.py#L7-L8) (clients already have `GET /api/v1/products/{id}/stock/`).

### Phase 3 — Concurrency Hardening & Automated Governance

7. **Harden Lock Contracts, Idempotency & Gateway Abstractions**
   - Extract `_lock_stocks_in_order(items: Sequence[StockLineItem])` in [`inventory/services.py`](../src/inventory/services.py#L85-L197) with an explicit `assert transaction.get_connection().in_atomic_block` guard and consistent `NotFoundDomainError` handling (fixing raw `KeyError` at [`L141`](../src/inventory/services.py#L141) and [`L179`](../src/inventory/services.py#L179)).
   - Refactor [`idempotent_endpoint`](../src/common/idempotency.py#L13-L89) to claim an `IN_PROGRESS` key atomically *before* running `view_func` (or persist inside the service's `transaction.atomic()`) to eliminate concurrent duplicate execution.
   - Introduce a `PaymentGateway(Protocol)` interface in [`payments/gateway.py`](../src/payments/gateway.py) and inject it into `submit_payment`.
8. **Enforce the Target DAG in CI with `import-linter`**
   - Target acyclic layering: `common` ← `catalog` ← `inventory` ← `orders` ← `payments`.
   - Configure `import-linter` contracts in CI forbidding:
     - `common` importing any domain app;
     - `catalog` importing `inventory`, `orders`, or `payments`;
     - `inventory` importing `orders` or `payments`;
     - `orders` importing `payments`;
     - `payments` importing `inventory` or `orders.models` directly (allowing only `orders.services` public contracts).
