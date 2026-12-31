"""Label-card match question and buttons: whose wine a tap uses."""

import asyncio
import threading
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from integrations.card_store import CardStore
from integrations.telegram_bot import (
    ADD_BOTTLE_PREFIX,
    ADD_TO_CELLAR,
    BUTTON_TEXT_LIMIT,
    DRANK_NEW_WINE,
    MATCH_QUESTION,
    MATCH_QUESTION_UNREADABLE,
    NEW_WINE_FROM_ANALYSIS,
    PRODUCER_HINT,
    TelegramBotHandler,
    _add_bottle_button,
    _cb,
    _drank_matched_button,
    _fit_labelled_wine,
    _identity_is_richer,
    _its_existing_button,
    _lookup_identity,
    _lookup_kwargs,
    _match_question_suffix,
    _scan_edit_key,
    _telegram_len,
    _truncate_button,
    _unique_labelled_wines,
    _wine_choice_label,
)
from tests.test_card_store import FakeRedis


LABEL = {
    "type": "label",
    "name": "Night Orchard Chenin",
    "producer": "Stone Creek",
    "vintage": 2020,
    "wine_type": "WH",
    "country": "ZA",
    "region": "Swartland",
    "grape_variety": "Chenin Blanc",
}

EXISTING = {
    "id": 68, "name": "Night Orchard Chenin", "producer": "Stone Creek",
    "vintage": 2020, "stock_count": 2, "barcode": "6001246543210",
    "items": [{"storage": "Fridge", "item_id": 4}],
}

NEIGHBOUR = {
    "id": 70, "name": "Night Orchard", "producer": "Stone Creek Cellar",
    "vintage": 2020, "stock_count": 1, "barcode": "",
    "items": [{"storage": "Cellar", "item_id": 8}],
}


def _status():
    msg = AsyncMock()
    msg.chat_id = 4242
    msg.message_id = 7
    return msg


def _handler(api, card_store=None):
    if isinstance(getattr(api.list_all_wines, "return_value", None), MagicMock):
        api.list_all_wines.return_value = []
    if isinstance(getattr(api, "web_url", None), MagicMock) or not getattr(
        api, "web_url", None,
    ):
        api.web_url = "https://cellar.test"
    api.household_id = 1
    return TelegramBotHandler(
        bot_token="t", chat_ids=["4242"], wine_cellar_api=api, pending_store={},
        card_store=card_store,
    )


def _redis_handler(api):
    return _handler(api, card_store=CardStore(redis_client=FakeRedis()))


def _two_storages():
    return [
        {"id": 2, "name": "Big Fridge", "bottles": 3, "drawers": 0},
        {"id": 3, "name": "Kitchen", "bottles": 0, "drawers": 0},
    ]


def _last_markup_buttons(status):
    for call in reversed(status.edit_text.call_args_list):
        markup = (call.kwargs or {}).get("reply_markup")
        if markup is None:
            continue
        keyboard = getattr(markup, "inline_keyboard", None)
        if keyboard is None:
            continue
        return [b for row in keyboard for b in row]
    return []


async def _drain():
    tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def _buttons(status):
    markup = status.edit_text.call_args.kwargs.get("reply_markup")
    if markup is None:
        return []
    return [b for row in markup.inline_keyboard for b in row]


def test_match_button_strings_fit_and_name_the_wine():
    wine = {
        "name": "A Very Long Estate Cuvée Name That Would Overflow",
        "producer": "Stone Creek Wines",
        "vintage": 2021,
    }
    its = _its_existing_button(wine)
    update = _its_existing_button(wine, update=True)
    drank = _drank_matched_button(wine)
    add = _add_bottle_button(wine)
    assert its.startswith("It's ")
    assert update.startswith("✏️ It's ")
    assert "(update details)" in update
    assert drank.startswith("🍷 Drank it (")
    assert drank.endswith(")")
    assert add.startswith(ADD_BOTTLE_PREFIX)
    assert DRANK_NEW_WINE == "🍷 Drank it (new wine)"
    assert NEW_WINE_FROM_ANALYSIS == "🆕 No, save as new wine"
    assert _telegram_len(its) <= BUTTON_TEXT_LIMIT
    assert _telegram_len(update) <= BUTTON_TEXT_LIMIT
    assert _telegram_len(drank) <= BUTTON_TEXT_LIMIT
    assert _telegram_len(add) <= BUTTON_TEXT_LIMIT
    assert "202" not in update or "2021" in update
    assert "202" not in drank or "2021" in drank
    assert len(_truncate_button("It's ", _wine_choice_label(wine, 80))) <= BUTTON_TEXT_LIMIT


def test_button_drops_producer_then_vintage_not_mid_token():
    wine = {
        "name": "Night Orchard Chenin Blanc Old Vines Reserve",
        "producer": "Stone Creek Cellars of the Ridge",
        "vintage": 2021,
    }
    update = _its_existing_button(wine, update=True)
    drank = _drank_matched_button(wine)
    add = _add_bottle_button(wine)
    for text in (update, drank, add):
        assert _telegram_len(text) <= BUTTON_TEXT_LIMIT
        assert "202" not in text or "2021" in text


def test_lookup_identity_keeps_producer_grape_region_country():
    ident = _lookup_identity({
        "name": "Hillside Ridge",
        "producer": "Stone Creek",
        "vintage": 2021,
        "grape_variety": "Shiraz",
        "region": "Swartland",
        "country": "ZA",
        "wine_type": "RE",
    })
    kwargs = _lookup_kwargs(ident)
    assert ident["producer"] == "Stone Creek"
    assert ident["grape_variety"] == "Shiraz"
    assert kwargs["grape"] == "Shiraz"
    assert kwargs["region"] == "Swartland"
    assert kwargs["country"] == "ZA"
    assert kwargs["wine_type"] == "RE"
    assert _identity_is_richer(
        {**ident, "producer": "Stone Creek"},
        {**ident, "producer": ""},
    )
    assert not _identity_is_richer(ident, ident)


@pytest.mark.asyncio
async def test_single_match_buttons_name_the_cellar_wine():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    text = status.edit_text.call_args.args[0]
    assert MATCH_QUESTION in text
    assert "This looks like" in text
    buttons = _buttons(status)
    labels = [b.text for b in buttons]
    assert any(t.startswith("✏️ It's ") and "(update details)" in t for t in labels)
    add = next(b for b in buttons if b.text.startswith(ADD_BOTTLE_PREFIX))
    assert "w:68" in add.callback_data
    assert "a:in," in add.callback_data
    drank = next(b for b in buttons if b.text.startswith("🍷 Drank it ("))
    assert "new wine" not in drank.text
    assert "Night Orchard" in drank.text
    assert "w:68" in drank.callback_data
    assert "a:dx," in drank.callback_data
    assert NEW_WINE_FROM_ANALYSIS in labels
    assert "That's the wrong wine" in labels
    assert any(t == "❌ Cancel" for t in labels)
    save = next(b for b in buttons if b.text == NEW_WINE_FROM_ANALYSIS)
    assert "a:grok," in save.callback_data
    assert "b:_label_" in save.callback_data


@pytest.mark.asyncio
async def test_several_matches_drank_new_uses_the_analysed_wine():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING, NEIGHBOUR]
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    text = status.edit_text.call_args.args[0]
    assert MATCH_QUESTION in text
    buttons = _buttons(status)
    labels = [b.text for b in buttons]
    assert any(t.startswith("It's ") or t.startswith("✏️ It's ") for t in labels)
    if any("(update details)" in t for t in labels):
        assert any(t.startswith(ADD_BOTTLE_PREFIX) for t in labels)
    drank = next(b for b in buttons if "Drank it" in b.text)
    assert drank.text == DRANK_NEW_WINE
    assert "a:dk," in drank.callback_data
    assert "b:_label_" in drank.callback_data
    assert "w:" not in drank.callback_data
    assert NEW_WINE_FROM_ANALYSIS in labels
    cancel = next(b for b in buttons if b.text == "❌ Cancel")
    assert "b:_label_" in cancel.callback_data
    assert "a:x," in cancel.callback_data


def test_unreadable_name_match_question_tells_them_to_tap():
    suffix = _match_question_suffix({"name": "Reserva"}, [EXISTING], EXISTING)
    assert MATCH_QUESTION_UNREADABLE in suffix
    assert "Tap it if so" in suffix


@pytest.mark.asyncio
async def test_place_name_lookup_passes_producer_grape_vintage_region():
    api = MagicMock()
    api.list_all_wines.return_value = []
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    status = _status()
    data = {
        "type": "label",
        "name": "Hillside Ridge",
        "producer": "Stone Creek",
        "vintage": 2021,
        "grape_variety": "Shiraz",
        "region": "Swartland",
        "country": "ZA",
        "wine_type": "RE",
    }
    await handler._handle_triage_label(status, data, photo_data=b"FRONT")
    await _drain()
    api.lookup_references.assert_called()
    args, kwargs = api.lookup_references.call_args
    assert args[0] == "Hillside Ridge"
    assert args[1] == "Stone Creek"
    assert args[2] == 2021
    assert kwargs["grape"] == "Shiraz"
    assert kwargs["region"] == "Swartland"
    assert kwargs["country"] == "ZA"
    assert kwargs["wine_type"] == "RE"


@pytest.mark.asyncio
async def test_drank_matched_second_tap_does_not_remove_again():
    api = MagicMock()
    api.household_id = 1
    api.get_wine_detail.return_value = dict(EXISTING)
    api.remove_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 1, "item_id": 4,
    }
    handler = _handler(api)
    handler._label_cards["4242:7"] = {"suffix": "", "pending_key": "_label_1"}
    query = AsyncMock()
    query.data = _cb("dx", wine_id=68)
    query.message = MagicMock()
    query.message.chat_id = 4242
    query.message.message_id = 7
    query.message.chat.id = 4242
    update = MagicMock()
    update.callback_query = query
    update.effective_chat.id = 4242
    await handler._handle_callback(update, MagicMock())
    api.remove_stock.assert_called_once()
    await handler._handle_callback(update, MagicMock())
    api.remove_stock.assert_called_once()


def _callback(handler, data, message_id=7):
    query = AsyncMock()
    query.data = data
    query.message = MagicMock()
    query.message.chat_id = 4242
    query.message.message_id = message_id
    query.message.chat.id = 4242
    update = MagicMock()
    update.callback_query = query
    update.effective_chat.id = 4242
    return update, query


@pytest.mark.asyncio
async def test_updatable_match_offers_add_a_bottle():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    buttons = _buttons(status)
    add = next(b for b in buttons if b.text.startswith(ADD_BOTTLE_PREFIX))
    update = next(b for b in buttons if "(update details)" in b.text)
    assert "Night Orchard" in add.text
    assert "a:in," in add.callback_data
    assert "a:edc," in update.callback_data
    assert add.callback_data != update.callback_data


@pytest.mark.asyncio
async def test_update_tap_marks_card_committed_and_second_tap_says_already():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    api.lookup_references.return_value = {"updated": False}
    api.get_wine_detail.return_value = dict(EXISTING)
    api.update_wine.return_value = dict(EXISTING)
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    pending_key = next(
        k for k in handler.pending_store if str(k).startswith("_label_")
    )
    edit_key = _scan_edit_key(pending_key, 68)
    assert edit_key in handler.pending_store
    assert "_edit_68" not in handler.pending_store
    handler._label_cards["4242:7"] = {
        **dict(handler._label_cards.get("4242:7") or {}),
        "pending_key": pending_key,
    }
    update = next(b for b in _buttons(status) if "(update details)" in b.text)
    tap, query = _callback(handler, update.callback_data)
    await handler._handle_callback(tap, MagicMock())
    card = handler._label_cards["4242:7"]
    assert card.get("committed") is True
    assert card.get("wine_id") == 68
    assert handler.pending_store[pending_key].get("committed") is True
    assert handler.pending_store[pending_key].get("wine_id") == 68
    assert edit_key not in handler.pending_store
    tap2, query2 = _callback(handler, update.callback_data)
    await handler._handle_callback(tap2, MagicMock())
    text = query2.edit_message_text.call_args.args[0]
    assert "Already updated" in text
    api.apply_references = MagicMock()
    n_before = len(status.edit_text.call_args_list)
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None, result=_real_lookup(critic_score=90, vivino_rating=4.0),
    )
    await _drain()
    later_labels = []
    later_texts = []
    for call in status.edit_text.call_args_list[n_before:]:
        if call.args:
            later_texts.append(call.args[0])
        markup = (call.kwargs or {}).get("reply_markup")
        if markup is None:
            continue
        later_labels.extend(
            b.text for row in markup.inline_keyboard for b in row
        )
    assert not any("save as new wine" in t for t in later_labels)
    assert not any("(update details)" in t for t in later_labels)
    assert any("Updated" in t for t in later_texts)
    assert any("90" in t or "4.0" in t or "References" in t for t in later_texts)
    assert not any(MATCH_QUESTION in t for t in later_texts)
    api.apply_references.assert_called()
    assert api.apply_references.call_args.args[0] == 68


@pytest.mark.asyncio
async def test_cancel_clears_the_pending_scan():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    cancel = next(b for b in _buttons(status) if b.text == "❌ Cancel")
    assert "b:_label_" in cancel.callback_data
    pending_before = [
        k for k in handler.pending_store if str(k).startswith("_label_")
    ]
    assert pending_before
    tap, query = _callback(handler, cancel.callback_data)
    await handler._handle_callback(tap, MagicMock())
    assert "Cancelled" in query.edit_message_text.call_args.args[0]
    assert pending_before[0] not in handler.pending_store
    assert handler._label_cards["4242:7"].get("cancelled") is True
    assert "_edit_68" not in handler.pending_store


def test_truncated_labels_keep_producer_when_they_would_collide():
    long_name = "Night Orchard Chenin Blanc Old Vines Reserve"
    a = {
        "name": long_name,
        "producer": "Stone Creek Cellars of the Ridge",
        "vintage": 2021,
    }
    b = {
        "name": long_name,
        "producer": "Old Quarry Farms of the Vale",
        "vintage": 2021,
    }
    assert _fit_labelled_wine(ADD_BOTTLE_PREFIX, a) == _fit_labelled_wine(
        ADD_BOTTLE_PREFIX, b,
    )
    texts = _unique_labelled_wines(ADD_BOTTLE_PREFIX, [a, b])
    assert texts[0] != texts[1]
    assert "Ridge" in texts[0]
    assert "Vale" in texts[1]
    for text in texts:
        assert _telegram_len(text) <= BUTTON_TEXT_LIMIT


@pytest.mark.asyncio
async def test_cancel_stops_richer_redo_and_does_not_restore_the_card():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    gate = threading.Event()
    calls = []

    def lookup(*args, **kwargs):
        calls.append(1)
        gate.wait(timeout=2)
        return {"updated": False}

    api.lookup_references.side_effect = lookup
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await asyncio.sleep(0.05)
    cancel = next(b for b in _buttons(status) if b.text == "❌ Cancel")
    tap, query = _callback(handler, cancel.callback_data)
    await handler._handle_callback(tap, MagicMock())
    assert handler._label_cards["4242:7"].get("cancelled") is True
    assert "_edit_68" not in handler.pending_store
    n_lookups = len(calls)
    n_before = len(status.edit_text.call_args_list)
    thin = {
        "name": LABEL["name"], "producer": LABEL["producer"],
        "vintage": LABEL["vintage"],
    }
    pending_key = handler._label_cards["4242:7"].get("pending_key") or "_label_1"
    done = asyncio.get_event_loop().create_future()
    done.set_result({"updated": False})
    await handler._attach_or_apply_lookup(
        status, dict(LABEL), api, "", None, pending_key,
        done, thin, {"t0": 0.0},
    )
    assert len(calls) == n_lookups
    gate.set()
    await _drain()
    later_labels = []
    for call in status.edit_text.call_args_list[n_before:]:
        markup = (call.kwargs or {}).get("reply_markup")
        if markup is None:
            continue
        later_labels.extend(
            b.text for row in markup.inline_keyboard for b in row
        )
    assert not any("save as new wine" in t for t in later_labels)
    assert not any("(update details)" in t for t in later_labels)
    assert not any(str(k).startswith("_label_") for k in handler.pending_store)
    assert "_edit_68" not in handler.pending_store
    api.apply_references.assert_not_called()


def _later_button_texts(status, n_before):
    labels = []
    texts = []
    for call in status.edit_text.call_args_list[n_before:]:
        if call.args:
            texts.append(call.args[0])
        markup = (call.kwargs or {}).get("reply_markup")
        if markup is None:
            continue
        labels.extend(b.text for row in markup.inline_keyboard for b in row)
    return texts, labels


@pytest.mark.asyncio
async def test_late_refs_keep_the_storage_picker():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    api.lookup_references.return_value = {"updated": False}
    api.list_storages.return_value = [
        {"id": 2, "name": "Big Fridge", "bottles": 3, "drawers": 0},
        {"id": 3, "name": "Kitchen", "bottles": 0, "drawers": 0},
    ]
    api.add_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 3, "item_id": 9,
    }
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    add = next(b for b in _buttons(status) if b.text.startswith(ADD_BOTTLE_PREFIX))
    tap, query = _callback(handler, add.callback_data)
    await handler._handle_callback(tap, MagicMock())
    shown = query.edit_message_text.call_args.args[0]
    assert "Where are you storing this" in shown
    assert MATCH_QUESTION not in shown
    assert handler._label_cards["4242:7"].get("prompt_kind") == "storage"
    assert handler._label_cards["4242:7"].get("wine_id") == 68
    n_before = len(status.edit_text.call_args_list)
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None,
        result=_real_lookup(critic_score=90, vivino_rating=4.0),
    )
    await _drain()
    texts, labels = _later_button_texts(status, n_before)
    assert any("Where are you storing this" in t for t in texts)
    assert any("90" in t or "References" in t for t in texts)
    assert any("Fridge" in t or "Kitchen" in t for t in labels)
    assert not any("save as new wine" in t for t in labels)
    assert not any("(update details)" in t for t in labels)
    assert not any(MATCH_QUESTION in t for t in texts)
    api.apply_references.assert_called_once()
    assert api.apply_references.call_args.args[0] == 68
    payload = api.apply_references.call_args.args[1]
    assert payload.get("details")["critic_score"]["value"] == 90
    fridge = next(b for b in _last_markup_buttons(status) if "Fridge" in b.text)
    tap2, query2 = _callback(handler, fridge.callback_data)
    await handler._handle_callback(tap2, MagicMock())
    api.add_stock.assert_called()
    api.apply_references.assert_called_once()


@pytest.mark.asyncio
async def test_late_refs_keep_the_overwrite_prompt():
    cellar = {**EXISTING, "name": "Night Orchard"}
    api = MagicMock()
    api.list_all_wines.return_value = [cellar]
    api.lookup_references.return_value = {"updated": False}
    api.get_wine_detail.return_value = dict(cellar)
    api.update_wine.return_value = dict(cellar)
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    update = next(b for b in _buttons(status) if "(update details)" in b.text)
    tap, query = _callback(handler, update.callback_data)
    await handler._handle_callback(tap, MagicMock())
    shown = query.edit_message_text.call_args.args[0]
    assert "This would change filled fields" in shown
    assert handler._label_cards["4242:7"].get("prompt_kind") == "overwrite"
    n_before = len(status.edit_text.call_args_list)
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None,
        result=_real_lookup(critic_score=91, vivino_rating=4.1),
    )
    await _drain()
    texts, labels = _later_button_texts(status, n_before)
    assert any("This would change filled fields" in t for t in texts)
    assert any("Yes, apply those changes" in t for t in labels)
    assert any("Only fill blanks" in t for t in labels)
    assert not any("save as new wine" in t for t in labels)
    assert not any(MATCH_QUESTION in t for t in texts)
    api.apply_references.assert_not_called()
    yes = next(b for b in _last_markup_buttons(status) if "Yes, apply" in b.text)
    tap2, query2 = _callback(handler, yes.callback_data)
    await handler._handle_callback(tap2, MagicMock())
    api.update_wine.assert_called()
    api.apply_references.assert_called()
    assert api.apply_references.call_args.args[0] == 68


@pytest.mark.asyncio
async def test_late_refs_keep_the_wrong_wine_prompt():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    wrong = next(b for b in _buttons(status) if b.text == "That's the wrong wine")
    tap, query = _callback(handler, wrong.callback_data)
    await handler._handle_callback(tap, MagicMock())
    shown = query.edit_message_text.call_args.args[0]
    assert "Type the producer" in shown
    assert handler._label_cards["4242:7"].get("prompt_kind") == "wrong_wine"
    n_before = len(status.edit_text.call_args_list)
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None,
        result={
            "updated": True, "critic_score": 90, "vivino_rating": 4.0,
        },
    )
    await _drain()
    texts, labels = _later_button_texts(status, n_before)
    assert not any("save as new wine" in t for t in labels)
    assert not any("(update details)" in t for t in labels)
    assert "Type the producer" in query.edit_message_text.call_args.args[0]
    assert not any("Already in your cellar" in t for t in texts)


@pytest.mark.asyncio
async def test_expired_update_without_commit_asks_for_another_photo():
    api = MagicMock()
    handler = _handler(api)
    tap, query = _callback(handler, _cb("edc", wine_id=68))
    await handler._handle_callback(tap, MagicMock())
    text = query.edit_message_text.call_args.args[0]
    assert "expired" in text.lower()
    assert "photo" in text.lower()
    assert "Already updated" not in text


@pytest.mark.asyncio
async def test_redis_existing_wine_storage_picker_keeps_markup_and_applies_refs():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    api.lookup_references.return_value = {"updated": False}
    api.list_storages.return_value = _two_storages()
    api.add_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 3, "item_id": 9,
    }
    handler = _redis_handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    add = next(b for b in _buttons(status) if b.text.startswith(ADD_BOTTLE_PREFIX))
    tap, query = _callback(handler, add.callback_data)
    await handler._handle_callback(tap, MagicMock())
    shown = query.edit_message_text.call_args.args[0]
    assert "Where are you storing this" in shown
    assert MATCH_QUESTION not in shown
    stored = handler._label_cards["4242:7"].get("prompt_markup")
    assert isinstance(stored, dict)
    assert stored.get("inline_keyboard")
    n_before = len(status.edit_text.call_args_list)
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None,
        result=_real_lookup(critic_score=90, vivino_rating=4.0),
    )
    await _drain()
    texts, labels = _later_button_texts(status, n_before)
    assert any("Where are you storing this" in t for t in texts)
    assert any("90" in t or "References" in t for t in texts)
    assert any("Fridge" in t or "Kitchen" in t for t in labels)
    assert not any(MATCH_QUESTION in t for t in texts)
    api.apply_references.assert_called_once()
    assert api.apply_references.call_args.args[0] == 68
    fridge = next(b for b in _last_markup_buttons(status) if "Fridge" in b.text)
    tap2, query2 = _callback(handler, fridge.callback_data)
    await handler._handle_callback(tap2, MagicMock())
    api.add_stock.assert_called()
    api.apply_references.assert_called_once()


@pytest.mark.asyncio
async def test_redis_new_wine_storage_picker_keeps_markup_and_applies_refs():
    api = MagicMock()
    api.list_all_wines.return_value = []
    api.lookup_references.return_value = {"updated": False}
    api.list_storages.return_value = _two_storages()
    api.create_wine.return_value = {"id": 99, "name": "Night Orchard Chenin"}
    api.add_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 1, "item_id": 11,
    }
    handler = _redis_handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    add = next(b for b in _buttons(status) if b.text == ADD_TO_CELLAR)
    tap, query = _callback(handler, add.callback_data)
    await handler._handle_callback(tap, MagicMock())
    shown = query.edit_message_text.call_args.args[0]
    assert "Where are you storing this" in shown
    assert MATCH_QUESTION not in shown
    stored = handler._label_cards["4242:7"].get("prompt_markup")
    assert isinstance(stored, dict)
    assert stored.get("inline_keyboard")
    assert handler._label_cards["4242:7"].get("wine_id") == 99
    n_before = len(status.edit_text.call_args_list)
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None,
        result=_real_lookup(critic_score=88, vivino_rating=3.9),
    )
    await _drain()
    texts, labels = _later_button_texts(status, n_before)
    assert any("Where are you storing this" in t for t in texts)
    assert any("88" in t or "References" in t for t in texts)
    assert any("Fridge" in t or "Kitchen" in t for t in labels)
    assert not any(MATCH_QUESTION in t for t in texts)
    api.apply_references.assert_called_once()
    assert api.apply_references.call_args.args[0] == 99
    fridge = next(b for b in _last_markup_buttons(status) if "Fridge" in b.text)
    tap2, query2 = _callback(handler, fridge.callback_data)
    await handler._handle_callback(tap2, MagicMock())
    api.add_stock.assert_called()
    api.apply_references.assert_called_once()


@pytest.mark.asyncio
async def test_redis_overwrite_confirm_keeps_markup_and_applies_refs():
    cellar = {**EXISTING, "name": "Night Orchard"}
    api = MagicMock()
    api.list_all_wines.return_value = [cellar]
    api.lookup_references.return_value = {"updated": False}
    api.get_wine_detail.return_value = dict(cellar)
    api.update_wine.return_value = dict(cellar)
    handler = _redis_handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    update = next(b for b in _buttons(status) if "(update details)" in b.text)
    tap, query = _callback(handler, update.callback_data)
    await handler._handle_callback(tap, MagicMock())
    shown = query.edit_message_text.call_args.args[0]
    assert "This would change filled fields" in shown
    stored = handler._label_cards["4242:7"].get("prompt_markup")
    assert isinstance(stored, dict)
    assert stored.get("inline_keyboard")
    n_before = len(status.edit_text.call_args_list)
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None,
        result=_real_lookup(critic_score=91, vivino_rating=4.1),
    )
    await _drain()
    texts, labels = _later_button_texts(status, n_before)
    assert any("This would change filled fields" in t for t in texts)
    assert any("Yes, apply those changes" in t for t in labels)
    assert not any(MATCH_QUESTION in t for t in texts)
    api.apply_references.assert_not_called()
    yes = next(b for b in _last_markup_buttons(status) if "Yes, apply" in b.text)
    tap2, query2 = _callback(handler, yes.callback_data)
    await handler._handle_callback(tap2, MagicMock())
    api.update_wine.assert_called()
    api.apply_references.assert_called()
    assert api.apply_references.call_args.args[0] == 68


@pytest.mark.asyncio
async def test_cancel_first_scan_does_not_steal_the_seconds_update():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    api.lookup_references.return_value = {"updated": False}
    api.get_wine_detail.return_value = dict(EXISTING)
    api.update_wine.return_value = dict(EXISTING)
    handler = _handler(api)
    first = _status()
    await handler._handle_triage_label(first, dict(LABEL), photo_data=b"FRONT1")
    await _drain()
    second = AsyncMock()
    second.chat_id = 4242
    second.message_id = 8
    await handler._handle_triage_label(second, dict(LABEL), photo_data=b"FRONT2")
    await _drain()
    first_keys = [
        k for k in handler.pending_store
        if str(k).startswith("_edit_") and str(k).endswith("_68")
    ]
    assert len(first_keys) == 2
    cancel = next(b for b in _buttons(first) if b.text == "❌ Cancel")
    tap, query = _callback(handler, cancel.callback_data, message_id=7)
    await handler._handle_callback(tap, MagicMock())
    assert handler._label_cards["4242:7"].get("cancelled") is True
    update = next(b for b in _buttons(second) if "(update details)" in b.text)
    tap2, query2 = _callback(handler, update.callback_data, message_id=8)
    await handler._handle_callback(tap2, MagicMock())
    api.update_wine.assert_called()
    assert handler._label_cards["4242:8"].get("updated") is True


@pytest.mark.asyncio
async def test_stale_update_after_add_bottle_asks_for_another_photo():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    api.lookup_references.return_value = {"updated": False}
    api.list_storages.return_value = [
        {"id": 1, "name": "Fridge", "bottles": 2, "drawers": 0},
    ]
    api.add_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 3, "item_id": 9,
    }
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    add = next(b for b in _buttons(status) if b.text.startswith(ADD_BOTTLE_PREFIX))
    update = next(b for b in _buttons(status) if "(update details)" in b.text)
    tap, query = _callback(handler, add.callback_data)
    await handler._handle_callback(tap, MagicMock())
    card = handler._label_cards["4242:7"]
    assert card.get("committed") is True
    assert card.get("wine_id") == 68
    assert not card.get("updated")
    for key in [k for k in handler.pending_store if str(k).startswith("_edit_")]:
        handler.pending_store.pop(key)
    tap2, query2 = _callback(handler, update.callback_data)
    await handler._handle_callback(tap2, MagicMock())
    text = query2.edit_message_text.call_args.args[0]
    assert "expired" in text.lower()
    assert "photo" in text.lower()
    assert "Already updated" not in text
    api.update_wine.assert_not_called()


@pytest.mark.asyncio
async def test_cancelled_card_rejects_add_and_drank():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    api.lookup_references.return_value = {"updated": False}
    api.list_storages.return_value = [
        {"id": 1, "name": "Fridge", "bottles": 2, "drawers": 0},
    ]
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    add = next(b for b in _buttons(status) if b.text.startswith(ADD_BOTTLE_PREFIX))
    drank = next(b for b in _buttons(status) if "Drank it" in b.text)
    cancel = next(b for b in _buttons(status) if b.text == "❌ Cancel")
    tap, query = _callback(handler, cancel.callback_data)
    await handler._handle_callback(tap, MagicMock())
    tap_in, q_in = _callback(handler, add.callback_data)
    await handler._handle_callback(tap_in, MagicMock())
    api.add_stock.assert_not_called()
    assert "Cancelled" in q_in.edit_message_text.call_args.args[0]
    tap_dx, q_dx = _callback(handler, drank.callback_data)
    await handler._handle_callback(tap_dx, MagicMock())
    api.remove_stock.assert_not_called()
    assert "Cancelled" in q_dx.edit_message_text.call_args.args[0]


def _real_lookup(*, critic_score=93, vivino_rating=4.4):
    return {
        "updated": True,
        "confidence": "high",
        "critic_score": critic_score,
        "vivino_rating": vivino_rating,
        "details": {
            "critic_score": {"value": critic_score, "confidence": "high"},
            "vivino_rating": {"value": vivino_rating, "confidence": "high"},
        },
    }


@pytest.mark.asyncio
async def test_redis_add_saves_lookup_not_cellar_vivino():
    cellar = {**EXISTING, "vivino_rating": 3.9, "critic_score": None}
    api = MagicMock()
    api.list_all_wines.return_value = [cellar]
    api.lookup_references.return_value = {"updated": False}
    api.list_storages.return_value = [
        {"id": 1, "name": "Fridge", "bottles": 2, "drawers": 0},
    ]
    api.add_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 3, "item_id": 9,
    }
    api.apply_references.return_value = {
        "updated": True, "critic_score": 93, "vivino_rating": 4.4,
    }
    handler = _redis_handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    grok = handler._label_cards["4242:7"].get("grok_data") or {}
    assert grok.get("vivino_rating") == 3.9
    add = next(b for b in _buttons(status) if b.text.startswith(ADD_BOTTLE_PREFIX))
    tap, query = _callback(handler, add.callback_data)
    await handler._handle_callback(tap, MagicMock())
    api.apply_references.assert_not_called()
    assert not handler._label_cards["4242:7"].get("refs_applied")
    lookup = _real_lookup()
    await handler._enrich_label_card_async(status, dict(LABEL), api, None, result=lookup)
    await _drain()
    api.apply_references.assert_called_once()
    wine_id, payload = api.apply_references.call_args.args
    assert wine_id == 68
    assert payload.get("details")["critic_score"]["value"] == 93
    assert payload.get("details")["vivino_rating"]["value"] == 4.4
    assert payload.get("confidence") == "high"
    assert payload.get("vivino_rating") == 4.4
    assert handler._label_cards["4242:7"].get("refs_applied") is True


@pytest.mark.asyncio
async def test_redis_update_saves_lookup_not_cellar_price():
    cellar = {**EXISTING, "market_price": 85, "vivino_rating": None}
    api = MagicMock()
    api.list_all_wines.return_value = [cellar]
    api.lookup_references.return_value = {"updated": False}
    api.get_wine_detail.return_value = dict(cellar)
    api.update_wine.return_value = dict(cellar)
    api.apply_references.return_value = {
        "updated": True, "critic_score": 93, "vivino_rating": 4.4,
    }
    handler = _redis_handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    update = next(b for b in _buttons(status) if "(update details)" in b.text)
    tap, query = _callback(handler, update.callback_data)
    await handler._handle_callback(tap, MagicMock())
    api.apply_references.assert_not_called()
    assert not handler._label_cards["4242:7"].get("refs_applied")
    lookup = _real_lookup()
    await handler._enrich_label_card_async(status, dict(LABEL), api, None, result=lookup)
    await _drain()
    if handler._label_cards["4242:7"].get("prompt_kind") == "overwrite":
        api.apply_references.assert_not_called()
        yes = next(b for b in _last_markup_buttons(status) if "Yes, apply" in b.text)
        tap2, query2 = _callback(handler, yes.callback_data)
        await handler._handle_callback(tap2, MagicMock())
    api.apply_references.assert_called()
    payload = api.apply_references.call_args.args[1]
    assert payload.get("details")["critic_score"]["value"] == 93
    assert payload.get("confidence") == "high"
    assert handler._label_cards["4242:7"].get("refs_applied") is True


@pytest.mark.asyncio
async def test_cancel_held_prompt_discards_late_refs():
    cellar = {**EXISTING, "name": "Night Orchard"}
    api = MagicMock()
    api.list_all_wines.return_value = [cellar]
    api.lookup_references.return_value = {"updated": False}
    api.get_wine_detail.return_value = dict(cellar)
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    update = next(b for b in _buttons(status) if "(update details)" in b.text)
    tap, query = _callback(handler, update.callback_data)
    await handler._handle_callback(tap, MagicMock())
    assert handler._label_cards["4242:7"].get("prompt_kind") == "overwrite"
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None, result=_real_lookup(),
    )
    await _drain()
    api.apply_references.assert_not_called()
    cancel = next(
        b for b in _last_markup_buttons(status) if b.text == "❌ Cancel"
    )
    tap2, query2 = _callback(handler, cancel.callback_data)
    await handler._handle_callback(tap2, MagicMock())
    api.apply_references.assert_not_called()
    api.update_wine.assert_not_called()


@pytest.mark.asyncio
async def test_duplicate_overwrite_tap_drops_match_question():
    cellar = {**EXISTING, "name": "Night Orchard"}
    api = MagicMock()
    api.list_all_wines.return_value = [cellar]
    api.lookup_references.return_value = {"updated": False}
    api.get_wine_detail.return_value = dict(cellar)
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    update = next(b for b in _buttons(status) if "(update details)" in b.text)
    tap, query = _callback(handler, update.callback_data)
    await handler._handle_callback(tap, MagicMock())
    tap2, query2 = _callback(handler, update.callback_data)
    await handler._handle_callback(tap2, MagicMock())
    shown = query2.edit_message_text.call_args.args[0]
    assert "This would change filled fields" in shown
    assert MATCH_QUESTION not in shown
    assert "This looks like" not in shown


@pytest.mark.asyncio
async def test_cancelled_card_rejects_to_drink_and_fix():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    api.lookup_references.return_value = {"updated": False}
    api.get_lists.return_value = [{"id": 4, "kind": "personal"}]
    api.add_list_item.return_value = {"id": 1}
    handler = _handler(api)
    handler.set_flags({"feature_lists": "on"})
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    td = next(b for b in _buttons(status) if "To-drink" in b.text or b.text.endswith("list"))
    fix = next(b for b in _buttons(status) if "Fix details" in b.text)
    cancel = next(b for b in _buttons(status) if b.text == "❌ Cancel")
    tap, query = _callback(handler, cancel.callback_data)
    await handler._handle_callback(tap, MagicMock())
    tap_td, q_td = _callback(handler, td.callback_data)
    await handler._handle_callback(tap_td, MagicMock())
    api.add_list_item.assert_not_called()
    assert "Cancelled" in q_td.edit_message_text.call_args.args[0]
    tap_fx, q_fx = _callback(handler, fix.callback_data)
    await handler._handle_callback(tap_fx, MagicMock())
    assert "Cancelled" in q_fx.edit_message_text.call_args.args[0]


@pytest.mark.asyncio
async def test_update_falls_back_to_legacy_edit_key():
    api = MagicMock()
    api.get_wine_detail.return_value = dict(EXISTING)
    api.update_wine.return_value = dict(EXISTING)
    handler = _handler(api)
    handler.pending_store["_edit_68"] = {
        "wine_id": 68,
        "grok_merged": dict(LABEL),
        "time": 0,
    }
    handler._label_cards["4242:7"] = {}
    tap, query = _callback(handler, _cb("edc", wine_id=68))
    await handler._handle_callback(tap, MagicMock())
    api.update_wine.assert_called()


@pytest.mark.asyncio
async def test_label_card_does_not_use_legacy_edit_key():
    api = MagicMock()
    api.get_wine_detail.return_value = dict(EXISTING)
    handler = _handler(api)
    handler.pending_store["_edit_68"] = {
        "wine_id": 68,
        "grok_merged": {**LABEL, "name": "Hillside Ridge"},
        "time": 0,
    }
    handler._label_cards["4242:7"] = {"pending_key": "_label_1"}
    tap, query = _callback(handler, _cb("edc", wine_id=68, barcode="_label_1"))
    await handler._handle_callback(tap, MagicMock())
    api.update_wine.assert_not_called()
    text = query.edit_message_text.call_args.args[0]
    assert "expired" in text.lower()
    assert "photo" in text.lower()


def test_apply_card_references_requires_details():
    api = MagicMock()
    handler = _handler(api)
    ok = handler._apply_card_references(api, 68, {
        "reference_lookup": {"updated": True, "critic_score": 90},
    })
    assert ok is False
    api.apply_references.assert_not_called()
    ok = handler._apply_card_references(api, 68, {
        "reference_lookup": _real_lookup(),
    })
    assert ok is True
    api.apply_references.assert_called_once()


def _drink_api():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    api.lookup_references.return_value = {"updated": False}
    api.get_wine_detail.return_value = dict(EXISTING)
    api.remove_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 1, "item_id": 4,
    }
    api.apply_references.return_value = {
        "updated": True, "critic_score": 93, "vivino_rating": 4.4,
    }
    return api


@pytest.mark.asyncio
async def test_redis_drink_existing_applies_finished_lookup():
    api = _drink_api()
    handler = _redis_handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None, result=_real_lookup(),
    )
    await _drain()
    api.apply_references.assert_not_called()
    drank = next(b for b in _buttons(status) if b.text.startswith("🍷 Drank it ("))
    tap, query = _callback(handler, drank.callback_data)
    await handler._handle_callback(tap, MagicMock())
    api.remove_stock.assert_called_once()
    api.apply_references.assert_called_once()
    assert api.apply_references.call_args.args[0] == 68
    assert api.apply_references.call_args.args[1]["details"]["critic_score"]["value"] == 93
    assert handler._label_cards["4242:7"].get("refs_applied") is True


@pytest.mark.asyncio
async def test_redis_drink_existing_applies_late_lookup():
    api = _drink_api()
    handler = _redis_handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    drank = next(b for b in _buttons(status) if b.text.startswith("🍷 Drank it ("))
    tap, query = _callback(handler, drank.callback_data)
    await handler._handle_callback(tap, MagicMock())
    api.remove_stock.assert_called_once()
    api.apply_references.assert_not_called()
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None, result=_real_lookup(),
    )
    await _drain()
    api.apply_references.assert_called_once()
    assert api.apply_references.call_args.args[0] == 68
    assert handler._label_cards["4242:7"].get("refs_applied") is True


@pytest.mark.asyncio
async def test_redis_drink_new_applies_finished_lookup():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING, NEIGHBOUR]
    api.lookup_references.return_value = {"updated": False}
    api.create_wine.return_value = {"id": 99, "name": "Night Orchard Chenin"}
    api.list_storages.return_value = [
        {"id": 1, "name": "Fridge", "bottles": 0, "drawers": 0},
    ]
    api.add_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 0, "item_id": 12,
    }
    api.apply_references.return_value = {
        "updated": True, "critic_score": 93, "vivino_rating": 4.4,
    }
    handler = _redis_handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None, result=_real_lookup(),
    )
    await _drain()
    api.apply_references.assert_not_called()
    drank = next(b for b in _buttons(status) if b.text == DRANK_NEW_WINE)
    tap, query = _callback(handler, drank.callback_data)
    await handler._handle_callback(tap, MagicMock())
    api.create_wine.assert_called_once()
    api.apply_references.assert_called_once()
    assert api.apply_references.call_args.args[0] == 99
    assert handler._label_cards["4242:7"].get("refs_applied") is True


@pytest.mark.asyncio
async def test_redis_drink_new_applies_late_lookup():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING, NEIGHBOUR]
    api.lookup_references.return_value = {"updated": False}
    api.create_wine.return_value = {"id": 99, "name": "Night Orchard Chenin"}
    api.list_storages.return_value = [
        {"id": 1, "name": "Fridge", "bottles": 0, "drawers": 0},
    ]
    api.add_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 0, "item_id": 12,
    }
    api.apply_references.return_value = {
        "updated": True, "critic_score": 93, "vivino_rating": 4.4,
    }
    handler = _redis_handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    drank = next(b for b in _buttons(status) if b.text == DRANK_NEW_WINE)
    tap, query = _callback(handler, drank.callback_data)
    await handler._handle_callback(tap, MagicMock())
    api.create_wine.assert_called_once()
    api.apply_references.assert_not_called()
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None, result=_real_lookup(),
    )
    await _drain()
    api.apply_references.assert_called_once()
    assert api.apply_references.call_args.args[0] == 99


@pytest.mark.asyncio
async def test_redis_add_existing_applies_finished_lookup():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    api.lookup_references.return_value = {"updated": False}
    api.list_storages.return_value = [
        {"id": 1, "name": "Fridge", "bottles": 2, "drawers": 0},
    ]
    api.add_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 3, "item_id": 9,
    }
    api.apply_references.return_value = {
        "updated": True, "critic_score": 93, "vivino_rating": 4.4,
    }
    handler = _redis_handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None, result=_real_lookup(),
    )
    await _drain()
    api.apply_references.assert_not_called()
    add = next(b for b in _buttons(status) if b.text.startswith(ADD_BOTTLE_PREFIX))
    tap, query = _callback(handler, add.callback_data)
    await handler._handle_callback(tap, MagicMock())
    api.add_stock.assert_called()
    api.apply_references.assert_called_once()
    assert api.apply_references.call_args.args[0] == 68
    assert handler._label_cards["4242:7"].get("refs_applied") is True


@pytest.mark.asyncio
async def test_redis_save_new_applies_finished_lookup():
    api = MagicMock()
    api.list_all_wines.return_value = []
    api.lookup_references.return_value = {"updated": False}
    api.create_wine.return_value = {"id": 99, "name": "Night Orchard Chenin"}
    api.list_storages.return_value = _two_storages()
    api.add_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 1, "item_id": 11,
    }
    api.apply_references.return_value = {
        "updated": True, "critic_score": 93, "vivino_rating": 4.4,
    }
    handler = _redis_handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None, result=_real_lookup(),
    )
    await _drain()
    api.apply_references.assert_not_called()
    save = next(b for b in _buttons(status) if b.text == ADD_TO_CELLAR)
    tap, query = _callback(handler, save.callback_data)
    await handler._handle_callback(tap, MagicMock())
    api.create_wine.assert_called_once()
    api.apply_references.assert_called_once()
    assert api.apply_references.call_args.args[0] == 99
    assert handler._label_cards["4242:7"].get("prompt_kind") == "storage"
    api.add_stock.assert_not_called()


@pytest.mark.asyncio
async def test_redis_link_applies_finished_lookup():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    api.get_wine_detail.return_value = dict(EXISTING)
    api.list_storages.return_value = [
        {"id": 1, "name": "Fridge", "bottles": 2, "drawers": 0},
    ]
    api.add_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 3, "item_id": 9,
    }
    api.apply_references.return_value = {
        "updated": True, "critic_score": 93, "vivino_rating": 4.4,
    }
    handler = _redis_handler(api)
    lookup = _real_lookup()
    handler.pending_store["_label_1"] = {
        "grok_merged": {**LABEL, "reference_lookup": lookup},
        "time": time.time(),
        "household_id": 1,
        "barcode": "_label_1",
    }
    handler._label_cards["4242:7"] = {
        "pending_key": "_label_1",
        "grok_data": {**LABEL, "reference_lookup": lookup},
    }
    tap, query = _callback(handler, _cb("lnk", wine_id=68, barcode="_label_1"))
    await handler._handle_callback(tap, MagicMock())
    api.apply_references.assert_called_once()
    assert api.apply_references.call_args.args[0] == 68
    assert api.apply_references.call_args.args[1]["details"]["critic_score"]["value"] == 93


@pytest.mark.asyncio
async def test_duplicate_guard_carries_finished_lookup():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    api.lookup_references.return_value = {"updated": False}
    api.list_storages.return_value = _two_storages()
    api.add_stock.return_value = {
        "error": "recent_duplicate",
        "wine_name": "Night Orchard Chenin",
        "stock_count": 3,
        "item_id": 9,
    }
    api.apply_references.return_value = {
        "updated": True, "critic_score": 93, "vivino_rating": 4.4,
    }
    handler = _redis_handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None, result=_real_lookup(),
    )
    await _drain()
    add = next(b for b in _buttons(status) if b.text.startswith(ADD_BOTTLE_PREFIX))
    tap, query = _callback(handler, add.callback_data)
    await handler._handle_callback(tap, MagicMock())
    fridge = next(
        b
        for row in query.edit_message_text.call_args.kwargs["reply_markup"].inline_keyboard
        for b in row
        if "Fridge" in b.text
    )
    tap2, query2 = _callback(handler, fridge.callback_data)
    await handler._handle_callback(tap2, MagicMock())
    shown = query2.edit_message_text.call_args.args[0]
    assert "Add another bottle?" in shown
    api.apply_references.assert_called()
    n_apply = api.apply_references.call_count
    another = next(
        b
        for row in query2.edit_message_text.call_args.kwargs["reply_markup"].inline_keyboard
        for b in row
        if "Add another" in b.text
    )
    api.add_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 4, "item_id": 10,
    }
    tap3, query3 = _callback(handler, another.callback_data)
    await handler._handle_callback(tap3, MagicMock())
    assert api.apply_references.call_count == n_apply


@pytest.mark.asyncio
async def test_late_lookup_apply_failure_retries_refresh():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    api.lookup_references.return_value = {"updated": False}
    api.list_storages.return_value = [
        {"id": 1, "name": "Fridge", "bottles": 2, "drawers": 0},
    ]
    api.add_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 3, "item_id": 9,
    }
    api.apply_references.side_effect = RuntimeError("save failed")
    api.refresh_references.return_value = {"updated": False}
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    add = next(b for b in _buttons(status) if b.text.startswith(ADD_BOTTLE_PREFIX))
    tap, query = _callback(handler, add.callback_data)
    await handler._handle_callback(tap, MagicMock())
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None, result=_real_lookup(),
    )
    await _drain()
    api.apply_references.assert_called()
    api.refresh_references.assert_called()


@pytest.mark.asyncio
async def test_duplicate_tap_after_add_drops_question_fragments():
    api = MagicMock()
    api.list_all_wines.return_value = [EXISTING]
    api.lookup_references.return_value = {"updated": False}
    api.list_storages.return_value = [
        {"id": 1, "name": "Fridge", "bottles": 2, "drawers": 0},
    ]
    api.add_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 3, "item_id": 9,
    }
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    add = next(b for b in _buttons(status) if b.text.startswith(ADD_BOTTLE_PREFIX))
    tap, query = _callback(handler, add.callback_data)
    await handler._handle_callback(tap, MagicMock())
    card = dict(handler._label_cards["4242:7"] or {})
    card["suffix"] = MATCH_QUESTION + PRODUCER_HINT
    handler._label_cards["4242:7"] = card
    tap2, query2 = _callback(handler, add.callback_data)
    await handler._handle_callback(tap2, MagicMock())
    shown = query2.edit_message_text.call_args.args[0]
    assert MATCH_QUESTION not in shown
    assert "Who makes this?" not in shown
    assert "This looks like" not in shown


def _other_cellar():
    return {
        "id": 70, "name": "Night Orchard Chenin", "producer": "Stone Creek",
        "vintage": 2020, "stock_count": 1, "barcode": "",
        "items": [{"storage": "Cellar", "item_id": 8}],
    }


def _add_api(wines=None):
    api = MagicMock()
    api.list_all_wines.return_value = list(wines or [EXISTING])
    api.lookup_references.return_value = {"updated": False}
    api.get_wine_detail.side_effect = lambda wid, *a, **k: next(
        (dict(w) for w in api.list_all_wines.return_value if w["id"] == wid),
        dict(EXISTING),
    )
    api.list_storages.return_value = [
        {"id": 1, "name": "Fridge", "bottles": 2, "drawers": 0},
    ]
    api.add_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 3, "item_id": 9,
    }
    api.update_wine.return_value = dict(EXISTING)
    api.apply_references.return_value = {
        "updated": True, "critic_score": 93, "vivino_rating": 4.4,
    }
    api.refresh_references.return_value = {"updated": False}
    api.remove_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 2, "item_id": 9,
    }
    api.restore_stock.return_value = {
        "wine_name": "Night Orchard Chenin", "stock_count": 2, "item_id": 9,
    }
    return api


@pytest.mark.asyncio
async def test_legacy_overwrite_confirm_keeps_edit_wine_id_buttons():
    cellar = {**EXISTING, "name": "Night Orchard"}
    api = MagicMock()
    api.get_wine_detail.return_value = dict(cellar)
    api.update_wine.return_value = dict(cellar)
    handler = _handler(api)
    handler.pending_store["_edit_68"] = {
        "wine_id": 68,
        "grok_merged": dict(LABEL),
        "time": 0,
    }
    handler._label_cards["4242:7"] = {}
    tap, query = _callback(handler, _cb("edc", wine_id=68))
    await handler._handle_callback(tap, MagicMock())
    yes = next(
        b for b in (
            btn
            for row in query.edit_message_text.call_args.kwargs["reply_markup"].inline_keyboard
            for btn in row
        )
        if "Yes, apply" in b.text
    )
    fill = next(
        b for b in (
            btn
            for row in query.edit_message_text.call_args.kwargs["reply_markup"].inline_keyboard
            for btn in row
        )
        if "Only fill" in b.text
    )
    assert "b:_label_" not in yes.callback_data
    assert "b:_label_" not in fill.callback_data
    assert "o:all" in yes.callback_data
    tap2, query2 = _callback(handler, yes.callback_data)
    await handler._handle_callback(tap2, MagicMock())
    api.update_wine.assert_called()
    shown = query2.edit_message_text.call_args.args[0]
    assert "expired" not in shown.lower()
    assert handler._label_cards["4242:7"].get("scan_edit_key") == "_edit_68" or (
        handler._label_cards["4242:7"].get("updated") is True
    )


@pytest.mark.asyncio
async def test_current_overwrite_confirm_keeps_label_key():
    cellar = {**EXISTING, "name": "Night Orchard"}
    api = _add_api([cellar])
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    update = next(b for b in _buttons(status) if "(update details)" in b.text)
    tap, query = _callback(handler, update.callback_data)
    await handler._handle_callback(tap, MagicMock())
    markup = query.edit_message_text.call_args.kwargs.get("reply_markup")
    yes = next(
        b
        for row in markup.inline_keyboard
        for b in row
        if "Yes, apply" in b.text
    )
    assert "b:_label_" in yes.callback_data
    tap2, query2 = _callback(handler, yes.callback_data)
    await handler._handle_callback(tap2, MagicMock())
    api.update_wine.assert_called()
    shown = query2.edit_message_text.call_args.args[0]
    assert "expired" not in shown.lower()


@pytest.mark.asyncio
async def test_stale_update_other_wine_refused_after_add():
    api = _add_api([EXISTING, _other_cellar()])
    handler = _redis_handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    buttons = _buttons(status)
    add68 = next(
        b for b in buttons
        if b.text.startswith(ADD_BOTTLE_PREFIX) and "w:68" in b.callback_data
    )
    upd70 = next(
        b for b in buttons
        if "(update details)" in b.text and "w:70" in b.callback_data
    )
    tap, query = _callback(handler, add68.callback_data)
    await handler._handle_callback(tap, MagicMock())
    api.add_stock.assert_called()
    assert handler._label_cards["4242:7"].get("wine_id") == 68
    tap2, query2 = _callback(handler, upd70.callback_data)
    await handler._handle_callback(tap2, MagicMock())
    api.update_wine.assert_not_called()
    shown = query2.edit_message_text.call_args.args[0]
    assert "another wine" in shown.lower()
    undo = next(
        b
        for row in query.edit_message_text.call_args.kwargs["reply_markup"].inline_keyboard
        for b in row
        if "Undo" in b.text
    )
    tap3, query3 = _callback(handler, undo.callback_data)
    await handler._handle_callback(tap3, MagicMock())
    api.remove_stock.assert_called()
    shown_undo = query3.edit_message_text.call_args.args[0]
    assert "another wine" not in shown_undo.lower()
    assert "expired" not in shown_undo.lower()


@pytest.mark.asyncio
async def test_concurrent_stale_update_other_wine_refused():
    api = _add_api([EXISTING, _other_cellar()])
    handler = _redis_handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    buttons = _buttons(status)
    add68 = next(
        b for b in buttons
        if b.text.startswith(ADD_BOTTLE_PREFIX) and "w:68" in b.callback_data
    )
    upd70 = next(
        b for b in buttons
        if "(update details)" in b.text and "w:70" in b.callback_data
    )
    tap_a, q_a = _callback(handler, add68.callback_data)
    tap_b, q_b = _callback(handler, upd70.callback_data)
    await asyncio.gather(
        handler._handle_callback(tap_a, MagicMock()),
        handler._handle_callback(tap_b, MagicMock()),
    )
    await _drain()
    api.update_wine.assert_not_called()
    assert api.add_stock.call_count == 1
    bound = any(
        c.args and "another wine" in str(c.args[0]).lower()
        for q in (q_a, q_b)
        for c in q.edit_message_text.call_args_list
    )
    busy = any(
        c.args and "Still working" in str(c.args[0])
        for q in (q_a, q_b)
        for c in q.answer.call_args_list
    )
    assert bound or busy


@pytest.mark.asyncio
async def test_open_card_shows_fresh_lookup_not_stored_vivino():
    cellar = {**EXISTING, "vivino_rating": 3.9, "critic_score": 88}
    api = _add_api([cellar])
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    grok = handler._label_cards["4242:7"].get("grok_data") or {}
    assert grok.get("vivino_rating") == 3.9
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None, result=_real_lookup(),
    )
    await _drain()
    grok = handler._label_cards["4242:7"].get("grok_data") or {}
    assert grok.get("vivino_rating") == 4.4
    text = status.edit_text.call_args.args[0]
    assert "4.4" in text
    assert "3.9" not in text


@pytest.mark.asyncio
async def test_immediate_add_apply_failure_retries_refresh():
    api = _add_api()
    api.apply_references.side_effect = RuntimeError("save failed")
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None, result=_real_lookup(),
    )
    await _drain()
    add = next(b for b in _buttons(status) if b.text.startswith(ADD_BOTTLE_PREFIX))
    tap, query = _callback(handler, add.callback_data)
    await handler._handle_callback(tap, MagicMock())
    await _drain()
    api.apply_references.assert_called()
    api.refresh_references.assert_called()


@pytest.mark.asyncio
async def test_immediate_update_apply_failure_retries_refresh():
    api = _add_api()
    api.apply_references.side_effect = RuntimeError("save failed")
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None, result=_real_lookup(),
    )
    await _drain()
    update = next(b for b in _buttons(status) if "(update details)" in b.text)
    tap, query = _callback(handler, update.callback_data)
    await handler._handle_callback(tap, MagicMock())
    if handler._label_cards["4242:7"].get("prompt_kind") == "overwrite":
        yes = next(b for b in _last_markup_buttons(status) if "Yes, apply" in b.text)
        tap, query = _callback(handler, yes.callback_data)
        await handler._handle_callback(tap, MagicMock())
    await _drain()
    api.update_wine.assert_called()
    api.apply_references.assert_called()
    api.refresh_references.assert_called()


@pytest.mark.asyncio
async def test_immediate_drink_apply_failure_retries_refresh():
    api = _drink_api()
    api.apply_references.side_effect = RuntimeError("save failed")
    api.refresh_references.return_value = {"updated": False}
    handler = _handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None, result=_real_lookup(),
    )
    await _drain()
    drank = next(b for b in _buttons(status) if b.text.startswith("🍷 Drank it ("))
    tap, query = _callback(handler, drank.callback_data)
    await handler._handle_callback(tap, MagicMock())
    await _drain()
    api.remove_stock.assert_called()
    api.apply_references.assert_called()
    api.refresh_references.assert_called()


@pytest.mark.asyncio
async def test_django_rejected_ratings_are_not_resent():
    api = _add_api()
    api.apply_references.return_value = {"updated": False}
    handler = _redis_handler(api)
    status = _status()
    await handler._handle_triage_label(status, dict(LABEL), photo_data=b"FRONT")
    await _drain()
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None, result=_real_lookup(),
    )
    await _drain()
    add = next(b for b in _buttons(status) if b.text.startswith(ADD_BOTTLE_PREFIX))
    tap, query = _callback(handler, add.callback_data)
    await handler._handle_callback(tap, MagicMock())
    await _drain()
    n = api.apply_references.call_count
    assert n >= 1
    assert handler._label_cards["4242:7"].get("refs_rejected") is True
    await handler._enrich_label_card_async(
        status, dict(LABEL), api, None, result=_real_lookup(),
    )
    await _drain()
    tap2, query2 = _callback(handler, add.callback_data)
    await handler._handle_callback(tap2, MagicMock())
    await _drain()
    assert api.apply_references.call_count == n
    api.refresh_references.assert_not_called()
