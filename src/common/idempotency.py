import functools
import json
import logging
from drf_spectacular.utils import OpenApiParameter
from rest_framework.response import Response
from common.exceptions import ConflictDomainError, ValidationDomainError
from common.idempotency_service import (
    claim_idempotency_key,
    complete_idempotency_key,
    compute_request_hash,
    release_idempotency_key,
)
from common.models import IdempotencyKey

logger = logging.getLogger(__name__)

IDEMPOTENCY_HEADER_PARAM = OpenApiParameter(
    name="Idempotency-Key",
    type=str,
    location=OpenApiParameter.HEADER,
    required=True,
    description="Unique client-generated key to safely retry mutating requests.",
)


def idempotent_endpoint(*, scope: str, required: bool = True):
    def decorator(view_func):
        @functools.wraps(view_func)
        def _wrapped(self, request, *args, **kwargs):
            raw_key = request.headers.get("Idempotency-Key", "").strip()
            if not raw_key:
                if required:
                    raise ValidationDomainError(
                        "Header 'Idempotency-Key' is required for this operation.",
                        code="idempotency_key_required",
                    )
                return view_func(self, request, *args, **kwargs)

            request_hash = compute_request_hash(
                {"data": request.data, "kwargs": {k: str(v) for k, v in kwargs.items()}}
            )

            record, claimed = claim_idempotency_key(
                scope=scope,
                key=raw_key,
                request_hash=request_hash,
            )
            if not claimed:
                if record.request_hash != request_hash:
                    logger.warning(
                        "Idempotency key reused with conflicting payload",
                        extra={"idempotency_scope": scope},
                    )
                    raise ConflictDomainError(
                        "Idempotency-Key was already used with a different request payload.",
                        code="idempotency_key_conflict",
                    )
                if record.status == IdempotencyKey.Status.IN_PROGRESS:
                    logger.info(
                        "Concurrent request rejected while idempotency key is in progress",
                        extra={"idempotency_scope": scope},
                    )
                    raise ConflictDomainError(
                        "A request with this Idempotency-Key is currently being processed. Please retry shortly.",
                        code="idempotency_key_in_progress",
                    )
                logger.info(
                    "Replaying cached idempotent response",
                    extra={"idempotency_scope": scope, "response_status": record.response_status},
                )
                return Response(
                    record.response_body,
                    status=record.response_status,
                    headers={"X-Idempotent-Replay": "true"},
                )

            try:
                response = view_func(self, request, *args, **kwargs)
            except BaseException:
                release_idempotency_key(record_id=record.id)
                raise

            if 200 <= response.status_code < 500:
                serializable_body = json.loads(json.dumps(response.data, default=str))
                complete_idempotency_key(
                    record_id=record.id,
                    response_status=response.status_code,
                    response_body=serializable_body,
                )
            else:
                release_idempotency_key(record_id=record.id)

            return response

        return _wrapped

    return decorator