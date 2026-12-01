class DomainError(Exception):
    """Base exception for all business rule violations."""
    default_code = "domain_error"

    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.message = message
        self.code = code or self.default_code


class ValidationDomainError(DomainError):
    default_code = "validation_error"


class NotFoundDomainError(DomainError):
    default_code = "not_found"


class ConflictDomainError(DomainError):
    default_code = "conflict"