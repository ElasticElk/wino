"""Normalise wine identity for cache keys and wrong-wine protection."""

from __future__ import annotations

import re
import unicodedata


def fold_identity(value) -> str:
    s = unicodedata.normalize("NFKD", str(value or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.casefold()
    s = re.sub(r"[^\w\s]+", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def vintage_key(value):
    if value in (None, "", 0, "0"):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        digits = re.search(r"(1[89]\d{2}|20\d{2})", str(value))
        return int(digits.group(1)) if digits else None


def identity_tuple(data: dict | None) -> tuple[str, str, int | None]:
    data = data or {}
    return (
        fold_identity(data.get("producer") or ""),
        fold_identity(data.get("name") or ""),
        vintage_key(data.get("vintage")),
    )


def identities_match(left, right) -> bool:
    """Strict producer + name + vintage. Missing producer only matches missing."""
    a = identity_tuple(left if isinstance(left, dict) else {})
    b = identity_tuple(right if isinstance(right, dict) else {})
    if not a[1] or not b[1]:
        return False
    return a == b
