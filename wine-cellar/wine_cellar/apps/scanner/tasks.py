"""Celery fan-out for queued Telegram broadcasts."""

from __future__ import annotations

import logging
import time

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from wine_cellar.apps.scanner.models import TelegramBroadcast
from wine_cellar.apps.wine.tasks import _bot_token, _send_telegram

logger = logging.getLogger(__name__)

_RATE_LIMIT_S = 0.1


def _claim_pending():
    """Lock one pending row and mark it sending. None if the queue is empty."""
    with transaction.atomic():
        locked = list(
            TelegramBroadcast.objects.select_for_update(skip_locked=True)
            .filter(status=TelegramBroadcast.STATUS_PENDING)
            .order_by("id")[:1]
        )
        if not locked:
            return None
        broadcast = locked[0]
        broadcast.status = TelegramBroadcast.STATUS_SENDING
        broadcast.started_at = timezone.now()
        broadcast.save(update_fields=["status", "started_at"])
        return broadcast


def _finish(broadcast, status, sent=0, failed=0, error=""):
    TelegramBroadcast.objects.filter(pk=broadcast.pk).update(
        status=status,
        sent_count=sent,
        failed_count=failed,
        error_message=error,
        completed_at=timezone.now(),
    )


def _deliver(broadcast):
    token = _bot_token()
    if not token:
        _finish(
            broadcast,
            TelegramBroadcast.STATUS_FAILED,
            error="bot_token missing",
        )
        logger.warning(
            "send_telegram_broadcasts: bot_token missing, id=%s", broadcast.pk,
        )
        return

    chats = list(broadcast.recipients())
    sent = 0
    failed = 0
    try:
        for i, chat in enumerate(chats):
            if i:
                time.sleep(_RATE_LIMIT_S)
            if _send_telegram(
                token, chat.chat_id, broadcast.message, purpose=broadcast.purpose,
            ):
                sent += 1
            else:
                failed += 1
    except Exception as exc:
        _finish(
            broadcast,
            TelegramBroadcast.STATUS_FAILED,
            sent=sent,
            failed=failed,
            error=f"{type(exc).__name__}: {exc}",
        )
        logger.exception(
            "send_telegram_broadcasts: unexpected error on id=%s", broadcast.pk,
        )
        return

    if chats and failed == len(chats):
        status = TelegramBroadcast.STATUS_FAILED
        error = "all recipients failed"
    else:
        status = TelegramBroadcast.STATUS_SENT
        error = ""
    _finish(broadcast, status, sent=sent, failed=failed, error=error)


@shared_task(name="send_telegram_broadcasts")
def send_telegram_broadcasts():
    """Claim and send pending TelegramBroadcast rows, one at a time.

    Empty-queue runs are a quiet no-op. Concurrent workers cannot double-send
    the same row (SELECT FOR UPDATE SKIP LOCKED).
    """
    while True:
        broadcast = _claim_pending()
        if broadcast is None:
            return
        _deliver(broadcast)
