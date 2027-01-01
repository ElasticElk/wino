"""Shelf/list reads are legible-only; taste cannot invent a cuvée.

Invented producers and wines only — nothing from a real cellar.
"""

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import requests

from integrations.grok_vision import (
    GrokVisionAPI,
    bind_winelist_recommendation,
    build_winelist_prompt,
    build_winelist_recommend_prompt,
    drop_unreadable_winelist_rows,
    normalize_winelist_read,
    readable_winelist_entries,
    wine_fields_consistent,
)
from integrations.telegram_bot import (
    TelegramBotHandler,
    apply_winelist_correction,
    build_winelist_view,
    list_entry_from_label,
)
from integrations.telegram_nav import is_confirm


NORTHRIDGE = "Northridge Cellars"
OLD_WALL = "Northridge Cellars Old Wall Chenin"
SUNFALL = "Northridge Cellars Sunfall Cabernet"
STONEKILN = "Stonekiln Blanc de Blancs NV"
HARBOR = "Harbor Light Pinotage"


def _readable(name, producer=NORTHRIDGE, grape="Chenin Blanc", wine_type="WH",
              **extra):
    row = {
        "name": name,
        "producer": producer,
        "grape": grape,
        "vintage": 2021,
        "wine_type": wine_type,
        "legibility": "readable",
        "confidence": 0.9,
        "note": "Honeyed and dry.",
        "list_price": 89,
        "retail_price": 18,
    }
    row.update(extra)
    return row


SHELF = {
    "type": "winelist",
    "scene": "shelf",
    "currency": "ZAR",
    "wines": [
        _readable(OLD_WALL),
        {
            "name": "",
            "producer": NORTHRIDGE,
            "grape": None,
            "vintage": None,
            "wine_type": None,
            "legibility": "partial",
            "confidence": 0.4,
            "note": None,
            "list_price": 95,
            "retail_price": None,
        },
        _readable(STONEKILN, producer="Stonekiln", grape="Chardonnay",
                  wine_type="SP", vintage=None),
    ],
    "recommendation": {
        "index": 0, "name": OLD_WALL,
        "why": "You like dry Chenin at home.",
    },
    "alternates": [2],
    "unreadable_count": 1,
}


def test_read_prompt_has_no_taste_and_nulls_unseen_fields():
    prompt = build_winelist_prompt("ZAR", "ZA")
    assert "Do not recommend" in prompt
    assert "Do not use anyone's taste" in prompt
    assert "Never infer grape" in prompt
    assert '"vintage": null' in prompt
    assert '"grape": null' in prompt
    assert "legibility" in prompt
    assert "recommendation" not in prompt
    assert "they drink" not in prompt.lower()
    assert "Old Wall" not in prompt


def test_recommend_prompt_is_the_only_place_taste_appears():
    prompt = build_winelist_recommend_prompt(
        [(0, _readable(OLD_WALL))],
        "Styles: White (3)\nGrapes: Chenin Blanc (2)",
    )
    assert "Chenin Blanc (2)" in prompt
    assert OLD_WALL in prompt
    assert "Do not add wines" in prompt


def test_all_unreadable_bottles_are_counted_in_the_empty_card():
    text, keyboard = build_winelist_view({
        "wines": [], "recommendation": None, "unreadable_count": 3,
        "scene": "shelf",
    })
    assert "3 bottles" in text
    assert "couldn't read them" in text
    assert not keyboard.inline_keyboard


def test_partial_producer_shows_couldnt_read_and_is_not_the_pick():
    data = {
        **SHELF,
        "wines": [dict(w) for w in SHELF["wines"]],
        "recommendation": None,
        "alternates": [],
    }
    text, keyboard = build_winelist_view(data)
    assert f"{NORTHRIDGE} — couldn't read the rest" in text
    assert "couldn't read any of these well enough to recommend" not in text.lower()
    labels = [b.text for row in keyboard.inline_keyboard for b in row]
    assert any("couldn't read the rest" in x for x in labels)

    partial_only = {
        "scene": "shelf",
        "unreadable_count": 2,
        "wines": [dict(SHELF["wines"][1])],
        "recommendation": None,
        "alternates": [],
    }
    text, keyboard = build_winelist_view(partial_only)
    assert f"{NORTHRIDGE} — couldn't read the rest" in text
    assert "couldn't read any of these well enough to recommend" in text
    assert "I'd go for" not in text
    assert "too blurred to read" in text
    assert keyboard.inline_keyboard  # Wrong still sits on the partial row


def test_normalize_drops_a_sneaked_in_pick_and_does_not_invent_a_name():
    raw = {
        "scene": "shelf",
        "wines": [
            {
                "name": "",
                "producer": NORTHRIDGE,
                "vintage": 2022,
                "grape": "Cabernet Sauvignon",
                "wine_type": "RE",
                "note": "Ripe cassis.",
                "retail_price": 20,
            }
        ],
        "recommendation": {"name": "Northridge Cellars Cabernet Sauvignon",
                           "why": "Matches their reds."},
        "alternates": ["Northridge Cellars Cabernet Sauvignon"],
    }
    data = normalize_winelist_read(raw)
    wine = data["wines"][0]
    assert wine["legibility"] == "partial"
    assert wine["name"] == ""
    assert wine["note"] is None
    assert wine["retail_price"] is None
    assert data["recommendation"] is None
    assert data["alternates"] == []
    assert readable_winelist_entries(data) == []


def test_pick_view_ignores_a_rec_that_points_at_a_partial():
    data = {
        "scene": "shelf",
        "wines": [dict(SHELF["wines"][1]), _readable(OLD_WALL)],
        "recommendation": {"index": 0, "name": NORTHRIDGE,
                           "why": "They drink Cabernet so this must be Cabernet."},
        "alternates": [],
    }
    text, _ = build_winelist_view(data)
    assert "I'd go for" not in text
    assert "They drink Cabernet" not in text
    assert f"{NORTHRIDGE} — couldn't read the rest" in text


def test_bind_recommendation_skips_partial_rows():
    data = {
        "wines": [dict(w) for w in SHELF["wines"]],
    }
    bind_winelist_recommendation(data, {
        "recommendation": {"index": 1, "name": NORTHRIDGE, "why": "Nope."},
        "alternates": [0],
    })
    assert data["recommendation"] is None
    bind_winelist_recommendation(data, {
        "recommendation": {"index": 0, "name": OLD_WALL, "why": "Dry Chenin."},
        "alternates": [1, 2],
    })
    assert data["recommendation"]["index"] == 0
    assert data["alternates"] == [2]  # partial skipped


def test_taste_does_not_change_identification():
    """Vision payload must not include the cellar; the pick call may."""
    vision = {
        "type": "winelist",
        "scene": "shelf",
        "wines": [
            {
                "name": OLD_WALL,
                "producer": NORTHRIDGE,
                "grape": "Chenin Blanc",
                "wine_type": "WH",
                "legibility": "readable",
                "confidence": 0.85,
            },
            {
                "name": "",
                "producer": NORTHRIDGE,
                "legibility": "partial",
                "confidence": 0.3,
            },
        ],
        "unreadable_count": 0,
        "recommendation": {
            "name": SUNFALL,
            "why": "They drink Cabernet.",
        },
    }
    rec = {
        "recommendation": {"index": 0, "name": OLD_WALL, "why": "Dry Chenin."},
        "alternates": [],
    }
    posts = [
        _completions(vision),
        _completions(rec),
    ]
    with patch("integrations.grok_vision.requests.post", side_effect=posts) as post:
        data = GrokVisionAPI("k").analyse_wine_list(
            b"jpeg", cellar_summary="Styles: Red (4)\nGrapes: Cabernet Sauvignon (3)",
            target_currency="ZAR", target_country="ZA",
        )
    first, second = post.call_args_list
    vision_text = first.kwargs["json"]["messages"][0]["content"][1]["text"]
    rec_text = second.kwargs["json"]["messages"][0]["content"]
    assert "Cabernet Sauvignon (3)" not in vision_text
    assert "Styles: Red" not in vision_text
    assert any(part.get("type") == "image_url"
               for part in first.kwargs["json"]["messages"][0]["content"])
    assert "image_url" not in json.dumps(second.kwargs["json"])
    assert "Cabernet Sauvignon (3)" in rec_text
    assert data["wines"][0]["name"] == OLD_WALL
    assert data["wines"][0]["grape"] == "Chenin Blanc"
    assert data["wines"][1]["legibility"] == "partial"
    assert data["recommendation"]["name"] == OLD_WALL
    assert SUNFALL not in json.dumps(data["wines"])


def _completions(body, status=200):
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = {"choices": [{"message": {"content": json.dumps(body)}}]}
    if status >= 400:
        resp.raise_for_status.side_effect = requests.HTTPError(response=resp)
    return resp


def test_no_readable_wines_skips_the_recommend_call():
    vision = {
        "type": "winelist",
        "scene": "shelf",
        "wines": [{
            "name": "", "producer": NORTHRIDGE, "legibility": "partial",
        }],
        "unreadable_count": 0,
    }
    with patch("integrations.grok_vision.requests.post",
               return_value=_completions(vision)) as post:
        data = GrokVisionAPI("k").analyse_wine_list(
            b"jpeg", cellar_summary="Grapes: Cabernet Sauvignon (3)",
        )
    assert post.call_count == 1
    assert data["recommendation"] is None
    assert data["wines"][0]["legibility"] == "partial"


def test_unreadable_rows_are_counted_then_dropped():
    data = normalize_winelist_read({
        "wines": [
            {"name": OLD_WALL, "producer": NORTHRIDGE, "legibility": "readable"},
            {"name": "", "producer": "", "legibility": "unreadable"},
        ],
        "unreadable_count": 0,
    })
    assert data["unreadable_count"] >= 1
    drop_unreadable_winelist_rows(data)
    assert [w["name"] for w in data["wines"]] == [OLD_WALL]


def test_inconsistent_chenin_typed_as_red_is_rejected():
    assert wine_fields_consistent({
        "name": OLD_WALL, "grape": "Chenin Blanc", "wine_type": "WH",
    })
    assert not wine_fields_consistent({
        "name": OLD_WALL, "grape": "Chenin Blanc", "wine_type": "RE",
    })
    assert not wine_fields_consistent({
        "name": "Harbor Light Chenin Blanc", "wine_type": "RE",
    })
    assert wine_fields_consistent({
        "name": HARBOR, "grape": "Pinotage", "wine_type": "RE",
    })
    assert wine_fields_consistent({
        "name": STONEKILN, "grape": "Chardonnay", "wine_type": "SP",
    })


def test_correcting_the_pick_clears_the_stale_reason():
    data = {
        "wines": [dict(w) for w in SHELF["wines"]],
        "recommendation": dict(SHELF["recommendation"]),
        "alternates": [2],
        "scene": "shelf",
    }
    entry = list_entry_from_label({
        "name": HARBOR, "producer": "Harbor Light",
        "vintage": 2019, "wine_type": "RE", "grape_variety": "Pinotage",
        "region": "Coastal", "country": "ZA",
        "description": "Dark fruit and smoke.",
    })
    assert apply_winelist_correction(data, 0, entry, OLD_WALL)
    assert data["recommendation"]["name"] == HARBOR
    assert data["recommendation"]["why"] is None
    assert data["recommendation"]["index"] == 0
    assert data["wines"][0]["grape"] == "Pinotage"
    assert data["wines"][0]["region"] == "Coastal"
    assert data["wines"][0]["list_price"] == 89  # original shelf tag
    text, _ = build_winelist_view(data)
    assert HARBOR in text
    assert "You like dry Chenin" not in text
    detail, _ = build_winelist_view(data, detail_index=0, from_pick=True)
    assert HARBOR in detail
    assert "You like dry Chenin" not in detail


def test_correcting_an_alternate_renames_by_index():
    data = {
        "wines": [dict(w) for w in SHELF["wines"]],
        "recommendation": dict(SHELF["recommendation"]),
        "alternates": [2],
        "scene": "shelf",
    }
    entry = list_entry_from_label({
        "name": HARBOR, "producer": "Harbor Light",
        "vintage": 2019, "wine_type": "RE", "grape_variety": "Pinotage",
        "description": "Dark fruit and smoke.",
    })
    assert apply_winelist_correction(data, 2, entry, STONEKILN)
    assert data["recommendation"]["name"] == OLD_WALL
    assert data["alternates"] == [2]
    text, _ = build_winelist_view(data)
    assert HARBOR in text
    assert STONEKILN not in text
    assert "I'd go for" in text
    assert "You like dry Chenin" in text


def test_pages_detail_and_back_to_the_pick():
    data = {
        **SHELF,
        "wines": [dict(w) for w in SHELF["wines"]],
        "recommendation": dict(SHELF["recommendation"]),
        "alternates": [2],
    }
    pick_text, pick_kb = build_winelist_view(data)
    assert "I'd go for" in pick_text
    assert OLD_WALL in pick_text
    assert "You like dry Chenin" in pick_text
    page_text, page_kb = build_winelist_view(data, show_all=True, per_page=2)
    labels = [b.text for row in page_kb.inline_keyboard for b in row]
    assert any("Back to the pick" in x for x in labels)
    assert any("1/2" in x for x in labels)
    detail, detail_kb = build_winelist_view(data, detail_index=0, from_pick=True)
    assert OLD_WALL in detail
    assert "You like dry Chenin" in detail
    back = [b.callback_data for row in detail_kb.inline_keyboard for b in row]
    assert any(x == "a:wlp" or (x or "").startswith("a:wlp") for x in back)
    alt_detail, _ = build_winelist_view(data, detail_index=2)
    assert STONEKILN in alt_detail
    assert "You like dry Chenin" not in alt_detail


def test_wrong_on_the_list_is_a_confirm_button():
    assert is_confirm("a:wlf,p:0")
    assert is_confirm("a:wlf,p:2")


def _handler(api):
    return TelegramBotHandler(
        bot_token="t", chat_ids=["4242"], wine_cellar_api=api, pending_store={},
    )


@pytest.mark.asyncio
async def test_finish_correction_regenerates_pick_why_and_updates_intent():
    api = MagicMock()
    api.list_all_wines.return_value = []
    api.get_taste.return_value = {"summary": "Styles: White (2)"}
    api.update_intent.return_value = {"id": 9}
    handler = _handler(api)
    handler.set_winelist_pick_why_callback(
        lambda wine, summary: f"Try {wine['name']} with what you already drink."
    )
    data = {
        "wines": [dict(w) for w in SHELF["wines"]],
        "recommendation": dict(SHELF["recommendation"]),
        "alternates": [2],
        "scene": "shelf",
        "corrections": [],
    }
    handler._winelists["4242:7"] = {
        "data": data, "time": time.time(), "photo": b"jpeg", "intent_id": 9,
    }
    handler._winelist_corrections["4242"] = {
        "list_key": "4242:7", "index": 0, "wrong_name": OLD_WALL, "time": time.time(),
    }
    entry = list_entry_from_label({
        "name": HARBOR, "producer": "Harbor Light",
        "vintage": 2019, "wine_type": "RE", "grape_variety": "Pinotage",
        "description": "Dark fruit and smoke.",
    })
    bot = MagicMock()
    bot.edit_message_text = AsyncMock()
    sent = SimpleNamespace(message_id=11)
    bot.send_message = AsyncMock(return_value=sent)
    update = MagicMock()
    update.effective_chat.id = 4242
    update.get_bot.return_value = bot
    update.message.reply_text = AsyncMock()

    await handler._finish_winelist_correction(update, entry, OLD_WALL)

    assert data["recommendation"]["name"] == HARBOR
    assert "Harbor Light Pinotage" in data["recommendation"]["why"]
    assert "You like dry Chenin" not in (data["recommendation"]["why"] or "")
    api.update_intent.assert_called_once()
    changes = api.update_intent.call_args.args[1]
    assert changes["recommendation"]["name"] == HARBOR
    assert changes["corrections"][0]["old"] == OLD_WALL
    assert HARBOR in changes["corrections"][0]["new"]
    assert changes["wines"][0]["name"] == HARBOR
    posted = bot.send_message.call_args.kwargs["text"]
    assert HARBOR in posted
    assert "You like dry Chenin" not in posted


@pytest.mark.asyncio
async def test_typed_correction_rejects_inconsistent_type():
    api = MagicMock()
    api.search_wines.return_value = []
    handler = _handler(api)
    handler._winelist_corrections["4242"] = {
        "list_key": "4242:7", "index": 0, "wrong_name": SUNFALL, "time": time.time(),
    }
    handler._winelists["4242:7"] = {
        "data": {"wines": [_readable(SUNFALL, grape="Cabernet Sauvignon",
                                     wine_type="RE")]},
        "time": time.time(),
    }
    handler.set_identify_callback(lambda *a, **k: {
        "name": OLD_WALL, "producer": NORTHRIDGE,
        "grape_variety": "Chenin Blanc", "wine_type": "RE",
    })
    update = MagicMock()
    update.effective_chat.id = 4242
    status = AsyncMock()
    update.message.reply_text = AsyncMock(return_value=status)

    assert await handler._maybe_correct_winelist_text(update, OLD_WALL) is True
    assert "don't match" in status.edit_text.call_args.args[0]
    assert handler._correction_for(4242) is not None  # still pending


@pytest.mark.asyncio
async def test_second_photo_during_correction_reads_a_new_list():
    api = MagicMock()
    api.list_all_wines.return_value = []
    api.get_taste.return_value = {}
    api.record_intent.return_value = {"intent_id": 3}
    handler = _handler(api)
    handler._winelist_corrections["4242"] = {
        "list_key": "4242:7", "index": 0, "wrong_name": OLD_WALL, "time": time.time(),
    }
    handler.set_triage_callback(lambda *a, **k: {"type": "winelist"})
    handler.set_winelist_callback(lambda *a, **k: {
        "scene": "shelf",
        "wines": [_readable(STONEKILN, producer="Stonekiln", grape="Chardonnay",
                            wine_type="SP")],
        "recommendation": {"index": 0, "name": STONEKILN, "why": "A toast."},
        "alternates": [],
        "unreadable_count": 0,
    })
    update = MagicMock()
    update.effective_chat.id = 4242
    status = AsyncMock()
    status.chat_id = 4242
    status.message_id = 8
    update.message.reply_text = AsyncMock(return_value=status)

    assert await handler._maybe_correct_winelist_photo(update, b"jpeg") is True
    assert handler._correction_for(4242) is None
    text = status.edit_text.call_args.args[0]
    assert STONEKILN in text


@pytest.mark.asyncio
async def test_command_drops_a_pending_list_correction():
    handler = _handler(MagicMock())
    handler._winelist_corrections["4242"] = {
        "list_key": "4242:7", "index": 0, "wrong_name": OLD_WALL, "time": time.time(),
    }
    await handler._abandon_pending_states("4242")
    assert handler._correction_for(4242) is None


@pytest.mark.asyncio
async def test_handle_wine_list_stores_legibility_on_the_intent():
    api = MagicMock()
    api.list_all_wines.return_value = []
    api.get_taste.return_value = {"summary": "Styles: White (1)"}
    api.record_intent.return_value = {"intent_id": 4}
    handler = _handler(api)
    handler.set_winelist_callback(lambda *a, **k: {
        "scene": "shelf",
        "wines": [
            _readable(OLD_WALL),
            dict(SHELF["wines"][1]),
        ],
        "recommendation": {"index": 0, "name": OLD_WALL, "why": "Dry Chenin."},
        "alternates": [],
        "unreadable_count": 1,
    })
    status = AsyncMock()
    status.chat_id = 4242
    status.message_id = 5
    update = MagicMock()
    update.effective_chat.id = 4242

    await handler._handle_wine_list(status, b"jpeg", update=update)

    payload = api.record_intent.call_args.kwargs["payload"]
    assert payload["unreadable_count"] == 1
    assert payload["wines"][0]["legibility"] == "readable"
    assert payload["wines"][1]["legibility"] == "partial"
    assert payload["corrections"] == []
    cached = handler._winelists["4242:5"]
    assert cached["intent_id"] == 4
    text = status.edit_text.call_args.args[0]
    assert "I'd go for" in text
    assert f"{NORTHRIDGE} — couldn't read the rest" in text
    assert "too blurred to read" in text
