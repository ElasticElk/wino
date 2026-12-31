"""End-to-end label path: read-only preview, one search, races, fallbacks."""

import asyncio
import threading
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from integrations.telegram_bot import (
    ADD_TO_CELLAR,
    PHOTO_TRIAGE_FAILED,
    READING_HEADER,
    TelegramBotHandler,
    _cb,
)

ANALYSIS = {
    "type": "label",
    "name": "Shiraz Estate Wine",
    "producer": "Mischa",
    "vintage": 2021,
    "wine_type": "RE",
    "country": "ZA",
    "region": "Wellington",
    "grape_variety": "Shiraz",
    "description": "Red berries, herbal notes and fine tannins.",
}

IDENTITY = {
    "type": "label",
    "name": "Shiraz Estate Wine",
    "producer": "Mischa",
    "vintage": 2021,
}

LOOKUP = {
    "updated": True,
    "cache": "hit",
    "critic_score": 92,
    "vivino_rating": 4.1,
    "market_price": 240.0,
    "market_price_currency": "ZAR",
    "details": {
        "critic_score": {"value": 92, "confidence": "high"},
        "vivino_rating": {"value": 4.1, "confidence": "high"},
        "market_price": {"value": 240.0, "confidence": "high"},
    },
}


def _status():
    msg = AsyncMock()
    msg.chat_id = 4242
    msg.message_id = 7
    return msg


def _photo_update(status):
    update = MagicMock()
    update.message.reply_to_message = None
    update.message.chat_id = 4242
    update.message.reply_text = AsyncMock(return_value=status)
    update.effective_chat.id = 4242
    return update


def _handler(api):
    if isinstance(getattr(api.list_all_wines, "return_value", None), MagicMock):
        api.list_all_wines.return_value = []
    if isinstance(getattr(api, "web_url", None), MagicMock) or not getattr(
        api, "web_url", None,
    ):
        api.web_url = "https://cellar.test"
    api.household_id = 1
    handler = TelegramBotHandler(
        bot_token="t", chat_ids=["4242"], wine_cellar_api=api, pending_store={},
    )
    handler._download_photo = AsyncMock(return_value=b"jpeg")
    handler.set_local_barcode_reader(lambda data: None)
    return handler


async def _drain():
    tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def _button_labels(status):
    markup = status.edit_text.call_args.kwargs.get("reply_markup")
    if markup is None:
        return []
    return [b.text for row in markup.inline_keyboard for b in row]


def _grok_query(barcode, message_id=7):
    query = AsyncMock()
    query.data = _cb("grok", barcode=barcode)
    query.message = MagicMock()
    query.message.chat_id = 4242
    query.message.message_id = message_id
    update = MagicMock()
    update.callback_query = query
    update.effective_chat.id = 4242
    return update, query


@pytest.mark.asyncio
async def test_quick_read_first_preview_has_no_action_buttons():
    api = MagicMock()
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    handler.set_identity_callback(lambda *a, **k: dict(IDENTITY))
    started = threading.Event()

    def slow_analysis(*a, **k):
        started.wait(timeout=2)
        return dict(ANALYSIS)

    handler.set_triage_callback(slow_analysis)
    status = _status()
    task = asyncio.create_task(
        handler._handle_photo_body(_photo_update(status), MagicMock()),
    )
    for _ in range(50):
        await asyncio.sleep(0.02)
        if status.edit_text.called:
            text = status.edit_text.call_args.args[0]
            if "Reading the label" in text:
                break
    else:
        started.set()
        await task
        raise AssertionError("preview never appeared")
    assert status.edit_text.call_args.kwargs.get("reply_markup") is None
    assert ADD_TO_CELLAR not in _button_labels(status)
    assert "Drank this" not in " ".join(_button_labels(status))
    assert "Just looking" not in " ".join(_button_labels(status))
    assert not any(str(k).startswith("_label_") for k in handler.pending_store)
    started.set()
    await task
    await _drain()
    assert ADD_TO_CELLAR in _button_labels(status)
    assert READING_HEADER not in status.edit_text.call_args.args[0]


@pytest.mark.asyncio
async def test_analysis_first_paints_the_full_card():
    api = MagicMock()
    api.list_all_wines.return_value = []
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    handler.set_identity_callback(
        lambda *a, **k: (time.sleep(0.4), dict(IDENTITY))[1],
    )
    handler.set_triage_callback(lambda *a, **k: dict(ANALYSIS))
    status = _status()
    t0 = time.monotonic()
    await handler._handle_photo_body(_photo_update(status), MagicMock())
    elapsed = time.monotonic() - t0
    leftover = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    for task in leftover:
        task.cancel()
    if leftover:
        await asyncio.gather(*leftover, return_exceptions=True)
    assert elapsed < 0.25
    assert ADD_TO_CELLAR in _button_labels(status)
    assert "Label analysis complete" in status.edit_text.call_args.args[0]
    assert "Reading the label" not in status.edit_text.call_args.args[0]


@pytest.mark.asyncio
async def test_pending_barcode_photo_is_front_label_not_side_photo():
    api = MagicMock()
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    handler._create_pending(api, "8410591003359")
    handler.set_identity_callback(lambda *a, **k: dict(IDENTITY))
    handler.set_photo_callback(lambda *a, **k: dict(ANALYSIS))
    handler.set_triage_callback(
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("pending barcode should use the label flow"),
        ),
    )
    status = _status()
    await handler._handle_photo_body(_photo_update(status), MagicMock())
    await _drain()
    pending = handler.pending_store.get("1:8410591003359") or {}
    assert pending.get("grok_merged", {}).get("name") == "Shiraz Estate Wine"
    assert pending.get("photo_data") == b"jpeg"
    assert ADD_TO_CELLAR in _button_labels(status)
    assert "already" not in status.edit_text.call_args.args[0].lower()


@pytest.mark.asyncio
async def test_preview_does_not_steal_a_pending_barcode():
    api = MagicMock()
    api.list_all_wines.return_value = []
    handler = _handler(api)
    handler._create_pending(api, "8410591003359")
    status = _status()
    await handler._show_identity_preview(status, IDENTITY)
    await handler._handle_triage_label(
        status, dict(ANALYSIS), photo_data=b"FRONT",
    )
    gun = handler.pending_store.get("1:8410591003359") or {}
    assert "photo_data" not in gun
    assert "grok_merged" not in gun
    label_keys = [k for k in handler.pending_store if str(k).startswith("_label_")]
    assert label_keys
    assert handler.pending_store[label_keys[0]].get("grok_merged", {}).get("name") == (
        "Shiraz Estate Wine"
    )


@pytest.mark.asyncio
async def test_add_during_early_lookup_searches_once():
    gate = threading.Event()
    api = MagicMock()
    api.create_wine.return_value = {"id": 88, "name": "Shiraz Estate Wine"}
    api.list_storages.return_value = [{"name": "Cellar", "drawers": 0}]
    api.add_stock.return_value = {"stock_count": 1, "item_id": 3}

    def slow_lookup(*a, **k):
        gate.wait(timeout=3)
        return LOOKUP

    api.lookup_references.side_effect = slow_lookup
    handler = _handler(api)
    handler.set_identity_callback(lambda *a, **k: dict(IDENTITY))

    def analysis(*a, **k):
        time.sleep(0.05)
        return dict(ANALYSIS)

    handler.set_triage_callback(analysis)
    status = _status()
    await handler._handle_photo_body(_photo_update(status), MagicMock())
    assert handler._label_cards["4242:7"].get("pending_lookup") is True
    pending_key = handler._label_cards["4242:7"]["pending_key"]
    update, _query = _grok_query(pending_key)
    await handler._handle_callback(update, MagicMock())
    api.refresh_references.assert_not_called()
    assert api.lookup_references.call_count == 1
    gate.set()
    await _drain()
    api.apply_references.assert_called_once()
    api.refresh_references.assert_not_called()
    assert api.lookup_references.call_count == 1


@pytest.mark.asyncio
async def test_cache_hit_before_analysis_lands_on_the_saved_wine():
    api = MagicMock()
    api.lookup_references.return_value = LOOKUP
    api.create_wine.return_value = {"id": 9, "name": "Shiraz Estate Wine"}
    api.list_storages.return_value = [{"name": "Cellar", "drawers": 0}]
    api.add_stock.return_value = {"stock_count": 1, "item_id": 3}
    handler = _handler(api)
    handler.set_identity_callback(lambda *a, **k: dict(IDENTITY))

    def analysis(*a, **k):
        time.sleep(0.05)
        return dict(ANALYSIS)

    handler.set_triage_callback(analysis)
    status = _status()
    await handler._handle_photo_body(_photo_update(status), MagicMock())
    await _drain()
    assert api.lookup_references.call_count == 1
    text = status.edit_text.call_args.args[0]
    assert "92" in text and "4.1" in text
    pending_key = handler._label_cards["4242:7"]["pending_key"]
    update, _query = _grok_query(pending_key)
    await handler._handle_callback(update, MagicMock())
    created = api.create_wine.call_args.args[0]
    assert created["critic_score"] == 92
    assert created["country"] == "ZA"
    assert created["wine_type"] == "RE"
    api.refresh_references.assert_not_called()


@pytest.mark.asyncio
async def test_analysis_failure_replaces_preview_and_cancels_lookup():
    api = MagicMock()
    gate = threading.Event()

    def slow_lookup(*a, **k):
        gate.wait(timeout=2)
        return LOOKUP

    api.lookup_references.side_effect = slow_lookup
    handler = _handler(api)
    handler.set_identity_callback(lambda *a, **k: dict(IDENTITY))
    handler.set_triage_callback(lambda *a, **k: None)
    status = _status()
    await handler._handle_photo_body(_photo_update(status), MagicMock())
    assert status.edit_text.call_args.args[0] == PHOTO_TRIAGE_FAILED
    assert status.edit_text.call_args.kwargs.get("reply_markup") is None
    gate.set()
    await _drain()
    api.apply_references.assert_not_called()
    assert not any(str(k).startswith("_label_") for k in handler.pending_store)


@pytest.mark.asyncio
async def test_new_user_first_scan_saves_analysis_not_swiss_red_defaults():
    api = MagicMock()
    api.lookup_references.return_value = LOOKUP
    api.create_wine.return_value = {"id": 3, "name": "Shiraz Estate Wine"}
    api.list_storages.return_value = [{"name": "Cellar", "drawers": 0}]
    api.add_stock.return_value = {"stock_count": 1, "item_id": 1}
    handler = _handler(api)
    handler.set_identity_callback(lambda *a, **k: {
        "type": "label", "name": "Shiraz Estate Wine", "producer": "Mischa",
        "vintage": 2021,
    })
    white = dict(ANALYSIS)
    white["wine_type"] = "WH"
    white["country"] = "ZA"
    handler.set_triage_callback(lambda *a, **k: white)
    status = _status()
    await handler._handle_photo_body(_photo_update(status), MagicMock())
    await _drain()
    pending_key = handler._label_cards["4242:7"]["pending_key"]
    update, _query = _grok_query(pending_key)
    await handler._handle_callback(update, MagicMock())
    created = api.create_wine.call_args.args[0]
    assert created["country"] == "ZA"
    assert created["wine_type"] == "WH"
    assert created["producer"] == "Mischa"
    assert "berries" in (created.get("description") or "")
    assert created.get("critic_score") == 92
    assert created.get("country") != "CH"
    assert created.get("wine_type") != "RE"


@pytest.mark.asyncio
async def test_analysis_does_not_restore_buttons_over_just_looking():
    api = MagicMock()
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    handler.set_identity_callback(lambda *a, **k: dict(IDENTITY))
    release = threading.Event()

    def slow_analysis(*a, **k):
        release.wait(timeout=2)
        return dict(ANALYSIS)

    handler.set_triage_callback(slow_analysis)
    status = _status()
    task = asyncio.create_task(
        handler._handle_photo_body(_photo_update(status), MagicMock()),
    )
    for _ in range(50):
        await asyncio.sleep(0.02)
        if (handler._label_cards.get("4242:7") or {}).get("preview"):
            break
    handler._label_cards["4242:7"]["looking"] = True
    release.set()
    await task
    await _drain()
    assert ADD_TO_CELLAR not in _button_labels(status)


@pytest.mark.asyncio
async def test_classification_reread_runs_when_the_quick_read_won():
    api = MagicMock()
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    handler.set_identity_callback(lambda *a, **k: {
        "type": "label", "name": "Reserva", "vintage": 2019,
    })
    handler.set_triage_callback(lambda *a, **k: {
        "type": "label", "name": "Reserva", "vintage": 2019, "wine_type": "RE",
    })
    handler.set_label_analyse_callback(lambda *a, **k: {
        "type": "label", "name": "Mischa Shiraz Estate Wine",
        "producer": "Mischa", "vintage": 2019, "wine_type": "RE",
        "country": "ZA",
    })
    status = _status()
    await handler._handle_photo_body(_photo_update(status), MagicMock())
    await _drain()
    text = status.edit_text.call_args.args[0]
    assert "Mischa Shiraz Estate Wine" in text
    assert ADD_TO_CELLAR in _button_labels(status)


@pytest.mark.asyncio
async def test_typed_add_during_preview_does_not_create_a_wine():
    api = MagicMock()
    handler = _handler(api)
    handler.set_identity_callback(lambda *a, **k: dict(IDENTITY))
    release = threading.Event()

    def slow_analysis(*a, **k):
        release.wait(timeout=2)
        return dict(ANALYSIS)

    handler.set_triage_callback(slow_analysis)
    status = _status()
    task = asyncio.create_task(
        handler._handle_photo_body(_photo_update(status), MagicMock()),
    )
    for _ in range(50):
        await asyncio.sleep(0.02)
        if (handler._label_cards.get("4242:7") or {}).get("preview"):
            break
    typed = MagicMock()
    typed.message.text = "Add"
    typed.message.chat_id = 4242
    typed.effective_chat.id = 4242
    typed.message.reply_text = AsyncMock()
    typed.callback_query = None
    handled = await handler._maybe_typed_add(typed, MagicMock(), "Add")
    assert handled is True
    api.create_wine.assert_not_called()
    release.set()
    await task
    await _drain()
    assert ADD_TO_CELLAR in _button_labels(status)
    api.create_wine.assert_not_called()


@pytest.mark.asyncio
async def test_second_photo_during_preview_does_not_attach_as_a_side():
    api = MagicMock()
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    handler.set_identity_callback(lambda *a, **k: dict(IDENTITY))
    release = threading.Event()

    def slow_analysis(*a, **k):
        release.wait(timeout=2)
        return dict(ANALYSIS)

    handler.set_triage_callback(slow_analysis)
    first = _status()
    task = asyncio.create_task(
        handler._handle_photo_body(_photo_update(first), MagicMock()),
    )
    for _ in range(50):
        await asyncio.sleep(0.02)
        if (handler._label_cards.get("4242:7") or {}).get("preview"):
            break
    second_update = _photo_update(_status())
    second_update.message.chat_id = 4242
    offered = await handler._maybe_handle_extra_label_photo(second_update, b"BACK")
    assert offered is False
    release.set()
    await task
    await _drain()
    assert ADD_TO_CELLAR in _button_labels(first)
    assert not any(
        (v or {}).get("photo_back") for v in handler.pending_store.values()
    )
