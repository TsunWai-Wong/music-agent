"""Decide what a failed model call means, in one place for all providers."""

from enum import Enum


class ErrorClass(Enum):
    """How LLMService should react to one failed call."""

    # A blip. The same model may answer if asked again.
    TRANSIENT = "transient"

    # HTTP 429 or 529. A chain moves to the next model instead of waiting.
    RATE_LIMITED = "rate_limited"

    # This model cannot take the call, so the next one gets a turn.
    UNAVAILABLE = "unavailable"

    # The request is wrong, so nothing retries.
    PERMANENT = "permanent"


class StructuredOutputError(ValueError):
    """A provider's output did not match the requested Pydantic model."""


# Checked first. Names, so this module imports no provider SDK.
_BY_TYPE = {
    "APIConnectionError": ErrorClass.TRANSIENT,
    "APITimeoutError": ErrorClass.TRANSIENT,
    "ConnectionError": ErrorClass.TRANSIENT,
    "InternalServerError": ErrorClass.TRANSIENT,
    # httpx's base class. The Gemini SDK lets these through unwrapped.
    "TransportError": ErrorClass.TRANSIENT,
    # A schema miss would repeat on every retry, so surface it.
    "JSONDecodeError": ErrorClass.PERMANENT,
    "StructuredOutputError": ErrorClass.PERMANENT,
    "ValidationError": ErrorClass.PERMANENT,
    "TimeoutError": ErrorClass.TRANSIENT,
    "AuthenticationError": ErrorClass.UNAVAILABLE,
    "NotFoundError": ErrorClass.UNAVAILABLE,
    "PermissionDeniedError": ErrorClass.UNAVAILABLE,
    "ProviderUnavailable": ErrorClass.UNAVAILABLE,
    "RateLimitError": ErrorClass.RATE_LIMITED,
    # Another provider may accept the file.
    "UnsupportedFile": ErrorClass.UNAVAILABLE,
}

# Checked second. 400 is absent: only the message can explain it.
_BY_STATUS = {
    408: ErrorClass.TRANSIENT,
    409: ErrorClass.TRANSIENT,
    500: ErrorClass.TRANSIENT,
    502: ErrorClass.TRANSIENT,
    503: ErrorClass.TRANSIENT,
    504: ErrorClass.TRANSIENT,
    401: ErrorClass.UNAVAILABLE,
    403: ErrorClass.UNAVAILABLE,
    404: ErrorClass.UNAVAILABLE,
    413: ErrorClass.UNAVAILABLE,
    429: ErrorClass.RATE_LIMITED,
    529: ErrorClass.RATE_LIMITED,
}

# Checked last. Unavailable first, so "context length" is not a bug.
_BY_MESSAGE = (
    (
        ErrorClass.UNAVAILABLE,
        (
            "rate limit",
            "quota",
            "overloaded",
            "capacity",
            "context length",
            "context window",
            "token limit",
            "out of memory",
            "no space left",
            "model not found",
            "does not exist",
            "api key",
            "unsupported",
        ),
    ),
    (
        ErrorClass.TRANSIENT,
        (
            "timeout",
            "timed out",
            "connection",
            "temporarily",
            "try again",
        ),
    ),
)


def classify_error(error: Exception) -> ErrorClass:
    """Decide what to do about one failed model call.

    Checks the class name (and parents), then the HTTP status, then the message.
    Anything else is permanent, so a bug is surfaced rather than retried.

    Args:
        error: What went wrong.

    Returns:
        How to react.
    """
    for error_type in type(error).__mro__:
        by_type = _BY_TYPE.get(error_type.__name__)
        if by_type is not None:
            return by_type

    status = getattr(error, "status_code", None) or getattr(error, "code", None)
    if isinstance(status, int) and status in _BY_STATUS:
        return _BY_STATUS[status]

    message = str(error).lower()
    for error_class, signals in _BY_MESSAGE:
        if any(signal in message for signal in signals):
            return error_class

    return ErrorClass.PERMANENT
