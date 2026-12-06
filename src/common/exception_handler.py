from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler
from common.exceptions import (
    ConflictDomainError,
    DomainError,
    NotFoundDomainError,
    ValidationDomainError,
)


def custom_exception_handler(exc, context):
    if isinstance(exc, DomainError):
        status_code = status.HTTP_400_BAD_REQUEST
        if isinstance(exc, NotFoundDomainError):
            status_code = status.HTTP_404_NOT_FOUND
        elif isinstance(exc, ConflictDomainError):
            status_code = status.HTTP_409_CONFLICT
        elif isinstance(exc, ValidationDomainError):
            status_code = status.HTTP_400_BAD_REQUEST

        return Response(
            {
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                }
            },
            status=status_code,
        )

    response = drf_exception_handler(exc, context)
    if response is not None:
        response.data = {
            "error": {
                "code": "request_error",
                "message": "Invalid request or validation failed.",
                "details": response.data,
            }
        }
    return response