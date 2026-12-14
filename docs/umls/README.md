# UML Diagrams — Order & Inventory Management System

This directory contains the UML 2.5 behavioral and structural diagrams for the **Order & Inventory Management System** (Django Modular Monolith: `common`, `catalog`, `inventory`, `orders`, `payments`).

Each diagram is provided in **two synchronized formats**:
- **Markdown + Mermaid (`.md`)** — renders natively on GitHub, GitLab, VS Code, and Markdown previewers without additional tooling, paired with traceability tables linking back to source code.
- **PlantUML (`plantuml/*.puml`)** — standards-compliant UML 2.5 source files (including native stick-figure Use Case diagrams and swimlane Activity diagrams) ready for rendering with PlantUML CLI, IntelliJ, or VS Code PlantUML extensions.

---

## Diagram Index

| UML Diagram Type | Markdown (Mermaid) | PlantUML Source | Scope & Highlights |
| :--- | :--- | :--- | :--- |
| **Use Case Diagram** | [`use-case-diagram.md`](use-case-diagram.md) | [`plantuml/use-case-diagram.puml`](plantuml/use-case-diagram.puml) | Actors (Customer, Store/Ops Admin, Scheduler, Payment Gateway, Notification Sink), 20 use cases across all 5 modules, and `<<include>>` / `<<extend>>` relationships. |
| **Class Diagram** | [`class-diagram.md`](class-diagram.md) | [`plantuml/class-diagram.puml`](plantuml/class-diagram.puml) | Domain models, abstract base class (`TimeStampedUUIDModel`), enums, dataclasses, protocols (`PaymentGateway`, `NotificationDispatcher`), `DomainError` hierarchy, and acyclic service/selector DAG. |
| **State Machine Diagram** | [`state-machine-diagram.md`](state-machine-diagram.md) | [`plantuml/state-machine-diagram.puml`](plantuml/state-machine-diagram.puml) | `Order` lifecycle (`ALLOWED_ORDER_TRANSITIONS`), `PaymentAttempt` lifecycle (including `REQUIRES_REFUND`), `IdempotencyKey` lifecycle, and `NotificationEvent` outbox states. |
| **Sequence Diagram** | [`sequence-diagram.md`](sequence-diagram.md) | [`plantuml/sequence-diagram.puml`](plantuml/sequence-diagram.puml) | End-to-end idempotent checkout, deadlock-safe `SELECT ... FOR UPDATE` reservation, split-transaction payment & partial failure recovery, plus concurrent cancellation vs. expiry sweep. |
| **Activity Diagram** | [`activity-diagram.md`](activity-diagram.md) | [`plantuml/activity-diagram.puml`](plantuml/activity-diagram.puml) | Swimlane control flow for order placement & split-transaction payment (with post-commit `fork`/`join` outbox dispatch), plus scheduled expiry sweep and commit-before-raise cancellation. |

---

## Rendering PlantUML Diagrams Locally (Optional)

If you have PlantUML installed locally, you can export all `.puml` diagrams to PNG or SVG:

```bash
plantuml -tsvg docs/umls/plantuml/*.puml
# or
plantuml -tpng docs/umls/plantuml/*.puml
```
