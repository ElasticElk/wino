"""Normalise wine identity for the shared reference cache."""

from __future__ import annotations

import hashlib
import re
import unicodedata

# Last-token place/site words. Short geographic stems ("berg", "kop") are
# not listed — too many estate names end that way. Compound Afrikaans
# farm/ward endings are matched separately.
_PLACE_TOKENS = frozenset({
    "kloof", "heuwel", "fontein", "vlakte", "poort", "vlei", "spruit",
    "hoek", "valley", "hill", "hills", "ridge", "creek", "river", "farm",
    "estate", "vineyard", "vineyards", "ranch", "plateau", "dale", "glen",
    "cote", "clos", "site", "ward", "mountain", "mount", "peak", "grove",
    "meadow", "park", "garden", "gardens",
})
_PLACE_COMPOUND_SUFFIXES = (
    "kloof", "heuwel", "fontein", "vlakte", "poort", "vlei", "spruit",
)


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


def name_looks_like_place(
    name,
    *,
    producer="",
    vineyard="",
    region="",
    appellation="",
) -> bool:
    """True when `name` is a site/farm/ward rather than a distinctive cuvée.

    Uses only fields we already have — never invents a gazetteer match.
    A name that is exactly the producer is left as a wine name.
    """
    folded = fold_identity(name)
    if not folded:
        return False
    if producer and folded == fold_identity(producer):
        return False
    for field in (vineyard, region, appellation):
        other = fold_identity(field)
        if other and other == folded:
            return True
    tokens = folded.split()
    if tokens[-1] in _PLACE_TOKENS:
        return True
    if len(tokens) == 1:
        word = tokens[0]
        for suffix in _PLACE_COMPOUND_SUFFIXES:
            if word.endswith(suffix) and len(word) > len(suffix) + 2:
                return True
    return False


def identity_log_fields(
    name,
    producer="",
    vintage=None,
    grape="",
    region="",
    country="",
) -> str:
    """One log fragment of the identity that was searched. No secrets."""
    return (
        f"producer={producer or ''!r} name={name or ''!r} grape={grape or ''!r} "
        f"vintage={vintage_key(vintage)!r} region={region or ''!r}"
        + (f" country={country!r}" if country else "")
    )


def cache_key(
    name,
    producer="",
    vintage=None,
    currency="",
    country="",
    grape="",
    region="",
    vineyard="",
    appellation="",
    wine_country="",
    wine_type="",
) -> str:
    """Hash of the fields actually used in a wine-less reference lookup.

    Missing vintage or producer is its own slot — a NV bottle never matches
    a dated one, and a nameless producer never matches a named estate.
    Grape / region / vineyard / appellation / wine country / type keep a
    thin-identity empty result from blocking a later richer search.
    Currency and shopper `country` keep UK supermarket prices off a ZA
    shopper's card.
    """
    raw = "|".join((
        fold_identity(producer),
        fold_identity(name),
        str(vintage_key(vintage) or ""),
        str(currency or "").strip().upper(),
        str(country or "").strip().upper(),
        fold_identity(grape),
        fold_identity(region),
        fold_identity(vineyard),
        fold_identity(appellation),
        str(wine_country or "").strip().upper(),
        fold_identity(wine_type),
    ))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
