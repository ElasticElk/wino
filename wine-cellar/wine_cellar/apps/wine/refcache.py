"""TTL cache for wine-less reference lookups (shop label scans)."""

from __future__ import annotations

import logging
from datetime import timedelta

from django.utils import timezone

from wine_cellar.apps.wine.identity import cache_key
from wine_cellar.apps.wine.models import ReferenceLookupCache

logger = logging.getLogger(__name__)

HIT_TTL = timedelta(days=7)
PARTIAL_TTL = timedelta(hours=12)
EMPTY_TTL = timedelta(minutes=15)
FAILURE_TTL = timedelta(minutes=2)


def _payload_is_partial(payload: dict) -> bool:
    """True when a hit is missing critic, Vivino, or market price."""
    data = payload or {}
    return (
        data.get("critic_score") is None
        or data.get("vivino_rating") is None
        or data.get("market_price") is None
    )


def _key_kwargs(grape="", region="", vineyard="", appellation="",
                wine_country="", wine_type=""):
    return dict(
        grape=grape or "",
        region=region or "",
        vineyard=vineyard or "",
        appellation=appellation or "",
        wine_country=wine_country or "",
        wine_type=wine_type or "",
    )


def lookup_cached(
    name, producer="", vintage=None, currency="", country="",
    grape="", region="", vineyard="", appellation="",
    wine_country="", wine_type="",
):
    """Return (payload, kind) where kind is hit|empty_hit, or (None, None)."""
    key = cache_key(
        name, producer, vintage, currency, country,
        **_key_kwargs(
            grape, region, vineyard, appellation, wine_country, wine_type,
        ),
    )
    now = timezone.now()
    row = (
        ReferenceLookupCache.objects.filter(key=key, expires_at__gt=now).first()
    )
    if row is None:
        ReferenceLookupCache.objects.filter(key=key, expires_at__lte=now).delete()
        return None, None
    kind = "empty_hit" if row.empty else "hit"
    logger.info("[refs] cache=%s key=%s", kind, key[:12])
    return dict(row.payload or {}), kind


def store_cached(
    name,
    payload: dict,
    *,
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
    empty=False,
    failed=False,
) -> None:
    from django.db import IntegrityError

    key = cache_key(
        name, producer, vintage, currency, country,
        **_key_kwargs(
            grape, region, vineyard, appellation, wine_country, wine_type,
        ),
    )
    if failed:
        ttl = FAILURE_TTL
    elif empty:
        ttl = EMPTY_TTL
    elif _payload_is_partial(payload or {}):
        ttl = PARTIAL_TTL
    else:
        ttl = HIT_TTL
    expires = timezone.now() + ttl
    defaults = {
        "payload": payload or {},
        "empty": empty or failed,
        "expires_at": expires,
    }
    # Django 5.2 update_or_create → get_or_create already catches IntegrityError
    # on the unique key and re-gets. Retry once more if a different constraint
    # (or SQLite) still surfaces it.
    try:
        ReferenceLookupCache.objects.update_or_create(key=key, defaults=defaults)
    except IntegrityError:
        ReferenceLookupCache.objects.update_or_create(key=key, defaults=defaults)
