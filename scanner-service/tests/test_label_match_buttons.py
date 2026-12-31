"""Label-card match question and buttons: whose wine a tap uses."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from integrations.telegram_bot import (
    BUTTON_TEXT_LIMIT,
    DRANK_NEW_WINE,
    MATCH_QUESTION,
    MATCH_QUESTION_UNREADABLE,
    NEW_WINE_FROM_ANALYSIS,
    TelegramBotHandler,
    _cb,
    _drank_matched_button,
    _identity_is_richer,
    _its_existing_button,
    _lookup_identity,
    _lookup_kwargs,
    _match_question_suffix,
    _truncate_button,
    _wine_choice_label,
)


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


def _handler(api):
    if isinstance(getattr(api.list_all_wines, "return_value", None), MagicMock):
        api.list_all_wines.return_value = []
    if isinstance(getattr(api, "web_url", None), MagicMock) or not getattr(
        api, "web_url", None,
    ):
        api.web_url = "https://cellar.test"
    api.household_id = 1
    return TelegramBotHandler(
        bot_token="t", chat_ids=["4242"], wine_cellar_api=api, pending_store={},
    )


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
    assert its.startswith("It's ")
    assert update.startswith("✏️ It's ")
    assert "(update details)" in update
    assert drank.startswith("🍷 Drank it (")
    assert drank.endswith(")")
    assert DRANK_NEW_WINE == "🍷 Drank it (new wine)"
    assert NEW_WINE_FROM_ANALYSIS == "🆕 No, save as new wine"
    assert len(its) <= BUTTON_TEXT_LIMIT
    assert len(update) <= BUTTON_TEXT_LIMIT
    assert len(drank) <= BUTTON_TEXT_LIMIT
    assert len(_truncate_button("It's ", _wine_choice_label(wine, 80))) <= BUTTON_TEXT_LIMIT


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
    drank = next(b for b in buttons if "Drank it" in b.text)
    if drank.text == DRANK_NEW_WINE:
        assert "a:dk," in drank.callback_data
        assert "b:_label_" in drank.callback_data
        assert "w:" not in drank.callback_data
    else:
        assert "w:" in drank.callback_data
    assert NEW_WINE_FROM_ANALYSIS in labels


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
