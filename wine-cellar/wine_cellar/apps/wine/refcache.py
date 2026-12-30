"""TTL cache for wine-less reference lookups (shop label scans)."""

from __future__ import annotations

import logging
from datetime import timedelta

from django.utils import timezone

from wine_cellar.apps.wine.identity import cache_key
from wine_cellar.apps.wine.models import ReferenceLookupCache

logger = logging.getLogger(__name__)

HIT_TTL = timedelta(days=7)
EMPTY_TTL = timedelta(minutes=15)
FAILURE_TTL = timedelta(minutes=2)


def lookup_cached(name, producer="", vintage=None, currency="", country=""):
    """Return (payload, kind) where kind is hit|empty_hit, or (None, None)."""
    key = cache_key(name, producer, vintage, currency, country)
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
    empty=False,
    failed=False,
) -> None:
    key = cache_key(name, producer, vintage, currency, country)
    ttl = FAILURE_TTL if failed else (EMPTY_TTL if empty else HIT_TTL)
    expires = timezone.now() + ttl
    ReferenceLookupCache.objects.update_or_create(
        key=key,
        defaults={
            "payload": payload or {},
            "empty": empty or failed,
            "expires_at": expires,
        },
    )
