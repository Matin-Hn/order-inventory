import hashlib
import json
from typing import Any
from uuid import UUID
from django.db import IntegrityError, transaction
from common.models import IdempotencyKey


def compute_request_hash(payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def claim_idempotency_key(
    *,
    scope: str,
    key: str,
    request_hash: str,
) -> tuple[IdempotencyKey, bool]:
    """
    Atomically claims an idempotency slot before executing the handler.

    Returns (record, True) if this caller owns execution, or (existing_record, False)
    if another request has already claimed or completed this (scope, key) pair.
    """
    try:
        with transaction.atomic():
            record = IdempotencyKey.objects.create(
                scope=scope,
                key=key,
                request_hash=request_hash,
                status=IdempotencyKey.Status.IN_PROGRESS,
            )
        return record, True
    except IntegrityError:
        existing = IdempotencyKey.objects.filter(scope=scope, key=key).first()
        if existing is None:
            # Rare race where a failing in-progress claim was just released; retry once.
            with transaction.atomic():
                record = IdempotencyKey.objects.create(
                    scope=scope,
                    key=key,
                    request_hash=request_hash,
                    status=IdempotencyKey.Status.IN_PROGRESS,
                )
            return record, True
        return existing, False


def complete_idempotency_key(
    *,
    record_id: UUID,
    response_status: int,
    response_body: Any,
) -> None:
    IdempotencyKey.objects.filter(id=record_id).update(
        status=IdempotencyKey.Status.COMPLETED,
        response_status=response_status,
        response_body=response_body,
    )


def release_idempotency_key(*, record_id: UUID) -> None:
    """Releases an unfinished IN_PROGRESS claim so transient failures can be safely retried."""
    IdempotencyKey.objects.filter(
        id=record_id,
        status=IdempotencyKey.Status.IN_PROGRESS,
    ).delete()
