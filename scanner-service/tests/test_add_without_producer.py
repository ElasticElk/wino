"""Add without a producer: empty producer, silent Add to cellar, typed Confirm.

Grok read "G.W.M Grenache Noir" with no producer. Tapping Add stripped the
keyboard; typing Confirm was stolen by the misread fallback. No wine created.
"""

import asyncio
import logging
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from integrations.card_store import CardStore
from integrations.telegram_bot import (
    ADD_TO_CELLAR,
    ADD_WITHOUT_PRODUCER,
    DRANK_THIS_LABEL,
    PRODUCER_HINT,
    PRODUCER_HINT_TTL,
    WHO_MAKES_THIS,
    TelegramBotHandler,
    _cb,
    _plausible_producer,
    _suggested_producer,
)


class FrozenCallbackQuery:
    """Stands in for telegram.CallbackQuery: methods work, assignment does not."""

    def __init__(self, data: str):
        object.__setattr__(self, "data", data)
        object.__setattr__(self, "id", "1")
        object.__setattr__(self, "chat_instance", "x")
        msg = MagicMock()
        msg.chat_id = 4242
        msg.message_id = 7
        object.__setattr__(self, "message", msg)
        object.__setattr__(self, "edit_message_text", AsyncMock())
        object.__setattr__(self, "answer", AsyncMock())

    def __setattr__(self, name, value):
        raise AttributeError(
            f"Attribute '{name}' of class 'CallbackQuery' can't be set!"
        )


class ClaimDict(dict):
    def __init__(self):
        super().__init__()
        self._held = set()

    def try_claim(self, key):
        if key in self._held:
            return False
        self._held.add(key)
        return True

    def release_claim(self, key):
        self._held.discard(key)


MARC = {
    "type": "label",
    "name": "G.W.M Grenache Noir",
    "producer": None,
    "wine_type": "RE",
}


def _handler(api, pending=None):
    if isinstance(getattr(api.list_all_wines, "return_value", None), MagicMock):
        api.list_all_wines.return_value = []
    if isinstance(getattr(api.list_storages, "return_value", None), MagicMock):
        api.list_storages.return_value = [
            {"name": "Cellar", "id": 35, "bottles": 0},
            {"name": "Kitchen", "id": 36, "bottles": 0},
        ]
    if isinstance(getattr(api, "web_url", None), MagicMock) or not getattr(api, "web_url", None):
        api.web_url = "https://cellar.test"
    api.lookup_references.return_value = {"updated": False}
    return TelegramBotHandler(
        bot_token="t", chat_ids=["4242"], wine_cellar_api=api,
        pending_store=pending if pending is not None else ClaimDict(),
    )


def _photo_update():
    status = AsyncMock()
    status.chat_id = 4242
    status.message_id = 7
    update = MagicMock()
    update.effective_chat.id = 4242
    update.message.chat_id = 4242
    update.message.message_id = 9
    update.message.reply_text = AsyncMock(return_value=status)
    return update, status


def _text_update(text, *, reply_to=None, chat_id=4242):
    msg = AsyncMock()
    msg.text = text
    msg.chat_id = chat_id
    msg.message_id = 11
    msg.reply_to_message = reply_to
    update = MagicMock()
    update.message = msg
    update.effective_chat.id = chat_id
    return update


def _context():
    ctx = MagicMock()
    ctx.bot = MagicMock()
    ctx.bot.edit_message_text = AsyncMock()
    ctx.bot.send_chat_action = AsyncMock()
    return ctx


def _card_labels(markup):
    return [b.text for row in markup.inline_keyboard for b in row]


def _edit_text_and_markup(ctx_or_msg):
    """Text and markup from a card redraw (bot edit or message reply)."""
    for target in (
        getattr(getattr(ctx_or_msg, "bot", None), "edit_message_text", None),
        getattr(ctx_or_msg, "edit_message_text", None),
        getattr(ctx_or_msg, "reply_text", None),
        getattr(getattr(ctx_or_msg, "message", None), "reply_text", None),
    ):
        if target is None or not getattr(target, "called", False):
            continue
        args, kwargs = target.call_args
        text = args[0] if args else kwargs.get("text") or ""
        markup = (kwargs or {}).get("reply_markup")
        return text, markup
    return "", None


async def _drain():
    tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _show_card(handler, grok=None):
    update, status = _photo_update()
    await handler._handle_triage_label(
        status, dict(grok or MARC), photo_data=b"JPEG", update=update,
    )
    await _drain()
    return update, status


def test_suggested_producer_from_initials():
    assert _suggested_producer("G.W.M Grenache Noir") == "G.W.M"
    assert _suggested_producer("Bosman Chenin Blanc") == "Bosman"
    assert _suggested_producer("Cepa Lebrel") == ""


def test_plausible_producer_rejects_questions_and_long_text():
    assert _plausible_producer("G.W.M")
    assert _plausible_producer("The Sadie Family Wines Swartland Old Vines")
    assert _plausible_producer("one two three four five")
    assert _plausible_producer("one two three four five six seven eight")
    assert not _plausible_producer("one two three four five six seven eight nine")
    assert not _plausible_producer("What wines do I have and where?")
    assert not _plausible_producer("what wines do I have")
    assert not _plausible_producer("wat het ek in voorraad")
    assert not _plausible_producer("/search")
    assert not _plausible_producer("Confirm")
    assert not _plausible_producer("add to cellar")
    assert not _plausible_producer("Drank this")
    assert not _plausible_producer("gedrink")


def test_plausible_producer_swipe_allows_longer_estate_names():
    long_name = "one two three four five six seven eight nine ten"
    assert not _plausible_producer(long_name)
    assert _plausible_producer(long_name, swipe=True)
    assert not _plausible_producer(long_name + " eleven twelve thirteen", swipe=True)


@pytest.mark.asyncio
async def test_photo_then_tap_add_keeps_buttons_and_releases_claim(caplog):
    api = MagicMock()
    api.household_id = 14
    store = ClaimDict()
    handler = _handler(api, store)
    await _show_card(handler)
    assert "_label_1" in handler.pending_store

    query = FrozenCallbackQuery(_cb("grok", barcode="_label_1"))
    update = MagicMock()
    update.callback_query = query
    update.effective_chat.id = 4242
    with caplog.at_level(logging.INFO, logger="integrations.telegram_bot"):
        await handler._handle_callback(update, MagicMock())

    api.create_wine.assert_not_called()
    assert "reason=no_producer" in caplog.text
    text = query.edit_message_text.call_args.args[0]
    assert text == WHO_MAKES_THIS
    markup = query.edit_message_text.call_args.kwargs.get("reply_markup")
    assert markup is not None
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert any(t == ADD_WITHOUT_PRODUCER or "Add without producer" in t for t in labels)
    assert any("Cancel" in t for t in labels)
    assert any("G.W.M" in t for t in labels)
    assert store.try_claim("_label_1") is True
    store.release_claim("_label_1")


@pytest.mark.asyncio
async def test_typed_confirm_does_not_search_or_misread():
    api = MagicMock()
    api.household_id = 14
    handler = _handler(api)
    handler._identify_callback = MagicMock(side_effect=AssertionError("misread"))
    await _show_card(handler)

    query = FrozenCallbackQuery(_cb("grok", barcode="_label_1"))
    tap = MagicMock()
    tap.callback_query = query
    tap.effective_chat.id = 4242
    await handler._handle_callback(tap, MagicMock())
    api.create_wine.assert_not_called()

    update = _text_update("Confirm")
    await handler._unknown_text(update, MagicMock())
    api.search_wines.assert_not_called()
    handler._identify_callback.assert_not_called()
    if api.create_wine.called:
        return
    replies = [
        c.args[0] for c in update.message.reply_text.call_args_list if c.args
    ]
    edits = [
        c.args[0] for c in query.edit_message_text.call_args_list if c.args
    ]
    texts = replies + edits
    assert any(WHO_MAKES_THIS == t or "Who makes this" in str(t) for t in texts)
    markups = []
    for call in list(update.message.reply_text.call_args_list) + list(
        query.edit_message_text.call_args_list
    ):
        markup = (call.kwargs or {}).get("reply_markup")
        if markup is not None:
            markups.append(markup)
    assert markups
    labels = [b.text for m in markups for row in m.inline_keyboard for b in row]
    assert labels


@pytest.mark.asyncio
async def test_typed_producer_creates_wine_and_shows_storage_picker():
    api = MagicMock()
    api.household_id = 14
    api.create_wine.return_value = {"id": 101, "name": "G.W.M Grenache Noir"}
    handler = _handler(api)
    handler._identify_callback = MagicMock(side_effect=AssertionError("misread"))
    await _show_card(handler)

    query = FrozenCallbackQuery(_cb("grok", barcode="_label_1"))
    tap = MagicMock()
    tap.callback_query = query
    tap.effective_chat.id = 4242
    await handler._handle_callback(tap, MagicMock())

    update = _text_update("G.W.M")
    await handler._unknown_text(update, MagicMock())
    api.search_wines.assert_not_called()
    handler._identify_callback.assert_not_called()
    api.create_wine.assert_called_once()
    payload = api.create_wine.call_args.args[0]
    assert payload["name"] == "G.W.M Grenache Noir"
    assert payload["producer"] == "G.W.M"
    replies = " ".join(
        str(c.args[0]) for c in update.message.reply_text.call_args_list if c.args
    )
    assert "Where are you storing" in replies
    markup = None
    for call in update.message.reply_text.call_args_list:
        markup = (call.kwargs or {}).get("reply_markup") or markup
    assert markup is not None
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert any("Cellar" in t for t in labels)


@pytest.mark.asyncio
async def test_question_while_producer_prompt_is_not_the_producer():
    api = MagicMock()
    api.household_id = 14
    api.search_wines.return_value = []
    handler = _handler(api)
    await _show_card(handler)

    query = FrozenCallbackQuery(_cb("grok", barcode="_label_1"))
    tap = MagicMock()
    tap.callback_query = query
    tap.effective_chat.id = 4242
    await handler._handle_callback(tap, MagicMock())
    assert "4242" in handler._await_producer

    update = _text_update("What wines do I have and where?")
    await handler._unknown_text(update, MagicMock())
    api.create_wine.assert_not_called()
    merged = handler.pending_store["_label_1"]["grok_merged"]
    assert not merged.get("producer")
    api.search_wines.assert_called_once_with("What wines do I have and where?")
    assert "4242" in handler._await_producer


@pytest.mark.asyncio
async def test_typed_confirm_with_no_card_says_send_a_photo():
    api = MagicMock()
    api.household_id = 14
    handler = _handler(api)
    update = _text_update("add to cellar")
    await handler._unknown_text(update, MagicMock())
    api.search_wines.assert_not_called()
    assert "Nothing waiting to add" in update.message.reply_text.call_args.args[0]


@pytest.mark.asyncio
async def test_label_card_offers_guessed_producer_button():
    api = MagicMock()
    api.household_id = 14
    handler = _handler(api)
    _, status = await _show_card(handler)
    labels = [
        b.text
        for row in status.edit_text.call_args.kwargs["reply_markup"].inline_keyboard
        for b in row
    ]
    assert ADD_TO_CELLAR in labels
    assert any("Producer: G.W.M" in t for t in labels)
    assert not any("Confirm" in t for t in labels)


def _open_card_producer(handler, api, ctx_or_update):
    """Producer written onto the pending card, without creating a wine."""
    api.create_wine.assert_not_called()
    pending = handler.pending_store["_label_1"]
    merged = pending.get("grok_merged") or {}
    return merged, pending


@pytest.mark.asyncio
async def test_typed_producer_on_open_card_redraws_without_creating():
    api = MagicMock()
    api.household_id = 14
    handler = _handler(api)
    handler._identify_callback = MagicMock(side_effect=AssertionError("misread"))
    _, status = await _show_card(handler)
    assert PRODUCER_HINT.strip() in status.edit_text.call_args.args[0]
    assert handler._await_producer == {}

    ctx = _context()
    update = _text_update("De Nuestra Bodega")
    await handler._unknown_text(update, ctx)
    api.search_wines.assert_not_called()
    handler._identify_callback.assert_not_called()
    merged, _ = _open_card_producer(handler, api, ctx)
    assert merged["producer"] == "De Nuestra Bodega"
    text, markup = _edit_text_and_markup(ctx)
    if not text:
        text, markup = _edit_text_and_markup(update.message)
    assert "De Nuestra Bodega" in text
    assert "Who makes this?" not in text
    labels = _card_labels(markup)
    assert ADD_TO_CELLAR in labels
    assert DRANK_THIS_LABEL in labels or any("Drank this" in t for t in labels)
    card = dict(handler._label_cards["4242:7"] or {})
    assert (card.get("grok_data") or {}).get("producer") == "De Nuestra Bodega"
    assert not card.get("missing_producer")


@pytest.mark.asyncio
async def test_long_estate_name_fills_open_card_not_cellar_search():
    api = MagicMock()
    api.household_id = 14
    api.search_wines.return_value = []
    handler = _handler(api)
    await _show_card(handler)

    ctx = _context()
    name = "The Sadie Family Wines Swartland Old Vines"
    update = _text_update(name)
    await handler._unknown_text(update, ctx)
    api.search_wines.assert_not_called()
    api.create_wine.assert_not_called()
    assert handler.pending_store["_label_1"]["grok_merged"]["producer"] == name


@pytest.mark.asyncio
async def test_swipe_reply_producer_fills_the_open_card():
    api = MagicMock()
    api.household_id = 14
    handler = _handler(api)
    _, status = await _show_card(handler)
    reply = MagicMock()
    reply.chat_id = 4242
    reply.message_id = 7
    reply.edit_text = AsyncMock()
    reply.from_user.is_bot = True

    ctx = _context()
    update = _text_update("Hamilton Russell Vineyards", reply_to=reply)
    await handler._unknown_text(update, ctx)
    api.create_wine.assert_not_called()
    assert handler.pending_store["_label_1"]["grok_merged"]["producer"] == (
        "Hamilton Russell Vineyards"
    )
    text = reply.edit_text.call_args.args[0]
    assert "Hamilton Russell Vineyards" in text
    assert "Who makes this?" not in text
    labels = _card_labels(reply.edit_text.call_args.kwargs["reply_markup"])
    assert ADD_TO_CELLAR in labels


@pytest.mark.asyncio
async def test_barcode_confirm_card_captures_typed_producer_before_add():
    api = MagicMock()
    api.household_id = 14
    handler = _handler(api)
    handler._create_pending(api, "4056489114406")
    status = AsyncMock()
    status.chat_id = 4242
    status.message_id = 7
    await handler._show_barcode_label_confirm(status, dict(MARC), "4056489114406", api)
    await _drain()
    assert PRODUCER_HINT.strip() in status.edit_text.call_args.args[0]
    assert handler._await_producer == {}

    ctx = _context()
    await handler._unknown_text(_text_update("De Nuestra Bodega"), ctx)
    api.create_wine.assert_not_called()
    merged = handler._get_pending(api, "4056489114406")["grok_merged"]
    assert merged["producer"] == "De Nuestra Bodega"
    text, markup = _edit_text_and_markup(ctx)
    assert "De Nuestra Bodega" in text
    assert "Who makes this?" not in text
    labels = _card_labels(markup)
    assert ADD_TO_CELLAR in labels


@pytest.mark.asyncio
async def test_typed_producer_then_add_creates_wine():
    api = MagicMock()
    api.household_id = 14
    api.create_wine.return_value = {"id": 101, "name": "G.W.M Grenache Noir"}
    handler = _handler(api)
    await _show_card(handler)

    ctx = _context()
    await handler._unknown_text(_text_update("G.W.M"), ctx)
    api.create_wine.assert_not_called()

    query = FrozenCallbackQuery(_cb("grok", barcode="_label_1"))
    tap = MagicMock()
    tap.callback_query = query
    tap.effective_chat.id = 4242
    await handler._handle_callback(tap, MagicMock())
    api.create_wine.assert_called_once()
    payload = api.create_wine.call_args.args[0]
    assert payload["producer"] == "G.W.M"
    assert payload["name"] == "G.W.M Grenache Noir"
    replies = " ".join(
        str(c.args[0]) for c in query.edit_message_text.call_args_list if c.args
    )
    assert "Where are you storing" in replies


@pytest.mark.asyncio
async def test_typed_producer_then_drank_creates_wine():
    api = MagicMock()
    api.household_id = 14
    api.create_wine.return_value = {"id": 102, "name": "G.W.M Grenache Noir"}
    api.add_stock.return_value = {
        "wine_name": "G.W.M Grenache Noir", "stock_count": 0, "item_id": 9,
    }
    handler = _handler(api)
    await _show_card(handler)
    await handler._unknown_text(_text_update("G.W.M"), _context())
    api.create_wine.assert_not_called()

    query = FrozenCallbackQuery(_cb("dk", barcode="_label_1"))
    tap = MagicMock()
    tap.callback_query = query
    tap.effective_chat.id = 4242
    await handler._handle_callback(tap, MagicMock())
    api.create_wine.assert_called_once()
    assert api.create_wine.call_args.args[0]["producer"] == "G.W.M"
    api.add_stock.assert_called_once()
    assert api.add_stock.call_args.kwargs.get("drank") is True


@pytest.mark.asyncio
async def test_back_label_redraw_still_captures_typed_producer():
    front = dict(MARC)
    back = {
        "type": "label", "name": "Red Wine", "barcode": "8026856001468",
        "abv": 13.5, "wine_type": "RE",
    }
    api = MagicMock()
    api.household_id = 14
    handler = _handler(api)
    handler.set_label_analyse_callback(
        lambda photo, *a, **k: dict(back) if photo == b"BACK" else dict(front),
    )
    update, status = await _show_card(handler, grok=front)
    assert PRODUCER_HINT.strip() in status.edit_text.call_args.args[0]

    await handler._attach_side_photo(status, "_label_1", b"BACK", update)
    merged = handler.pending_store["_label_1"]["grok_merged"]
    assert not str(merged.get("producer") or "").strip()
    assert "8026856001468" in str(merged.get("barcode") or "")

    ctx = _context()
    await handler._unknown_text(_text_update("De Nuestra Bodega"), ctx)
    api.create_wine.assert_not_called()
    filled = handler.pending_store["_label_1"]["grok_merged"]
    assert filled["producer"] == "De Nuestra Bodega"
    text, markup = _edit_text_and_markup(ctx)
    if not text:
        text, markup = _edit_text_and_markup(status)
    assert "De Nuestra Bodega" in text
    assert "Who makes this?" not in text
    labels = _card_labels(markup)
    assert ADD_TO_CELLAR in labels
    assert any("Drank this" in t for t in labels)


@pytest.mark.asyncio
async def test_post_add_producer_prompt_still_creates_wine():
    api = MagicMock()
    api.household_id = 14
    api.create_wine.return_value = {"id": 101, "name": "G.W.M Grenache Noir"}
    handler = _handler(api)
    await _show_card(handler)

    query = FrozenCallbackQuery(_cb("grok", barcode="_label_1"))
    tap = MagicMock()
    tap.callback_query = query
    tap.effective_chat.id = 4242
    await handler._handle_callback(tap, MagicMock())
    api.create_wine.assert_not_called()
    assert "4242" in handler._await_producer
    assert handler.pending_store["_label_1"].get("await_producer") is True

    await handler._unknown_text(_text_update("G.W.M"), _context())
    api.create_wine.assert_called_once()
    assert api.create_wine.call_args.args[0]["producer"] == "G.W.M"


@pytest.mark.asyncio
async def test_producer_wait_survives_restart_via_card_store():
    api = MagicMock()
    api.household_id = 14
    api.create_wine.return_value = {"id": 101, "name": "G.W.M Grenache Noir"}
    pending = CardStore()
    cards = CardStore()
    handler = TelegramBotHandler(
        bot_token="t", chat_ids=["4242"], wine_cellar_api=api,
        pending_store=pending, card_store=cards,
    )
    api.list_all_wines.return_value = []
    api.list_storages.return_value = [
        {"name": "Cellar", "id": 35, "bottles": 0},
    ]
    api.web_url = "https://cellar.test"
    api.lookup_references.return_value = {"updated": False}

    await _show_card(handler)
    assert handler._await_producer == {}
    restarted = TelegramBotHandler(
        bot_token="t", chat_ids=["4242"], wine_cellar_api=api,
        pending_store=pending, card_store=cards,
    )
    ctx = _context()
    await restarted._unknown_text(_text_update("De Nuestra Bodega"), ctx)
    api.create_wine.assert_not_called()
    assert pending["_label_1"]["grok_merged"]["producer"] == "De Nuestra Bodega"

    query = FrozenCallbackQuery(_cb("grok", barcode="_label_1"))
    tap = MagicMock()
    tap.callback_query = query
    tap.effective_chat.id = 4242
    await restarted._handle_callback(tap, MagicMock())
    api.create_wine.assert_called_once()
    assert api.create_wine.call_args.args[0]["producer"] == "De Nuestra Bodega"


@pytest.mark.asyncio
async def test_post_add_producer_survives_restart():
    api = MagicMock()
    api.household_id = 14
    api.create_wine.return_value = {"id": 101, "name": "G.W.M Grenache Noir"}
    pending = CardStore()
    cards = CardStore()
    handler = TelegramBotHandler(
        bot_token="t", chat_ids=["4242"], wine_cellar_api=api,
        pending_store=pending, card_store=cards,
    )
    api.list_all_wines.return_value = []
    api.list_storages.return_value = [
        {"name": "Cellar", "id": 35, "bottles": 0},
    ]
    api.web_url = "https://cellar.test"
    api.lookup_references.return_value = {"updated": False}
    await _show_card(handler)

    query = FrozenCallbackQuery(_cb("grok", barcode="_label_1"))
    tap = MagicMock()
    tap.callback_query = query
    tap.effective_chat.id = 4242
    await handler._handle_callback(tap, MagicMock())
    assert pending["_label_1"].get("await_producer") is True

    restarted = TelegramBotHandler(
        bot_token="t", chat_ids=["4242"], wine_cellar_api=api,
        pending_store=pending, card_store=cards,
    )
    assert restarted._await_producer == {}
    await restarted._unknown_text(_text_update("G.W.M"), _context())
    api.create_wine.assert_called_once()
    assert api.create_wine.call_args.args[0]["producer"] == "G.W.M"


@pytest.mark.asyncio
async def test_expired_producer_hint_does_not_hijack_search():
    api = MagicMock()
    api.household_id = 14
    api.search_wines.return_value = []
    handler = _handler(api)
    await _show_card(handler)
    card = dict(handler._label_cards["4242:7"])
    card["producer_hint_at"] = time.time() - PRODUCER_HINT_TTL - 30
    handler._label_cards["4242:7"] = card
    handler.pending_store["_label_1"]["producer_hint_at"] = (
        time.time() - PRODUCER_HINT_TTL - 30
    )

    update = _text_update("De Nuestra Bodega")
    await handler._unknown_text(update, _context())
    api.create_wine.assert_not_called()
    assert not handler.pending_store["_label_1"]["grok_merged"].get("producer")
    api.search_wines.assert_called_once_with("De Nuestra Bodega")


@pytest.mark.asyncio
async def test_just_looking_does_not_capture_later_producer():
    api = MagicMock()
    api.household_id = 14
    api.search_wines.return_value = []
    handler = _handler(api)
    await _show_card(handler)

    query = FrozenCallbackQuery(_cb("look"))
    tap = MagicMock()
    tap.callback_query = query
    tap.effective_chat.id = 4242
    await handler._handle_callback(tap, MagicMock())

    update = _text_update("De Nuestra Bodega")
    await handler._unknown_text(update, _context())
    api.create_wine.assert_not_called()
    api.search_wines.assert_called_once_with("De Nuestra Bodega")


@pytest.mark.asyncio
async def test_slash_command_and_question_are_not_producers():
    api = MagicMock()
    api.household_id = 14
    api.search_wines.return_value = []
    handler = _handler(api)
    await _show_card(handler)

    update = _text_update("/stock")
    await handler._unknown_text(update, _context())
    api.create_wine.assert_not_called()
    assert not handler.pending_store["_label_1"]["grok_merged"].get("producer")

    update = _text_update("what wines do I have")
    await handler._unknown_text(update, _context())
    api.create_wine.assert_not_called()
    assert not handler.pending_store["_label_1"]["grok_merged"].get("producer")
    api.search_wines.assert_called_with("what wines do I have")


@pytest.mark.asyncio
async def test_committed_card_does_not_capture_later_search():
    api = MagicMock()
    api.household_id = 14
    api.create_wine.return_value = {"id": 101, "name": "G.W.M Grenache Noir"}
    handler = _handler(api)
    await _show_card(handler)
    await handler._unknown_text(_text_update("G.W.M"), _context())

    query = FrozenCallbackQuery(_cb("grok", barcode="_label_1"))
    tap = MagicMock()
    tap.callback_query = query
    tap.effective_chat.id = 4242
    await handler._handle_callback(tap, MagicMock())
    api.create_wine.assert_called_once()
    api.search_wines.return_value = []

    update = _text_update("Kanonkop")
    await handler._unknown_text(update, _context())
    assert api.create_wine.call_count == 1
    api.search_wines.assert_called_once_with("Kanonkop")


def test_producer_wait_kind_requires_shown_hint():
    api = MagicMock()
    api.household_id = 14
    handler = _handler(api)
    now = time.time()
    pending = {
        "time": now, "household_id": 14, "barcode": "_label_1",
        "grok_merged": dict(MARC),
    }
    card = {"pending_key": "_label_1", "grok_data": dict(MARC)}
    assert handler._producer_wait_kind(card, pending, None, "_label_1", now) is None
    pending["missing_producer"] = True
    pending["producer_hint_at"] = now
    assert handler._producer_wait_kind(card, pending, None, "_label_1", now) == "hint"


@pytest.mark.asyncio
async def test_typed_producer_does_not_fill_another_chats_card():
    """Two chats, one household: B's typed name must not land on A's scan card."""
    api = MagicMock()
    api.household_id = 14
    api.search_wines.return_value = []
    handler = _handler(api)
    handler.chat_ids = ["4242", "9999"]
    await _show_card(handler)
    assert handler.pending_store["_label_1"].get("card_key") == "4242:7"
    assert not (handler.pending_store["_label_1"].get("grok_merged") or {}).get("producer")

    ctx = _context()
    update = _text_update("De Nuestra Bodega", chat_id=9999)
    await handler._unknown_text(update, ctx)

    api.create_wine.assert_not_called()
    pending = handler.pending_store["_label_1"]
    assert not (pending.get("grok_merged") or {}).get("producer")
    card = dict(handler._label_cards["4242:7"] or {})
    assert not (card.get("grok_data") or {}).get("producer")
    api.search_wines.assert_called_once_with("De Nuestra Bodega")


@pytest.mark.asyncio
async def test_late_ratings_keep_typed_producer_and_drop_hint():
    api = MagicMock()
    api.household_id = 14
    handler = _handler(api)
    _, status = await _show_card(handler)
    original_markup = status.edit_text.call_args.kwargs["reply_markup"]

    ctx = _context()
    await handler._unknown_text(_text_update("De Nuestra Bodega"), ctx)
    assert handler.pending_store["_label_1"]["grok_merged"]["producer"] == (
        "De Nuestra Bodega"
    )

    grok = dict(MARC)
    api.lookup_references.return_value = {
        "updated": True, "critic_score": 91, "vivino_rating": 3.9,
        "market_price": 12, "market_price_currency": "GBP",
    }
    await handler._enrich_label_card_async(status, grok, api, original_markup)

    text = status.edit_text.call_args.args[0]
    markup = status.edit_text.call_args.kwargs.get("reply_markup")
    assert "De Nuestra Bodega" in text
    assert "Who makes this?" not in text
    assert "91" in text
    labels = _card_labels(markup)
    assert ADD_TO_CELLAR in labels
    assert not any(t.startswith("Producer: G.W.M") for t in labels)
    card = dict(handler._label_cards["4242:7"] or {})
    assert (card.get("grok_data") or {}).get("producer") == "De Nuestra Bodega"
    assert not card.get("missing_producer")
    assert handler.pending_store["_label_1"]["grok_merged"]["producer"] == (
        "De Nuestra Bodega"
    )


@pytest.mark.asyncio
async def test_reply_to_other_bot_message_does_not_overwrite_it():
    api = MagicMock()
    api.household_id = 14
    handler = _handler(api)
    await _show_card(handler)

    other = MagicMock()
    other.chat_id = 4242
    other.message_id = 99
    other.edit_text = AsyncMock()
    other.from_user.is_bot = True

    ctx = _context()
    update = _text_update("De Nuestra Bodega", reply_to=other)
    await handler._unknown_text(update, ctx)

    other.edit_text.assert_not_called()
    api.create_wine.assert_not_called()
    assert handler.pending_store["_label_1"]["grok_merged"]["producer"] == (
        "De Nuestra Bodega"
    )
    text, markup = _edit_text_and_markup(ctx)
    assert "De Nuestra Bodega" in text
    assert "Who makes this?" not in text
    labels = _card_labels(markup)
    assert ADD_TO_CELLAR in labels
    ctx.bot.edit_message_text.assert_called()
    assert ctx.bot.edit_message_text.call_args.kwargs.get("message_id") == 7


@pytest.mark.asyncio
async def test_double_tap_add_after_typed_producer_creates_once():
    api = MagicMock()
    api.household_id = 14
    api.create_wine.return_value = {"id": 101, "name": "G.W.M Grenache Noir"}
    store = ClaimDict()
    handler = _handler(api, store)
    await _show_card(handler)
    await handler._unknown_text(_text_update("G.W.M"), _context())

    query = FrozenCallbackQuery(_cb("grok", barcode="_label_1"))
    tap = MagicMock()
    tap.callback_query = query
    tap.effective_chat.id = 4242
    await handler._handle_callback(tap, MagicMock())
    await handler._handle_callback(tap, MagicMock())
    api.create_wine.assert_called_once()
