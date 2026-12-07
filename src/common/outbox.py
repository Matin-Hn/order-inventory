import logging
from typing import Any, Protocol
from uuid import UUID
from django.db import transaction
from common.models import NotificationEvent

logger = logging.getLogger(__name__)


class NotificationDispatcher(Protocol):
    def dispatch(self, event: NotificationEvent) -> None: ...


class LoggingNotificationDispatcher:
    """Mock notification adapter that emits a structured log entry."""

    def dispatch(self, event: NotificationEvent) -> None:
        logger.info(
            "Mock notification dispatched",
            extra={
                "event_id": str(event.id),
                "aggregate_type": event.aggregate_type,
                "aggregate_id": str(event.aggregate_id),
                "event_type": event.event_type,
                "payload": event.payload,
            },
        )


_default_dispatcher: NotificationDispatcher = LoggingNotificationDispatcher()


def enqueue_notification_event(
    *,
    aggregate_type: str,
    aggregate_id: UUID,
    event_type: NotificationEvent.EventType | str,
    payload: dict[str, Any],
    dispatcher: NotificationDispatcher | None = None,
) -> NotificationEvent:
    """
    Persists a notification event inside the caller's DB transaction (Transactional Outbox)
    and dispatches it via the mock/log adapter only after commit.
    """
    active_dispatcher = dispatcher or _default_dispatcher
    event = NotificationEvent.objects.create(
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        event_type=str(event_type),
        payload=payload,
        status=NotificationEvent.Status.PENDING,
    )

    def _dispatch_after_commit() -> None:
        try:
            active_dispatcher.dispatch(event)
            NotificationEvent.objects.filter(id=event.id).update(
                status=NotificationEvent.Status.SENT
            )
        except Exception:
            logger.exception(
                "Failed to dispatch notification event",
                extra={
                    "event_id": str(event.id),
                    "aggregate_type": aggregate_type,
                    "aggregate_id": str(aggregate_id),
                    "event_type": str(event_type),
                },
            )
            NotificationEvent.objects.filter(id=event.id).update(
                status=NotificationEvent.Status.FAILED
            )

    transaction.on_commit(_dispatch_after_commit)
    return event
