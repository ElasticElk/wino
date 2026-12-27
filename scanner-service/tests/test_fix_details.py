"""Typed Fix details on saved wines and open scan cards."""

import asyncio
import threading
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from integrations.card_store import CardStore
from integrations.telegram_bot import (
    ADD_TO_CELLAR,
    TelegramBotHandler,
    _cb,
)
from integrations.telegram_fix import (
    FIX_DETAILS,
    FIX_TTL_SECONDS,
    apply_correction,
    insert_fix_details,
    merge_deferred_refs,
    session_key,
    update_payload,
    wine_as_current,
)


WRONG = {
    "name": "Wrong Cuvée",
    "producer": "Old Estate",
    "vintage": 2019,
    "wine_type": "WH",
    "country": "ZA",
    "grape_variety": "Chenin Blanc",
    "description": "Notes for the wrong bottle.",
    "barcode": "6001240000001",
}

CORRECTED = {
    "kind": "identity",
    "name": "Jar From Dirt",
    "producer": "Stettyn",
    "vintage": 2023,
    "wine_type": "RE",
    "category": "DR",
    "country": "ZA",
    "region": "Breedekloof",
    "grape_variety": "Syrah",
    "description": "Dark fruit and cracked pepper.",
}

SAVED = {
    "id": 12,
    "name": "Wrong Cuvée 2019",
    "producer": "Old Estate",
    "vintage": 2019,
    "wine_type": "WH",
    "country": "ZA",
    "grape_variety": "Chenin Blanc",
    "comment": "Notes for the wrong bottle.",
    "barcode": "6001240000001",
    "rating": 8,
    "stock_count": 2,
    "items": [{"storage": "Fridge", "item_id": 4}],
}


def _status_msg(chat_id=4242, message_id=7):
    msg = AsyncMock()
    msg.chat_id = chat_id
    msg.message_id = message_id
    return msg


def _handler(api, pending=None, chats=None):
    if isinstance(getattr(api.list_all_wines, "return_value", None), MagicMock):
        api.list_all_wines.return_value = []
    if isinstance(getattr(api, "web_url", None), MagicMock) or not getattr(api, "web_url", None):
        api.web_url = "https://cellar.test"
    if isinstance(getattr(api.lookup_references, "return_value", None), MagicMock):
        api.lookup_references.return_value = {"updated": False}
    handler = TelegramBotHandler(
        bot_token="t",
        chat_ids=chats or ["4242"],
        wine_cellar_api=api,
        pending_store=pending if pending is not None else {},
    )
    return handler


def _tap(data, chat_id=4242, message_id=7):
    query = AsyncMock()
    query.data = data
    query.message = MagicMock()
    query.message.chat_id = chat_id
    query.message.message_id = message_id
    query.edit_message_text = AsyncMock()
    chat = MagicMock()
    chat.id = chat_id
    query.effective_chat = chat
    update = MagicMock()
    update.callback_query = query
    update.effective_chat.id = chat_id
    return update, query


def _text(text, chat_id=4242):
    status = _status_msg(chat_id=chat_id, message_id=11)
    msg = AsyncMock()
    msg.text = text
    msg.chat_id = chat_id
    msg.message_id = 10
    msg.reply_text = AsyncMock(return_value=status)
    update = MagicMock()
    update.message = msg
    update.effective_chat.id = chat_id
    return update, status


def _labels(markup):
    if markup is None:
        return []
    return [b.text for row in markup.inline_keyboard for b in row]


async def _drain():
    tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def test_apply_correction_identity_replaces_notes_keeps_barcode():
    kind, merged = apply_correction(WRONG, CORRECTED)
    assert kind == "identity"
    assert merged["name"] == "Jar From Dirt"
    assert merged["producer"] == "Stettyn"
    assert merged["grape_variety"] == "Syrah"
    assert merged["description"] == "Dark fruit and cracked pepper."
    assert merged["barcode"] == "6001240000001"
    assert merged.get("critic_score") is None


def test_apply_correction_fields_only_patches_vintage():
    kind, merged = apply_correction(WRONG, {"kind": "fields", "vintage": 2021})
    assert kind == "fields"
    assert merged["vintage"] == 2021
    assert merged["name"] == "Wrong Cuvée"
    assert merged["description"] == "Notes for the wrong bottle."
    assert merged["barcode"] == "6001240000001"


def test_apply_correction_identity_clears_stale_fields():
    current = {
        **WRONG,
        "region": "Stellenbosch",
        "appellation": "WO Coastal",
        "vineyard": "Old block",
        "attributes": ["chenin"],
        "food_pairings": ["fish"],
        "critic_score": 91,
        "vivino_rating": 4.1,
        "market_price": 180,
    }
    parsed = {
        "kind": "identity",
        "name": "Jar From Dirt",
        "producer": "Stettyn",
        "vintage": 2023,
    }
    kind, merged = apply_correction(current, parsed)
    assert kind == "identity"
    assert merged["name"] == "Jar From Dirt"
    assert merged["grape_variety"] == ""
    assert merged["region"] == ""
    assert merged["appellation"] == ""
    assert merged["vineyard"] == ""
    assert merged["description"] == ""
    assert merged["attributes"] == []
    assert merged["food_pairings"] == []
    assert merged["barcode"] == "6001240000001"
    assert merged["critic_score"] is None
    assert merged["vivino_rating"] is None
    assert merged["market_price"] is None
    assert merged["wine_type"] == "WH"


def test_update_payload_identity_sends_blanks_and_null_refs():
    current = wine_as_current({
        **SAVED, "region": "Stellenbosch", "grape_variety": "Chenin Blanc",
        "comment": "Notes for the wrong bottle.", "attributes": ["old"],
        "critic_score": 91, "vivino_rating": 4.1, "market_price": 180,
        "market_price_currency": "ZAR", "reference_confidence": "high",
    })
    parsed = {
        "kind": "identity", "name": "Jar From Dirt", "producer": "Stettyn",
        "vintage": 2023,
    }
    kind, merged = apply_correction(current, parsed)
    payload = update_payload(merged, current, kind)
    assert payload["name"] == "Jar From Dirt"
    assert payload["producer"] == "Stettyn"
    assert payload["grape_variety"] == ""
    assert payload["region"] == ""
    assert payload["description"] == ""
    assert payload["attributes"] == []
    assert payload["critic_score"] is None
    assert payload["vivino_rating"] is None
    assert payload["market_price"] is None
    assert payload["market_price_currency"] is None
    assert payload["reference_confidence"] is None
    assert "barcode" not in payload
    assert "rating" not in payload


def test_update_payload_omits_barcode_and_unchanged_fields():
    current = wine_as_current(SAVED)
    kind, merged = apply_correction(current, {"kind": "fields", "vintage": 2021})
    payload = update_payload(merged, current, kind)
    assert payload == {"vintage": 2021}
    assert "barcode" not in payload
    assert "rating" not in payload


def test_insert_fix_details_lands_after_drank_this():
    from telegram import InlineKeyboardButton

    keyboard = [
        [InlineKeyboardButton(ADD_TO_CELLAR, callback_data="a:grok")],
        [InlineKeyboardButton("🍷 Drank this", callback_data="a:dk")],
        [InlineKeyboardButton("That's the wrong wine", callback_data="a:wr")],
    ]
    out = insert_fix_details(keyboard, barcode="_label_1")
    labels = [row[0].text for row in out]
    assert labels[1] == "🍷 Drank this"
    assert labels[2] == FIX_DETAILS
    assert labels[3] == "That's the wrong wine"


@pytest.mark.asyncio
async def test_unmatched_label_card_has_fix_details():
    api = MagicMock()
    api.household_id = 1
    handler = _handler(api)
    status = _status_msg()
    await handler._handle_triage_label(status, dict(WRONG), photo_data=b"FRONT")
    await _drain()
    labels = _labels(status.edit_text.call_args.kwargs["reply_markup"])
    assert FIX_DETAILS in labels
    assert ADD_TO_CELLAR in labels


@pytest.mark.asyncio
async def test_unknown_barcode_card_has_fix_details():
    api = MagicMock()
    api.household_id = 1
    handler = _handler(api)
    status = _status_msg()
    await handler._show_barcode_label_confirm(status, dict(WRONG), "6001240000001", api)
    await _drain()
    labels = _labels(status.edit_text.call_args.kwargs["reply_markup"])
    assert FIX_DETAILS in labels


@pytest.mark.asyncio
async def test_saved_wine_fix_details_identity_preview_and_save():
    api = MagicMock()
    api.household_id = 1
    api.get_wine_detail.return_value = dict(SAVED)
    api.update_wine.return_value = {"id": 12, "name": "Jar From Dirt 2023"}
    handler = _handler(api)
    handler._correct_callback = lambda *a, **k: dict(CORRECTED)
    handler._kick_enrich = MagicMock()

    tap, query = _tap(_cb("ed", wine_id=12))
    await handler._handle_callback(tap, MagicMock())
    prompt = query.edit_message_text.call_args.args[0]
    assert "Fix details" in prompt
    assert "edit:12" in prompt
    assert session_key(4242) in handler.pending_store
    assert handler.pending_store[session_key(4242)]["wine_id"] == 12

    update, status = _text("Stettyn Jar From Dirt Syrah 2023")
    assert await handler._fix_flow().on_text(update, update.message.text)
    preview = status.edit_text.call_args.args[0]
    assert "Jar From Dirt" in preview
    assert "Save" in _labels(status.edit_text.call_args.kwargs["reply_markup"])
    session = handler._fix_flow().get_session(4242)
    assert session["payload"]["name"] == "Jar From Dirt"
    assert "barcode" not in session["payload"]

    api.get_wine_detail.return_value = {
        **SAVED, "name": "Jar From Dirt 2023", "producer": "Stettyn",
        "vintage": 2023, "grape_variety": "Syrah", "barcode": "6001240000001",
        "rating": 8,
    }
    save, save_q = _tap(_cb("fxs", wine_id=12), message_id=11)
    await handler._handle_callback(save, MagicMock())
    api.update_wine.assert_called_once()
    payload = api.update_wine.call_args.args[1]
    assert payload["name"] == "Jar From Dirt"
    assert payload["producer"] == "Stettyn"
    assert payload["grape_variety"] == "Syrah"
    assert "barcode" not in payload
    assert "rating" not in payload
    handler._kick_enrich.assert_called_once()
    assert handler._kick_enrich.call_args.kwargs.get("force") is True
    assert handler._fix_flow().get_session(4242) is None
    shown = save_q.edit_message_text.call_args.args[0]
    assert "Jar From Dirt" in shown


@pytest.mark.asyncio
async def test_saved_wine_partial_field_fix_keeps_the_rest():
    api = MagicMock()
    api.household_id = 1
    api.get_wine_detail.return_value = dict(SAVED)
    handler = _handler(api)
    handler._correct_callback = lambda *a, **k: {
        "kind": "fields", "vintage": 2021,
    }
    tap, query = _tap(_cb("ed", wine_id=12))
    await handler._handle_callback(tap, MagicMock())
    update, status = _text("vintage is 2021")
    assert await handler._fix_flow().on_text(update, update.message.text)
    session = handler._fix_flow().get_session(4242)
    assert session["payload"] == {"vintage": 2021}
    assert session["preview"]["name"] == "Wrong Cuvée 2019" or "Wrong Cuvée" in str(
        session["preview"]["name"]
    )
    assert session["preview"]["barcode"] == "6001240000001"


@pytest.mark.asyncio
async def test_saved_wine_cancel_restores_the_detail_card():
    api = MagicMock()
    api.household_id = 1
    api.get_wine_detail.return_value = dict(SAVED)
    handler = _handler(api)
    tap, query = _tap(_cb("ed", wine_id=12))
    await handler._handle_callback(tap, MagicMock())
    cancel, cancel_q = _tap(_cb("fxc", wine_id=12))
    await handler._handle_callback(cancel, MagicMock())
    assert handler._fix_flow().get_session(4242) is None
    text = cancel_q.edit_message_text.call_args.args[0]
    assert "Wrong Cuvée" in text
    labels = _labels(cancel_q.edit_message_text.call_args.kwargs.get("reply_markup"))
    assert any("Fix details" in t for t in labels)


@pytest.mark.asyncio
async def test_double_tap_save_only_updates_once():
    api = MagicMock()
    api.household_id = 1
    api.get_wine_detail.return_value = dict(SAVED)
    api.update_wine.return_value = {"id": 12, "name": "Jar From Dirt"}
    handler = _handler(api)
    handler._correct_callback = lambda *a, **k: dict(CORRECTED)
    handler._kick_enrich = MagicMock()
    tap, _query = _tap(_cb("ed", wine_id=12))
    await handler._handle_callback(tap, MagicMock())
    update, _status = _text("Jar From Dirt")
    await handler._fix_flow().on_text(update, update.message.text)

    first, _q1 = _tap(_cb("fxs", wine_id=12), message_id=11)
    second, q2 = _tap(_cb("fxs", wine_id=12), message_id=11)
    await handler._handle_callback(first, MagicMock())
    await handler._handle_callback(second, MagicMock())
    assert api.update_wine.call_count == 1
    assert any(
        "Already done" in str(c)
        for c in q2.answer.call_args_list
    )
    extra, extra_q = _tap(_cb("fxs", wine_id=12), message_id=99)
    await handler._fix_flow().save_preview(extra_q, api)
    assert "Already done" in extra_q.edit_message_text.call_args.args[0]


@pytest.mark.asyncio
async def test_saved_wine_photo_edit_still_works():
    api = MagicMock()
    api.household_id = 1
    api.get_wine_detail.return_value = {
        "id": 12, "name": "Existing", "producer": "Old Prod",
        "vintage": 2018, "barcode": "6001240000001",
    }
    handler = _handler(api)
    handler._photo_callback = lambda *a, **k: {
        "name": "Existing", "producer": "New Prod", "vintage": 2020,
        "wine_type": "RE", "country": "ZA",
    }
    update = MagicMock()
    update.effective_chat.id = 4242
    status = _status_msg()
    update.message.reply_text = AsyncMock(return_value=status)
    handler._fix_flow().set_session(4242, kind="saved", wine_id=12)
    await handler._handle_edit_photo(update, MagicMock(), 12, b"PHOTO")
    assert handler._fix_flow().get_session(4242) is None
    text = status.edit_text.call_args.args[0]
    assert "Would change" in text or "Update details" in text
    assert handler.pending_store["_edit_12"]["photo_data"] == b"PHOTO"


@pytest.mark.asyncio
async def test_open_scan_card_typed_fix_rerenders_and_keeps_photos():
    api = MagicMock()
    api.household_id = 1
    handler = _handler(api)
    handler._correct_callback = lambda *a, **k: dict(CORRECTED)
    handler.pending_store["_label_1"] = {
        "grok_merged": dict(WRONG),
        "photo_data": b"FRONTJPEG",
        "photo_front": b"FRONTJPEG",
        "photo_back": b"BACKJPEG",
        "time": time.time(),
        "household_id": 1,
        "barcode": "_label_1",
    }
    tap, query = _tap(_cb("fx", barcode="_label_1"))
    await handler._handle_callback(tap, MagicMock())
    prompt = query.edit_message_text.call_args.args[0]
    assert "Fix details" in prompt
    assert handler._fix_flow().get_session(4242)["barcode"] == "_label_1"

    update, status = _text("Stettyn Jar From Dirt Syrah 2023")
    assert await handler._fix_flow().on_text(update, update.message.text)
    await _drain()
    pending = handler.pending_store["_label_1"]
    assert pending["grok_merged"]["name"] == "Jar From Dirt"
    assert pending["grok_merged"]["barcode"] == "6001240000001"
    assert pending["photo_front"] == b"FRONTJPEG"
    assert pending["photo_back"] == b"BACKJPEG"
    assert pending["photo_data"] == b"FRONTJPEG"
    labels = _labels(status.edit_text.call_args.kwargs.get("reply_markup"))
    assert ADD_TO_CELLAR in labels
    assert FIX_DETAILS in labels
    assert "Jar From Dirt" in status.edit_text.call_args.args[0]


@pytest.mark.asyncio
async def test_scan_card_cancel_restores_original_reading():
    api = MagicMock()
    api.household_id = 1
    handler = _handler(api)
    handler.pending_store["_label_1"] = {
        "grok_merged": dict(WRONG),
        "time": time.time(),
        "household_id": 1,
        "barcode": "_label_1",
    }
    tap, query = _tap(_cb("fx", barcode="_label_1"))
    await handler._handle_callback(tap, MagicMock())
    cancel, cancel_q = _tap(_cb("fxc", barcode="_label_1"))
    await handler._handle_callback(cancel, MagicMock())
    assert handler._fix_flow().get_session(4242) is None
    text = cancel_q.edit_message_text.call_args.args[0]
    assert "Wrong Cuvée" in text
    assert ADD_TO_CELLAR in _labels(
        cancel_q.edit_message_text.call_args.kwargs.get("reply_markup")
    )


@pytest.mark.asyncio
async def test_stale_ref_lookup_does_not_revert_corrected_scan_card():
    api = MagicMock()
    api.household_id = 1
    gate = threading.Event()

    def slow_lookup(name, *a, **kw):
        gate.wait(timeout=2)
        return {
            "updated": True, "critic_score": 77, "vivino_rating": 3.1,
            "confidence": "high",
        }

    api.lookup_references.side_effect = slow_lookup
    handler = _handler(api)
    handler._correct_callback = lambda *a, **k: dict(CORRECTED)
    status = _status_msg()
    await handler._handle_triage_label(status, dict(WRONG), photo_data=b"FRONT")
    pending_key = next(k for k in handler.pending_store if str(k).startswith("_label_"))
    tap, _query = _tap(_cb("fx", barcode=pending_key))
    await handler._handle_callback(tap, MagicMock())
    update, _st = _text("Jar From Dirt Syrah 2023")
    await handler._fix_flow().on_text(update, update.message.text)
    gate.set()
    await _drain()
    merged = handler.pending_store[pending_key]["grok_merged"]
    assert merged["name"] == "Jar From Dirt"
    assert merged["producer"] == "Stettyn"
    assert handler.pending_store[pending_key].get("photo_front") == b"FRONT"
    assert handler.pending_store[pending_key].get("photo_data") == b"FRONT"


@pytest.mark.asyncio
async def test_unknown_barcode_fix_keeps_scanned_ean_on_add():
    api = MagicMock()
    api.household_id = 1
    api.create_wine.return_value = {"id": 99, "name": "Jar From Dirt"}
    api.list_storages.return_value = [{"name": "Cellar", "drawers": 0}]
    api.add_stock.return_value = {"stock_count": 1, "item_id": 3}
    api.list_all_wines.return_value = []
    handler = _handler(api)
    handler._correct_callback = lambda *a, **k: dict(CORRECTED)
    ean = "6001240000001"
    handler.pending_store[ean] = {
        "grok_merged": dict(WRONG),
        "photo_data": b"FRONTJPEG",
        "photo_front": b"FRONTJPEG",
        "time": time.time(),
        "household_id": 1,
        "barcode": ean,
    }
    tap, _query = _tap(_cb("fx", barcode=ean))
    await handler._handle_callback(tap, MagicMock())
    update, _status = _text("Jar From Dirt")
    await handler._fix_flow().on_text(update, update.message.text)
    grok_tap, grok_q = _tap(_cb("grok", barcode=ean), message_id=11)
    grok_q.message = MagicMock()
    grok_q.message.chat_id = 4242
    grok_q.message.message_id = 11
    await handler._handle_callback(grok_tap, MagicMock())
    created = api.create_wine.call_args.args[0]
    assert created["name"] == "Jar From Dirt"
    assert created["barcode"] == ean


@pytest.mark.asyncio
async def test_add_after_scan_fix_creates_the_corrected_wine():
    api = MagicMock()
    api.household_id = 1
    api.create_wine.return_value = {"id": 99, "name": "Jar From Dirt"}
    api.list_storages.return_value = [{"name": "Cellar", "drawers": 0}]
    api.add_stock.return_value = {"stock_count": 1, "item_id": 3}
    handler = _handler(api)
    handler._correct_callback = lambda *a, **k: dict(CORRECTED)
    handler.pending_store["_label_1"] = {
        "grok_merged": dict(WRONG),
        "photo_data": b"FRONTJPEG",
        "photo_front": b"FRONTJPEG",
        "time": time.time(),
        "household_id": 1,
        "barcode": "_label_1",
    }
    tap, _query = _tap(_cb("fx", barcode="_label_1"))
    await handler._handle_callback(tap, MagicMock())
    update, status = _text("Jar From Dirt")
    await handler._fix_flow().on_text(update, update.message.text)
    grok_tap, grok_q = _tap(_cb("grok", barcode="_label_1"))
    grok_q.message = MagicMock()
    grok_q.message.chat_id = 4242
    grok_q.message.message_id = 11
    await handler._handle_callback(grok_tap, MagicMock())
    created = api.create_wine.call_args.args[0]
    assert created["name"] == "Jar From Dirt"
    assert created["producer"] == "Stettyn"
    assert "barcode" not in created or created.get("barcode") in ("", None)


@pytest.mark.asyncio
async def test_cross_chat_session_does_not_hijack():
    api = MagicMock()
    api.household_id = 1
    api.get_wine_detail.return_value = dict(SAVED)
    store = {}
    handler = _handler(api, pending=store, chats=["4242", "9999"])
    handler._chat_id_to_api = {"4242": api, "9999": api}
    handler._correct_callback = lambda *a, **k: dict(CORRECTED)
    tap, _query = _tap(_cb("ed", wine_id=12), chat_id=4242)
    await handler._handle_callback(tap, MagicMock())
    assert handler._fix_flow().get_session(4242)
    other, _status = _text("Jar From Dirt", chat_id=9999)
    handled = await handler._fix_flow().on_text(other, other.message.text)
    assert handled is False
    assert handler._fix_flow().get_session(4242)["wine_id"] == 12
    assert handler._fix_flow().get_session(9999) is None
    api.update_wine.assert_not_called()


@pytest.mark.asyncio
async def test_pending_edit_survives_in_memory_clear():
    api = MagicMock()
    api.household_id = 1
    store = CardStore()
    first = _handler(api, pending=store)
    first._fix_flow().set_session(4242, kind="saved", wine_id=12)
    first._fixes = None
    store_keys = list(store)
    assert session_key(4242) in store_keys
    second = _handler(api, pending=store)
    session = second._fix_flow().get_session(4242)
    assert session is not None
    assert session["wine_id"] == 12
    assert session["kind"] == "saved"


@pytest.mark.asyncio
async def test_afrikaans_correction_is_parsed():
    api = MagicMock()
    api.household_id = 1
    api.get_wine_detail.return_value = dict(SAVED)
    handler = _handler(api)
    seen = {}

    def parse(hint, current, *a, **k):
        seen["hint"] = hint
        return {"kind": "fields", "vintage": 2021}

    handler._correct_callback = parse
    tap, _query = _tap(_cb("ed", wine_id=12))
    await handler._handle_callback(tap, MagicMock())
    update, status = _text("die oesjaar is 2021")
    assert await handler._fix_flow().on_text(update, update.message.text)
    assert seen["hint"] == "die oesjaar is 2021"
    assert handler._fix_flow().get_session(4242)["payload"] == {"vintage": 2021}
    assert "2021" in status.edit_text.call_args.args[0]


@pytest.mark.asyncio
async def test_add_photo_info_still_starts_edit_flow():
    api = MagicMock()
    api.household_id = 1
    api.update_wine.return_value = {"name": "L'Originelle"}
    handler = _handler(api)
    tap, query = _tap(_cb("ai", wine_id=200))
    await handler._handle_callback(tap, MagicMock())
    text = query.edit_message_text.call_args.args[0]
    assert "Edit:" in text
    assert "_edit_200" in handler.pending_store


@pytest.mark.asyncio
async def test_enrich_does_not_overwrite_open_fix_prompt():
    api = MagicMock()
    api.household_id = 1
    gate = threading.Event()

    def slow_lookup(name, *a, **kw):
        gate.wait(timeout=2)
        return {
            "updated": True, "critic_score": 77, "vivino_rating": 3.1,
            "confidence": "high",
        }

    api.lookup_references.side_effect = slow_lookup
    handler = _handler(api)
    status = _status_msg()
    await handler._handle_triage_label(status, dict(WRONG), photo_data=b"FRONT")
    pending_key = next(k for k in handler.pending_store if str(k).startswith("_label_"))
    tap, query = _tap(_cb("fx", barcode=pending_key))
    await handler._handle_callback(tap, MagicMock())
    prompt = query.edit_message_text.call_args.args[0]
    assert "Fix details" in prompt
    assert "Cancel" in _labels(query.edit_message_text.call_args.kwargs.get("reply_markup"))
    assert handler.pending_store[pending_key].get("fix_prompt_open") is True
    n_status = status.edit_text.call_count
    gate.set()
    await _drain()
    assert status.edit_text.call_count == n_status
    last_prompt = query.edit_message_text.call_args.args[0]
    assert "Fix details" in last_prompt
    assert "Cancel" in _labels(query.edit_message_text.call_args.kwargs.get("reply_markup"))
    assert ADD_TO_CELLAR not in last_prompt
    merged = handler.pending_store[pending_key]["grok_merged"]
    assert merged["name"] == "Wrong Cuvée"
    assert merged.get("critic_score") != 77
    deferred = handler.pending_store[pending_key].get("deferred_refs") or {}
    assert deferred.get("critic_score") == 77
    assert deferred.get("vivino_rating") == 3.1


def test_merge_deferred_refs_ignores_other_generation():
    pending = {
        "fix_generation": 1,
        "grok_merged": dict(WRONG),
        "deferred_refs": {"generation": 0, "critic_score": 77},
    }
    out = merge_deferred_refs(pending)
    assert out["grok_merged"].get("critic_score") != 77
    assert out.get("deferred_refs") is None


@pytest.mark.asyncio
async def test_identity_swap_clears_refs_and_forces_refresh():
    api = MagicMock()
    api.household_id = 1
    wine = {
        **SAVED, "critic_score": 91, "vivino_rating": 4.1,
        "market_price": 180, "market_price_currency": "ZAR",
        "reference_confidence": "high",
    }
    api.get_wine_detail.return_value = dict(wine)
    api.update_wine.return_value = {"id": 12, "name": "Jar From Dirt"}
    handler = _handler(api)
    handler._correct_callback = lambda *a, **k: dict(CORRECTED)
    handler._kick_enrich = MagicMock()
    tap, _query = _tap(_cb("ed", wine_id=12))
    await handler._handle_callback(tap, MagicMock())
    update, _status = _text("Jar From Dirt Syrah 2023")
    await handler._fix_flow().on_text(update, update.message.text)
    save, _save_q = _tap(_cb("fxs", wine_id=12), message_id=11)
    await handler._handle_callback(save, MagicMock())
    payload = api.update_wine.call_args.args[1]
    assert payload["critic_score"] is None
    assert payload["vivino_rating"] is None
    assert payload["market_price"] is None
    assert payload["market_price_currency"] is None
    assert payload["reference_confidence"] is None
    assert "barcode" not in payload
    handler._kick_enrich.assert_called_once()
    assert handler._kick_enrich.call_args.kwargs.get("force") is True


@pytest.mark.asyncio
async def test_stale_save_button_does_not_apply_to_newer_session():
    api = MagicMock()
    api.household_id = 1
    api.get_wine_detail.return_value = dict(SAVED)
    handler = _handler(api)
    handler._fix_flow().set_session(
        4242, kind="saved", wine_id=15,
        payload={"vintage": 2011}, preview={"name": "Other"},
        preview_kind="fields",
    )
    stale, stale_q = _tap(_cb("fxs", wine_id=12))
    await handler._handle_callback(stale, MagicMock())
    api.update_wine.assert_not_called()
    session = handler._fix_flow().get_session(4242)
    assert session is not None
    assert session["wine_id"] == 15


@pytest.mark.asyncio
async def test_fix_text_beats_typed_stock():
    api = MagicMock()
    api.household_id = 1
    api.get_wine_detail.return_value = dict(SAVED)
    api.wines_in_stock.return_value = [dict(SAVED, name="Barolo Cannubi 2018")]
    handler = _handler(api)
    handler.min_reply_ms = lambda: 0
    handler._correct_callback = lambda *a, **k: {"kind": "fields", "vintage": 2021}
    tap, _query = _tap(_cb("ed", wine_id=12))
    await handler._handle_callback(tap, MagicMock())
    update, status = _text("I drank one of my barolos")
    context = MagicMock()
    context.bot = AsyncMock()
    await handler._unknown_text(update, context)
    api.remove_stock.assert_not_called()
    session = handler._fix_flow().get_session(4242)
    assert session is not None
    assert session.get("payload") == {"vintage": 2021}


@pytest.mark.asyncio
async def test_reuse_key_skips_refs_unless_forced():
    api = MagicMock()
    api.household_id = 1
    handler = _handler(api)
    handler._kick_label_refs = MagicMock()
    status = _status_msg()
    grok = dict(WRONG)
    handler.pending_store["_label_1"] = {
        "grok_merged": grok, "time": time.time(),
        "household_id": 1, "barcode": "_label_1",
    }
    await handler._handle_triage_label(
        status, grok, reuse_key="_label_1", api=api, kick_refs=True,
    )
    handler._kick_label_refs.assert_not_called()
    await handler._handle_triage_label(
        status, grok, reuse_key="_label_1", api=api, kick_refs=True, force_refs=True,
    )
    handler._kick_label_refs.assert_called()


@pytest.mark.asyncio
async def test_cancel_after_deferred_lookup_shows_ratings():
    api = MagicMock()
    api.household_id = 1
    gate = threading.Event()

    def slow_lookup(name, *a, **kw):
        gate.wait(timeout=2)
        return {
            "updated": True, "critic_score": 77, "vivino_rating": 3.1,
            "confidence": "high",
        }

    api.lookup_references.side_effect = slow_lookup
    handler = _handler(api)
    status = _status_msg()
    await handler._handle_triage_label(status, dict(WRONG), photo_data=b"FRONT")
    pending_key = next(k for k in handler.pending_store if str(k).startswith("_label_"))
    tap, query = _tap(_cb("fx", barcode=pending_key))
    await handler._handle_callback(tap, MagicMock())
    assert "Fix details" in query.edit_message_text.call_args.args[0]
    gate.set()
    await _drain()
    assert handler.pending_store[pending_key].get("fix_prompt_open") is True
    assert (handler.pending_store[pending_key].get("deferred_refs") or {}).get(
        "critic_score",
    ) == 77

    cancel, cancel_q = _tap(_cb("fxc", barcode=pending_key))
    await handler._handle_callback(cancel, MagicMock())
    text = cancel_q.edit_message_text.call_args.args[0]
    assert "Wrong Cuvée" in text
    assert "77" in text
    assert "3.1" in text
    assert ADD_TO_CELLAR in _labels(
        cancel_q.edit_message_text.call_args.kwargs.get("reply_markup")
    )
    pending = handler.pending_store[pending_key]
    assert pending.get("fix_prompt_open") is False
    assert pending.get("deferred_refs") in (None, {})
    assert pending["grok_merged"].get("critic_score") == 77


@pytest.mark.asyncio
async def test_correction_drops_deferred_refs():
    api = MagicMock()
    api.household_id = 1
    handler = _handler(api)
    handler._correct_callback = lambda *a, **k: dict(CORRECTED)
    handler.pending_store["_label_1"] = {
        "grok_merged": dict(WRONG),
        "deferred_refs": {"generation": 0, "critic_score": 77, "vivino_rating": 3.1},
        "fix_prompt_open": True,
        "time": time.time(),
        "household_id": 1,
        "barcode": "_label_1",
    }
    tap, _query = _tap(_cb("fx", barcode="_label_1"))
    await handler._handle_callback(tap, MagicMock())
    update, _status = _text("Jar From Dirt")
    await handler._fix_flow().on_text(update, update.message.text)
    await _drain()
    pending = handler.pending_store["_label_1"]
    assert pending.get("deferred_refs") in (None, {})
    assert pending.get("fix_prompt_open") is False
    assert pending["grok_merged"]["name"] == "Jar From Dirt"
    assert pending["grok_merged"].get("critic_score") != 77


def test_expired_fix_session_clears_prompt_flag():
    api = MagicMock()
    api.household_id = 1
    handler = _handler(api)
    handler.pending_store["_label_1"] = {
        "grok_merged": dict(WRONG),
        "fix_prompt_open": True,
        "deferred_refs": {"generation": 0, "critic_score": 77, "vivino_rating": 3.1},
        "time": time.time(),
        "household_id": 1,
        "barcode": "_label_1",
    }
    handler._fix_flow().set_session(
        4242, kind="scan", barcode="_label_1", household_id=1,
    )
    handler.pending_store[session_key(4242)]["time"] = time.time() - FIX_TTL_SECONDS - 1
    assert handler._fix_flow().get_session(4242) is None
    pending = handler.pending_store["_label_1"]
    assert pending.get("fix_prompt_open") is False
    assert pending["grok_merged"].get("critic_score") == 77
    assert pending.get("deferred_refs") in (None, {})


@pytest.mark.asyncio
async def test_cancel_after_expiry_clears_prompt_flag():
    api = MagicMock()
    api.household_id = 1
    handler = _handler(api)
    handler.pending_store["_label_1"] = {
        "grok_merged": dict(WRONG),
        "fix_prompt_open": True,
        "time": time.time(),
        "household_id": 1,
        "barcode": "_label_1",
    }
    cancel, cancel_q = _tap(_cb("fxc", barcode="_label_1"))
    await handler._handle_callback(cancel, MagicMock())
    assert "timed out" in cancel_q.edit_message_text.call_args.args[0].lower() or (
        "uitgeloop" in cancel_q.edit_message_text.call_args.args[0].lower()
    )
    assert handler.pending_store["_label_1"].get("fix_prompt_open") is False
