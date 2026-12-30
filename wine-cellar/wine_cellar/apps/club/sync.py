"""Keep opened-wine club cards in sync when a bottle's displayed details change.

A Fix-details correction must update the event snapshot and edit already
delivered cards in place. Retracted bottles stay retracted — never a new
message, never a revived card. Want-this list rows follow the new name.
"""

from __future__ import annotations

import logging

from wine_cellar.apps.club.models import ClubEvent
from wine_cellar.apps.club.opened import snapshot_from_wine

logger = logging.getLogger(__name__)


def sync_opened_events_for_wine(wine) -> int:
    """Rewrite snapshots on opened events for this wine. Returns events touched."""
    if wine is None or not getattr(wine, "id", None):
        return 0
    events = list(
        ClubEvent.objects.filter(wine_id=wine.id, kind=ClubEvent.KIND_OPENED)
    )
    if not events:
        return 0
    snap = snapshot_from_wine(wine)
    touched = 0
    for event in events:
        old_name = event.wine_name
        old_producer = event.producer
        old_vintage = event.vintage
        payload = dict(event.payload or {})
        payload["display"] = snap
        event.wine_name = wine.name or ""
        event.producer = wine.producer or ""
        event.vintage = wine.vintage
        event.payload = payload
        event.save(update_fields=["wine_name", "producer", "vintage", "payload"])
        _sync_want_items(
            event,
            old_name=old_name,
            old_producer=old_producer,
            old_vintage=old_vintage,
        )
        touched += 1
        if event.retracted:
            continue
        _schedule_card_refresh(event.id)
    return touched


def _sync_want_items(event, *, old_name, old_producer, old_vintage) -> None:
    from wine_cellar.apps.wine.models import WineListItem

    qs = WineListItem.objects.filter(
        source="club_feed",
        moved_at__isnull=True,
    )
    snap = event.payload.get("display") if isinstance(event.payload, dict) else {}
    snap = snap if isinstance(snap, dict) else {}
    grape = ", ".join((snap.get("grapes") or [])[:2])
    fields = {
        "name": (event.wine_name or "wine")[:100],
        "producer": (event.producer or "")[:100],
        "vintage": event.vintage,
        "wine_type": (snap.get("wine_type") or "")[:2],
        "country": (snap.get("country") or "")[:3],
        "grape": grape[:100],
    }
    by_event = qs.filter(payload__event_id=event.id)
    if by_event.exists():
        by_event.update(**fields)
        return
    qs.exclude(payload__has_key="event_id").filter(
        name=old_name,
        producer=old_producer or "",
        vintage=old_vintage,
    ).update(**fields)


def _schedule_card_refresh(event_id) -> None:
    try:
        from wine_cellar.apps.club.tasks import refresh_opened_cards

        refresh_opened_cards.delay(event_id)
    except Exception:
        logger.warning("could not schedule refresh_opened_cards", exc_info=True)
