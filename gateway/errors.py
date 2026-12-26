"""Standard error codes. Adapters translate every library error into one of these.

Outcome semantics (the delivery guarantee):
  sent     the messenger acknowledged the message (we have its message id)
  failed   the message was definitely NOT sent; `error.code` says why
  unknown  the message may or may not have been sent (OUTCOME_UNKNOWN); never auto-retried
"""
from __future__ import annotations

from enum import Enum


class ErrorCode(str, Enum):
    INVALID_REQUEST = "INVALID_REQUEST"
    UNAUTHORIZED = "UNAUTHORIZED"
    NOT_FOUND = "NOT_FOUND"
    DUPLICATE = "DUPLICATE"                       # idempotency key reused with a different request
    SESSION_INVALID = "SESSION_INVALID"           # the supplied session is malformed, expired or revoked
    RECIPIENT_NOT_FOUND = "RECIPIENT_NOT_FOUND"
    RATE_LIMITED = "RATE_LIMITED"                 # messenger throttled us; see retry_after
    UNSUPPORTED = "UNSUPPORTED"                   # messenger has no such feature
    UPSTREAM_REJECTED = "UPSTREAM_REJECTED"       # messenger refused (blocked, forbidden, ...)
    TRANSIENT = "TRANSIENT"                       # could not reach the messenger; NOTHING was sent
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"           # sent to the wire, no acknowledgement
    LOGIN_CODE_INVALID = "LOGIN_CODE_INVALID"     # wrong one-time code (the login stays open while attempts remain)
    PASSWORD_REQUIRED = "PASSWORD_REQUIRED"       # two-step password needed: call verify again with `password`
    PASSWORD_INVALID = "PASSWORD_INVALID"
    LOGIN_EXPIRED = "LOGIN_EXPIRED"               # unknown, expired, cancelled or finished login_id
    LOGIN_IN_PROGRESS = "LOGIN_IN_PROGRESS"       # a login for this platform+phone is already pending
    WEBHOOK_NOT_CONFIGURED = "WEBHOOK_NOT_CONFIGURED"
    INTERNAL = "INTERNAL"


_HTTP = {
    ErrorCode.INVALID_REQUEST: 422, ErrorCode.UNAUTHORIZED: 401, ErrorCode.NOT_FOUND: 404,
    ErrorCode.DUPLICATE: 409, ErrorCode.SESSION_INVALID: 422, ErrorCode.RECIPIENT_NOT_FOUND: 404,
    ErrorCode.RATE_LIMITED: 429, ErrorCode.UNSUPPORTED: 501, ErrorCode.UPSTREAM_REJECTED: 502,
    ErrorCode.TRANSIENT: 503, ErrorCode.OUTCOME_UNKNOWN: 504,
    ErrorCode.WEBHOOK_NOT_CONFIGURED: 409, ErrorCode.INTERNAL: 500,
    ErrorCode.LOGIN_CODE_INVALID: 422, ErrorCode.PASSWORD_REQUIRED: 422, ErrorCode.PASSWORD_INVALID: 422,
    ErrorCode.LOGIN_EXPIRED: 410, ErrorCode.LOGIN_IN_PROGRESS: 409,
}


class GatewayError(Exception):
    def __init__(self, code: ErrorCode, message: str = "", *, retry_after: float | None = None):
        super().__init__(message or code.value)
        self.code, self.message, self.retry_after = code, message or code.value, retry_after

    @property
    def http_status(self) -> int:
        return _HTTP.get(self.code, 500)

    @property
    def outcome(self) -> str:
        return "unknown" if self.code == ErrorCode.OUTCOME_UNKNOWN else "failed"

    def to_dict(self) -> dict:
        d = {"code": self.code.value, "message": self.message}
        if self.retry_after is not None:
            d["retry_after"] = round(self.retry_after, 1)
        return d


def http_status_for(code: str) -> int:
    try:
        return _HTTP[ErrorCode(code)]
    except (ValueError, KeyError):
        return 500
