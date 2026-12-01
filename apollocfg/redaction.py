"""Redact credentials before configuration values reach any log handler."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

MASK = "***"
_SECRET_PARTS = (
    "PASSWORD",
    "PASSWD",
    "SECRET",
    "TOKEN",
    "CREDENTIAL",
    "AUTHORIZATION",
    "COOKIE",
    "PRIVATEKEY",
    "ACCESSKEY",
    "APIKEY",
    "SIGNINGKEY",
    "ENCRYPTIONKEY",
    "WEBHOOK",
    "CLIENTKEY",
    "APPKEY",
    "SIGNATURE",
)


def sensitive_key(key: str) -> bool:
    normalized = re.sub(r"[^A-Z0-9]", "", key.upper())
    return (
        any(part in normalized for part in _SECRET_PARTS)
        or normalized in {"PASS", "PWD", "AUTH", "KEY", "SIG", "SIGNATURE", "DSN", "LINK"}
        or normalized.endswith(("DSN", "CONNECTIONSTRING", "CONNSTRING", "PASS", "PWD", "KEY"))
    )


def redact_value(key: str, value: Any) -> Any:
    """Return a detached, log-safe value, including nested JSON and URL credentials."""
    if sensitive_key(key):
        return MASK
    if isinstance(value, Mapping):
        return {str(k): redact_value(str(k), v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value("", item) for item in value]
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if stripped.startswith(("{", "[")):
        try:
            return redact_value("", json.loads(value))
        except (ValueError, RecursionError):
            return MASK
    if value.count("://") > 1 or "PRIVATE KEY-----" in value:
        return MASK
    if "://" in value:
        try:
            parsed = urlsplit(value)
            if not parsed.scheme or not parsed.netloc:
                return MASK
            netloc = parsed.netloc
            if "@" in netloc:
                netloc = MASK + ":" + MASK + "@" + netloc.rsplit("@", 1)[1]
            query = urlencode(
                [
                    (name, str(redact_value(name, item)))
                    for name, item in parse_qsl(parsed.query, keep_blank_values=True)
                ]
            )
            return urlunsplit(
                (parsed.scheme, netloc, parsed.path, query, MASK if parsed.fragment else "")
            )
        except (ValueError, RecursionError):
            return MASK
    # Opaque DSNs and text formats that cannot be safely parsed fail closed.
    if re.search(r"[^\s/:]+:[^@\s]+@", value) or re.search(
        r"(?i)(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)\s*[=:]", value
    ):
        return MASK
    return value
