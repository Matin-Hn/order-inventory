import functools
import json
from django.db import IntegrityError
from rest_framework import status
from rest_framework.response import Response
from common.services import (
    compute_request_hash,
    get_idempotency_record,
    save_idempotency_record,
)


def idempotent_endpoint(*, scope: str, required: bool = True):
    def decorator(view_func):
        @functools.wraps(view_func)
        def _wrapped(self, request, *args, **kwargs):
            raw_key = request.headers.get("Idempotency-Key", "").strip()
            if not raw_key:
                if required:
                    return Response(
                        {
                            "error": {
                                "code": "idempotency_key_required",
                                "message": "Header 'Idempotency-Key' is required for this operation.",
                            }
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                return view_func(self, request, *args, **kwargs)

            request_hash = compute_request_hash(
                {"data": request.data, "kwargs": {k: str(v) for k, v in kwargs.items()}}
            )

            existing = get_idempotency_record(scope, raw_key)
            if existing is not None:
                if existing.request_hash != request_hash:
                    return Response(
                        {
                            "error": {
                                "code": "idempotency_key_conflict",
                                "message": "Idempotency-Key was already used with a different request payload.",
                            }
                        },
                        status=status.HTTP_409_CONFLICT,
                    )
                return Response(
                    existing.response_body,
                    status=existing.response_status,
                    headers={"X-Idempotent-Replay": "true"},
                )

            response = view_func(self, request, *args, **kwargs)

            # Cache deterministic client/success outcomes (2xx and 4xx business rejections)
            if 200 <= response.status_code < 500:
                serializable_body = json.loads(json.dumps(response.data, default=str))
                try:
                    save_idempotency_record(
                        scope=scope,
                        key=raw_key,
                        request_hash=request_hash,
                        response_status=response.status_code,
                        response_body=serializable_body,
                    )
                except IntegrityError:
                    winner = get_idempotency_record(scope, raw_key)
                    if winner is not None:
                        if winner.request_hash != request_hash:
                            return Response(
                                {
                                    "error": {
                                        "code": "idempotency_key_conflict",
                                        "message": "Idempotency-Key was already used with a different request payload.",
                                    }
                                },
                                status=status.HTTP_409_CONFLICT,
                            )
                        return Response(
                            winner.response_body,
                            status=winner.response_status,
                            headers={"X-Idempotent-Replay": "true"},
                        )

            return response

        return _wrapped

    return decorator