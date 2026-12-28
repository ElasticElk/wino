"""Add photo (action=ap): enrich a pending scan, never erase its identity."""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from integrations.grok_vision import build_additional_label_hint
from integrations.telegram_bot import (
    DIFFERENT_BOTTLE,
    TelegramBotHandler,
    _cb,
    _clearly_different_label,
    find_existing_wines,
    merge_front_back,
)


QUATRINO = "8026856001468"

BENGUELA = {
    "type": "label",
    "name": "Benguela Cove Chardonnay",
    "producer": "Benguela Cove",
    "wine_type": "WH",
    "country": "ZA",
}

BACK_VARIETAL = {
    "type": "label",
    "name": "Chardonnay",
    "vintage": 2024,
    "abv": 13.5,
    "description": "Citrus and peach with a saline finish.",
    "region": "Walker Bay",
    "grape_variety": "Chardonnay",
}

BACK_FULL = {
    "type": "label",
    "name": "Benguela Cove Estate Reserve",
    "producer": "Benguela Cove",
    "vintage": 2024,
    "abv": 13.5,
    "wine_type": "WH",
}

HONEYCOMB = {
    "id": 88,
    "name": "M&S Honeycomb Chardonnay",
    "producer": "M&S",
    "vintage": 2025,
    "stock_count": 1,
}

SAME_CELLAR = {
    "id": 12,
    "name": "Benguela Cove Chardonnay",
    "producer": "Benguela Cove",
    "vintage": 2024,
    "stock_count": 1,
}


def _status_msg(message_id=7):
    msg = AsyncMock()
    msg.chat_id = 4242
    msg.message_id = message_id
    return msg


def _handler(api):
    if isinstance(getattr(api.list_all_wines, "return_value", None), MagicMock):
        api.list_all_wines.return_value = []
    if isinstance(getattr(api, "web_url", None), MagicMock) or not getattr(
        api, "web_url", None,
    ):
        api.web_url = "https://cellar.test"
    return TelegramBotHandler(
        bot_token="t", chat_ids=["4242"], wine_cellar_api=api, pending_store={},
    )


def _tap(handler, data):
    query = AsyncMock()
    query.data = data
    query.message = MagicMock()
    query.message.chat_id = 4242
    query.message.message_id = 7
    update = MagicMock()
    update.callback_query = query
    update.effective_chat.id = 4242
    return update, query


def _photo_update():
    status = _status_msg(8)
    update = MagicMock()
    update.effective_chat.id = 4242
    update.message.chat_id = 4242
    update.message.message_id = 9
    update.message.reply_to_message = None
    update.message.reply_text = AsyncMock(return_value=status)
    return update, status


async def _drain():
    tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    if tasks:
        await asyncio.gather(*tasks)


def _callbacks(status):
    markup = status.edit_text.call_args.kwargs.get("reply_markup")
    if markup is None:
        return []
    return [b.callback_data for row in markup.inline_keyboard for b in row]


def _front_pending(handler, api, grok=None):
    handler._create_pending(api, "_label_1")
    handler.pending_store["_label_1"].update({
        "grok_merged": dict(grok or BENGUELA),
        "photo_front": b"FRONT",
        "photo_data": b"FRONT",
        "time": time.time(),
        "household_id": 1,
        "barcode": "_label_1",
    })


# --- merge / match unit tests -------------------------------------------------


def test_merge_does_not_downgrade_specific_name_to_varietal():
    merged = merge_front_back(
        dict(BENGUELA),
        dict(BACK_VARIETAL, barcode=QUATRINO),
    )
    assert merged["name"] == "Benguela Cove Chardonnay"
    assert merged["producer"] == "Benguela Cove"
    assert merged["barcode"] == QUATRINO
    assert merged["vintage"] == 2024
    assert merged["abv"] == 13.5
    assert merged["region"] == "Walker Bay"
    assert "saline" in merged["description"]


def test_merge_keeps_producer_when_back_omits_it():
    merged = merge_front_back(
        {"name": "Benguela Cove Chardonnay", "producer": "Benguela Cove"},
        {"name": "Chardonnay", "producer": None, "abv": 13.5},
    )
    assert merged["producer"] == "Benguela Cove"
    assert merged["name"] == "Benguela Cove Chardonnay"
    assert merged["abv"] == 13.5


def test_merge_upgrades_generic_front_from_specific_back():
    merged = merge_front_back(
        {"name": "Chardonnay", "wine_type": "WH"},
        dict(BACK_FULL, barcode=QUATRINO),
    )
    assert merged["name"] == "Benguela Cove Estate Reserve"
    assert merged["producer"] == "Benguela Cove"
    assert merged["vintage"] == 2024
    assert merged["abv"] == 13.5
    assert merged["barcode"] == QUATRINO


def test_merge_keeps_estate_reserve_over_bare_grape():
    merged = merge_front_back(
        {"name": "Estate Reserve Chardonnay", "producer": "Benguela Cove"},
        {"name": "Chardonnay", "producer": "", "vintage": 2024},
    )
    assert merged["name"] == "Estate Reserve Chardonnay"
    assert merged["producer"] == "Benguela Cove"
    assert merged["vintage"] == 2024


def test_generic_back_is_not_a_different_bottle():
    assert _clearly_different_label(BENGUELA, BACK_VARIETAL) is False
    assert _clearly_different_label(
        {"name": "Chardonnay"}, BACK_FULL,
    ) is False


def test_grape_name_with_producer_conflicts_with_other_estate():
    assert _clearly_different_label(
        {"name": "Chenin Blanc", "producer": "Ken Forrester"},
        {"name": "Meerlust Rubicon", "producer": "Meerlust"},
    ) is True


def test_grape_name_with_producer_keeps_style_phrase_as_same_bottle():
    assert _clearly_different_label(
        {"name": "Chenin Blanc", "producer": "Ken Forrester"},
        {"name": "Blanc de Blancs"},
    ) is False


def test_two_specific_unrelated_names_are_different():
    assert _clearly_different_label(
        {"name": "Benguela Cove Chardonnay"},
        {"name": "Scaranto Chianti"},
    ) is True


def test_merge_keeps_grape_name_over_back_style_phrase():
    merged = merge_front_back(
        {"name": "Chenin Blanc", "producer": "Ken Forrester"},
        {"name": "Blanc de Blancs", "abv": 12.0},
    )
    assert merged["name"] == "Chenin Blanc"
    assert merged["producer"] == "Ken Forrester"
    assert merged["abv"] == 12.0


def test_benguela_does_not_match_honeycomb_chardonnay():
    hits = find_existing_wines(BENGUELA, [HONEYCOMB, SAME_CELLAR])
    assert [w["id"] for w in hits] == [12]


def test_bare_chardonnay_does_not_match_honeycomb():
    hits = find_existing_wines(
        {"name": "Chardonnay", "vintage": 2024, "abv": 13.5},
        [HONEYCOMB],
    )
    assert hits == []


def test_name_without_producer_still_rejects_unrelated_chardonnay():
    hits = find_existing_wines(
        {"name": "Benguela Cove Chardonnay"},
        [HONEYCOMB],
    )
    assert hits == []


def test_additional_label_hint_keeps_prior_identity():
    hint = build_additional_label_hint(BENGUELA)
    assert "SAME bottle" in hint
    assert "Benguela Cove Chardonnay" in hint
    assert "Chardonnay, Syrah, or Red Wine" in hint
    assert "Fill in missing details" in hint


# --- attach / ap flow ---------------------------------------------------------


@pytest.mark.asyncio
async def test_ap_back_label_with_barcode_keeps_front_identity():
    api = MagicMock()
    api.household_id = 1
    api.list_all_wines.return_value = [HONEYCOMB]
    api.lookup_barcode.return_value = []
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    seen = {}

    def analyse(photo, *args, **kwargs):
        seen["photo"] = photo
        seen["hint"] = args[2] if len(args) >= 3 else kwargs.get("hint", "")
        return dict(BACK_VARIETAL)

    handler.set_triage_callback(lambda *a, **k: {"type": "other"})
    handler.set_label_analyse_callback(analyse)
    handler.set_local_barcode_reader(lambda data: QUATRINO)
    handler._download_photo = AsyncMock(return_value=b"BACKJPEG")

    status = _status_msg()
    front_update = MagicMock()
    front_update.effective_chat.id = 4242
    await handler._handle_triage_label(
        status, dict(BENGUELA), photo_data=b"FRONT", update=front_update,
    )
    await _drain()

    tap, query = _tap(handler, _cb("ap", barcode="_label_1"))
    await handler._handle_callback(tap, MagicMock())
    query.answer.assert_awaited()
    assert handler._await_side_photo["4242"]["barcode"] == "_label_1"

    photo_update, attach_status = _photo_update()
    await handler._handle_photo_body(photo_update, MagicMock())

    pending = handler.pending_store["_label_1"]
    merged = pending["grok_merged"]
    assert merged["name"] == "Benguela Cove Chardonnay"
    assert merged["producer"] == "Benguela Cove"
    assert merged["barcode"] == QUATRINO
    assert merged["vintage"] == 2024
    assert merged["abv"] == 13.5
    assert pending["photo_front"] == b"FRONT"
    assert pending["photo_back"] == b"BACKJPEG"
    assert seen["photo"] == b"BACKJPEG"
    assert "Benguela Cove Chardonnay" in (seen.get("hint") or "")

    text = attach_status.edit_text.call_args.args[0]
    assert "Honeycomb" not in text
    assert "Benguela Cove" in text
    assert "w:88" not in "".join(_callbacks(attach_status))
    assert find_existing_wines(merged, [HONEYCOMB]) == []


@pytest.mark.asyncio
async def test_ap_back_label_without_barcode_keeps_front_identity():
    api = MagicMock()
    api.household_id = 1
    api.list_all_wines.return_value = [HONEYCOMB]
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    handler.set_label_analyse_callback(lambda *a, **k: dict(BACK_VARIETAL))
    _front_pending(handler, api)
    status = _status_msg()
    update = MagicMock()
    update.effective_chat.id = 4242

    await handler._attach_side_photo(status, "_label_1", b"BACK", update)

    pending = handler.pending_store["_label_1"]
    merged = pending["grok_merged"]
    assert merged["name"] == "Benguela Cove Chardonnay"
    assert merged["producer"] == "Benguela Cove"
    assert not str(merged.get("barcode") or "").strip()
    assert merged["vintage"] == 2024
    assert merged["abv"] == 13.5
    assert pending["photo_back"] == b"BACK"
    text = status.edit_text.call_args.args[0]
    assert "Honeycomb" not in text
    assert "w:88" not in "".join(_callbacks(status))


@pytest.mark.asyncio
async def test_ap_upgrades_generic_front_from_specific_back():
    api = MagicMock()
    api.household_id = 1
    api.list_all_wines.return_value = []
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    handler.set_label_analyse_callback(lambda *a, **k: dict(BACK_FULL))
    _front_pending(handler, api, grok={"type": "label", "name": "Chardonnay"})
    status = _status_msg()
    update = MagicMock()
    update.effective_chat.id = 4242

    await handler._attach_side_photo(
        status, "_label_1", b"BACK", update, detected=QUATRINO,
    )

    merged = handler.pending_store["_label_1"]["grok_merged"]
    assert merged["name"] == "Benguela Cove Estate Reserve"
    assert merged["producer"] == "Benguela Cove"
    assert merged["vintage"] == 2024
    assert merged["abv"] == 13.5
    assert merged["barcode"] == QUATRINO


@pytest.mark.asyncio
async def test_decoded_barcode_does_not_swap_front_to_varietal_name():
    """Storing the back-label barcode on the pending scan used to make the
    front look like a back label, so merge kept Grok's grape-only name."""
    api = MagicMock()
    api.household_id = 1
    api.list_all_wines.return_value = [HONEYCOMB]
    api.lookup_barcode.return_value = []
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    handler.set_label_analyse_callback(lambda *a, **k: dict(BACK_VARIETAL))
    _front_pending(handler, api)
    status = _status_msg()
    update = MagicMock()
    update.effective_chat.id = 4242

    await handler._attach_side_photo(
        status, "_label_1", b"BACK", update, detected=QUATRINO,
    )

    merged = handler.pending_store["_label_1"]["grok_merged"]
    assert merged["name"] == "Benguela Cove Chardonnay"
    assert merged["producer"] == "Benguela Cove"
    assert merged["barcode"] == QUATRINO
    text = status.edit_text.call_args.args[0]
    assert "Honeycomb" not in text


@pytest.mark.asyncio
async def test_add_after_merged_back_label_saves_barcode_not_honeycomb():
    api = MagicMock()
    api.household_id = 1
    api.list_all_wines.return_value = [HONEYCOMB]
    api.create_wine.return_value = {
        "id": 200, "name": "Benguela Cove Chardonnay",
    }
    api.list_storages.return_value = [{"name": "Cellar", "drawers": 0}]
    api.add_stock.return_value = {"stock_count": 1, "item_id": 1}
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    handler.set_label_analyse_callback(
        lambda *a, **k: dict(BACK_VARIETAL, barcode=QUATRINO),
    )
    _front_pending(handler, api)
    status = _status_msg()
    update = MagicMock()
    update.effective_chat.id = 4242
    await handler._attach_side_photo(
        status, "_label_1", b"BACK", update, detected=QUATRINO,
    )

    tap, query = _tap(handler, _cb("grok", barcode="_label_1"))
    await handler._handle_callback(tap, MagicMock())
    api.create_wine.assert_called_once()
    created = api.create_wine.call_args.args[0]
    assert created["name"] == "Benguela Cove Chardonnay"
    assert created["producer"] == "Benguela Cove"
    assert created["barcode"] == QUATRINO
    api.remove_stock.assert_not_called()


@pytest.mark.asyncio
async def test_barcode_first_pending_then_side_photo_keeps_identity():
    api = MagicMock()
    api.household_id = 1
    api.list_all_wines.return_value = []
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    handler.set_label_analyse_callback(lambda *a, **k: dict(BACK_VARIETAL))
    handler._create_pending(api, QUATRINO)
    handler._update_pending(
        api, QUATRINO,
        grok_merged=dict(BENGUELA),
        photo_front=b"FRONT",
        photo_data=b"FRONT",
    )
    status = _status_msg()
    update = MagicMock()
    update.effective_chat.id = 4242

    await handler._attach_side_photo(
        status, QUATRINO, b"BACK", update, detected=QUATRINO,
    )

    merged = handler._get_pending(api, QUATRINO)["grok_merged"]
    assert merged["name"] == "Benguela Cove Chardonnay"
    assert merged["producer"] == "Benguela Cove"
    assert merged["barcode"] == QUATRINO
    assert merged["abv"] == 13.5


@pytest.mark.asyncio
async def test_conflicting_estate_photo_asks_instead_of_overwriting():
    api = MagicMock()
    api.household_id = 1
    api.list_all_wines.return_value = []
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    handler.set_label_analyse_callback(lambda *a, **k: {
        "type": "label",
        "name": "Meerlust Rubicon",
        "producer": "Meerlust",
        "wine_type": "RE",
    })
    _front_pending(handler, api, grok={
        "type": "label",
        "name": "Chenin Blanc",
        "producer": "Ken Forrester",
        "wine_type": "WH",
    })
    status = _status_msg()
    update = MagicMock()
    update.effective_chat.id = 4242
    update.message.reply_text = AsyncMock()

    await handler._attach_side_photo(status, "_label_1", b"BACK", update)

    text = status.edit_text.call_args.args[0]
    assert text == DIFFERENT_BOTTLE
    pending = handler.pending_store["_label_1"]["grok_merged"]
    assert pending["name"] == "Chenin Blanc"
    assert pending["producer"] == "Ken Forrester"
    assert pending.get("photo_back") is None


@pytest.mark.asyncio
async def test_style_phrase_back_label_keeps_grape_name():
    api = MagicMock()
    api.household_id = 1
    api.list_all_wines.return_value = []
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    handler.set_label_analyse_callback(lambda *a, **k: {
        "type": "label", "name": "Blanc de Blancs", "abv": 12.0,
    })
    _front_pending(handler, api, grok={
        "type": "label",
        "name": "Chenin Blanc",
        "producer": "Ken Forrester",
        "wine_type": "WH",
    })
    status = _status_msg()
    update = MagicMock()
    update.effective_chat.id = 4242

    await handler._attach_side_photo(status, "_label_1", b"BACK", update)

    merged = handler.pending_store["_label_1"]["grok_merged"]
    assert merged["name"] == "Chenin Blanc"
    assert merged["producer"] == "Ken Forrester"
    assert merged["abv"] == 12.0
    text = status.edit_text.call_args.args[0]
    assert text != DIFFERENT_BOTTLE
    assert "Chenin Blanc" in text


@pytest.mark.asyncio
async def test_fix_details_still_opens_after_add_photo_merge():
    api = MagicMock()
    api.household_id = 1
    api.list_all_wines.return_value = []
    api.lookup_references.return_value = {"updated": False}
    handler = _handler(api)
    handler.set_label_analyse_callback(lambda *a, **k: dict(BACK_VARIETAL))
    _front_pending(handler, api)
    status = _status_msg()
    update = MagicMock()
    update.effective_chat.id = 4242
    await handler._attach_side_photo(status, "_label_1", b"BACK", update)

    tap, query = _tap(handler, _cb("fx", barcode="_label_1"))
    await handler._handle_callback(tap, MagicMock())
    session = handler._fix_flow().get_session(4242)
    assert session["barcode"] == "_label_1"
    pending = handler.pending_store["_label_1"]
    assert pending["grok_merged"]["name"] == "Benguela Cove Chardonnay"
    query.edit_message_text.assert_awaited()
