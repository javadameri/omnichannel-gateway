from __future__ import annotations

import datetime as _dt
import re

from .errors import ErrorCode, GatewayError

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def normalize_phone(raw: str) -> str:
    """Return E.164. Accepts 0912..., +98912..., 98912..., 912..., Persian digits."""
    if not isinstance(raw, str):
        raise GatewayError(ErrorCode.INVALID_REQUEST, "phone must be a string")
    s = re.sub(r"[\s\-().]", "", raw.translate(_DIGITS))
    if s.startswith("00"):
        s = "+" + s[2:]
    if s.startswith("+"):
        out = s
    elif s.startswith("09") and len(s) == 11:
        out = "+98" + s[1:]
    elif s.startswith("98") and len(s) == 12:
        out = "+" + s
    elif s.startswith("9") and len(s) == 10:
        out = "+98" + s
    else:
        raise GatewayError(ErrorCode.INVALID_REQUEST, "unrecognised phone number format")
    if not re.fullmatch(r"\+[1-9]\d{7,14}", out):
        raise GatewayError(ErrorCode.INVALID_REQUEST, "invalid phone number")
    return out


def iso(ts: float) -> str:
    return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
