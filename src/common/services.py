import hashlib
import json
import logging
from typing import Any
from django.db import transaction
from common.models import IdempotencyKey, NotificationEvent

logger = logging.getLogger(__name__)


def compute_request_hash(payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def get_idempotency_record(scope: str, key: str) -> IdempotencyKey | None:
    return IdempotencyKey.objects.filter(scope=scope, key=key).first()


def save_idempotency_record(
    *,
    scope: str,
    key: str,
    request_hash: str,
    response_status: int,
    response_body: Any,
) -> IdempotencyKey:
    return IdempotencyKey.objects.create(
        scope=scope,
        key=key,
        request_hash=request_hash,
        response_status=response_status,
        response_body=response_body,
    )


def enqueue_notification_event(*, order, event_type: str, payload: dict[str, Any]) -> NotificationEvent:
    """
    Persists notification inside the caller's DB transaction (Transactional Outbox)
    and dispatches to the mock/log adapter only after commit.
    """
    event = NotificationEvent.objects.create(
        order=order,
        event_type=event_type,
        payload=payload,
        status=NotificationEvent.Status.PENDING,
    )

    def _dispatch_after_commit() -> None:
        try:
            logger.info(
                "Mock notification dispatched | event_id=%s order_id=%s type=%s payload=%s",
                event.id,
                order.id,
                event_type,
                payload,
            )
            NotificationEvent.objects.filter(id=event.id).update(
                status=NotificationEvent.Status.SENT
            )
        except Exception:
            logger.exception("Failed to dispatch notification event_id=%s", event.id)
            NotificationEvent.objects.filter(id=event.id).update(
                status=NotificationEvent.Status.FAILED
            )

    transaction.on_commit(_dispatch_after_commit)
    return event