"""Normalise wine identity for the shared reference cache."""

from __future__ import annotations

import hashlib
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


def cache_key(name, producer="", vintage=None, currency="", country="") -> str:
    """Hash of normalised producer|name|vintage|currency|country.

    Missing vintage or producer is its own slot — a NV bottle never matches
    a dated one, and a nameless producer never matches a named estate.
    Currency and country keep UK supermarket prices off a ZA shopper's card.
    """
    raw = "|".join((
        fold_identity(producer),
        fold_identity(name),
        str(vintage_key(vintage) or ""),
        str(currency or "").strip().upper(),
        str(country or "").strip().upper(),
    ))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
