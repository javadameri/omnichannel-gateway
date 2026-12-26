"""Turn the caller's contact JSON into an ordered list of addresses to try on one platform.

    {"phone": "0912...", "telegram": {"user_id": 1, "username": "a"}, "eitaa": {"username": "b"}}

A phone number means the same person everywhere. A user id, username or chat id belongs to ONE
messenger (the same value elsewhere may be a stranger), so they are read only from that platform's key.
Other fields (name, email, ...) are ignored.
"""
from __future__ import annotations

from .errors import ErrorCode, GatewayError
from .util import normalize_phone

# Most exact and side-effect free first; phone last because it may add a contact to the account.
PRIORITY = ("chat_id", "user_id", "username", "phone")
_SCOPED = ("chat_id", "user_id", "username")


def _invalid(message: str) -> GatewayError:
    return GatewayError(ErrorCode.INVALID_REQUEST, message)


def _value(source: dict, key: str) -> str | None:
    v = source.get(key)
    if v is None or v == "":
        return None
    if isinstance(v, bool) or not isinstance(v, (str, int)):
        raise _invalid(f"recipient {key} must be a string or an integer")
    return str(v).strip() or None


def candidates(recipient, platform: str, user_chat_id) -> list[tuple[str, str | None, str | None]]:
    """[(kind, to_phone, chat_id), ...] in the order they should be tried."""
    if not isinstance(recipient, dict):
        raise _invalid("recipient must be a JSON object")
    misplaced = [k for k in _SCOPED if recipient.get(k) not in (None, "")]
    if misplaced:
        raise _invalid(f"put {', '.join(misplaced)} under recipient.{platform}: it is specific to one messenger")
    scoped = recipient.get(platform) or {}
    if not isinstance(scoped, dict):
        raise _invalid(f"recipient.{platform} must be a JSON object")

    found: dict[str, tuple] = {}
    if v := _value(scoped, "chat_id"):
        found["chat_id"] = (None, v)
    if v := _value(scoped, "user_id"):
        found["user_id"] = (None, user_chat_id(v))
    if v := _value(scoped, "username"):
        found["username"] = (None, "@" + v.lstrip("@"))
    phone = _value(scoped, "phone") or _value(recipient, "phone") or _value(recipient, "mobile")
    bad_phone = None
    if phone:
        try:
            found["phone"] = (normalize_phone(phone), None)
        except GatewayError as err:
            bad_phone = err                  # dirty CRM data must not block the other identifiers
    if not found:
        raise bad_phone or _invalid(f"recipient has no identifier usable on {platform}")
    return [(kind, *found[kind]) for kind in PRIORITY if kind in found]
