"""Shelf/list reads are legible-only; taste cannot invent a cuvée.

Invented producers and wines only — nothing from a real cellar.
"""

import json
import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import requests

from integrations.grok_vision import (
    GrokVisionAPI,
    WINELIST_MISSING_VISIBLE_CONFIDENCE,
    WINELIST_READABLE_CONFIDENCE,
    _MAX_PHRASE_TOKENS,
    _PHRASE_TO_CANON,
    _fold_visible,
    _loads_json_content,
    _normalize_winelist_pick,
    _phrase_spans,
    bind_winelist_recommendation,
    build_winelist_prompt,
    build_winelist_recommend_prompt,
    drop_unreadable_winelist_rows,
    grape_style_vocabulary,
    normalize_winelist_read,
    readable_winelist_entries,
    reconcile_wine_type,
    wine_fields_consistent,
)
from integrations.telegram_bot import (
    TelegramBotHandler,
    _as_money,
    _cb,
    _is_pick,
    _wine_label,
    apply_winelist_correction,
    build_winelist_view,
    list_entry_from_cellar,
    list_entry_from_label,
    mark_owned_wines,
)
from integrations.telegram_nav import ALREADY_DONE, is_confirm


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
    assert "missing vintage alone never makes a wine partial" in prompt.lower()
    assert "15–20 words" in prompt or "15-20 word" in prompt
    assert "two sentences" in prompt
    assert '"vintage": null' in prompt
    assert '"grape": null' in prompt
    assert "visible_text is required" in prompt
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
    assert "3 wines" in text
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
    assert "I couldn't choose a pick this time" in text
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


def test_producer_plus_grape_is_readable_with_grape_as_name():
    raw = {
        "scene": "shelf",
        "wines": [
            {
                "name": "",
                "producer": NORTHRIDGE,
                "vintage": 2022,
                "grape": "Cabernet Sauvignon",
                "wine_type": "RE",
                "visible_text": "NORTHRIDGE CABERNET SAUVIGNON 2022",
                "confidence": 0.85,
                "note": "Ripe cassis on a dry finish.",
                "retail_price": 20,
            }
        ],
        "recommendation": {"name": "Northridge Cellars Cabernet Sauvignon",
                           "why": "Matches their reds."},
        "alternates": ["Northridge Cellars Cabernet Sauvignon"],
    }
    data = normalize_winelist_read(raw)
    wine = data["wines"][0]
    assert wine["legibility"] == "readable"
    assert wine["name"] == "Cabernet Sauvignon"
    assert wine["grape"] == "Cabernet Sauvignon"
    assert wine["vintage"] == 2022
    assert wine["note"] == "Ripe cassis on a dry finish."
    assert data["recommendation"] is None
    assert data["alternates"] == []
    assert readable_winelist_entries(data)[0][1] is wine


def test_sneaked_in_pick_is_dropped_even_when_the_row_is_readable():
    raw = {
        "scene": "shelf",
        "wines": [{
            "name": "",
            "producer": NORTHRIDGE,
            "vintage": 2022,
            "grape": "Cabernet Sauvignon",
            "wine_type": "RE",
            "note": "Ripe cassis.",
            "retail_price": 20,
        }],
        "recommendation": {"name": "Northridge Cellars Cabernet Sauvignon",
                           "why": "Matches their reds."},
        "alternates": ["Northridge Cellars Cabernet Sauvignon"],
    }
    data = normalize_winelist_read(raw)
    wine = data["wines"][0]
    # No visible_text and no high confidence: conservative partial.
    assert wine["legibility"] == "partial"
    assert wine["name"] == "Cabernet Sauvignon"
    assert data["recommendation"] is None
    assert data["alternates"] == []


def test_producer_without_grape_or_cuvee_is_partial():
    data = normalize_winelist_read({
        "wines": [{
            "name": "", "producer": NORTHRIDGE, "confidence": 0.4,
        }],
    })
    wine = data["wines"][0]
    assert wine["legibility"] == "partial"
    assert wine["name"] == ""
    assert wine["grape"] is None
    assert wine["vintage"] is None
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


def _completions(body, status=200, finish_reason="stop"):
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = {
        "choices": [{
            "message": {"content": json.dumps(body)},
            "finish_reason": finish_reason,
        }],
    }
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
    assert wine_fields_consistent({
        "name": "Coastal Grenache Blanc", "grape": "Grenache Blanc",
        "wine_type": "WH",
    })
    assert wine_fields_consistent({
        "name": "Coastal Cabernet Blanc", "grape": "Cabernet Blanc",
        "wine_type": "WH",
    })
    assert wine_fields_consistent({
        "name": "Syrah Viognier", "grape": "Syrah/Viognier", "wine_type": "RE",
    })
    assert wine_fields_consistent({
        "name": "Chenin Cabernet", "grape": "Chenin/Cabernet", "wine_type": "RE",
    })
    assert wine_fields_consistent({
        "name": "Red Muscat", "grape": "Muscat", "wine_type": "RE",
    })
    assert wine_fields_consistent({
        "name": "Muscat", "grape": "Muscat", "wine_type": "WH",
    })


def test_reconcile_corrects_type_instead_of_rejecting():
    entry = {"name": OLD_WALL, "grape": "Chenin Blanc", "wine_type": "RE"}
    assert not wine_fields_consistent(entry)
    reconcile_wine_type(entry)
    assert entry["wine_type"] == "WH"
    assert wine_fields_consistent(entry)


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
async def test_typed_correction_corrects_type_instead_of_rejecting():
    api = MagicMock()
    api.search_wines.return_value = []
    api.list_all_wines.return_value = []
    api.get_taste.return_value = {}
    handler = _handler(api)
    data = {
        "wines": [_readable(SUNFALL, grape="Cabernet Sauvignon", wine_type="RE")],
        "recommendation": {"index": 0, "name": SUNFALL, "why": "A red."},
        "alternates": [],
        "corrections": [],
    }
    handler._winelist_corrections["4242"] = {
        "list_key": "4242:7", "index": 0, "wrong_name": SUNFALL, "time": time.time(),
    }
    handler._winelists["4242:7"] = {
        "data": data, "time": time.time(), "api": api,
    }
    handler.set_identify_callback(lambda *a, **k: {
        "name": OLD_WALL, "producer": NORTHRIDGE,
        "grape_variety": "Chenin Blanc", "wine_type": "RE",
    })
    bot = MagicMock()
    bot.edit_message_text = AsyncMock()
    bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=11))
    update = MagicMock()
    update.effective_chat.id = 4242
    update.get_bot.return_value = bot
    status = AsyncMock()
    update.message.reply_text = AsyncMock(return_value=status)

    assert await handler._maybe_correct_winelist_text(update, OLD_WALL) is True
    assert data["wines"][0]["wine_type"] == "WH"
    assert data["wines"][0]["grape"] == "Chenin Blanc"
    assert handler._correction_for(4242) is None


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
    assert "visible_text" in payload["wines"][0]
    assert payload["corrections"] == []
    cached = handler._winelists["4242:5"]
    assert cached["intent_id"] == 4
    assert cached["api"] is api
    text = status.edit_text.call_args.args[0]
    assert "I'd go for" in text
    assert f"{NORTHRIDGE} — couldn't read the rest" in text
    assert "too blurred to read" in text


def test_card_renders_producer_plus_name_and_stars_by_index_only():
    wines = [
        _readable("Chenin Blanc", producer="Northridge Cellars"),
        _readable("Chenin Blanc", producer="Stonekiln"),
    ]
    data = {
        "scene": "shelf",
        "wines": wines,
        "recommendation": {"index": 1, "name": "Chenin Blanc", "why": "Dry."},
        "alternates": [0],
    }
    assert "Northridge Cellars" in _wine_label(wines[0])
    assert "Stonekiln" in _wine_label(wines[1])
    assert _wine_label(wines[0]) != _wine_label(wines[1])
    text, keyboard = build_winelist_view(data)
    assert "I'd go for: Stonekiln Chenin Blanc" in text
    assert "Northridge Cellars Chenin Blanc" in text
    labels = [b.text for row in keyboard.inline_keyboard for b in row]
    starred = [x for x in labels if "⭐" in x or "\u2B50" in x]
    assert len(starred) == 1
    assert "Stonekiln" in starred[0]
    assert _is_pick(wines[1], wines[1])
    assert not _is_pick(wines[0], wines[1])


def test_wine_label_does_not_repeat_producer_already_in_the_name():
    assert _wine_label(_readable(OLD_WALL)) == f"{OLD_WALL} 2021"


def test_correcting_a_duplicate_name_does_not_move_the_pick():
    data = {
        "wines": [
            _readable("Chenin Blanc", producer="Northridge Cellars"),
            _readable("Chenin Blanc", producer="Stonekiln"),
        ],
        "recommendation": {"index": 1, "name": "Chenin Blanc", "why": "Dry."},
        "alternates": [0],
        "currency": "ZAR",
    }
    entry = list_entry_from_label({
        "name": HARBOR, "producer": "Harbor Light",
        "vintage": 2019, "wine_type": "RE", "grape_variety": "Pinotage",
    })
    assert apply_winelist_correction(data, 0, entry, "Chenin Blanc")
    assert data["recommendation"]["index"] == 1
    assert data["recommendation"]["name"] == "Chenin Blanc"
    assert data["recommendation"]["why"] == "Dry."
    assert data["alternates"] == [0]
    assert data["wines"][0]["name"] == HARBOR


def test_contained_names_do_not_retarget_the_pick():
    short = "X Cellars"
    long = "X Cellars Sunfall"
    data = {
        "wines": [
            _readable(short, producer="X Cellars", grape="Chenin Blanc"),
            _readable(long, producer="X Cellars", grape="Cabernet Sauvignon",
                      wine_type="RE"),
        ],
        "recommendation": {"index": 0, "name": short, "why": "Chenin."},
        "alternates": [{"index": 1, "name": long}],
        "currency": "ZAR",
    }
    entry = list_entry_from_label({
        "name": HARBOR, "producer": "Harbor Light",
        "vintage": 2019, "wine_type": "RE", "grape_variety": "Pinotage",
    })
    assert apply_winelist_correction(data, 1, entry, long)
    assert data["recommendation"]["index"] == 0
    assert data["recommendation"]["name"] == short
    assert data["alternates"][0]["index"] == 1
    assert data["alternates"][0]["name"] == HARBOR


def test_legacy_name_match_only_when_index_is_missing():
    data = {
        "wines": [_readable(OLD_WALL), _readable(STONEKILN, producer="Stonekiln",
                                                 grape="Chardonnay", wine_type="SP")],
        "recommendation": {"name": OLD_WALL, "why": "Chenin."},
        "alternates": [OLD_WALL],
    }
    entry = list_entry_from_label({
        "name": HARBOR, "producer": "Harbor Light",
        "vintage": 2019, "wine_type": "RE", "grape_variety": "Pinotage",
    })
    assert apply_winelist_correction(data, 0, entry, OLD_WALL)
    assert data["recommendation"]["index"] == 0
    assert data["recommendation"]["name"] == HARBOR
    assert data["recommendation"]["why"] is None
    assert data["alternates"] == [0]


def test_missing_vintage_does_not_make_a_wine_partial():
    data = normalize_winelist_read({
        "wines": [{
            "name": "Old Wall",
            "producer": NORTHRIDGE,
            "grape": "Chenin Blanc",
            "visible_text": "NORTHRIDGE OLD WALL CHENIN BLANC",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    assert data["wines"][0]["legibility"] == "readable"
    assert data["wines"][0]["vintage"] is None
    assert data["wines"][0]["wine_type"] == "WH"


def test_vintage_not_in_visible_text_is_nulled():
    data = normalize_winelist_read({
        "wines": [{
            "name": "Old Wall",
            "producer": NORTHRIDGE,
            "grape": "Chenin Blanc",
            "vintage": 2018,
            "visible_text": "NORTHRIDGE OLD WALL CHENIN BLANC",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    assert data["wines"][0]["vintage"] is None
    assert data["wines"][0]["legibility"] == "readable"
    assert data["wines"][0]["grape"] == "Chenin Blanc"


def test_unread_name_words_downgrade_to_partial():
    data = normalize_winelist_read({
        "wines": [{
            "name": "Sunfall",
            "producer": NORTHRIDGE,
            "grape": "Cabernet Sauvignon",
            "visible_text": "NORTHRIDGE CHENIN",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    wine = data["wines"][0]
    assert wine["legibility"] == "partial"
    assert wine["grape"] is None
    assert wine["note"] is None


def _assert_readable(visible, name, producer=NORTHRIDGE, grape=None, **extra):
    row = {
        "name": name,
        "producer": producer,
        "grape": grape,
        "visible_text": visible,
        "confidence": extra.pop("confidence", 0.9),
        "legibility": extra.pop("legibility", "readable"),
    }
    row.update(extra)
    data = normalize_winelist_read({"wines": [row]})
    wine = data["wines"][0]
    assert wine["legibility"] == "readable", (
        f"{name!r} vs {visible!r} → {wine['legibility']}"
    )
    return wine


def test_cab_sauv_abbreviation_keeps_cabernet_sauvignon_readable():
    wine = _assert_readable(
        "NORTHRIDGE CAB SAUV", "Cabernet Sauvignon", grape="Cabernet Sauvignon",
    )
    assert wine["grape"] == "Cabernet Sauvignon"


def test_sauv_blanc_and_sb_keep_sauvignon_blanc_readable():
    _assert_readable(
        "HARBOR LIGHT SAUV BLANC", "Sauvignon Blanc",
        producer="Harbor Light", grape="Sauvignon Blanc",
    )
    _assert_readable(
        "HARBOR LIGHT SB", "Sauvignon Blanc",
        producer="Harbor Light", grape="Sauvignon Blanc",
    )
    _assert_readable(
        "HARBOR LIGHT S.B.", "Sauvignon Blanc",
        producer="Harbor Light", grape="Sauvignon Blanc",
    )


def test_syrah_visible_keeps_shiraz_name_readable():
    wine = _assert_readable(
        "NORTHRIDGE SYRAH", "Shiraz", grape="Shiraz",
    )
    assert wine["grape"] == "Shiraz"


def test_producer_plus_chenin_blanc_stays_readable():
    _assert_readable(
        "NORTHRIDGE CHENIN BLANC", "Chenin Blanc", grape="Chenin Blanc",
    )


def test_accented_producer_name_matches_with_or_without_accent():
    _assert_readable("COTEAUX NERIVE", "Nérive", producer="Coteaux")
    _assert_readable("COTEAUX NÉRIVE", "Nérive", producer="Coteaux")


def test_cap_classique_matches_mcc_abbreviation():
    wine = _assert_readable(
        "NORTHRIDGE MCC", "Cap Classique", grape="Chardonnay",
    )
    assert wine["wine_type"] == "SP"


def test_sancerre_appellation_name_stays_readable():
    _assert_readable("STONEKILN SANCERRE", "Sancerre", producer="Stonekiln")


def test_dorvelle_apostrophe_and_pinotage_stay_readable():
    _assert_readable(
        "D'ORVELLE CHENIN BLANC", "Chenin Blanc",
        producer="d'Orvelle", grape="Chenin Blanc",
    )
    _assert_readable("D'ORVELLE", "d'Orvelle", producer="d'Orvelle")
    _assert_readable(
        "HARBOR LIGHT PINOTAGE", "Pinotage",
        producer="Harbor Light", grape="Pinotage",
    )


def test_grenache_rose_is_not_inferred_as_red():
    wine = _assert_readable(
        "HARBOR LIGHT GRENACHE ROSE", "Grenache Rosé",
        producer="Harbor Light", grape="Grenache",
    )
    assert wine["wine_type"] == "RO"


def test_sparkling_markers_set_sp():
    for visible, name in (
        ("NORTHRIDGE MCC", "Cap Classique"),
        ("NORTHRIDGE CAP CLASSIQUE", "Cap Classique"),
        ("STONEKILN BRUT", "Brut"),
        ("STONEKILN CHAMPAGNE", "Champagne"),
        ("NORTHRIDGE METHODE TRADITIONNELLE", "Méthode Traditionnelle"),
        ("NORTHRIDGE METHODE TRADITIONNELLE", "Methode Traditionnelle"),
        ("NORTHRIDGE TRADITIONAL METHOD", "Traditional Method"),
    ):
        wine = _assert_readable(visible, name, producer=NORTHRIDGE)
        assert wine["wine_type"] == "SP", name


def test_invented_grape_in_producer_plus_name_is_not_shown():
    cases = (
        ("NORTHRIDGE", "Northridge Cabernet Sauvignon", "Cabernet Sauvignon"),
        ("NORTHRIDGE", "Northridge Chenin Blanc", "Chenin Blanc"),
        ("NORTHRIDGE", "Northridge Riesling", "Riesling"),
        ("NORTHRIDGE", "Northridge Malbec", "Malbec"),
        ("NORTHRIDGE", "Northridge Tempranillo", "Tempranillo"),
        ("NORTHRIDGE CHENIN BLANC", "Northridge Cabernet Sauvignon",
         "Cabernet Sauvignon"),
    )
    for visible, name, grape in cases:
        data = normalize_winelist_read({
            "wines": [{
                "name": name,
                "producer": NORTHRIDGE,
                "grape": grape,
                "visible_text": visible,
                "confidence": 0.9,
                "legibility": "readable",
            }],
        })
        wine = data["wines"][0]
        shown = (wine.get("name") or "").casefold()
        label = _wine_label(wine).casefold()
        assert wine["legibility"] == "partial", visible
        assert "cabernet" not in shown
        assert "sauvignon" not in shown
        if "CHENIN" not in visible:
            assert "chenin" not in shown
        for token in _fold_visible(grape).split():
            if token in _fold_visible(NORTHRIDGE).split():
                continue
            assert token not in shown
            assert token not in label
            assert token not in (wine.get("grape") or "").casefold()


def _vocab_display(canon: str) -> str:
    if len(canon) <= 3:
        return canon.upper()
    return " ".join(part.capitalize() for part in canon.split())


@pytest.mark.parametrize("canon", grape_style_vocabulary())
def test_printed_vocab_grape_stays_readable(canon):
    display = _vocab_display(canon)
    wine = _assert_readable(
        f"NORTHRIDGE {canon.upper()}", display, grape=display,
    )
    shown = (wine.get("name") or "").casefold()
    for token in canon.split():
        assert token in shown
    assert (wine.get("grape") or "").casefold() == display.casefold()


@pytest.mark.parametrize("canon", grape_style_vocabulary())
def test_unprinted_vocab_grape_is_never_displayed(canon):
    display = _vocab_display(canon)
    data = normalize_winelist_read({
        "wines": [{
            "name": f"Northridge {display}",
            "producer": NORTHRIDGE,
            "grape": display,
            "visible_text": "NORTHRIDGE",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    wine = data["wines"][0]
    shown = (wine.get("name") or "").casefold()
    grape_shown = (wine.get("grape") or "").casefold()
    label = _wine_label(wine).casefold()
    prod = set(_fold_visible(NORTHRIDGE).split())
    for token in canon.split():
        if token in prod:
            continue
        assert token not in shown, canon
        assert token not in grape_shown, canon
        assert token not in label, canon
    assert wine["legibility"] != "readable" or all(
        token in prod for token in canon.split()
    )


def test_smv_and_gsm_abbrev_or_expanded_stay_readable():
    for visible, name in (
        ("NORTHRIDGE SMV", "SMV"),
        ("NORTHRIDGE SMV", "Shiraz Mourvedre Viognier"),
        ("NORTHRIDGE SHIRAZ MOURVEDRE VIOGNIER", "SMV"),
        ("NORTHRIDGE GSM", "GSM"),
        ("NORTHRIDGE GSM", "Grenache Syrah Mourvedre"),
        ("NORTHRIDGE GRENACHE SYRAH MOURVEDRE", "GSM"),
    ):
        wine = _assert_readable(visible, name, grape=name)
        assert wine["grape"] == name


def test_strip_one_grape_span_does_not_eat_another():
    data = normalize_winelist_read({
        "wines": [{
            "name": "Cabernet Sauvignon Cabernet Franc",
            "producer": "Harbor Light",
            "grape": "Cabernet Sauvignon",
            "visible_text": "HARBOR CABERNET FRANC",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    wine = data["wines"][0]
    shown = wine.get("name") or ""
    assert "Franc" in shown
    assert "Sauvignon" not in shown
    assert shown.casefold().count("cabernet") == 1


def test_strip_tidies_trailing_separators():
    data = normalize_winelist_read({
        "wines": [{
            "name": "Northridge Riesling -",
            "producer": NORTHRIDGE,
            "grape": "Riesling",
            "visible_text": "NORTHRIDGE",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    wine = data["wines"][0]
    shown = wine.get("name") or ""
    assert not shown.endswith("-")
    assert "/" not in shown
    assert "riesling" not in shown.casefold()
    assert wine["legibility"] == "partial"
    assert "couldn't read the rest" in _wine_label(wine)
    slash = normalize_winelist_read({
        "wines": [{
            "name": "Northridge / Riesling",
            "producer": NORTHRIDGE,
            "grape": "Riesling",
            "visible_text": "NORTHRIDGE",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    leftover = slash["wines"][0].get("name") or ""
    assert "/" not in leftover
    assert "riesling" not in leftover.casefold()


def test_blanc_suffix_on_red_grape_is_white_and_keeps_wh():
    for name, grape, visible in (
        ("Shiraz Blanc", "Shiraz Blanc", "NORTHRIDGE SHIRAZ BLANC"),
        ("Cinsault Blanc", "Cinsault Blanc", "NORTHRIDGE CINSAULT BLANC"),
        ("Grenache Blanco", "Grenache Blanco", "NORTHRIDGE GRENACHE BLANCO"),
    ):
        assert wine_fields_consistent({
            "name": name, "grape": grape, "wine_type": "WH",
        }), name
        assert not wine_fields_consistent({
            "name": name, "grape": grape, "wine_type": "RE",
        }), name
        kept = reconcile_wine_type({
            "name": name, "grape": grape, "wine_type": "WH",
        })
        assert kept["wine_type"] == "WH", name
        wine = _assert_readable(visible, name, grape=grape)
        assert wine["wine_type"] == "WH", name
        stated = normalize_winelist_read({
            "wines": [{
                "name": name,
                "producer": NORTHRIDGE,
                "grape": grape,
                "wine_type": "WH",
                "visible_text": visible,
                "confidence": 0.9,
                "legibility": "readable",
            }],
        })
        assert stated["wines"][0]["wine_type"] == "WH", name


def test_producer_named_rose_does_not_hide_rose_in_the_name():
    wine = _assert_readable(
        "SUN ROSE GRENACHE ROSE", "Grenache Rosé",
        producer="Sun Rose", grape="Grenache",
    )
    assert wine["wine_type"] == "RO"


def test_generic_or_short_names_are_partial_unless_printed():
    for name in ("Estate", "Wine", "CX", "2021"):
        data = normalize_winelist_read({
            "wines": [{
                "name": name,
                "producer": NORTHRIDGE,
                "visible_text": "NORTHRIDGE",
                "confidence": 0.9,
                "legibility": "readable",
            }],
        })
        wine = data["wines"][0]
        assert wine["legibility"] == "partial", name
    printed = _assert_readable("NORTHRIDGE ESTATE", "Estate")
    assert printed["legibility"] == "readable"
    _assert_readable("NORTHRIDGE", NORTHRIDGE, grape=None)


def test_strip_keeps_capitals_and_accents_in_slashed_token():
    data = normalize_winelist_read({
        "wines": [{
            "name": "Northridge Shiraz/Mourvèdre",
            "producer": NORTHRIDGE,
            "grape": "Shiraz/Mourvèdre",
            "visible_text": "NORTHRIDGE SHIRAZ",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    wine = data["wines"][0]
    assert wine["name"] == "Northridge Shiraz"
    assert "mourv" not in (wine.get("name") or "").casefold()
    assert wine["wine_type"] == "RE"


def test_type_is_not_kept_from_a_stripped_grape():
    data = normalize_winelist_read({
        "wines": [{
            "name": "Northridge Riesling",
            "producer": NORTHRIDGE,
            "grape": "Riesling",
            "visible_text": "NORTHRIDGE",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    wine = data["wines"][0]
    assert wine["legibility"] == "partial"
    assert wine["wine_type"] is None
    assert wine["grape"] is None


def test_colombar_and_colombard_are_synonyms():
    _assert_readable(
        "NORTHRIDGE COLOMBAR", "Colombard", grape="Colombard",
    )
    _assert_readable(
        "NORTHRIDGE COLOMBARD", "Colombar", grape="Colombar",
    )


def test_phrase_spans_cap_at_longest_vocab_phrase():
    assert _MAX_PHRASE_TOKENS == max(
        len(phrase.split()) for phrase in _PHRASE_TO_CANON
    )
    tokens = (
        ["extra"] * 20
        + ["shiraz", "mourvedre", "viognier"]
        + ["extra"] * 20
    )
    spans = _phrase_spans(tokens)
    assert any(
        tokens[start:end] == ["shiraz", "mourvedre", "viognier"]
        for start, end, _canon in spans
    )


def test_obvious_rose_typed_red_is_corrected_to_ro():
    data = normalize_winelist_read({
        "wines": [{
            "name": "Grenache Rosé",
            "producer": "Harbor Light",
            "grape": "Grenache",
            "wine_type": "RE",
            "visible_text": "HARBOR LIGHT GRENACHE ROSE",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    assert data["wines"][0]["wine_type"] == "RO"
    assert reconcile_wine_type({
        "name": "Grenache Rosé",
        "producer": "Harbor Light",
        "grape": "Grenache",
        "wine_type": "RE",
    })["wine_type"] == "RO"


def test_producer_in_name_with_abbreviated_grape_stays_readable():
    wine = _assert_readable(
        "NORTHRIDGE CAB SAUV", "Northridge Cabernet Sauvignon",
        grape="Cabernet Sauvignon",
    )
    assert wine["grape"] == "Cabernet Sauvignon"
    assert "Cabernet" in wine["name"]
    _assert_readable(
        "NORTHRIDGE CHENIN BLANC", "Northridge Chenin Blanc",
        grape="Chenin Blanc",
    )


def test_cabernet_franc_does_not_count_as_cabernet_sauvignon():
    data = normalize_winelist_read({
        "wines": [{
            "name": "Cabernet Sauvignon",
            "producer": "Harbor Light",
            "grape": "Cabernet Sauvignon",
            "visible_text": "HARBOR CABERNET FRANC",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    wine = data["wines"][0]
    assert wine["grape"] != "Cabernet Sauvignon"
    assert "sauvignon" not in (wine.get("name") or "").casefold()
    assert wine["legibility"] == "partial"


def test_pinot_grigio_does_not_count_as_pinot_noir():
    data = normalize_winelist_read({
        "wines": [{
            "name": "Pinot Noir",
            "producer": "Harbor Light",
            "grape": "Pinot Noir",
            "visible_text": "HARBOR PINOT GRIGIO",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    wine = data["wines"][0]
    assert wine["legibility"] == "partial"
    assert "noir" not in (wine.get("name") or "").casefold()


def test_sauvignon_in_cabernet_sauvignon_is_not_sauvignon_blanc():
    data = normalize_winelist_read({
        "wines": [{
            "name": "Sauvignon Blanc",
            "producer": NORTHRIDGE,
            "grape": "Sauvignon Blanc",
            "visible_text": "NORTHRIDGE CABERNET SAUVIGNON",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    wine = data["wines"][0]
    assert wine["legibility"] == "partial"
    assert wine["grape"] != "Sauvignon Blanc"


def test_grenache_blanc_does_not_count_as_red_grenache():
    data = normalize_winelist_read({
        "wines": [{
            "name": "Grenache",
            "producer": "Harbor Light",
            "grape": "Grenache",
            "visible_text": "HARBOR GRENACHE BLANC",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    wine = data["wines"][0]
    assert wine["grape"] != "Grenache"
    assert wine["legibility"] == "partial"


def test_stated_white_is_not_overridden_by_producer_or_name_sparkling_words():
    hills = normalize_winelist_read({
        "wines": [{
            "name": "Chardonnay",
            "producer": "Champagne Hills",
            "grape": "Chardonnay",
            "wine_type": "WH",
            "visible_text": "CHAMPAGNE HILLS CHARDONNAY",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    assert hills["wines"][0]["wine_type"] == "WH"
    brut = normalize_winelist_read({
        "wines": [{
            "name": "Brut Chenin",
            "producer": NORTHRIDGE,
            "grape": "Chenin Blanc",
            "wine_type": "WH",
            "visible_text": "NORTHRIDGE BRUT CHENIN",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    assert brut["wines"][0]["wine_type"] == "WH"
    inferred = normalize_winelist_read({
        "wines": [{
            "name": "Chardonnay",
            "producer": "Champagne Hills",
            "grape": "Chardonnay",
            "visible_text": "CHAMPAGNE HILLS CHARDONNAY",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    assert inferred["wines"][0]["wine_type"] == "WH"


def test_low_confidence_with_matching_text_stays_readable():
    assert WINELIST_READABLE_CONFIDENCE == 0.45
    data = normalize_winelist_read({
        "wines": [{
            "name": "Chenin Blanc",
            "producer": NORTHRIDGE,
            "grape": "Chenin Blanc",
            "visible_text": "NORTHRIDGE CHENIN BLANC",
            "confidence": 0.4,
            "legibility": "readable",
        }],
    })
    assert data["wines"][0]["legibility"] == "readable"


def test_low_confidence_without_supporting_text_is_partial():
    data = normalize_winelist_read({
        "wines": [{
            "name": "Sunfall",
            "producer": NORTHRIDGE,
            "grape": "Cabernet Sauvignon",
            "visible_text": "NORTHRIDGE CHENIN",
            "confidence": 0.2,
            "legibility": "readable",
        }],
    })
    assert data["wines"][0]["legibility"] == "partial"


def test_missing_legibility_is_not_assumed_readable_from_a_name_alone():
    data = normalize_winelist_read({
        "wines": [{"name": "Red", "producer": "", "confidence": 0.9}],
    })
    assert data["wines"][0]["legibility"] != "readable"


def test_grape_alias_syrah_matches_shiraz_in_visible_text():
    data = normalize_winelist_read({
        "wines": [{
            "name": "Reserve",
            "producer": NORTHRIDGE,
            "grape": "Syrah",
            "visible_text": "NORTHRIDGE RESERVE SHIRAZ 2021",
            "vintage": 2021,
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    assert data["wines"][0]["grape"] == "Syrah"
    assert data["wines"][0]["vintage"] == 2021
    assert data["wines"][0]["legibility"] == "readable"


def test_visible_text_match_ignores_case_accents_and_punctuation():
    data = normalize_winelist_read({
        "wines": [{
            "name": "Chenin Blanc",
            "producer": "Coteaux",
            "grape": "Chenin Blanc",
            "visible_text": "COTEAUX — CHÉNIN-BLANC",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    assert data["wines"][0]["legibility"] == "readable"
    assert data["wines"][0]["grape"] == "Chenin Blanc"


def test_malformed_fields_are_coerced_per_field():
    data = normalize_winelist_read({
        "wines": [{
            "name": 2021,
            "producer": NORTHRIDGE,
            "grape": ["Chenin", "Blanc"],
            "visible_text": "NORTHRIDGE 2021 CHENIN BLANC",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    assert data["wines"][0]["name"] == "2021"
    assert "Chenin" in data["wines"][0]["grape"]


def test_malformed_pick_drops_the_recommendation_only():
    assert _normalize_winelist_pick({
        "recommendation": {"index": 0, "name": "X", "why": ["nope"]},
        "alternates": [1],
    }) is None
    assert _normalize_winelist_pick({
        "recommendation": {"index": 0, "name": "X", "why": "ok"},
        "alternates": "nope",
    }) is None
    clean = _normalize_winelist_pick({
        "recommendation": {"index": 0, "name": 12, "why": "ok"},
        "alternates": [2],
    })
    assert clean["recommendation"]["name"] == "12"
    assert clean["alternates"] == [2]


def test_index_name_disagreement_trusts_index_and_drops_why():
    data = {
        "wines": [_readable(OLD_WALL), _readable(HARBOR, producer="Harbor Light",
                                                 grape="Pinotage", wine_type="RE")],
    }
    bind_winelist_recommendation(data, {
        "recommendation": {"index": 0, "name": HARBOR, "why": "Smoky Pinotage."},
        "alternates": [1],
    })
    assert data["recommendation"]["index"] == 0
    assert data["recommendation"]["name"] == OLD_WALL
    assert data["recommendation"]["why"] is None


def test_cellar_match_uses_serializer_field_names():
    """WineSerializer returns grape_variety and region_name, not grape/region."""
    wine = {
        "id": 9,
        "name": "Harbor Light Pinotage 2019",
        "producer": "Harbor Light",
        "grape_variety": "Pinotage",
        "region_name": "Coastal",
        "wine_type": "RE",
        "vintage": 2019,
        "country": "ZA",
        "comment": "Dark fruit and smoke.",
        "market_price": 18,
        "market_price_currency": "ZAR",
    }
    entry = list_entry_from_cellar(wine)
    assert entry["grape"] == "Pinotage"
    assert entry["region"] == "Coastal"
    reconcile_wine_type(entry)
    assert entry["wine_type"] == "RE"


def test_partial_rows_are_not_already_owned_and_empty_label_is_not_rendered():
    data = {
        "scene": "shelf",
        "wines": [
            {
                "name": "", "producer": NORTHRIDGE, "legibility": "partial",
                "already_owned": True,
            },
            _readable(OLD_WALL),
        ],
        "recommendation": {"index": 1, "name": OLD_WALL, "why": "Dry."},
        "alternates": [],
    }
    hits = mark_owned_wines(data, [
        {"name": "Northridge Cellars Old Wall Chenin", "producer": NORTHRIDGE},
    ])
    assert data["wines"][0]["already_owned"] is False
    assert hits == 1
    text, _ = build_winelist_view(data)
    assert "You already own  —" not in text
    assert "You already own  — …" not in text
    assert NORTHRIDGE in text


def test_correction_keeps_original_price_when_currency_differs():
    data = {
        "wines": [_readable(OLD_WALL)],
        "recommendation": {"index": 0, "name": OLD_WALL, "why": "x"},
        "alternates": [],
        "currency": "ZAR",
    }
    data["wines"][0]["list_price"] = 89
    data["wines"][0]["list_price_currency"] = "ZAR"
    entry = list_entry_from_label({
        "name": HARBOR, "producer": "Harbor Light",
        "vintage": 2019, "wine_type": "RE", "grape_variety": "Pinotage",
        "list_price": 45,
    })
    entry["list_price_currency"] = "USD"
    apply_winelist_correction(data, 0, entry, OLD_WALL)
    assert data["wines"][0]["list_price"] == 89


def test_correction_replaces_price_when_currency_matches_and_in_range():
    data = {
        "wines": [_readable(OLD_WALL)],
        "recommendation": {"index": 0, "name": OLD_WALL, "why": "x"},
        "alternates": [],
        "currency": "ZAR",
    }
    data["wines"][0]["list_price"] = 89
    entry = list_entry_from_label({
        "name": HARBOR, "producer": "Harbor Light",
        "vintage": 2019, "wine_type": "RE", "grape_variety": "Pinotage",
        "list_price": 95,
    })
    apply_winelist_correction(data, 0, entry, OLD_WALL)
    assert data["wines"][0]["list_price"] == 95


def test_unreadable_empty_card_does_not_invite_typing():
    text, keyboard = build_winelist_view({
        "wines": [], "recommendation": None, "unreadable_count": 2,
        "scene": "menu",
    })
    assert "type a producer" not in text.lower()
    assert not keyboard.inline_keyboard


def test_pick_uses_json_schema():
    vision = {
        "type": "winelist",
        "scene": "shelf",
        "wines": [_readable(OLD_WALL)],
        "unreadable_count": 0,
    }
    rec = {
        "recommendation": {"index": 0, "name": OLD_WALL, "why": "Dry Chenin."},
        "alternates": [],
    }
    with patch("integrations.grok_vision.requests.post",
               side_effect=[_completions(vision), _completions(rec)]) as post:
        GrokVisionAPI("k").analyse_wine_list(b"jpeg", cellar_summary="Chenin (2)")
    schema = post.call_args_list[1].kwargs["json"]["response_format"]["json_schema"]
    assert schema["name"] == "winelist_pick"
    assert schema["strict"] is True
    vision = post.call_args_list[0].kwargs["json"]
    assert vision["max_tokens"] == 8192
    read_schema = vision["response_format"]["json_schema"]
    assert read_schema["name"] == "winelist_read"
    assert read_schema["strict"] is True
    assert "visible_text" in read_schema["schema"]["properties"]["wines"]["items"]["properties"]


def test_truncated_vision_still_returns_parsed_rows():
    vision = {
        "type": "winelist",
        "scene": "shelf",
        "wines": [_readable(OLD_WALL)],
        "unreadable_count": 0,
    }
    rec = {
        "recommendation": {"index": 0, "name": OLD_WALL, "why": "Dry."},
        "alternates": [],
    }
    with patch("integrations.grok_vision.requests.post", side_effect=[
        _completions(vision, finish_reason="length"),
        _completions(rec),
    ]):
        data = GrokVisionAPI("k").analyse_wine_list(b"jpeg")
    assert data["truncated"] is True
    assert data["wines"][0]["name"] == OLD_WALL


def test_pick_failure_keeps_the_list():
    vision = {
        "type": "winelist",
        "scene": "shelf",
        "wines": [_readable(OLD_WALL), _readable(HARBOR, producer="Harbor Light",
                                                 grape="Pinotage", wine_type="RE")],
        "unreadable_count": 0,
    }
    fail = MagicMock()
    fail.raise_for_status.side_effect = requests.HTTPError()
    with patch("integrations.grok_vision.requests.post",
               side_effect=[_completions(vision), fail]):
        data = GrokVisionAPI("k").analyse_wine_list(b"jpeg", cellar_summary="x")
    assert data["pick_failed"] is True
    assert data["recommendation"] is None
    text, _ = build_winelist_view(data)
    assert "I couldn't choose a pick this time" in text
    assert OLD_WALL in text


def _cb_update(handler, data, *, chat_id=4242, message_id=7):
    query = AsyncMock()
    query.data = data
    query.message = MagicMock()
    query.message.chat_id = chat_id
    query.message.message_id = message_id
    query.message.reply_text = AsyncMock()
    query.answer = AsyncMock()
    update = MagicMock()
    update.callback_query = query
    update.effective_chat.id = chat_id
    return update, query


@pytest.mark.asyncio
async def test_wrong_callback_opens_correction_with_cancel():
    api = MagicMock()
    handler = _handler(api)
    wines = [
        _readable("Chenin Blanc", producer="Northridge Cellars"),
        _readable("Chenin Blanc", producer="Stonekiln"),
    ]
    handler._winelists["4242:7"] = {
        "data": {
            "wines": wines,
            "recommendation": {"index": 1, "name": "Chenin Blanc", "why": "x"},
            "alternates": [],
        },
        "time": time.time(),
        "api": api,
    }
    update, query = _cb_update(handler, _cb("wlf", page=0))
    await handler._handle_callback(update, MagicMock())
    pending = handler._correction_for(4242)
    assert pending["index"] == 0
    prompt = query.message.reply_text.call_args
    assert "Northridge Cellars Chenin Blanc" in prompt.args[0]
    markup = prompt.kwargs["reply_markup"]
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert any("Cancel" in t for t in labels)
    cancel_data = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert any(
        (x or "").startswith("a:wlc") and "p:0" in (x or "")
        for x in cancel_data
    )


@pytest.mark.asyncio
async def test_cancel_drops_the_pending_correction():
    api = MagicMock()
    handler = _handler(api)
    handler._winelist_corrections["4242"] = {
        "list_key": "4242:7", "index": 0, "wrong_name": OLD_WALL, "time": time.time(),
    }
    update, query = _cb_update(handler, _cb("wlc"))
    await handler._handle_callback(update, MagicMock())
    assert handler._correction_for(4242) is None
    assert "Cancelled" in query.edit_message_text.call_args.args[0]


@pytest.mark.asyncio
async def test_cellar_match_correction_keeps_grape_and_does_not_move_pick():
    api = MagicMock()
    api.search_wines.return_value = [{
        "id": 9,
        "name": "Harbor Light Pinotage 2019",
        "producer": "Harbor Light",
        "grape_variety": "Pinotage",
        "region_name": "Coastal",
        "wine_type": "RE",
        "vintage": 2019,
        "comment": "Dark fruit.",
    }]
    api.list_all_wines.return_value = []
    api.get_taste.return_value = {}
    handler = _handler(api)
    data = {
        "wines": [
            _readable("Chenin Blanc", producer="Northridge Cellars"),
            _readable("Chenin Blanc", producer="Stonekiln"),
        ],
        "recommendation": {"index": 1, "name": "Chenin Blanc", "why": "Dry."},
        "alternates": [0],
        "corrections": [],
        "scene": "shelf",
    }
    handler._winelists["4242:7"] = {
        "data": data, "time": time.time(), "api": api, "intent_id": 3,
    }
    handler._winelist_corrections["4242"] = {
        "list_key": "4242:7", "index": 0, "wrong_name": "Chenin Blanc",
        "time": time.time(),
    }
    bot = MagicMock()
    bot.edit_message_text = AsyncMock()
    bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=11))
    update = MagicMock()
    update.effective_chat.id = 4242
    update.get_bot.return_value = bot
    status = AsyncMock()
    update.message.reply_text = AsyncMock(return_value=status)

    assert await handler._maybe_correct_winelist_text(update, "Harbor Light") is True
    assert data["wines"][0]["grape"] == "Pinotage"
    assert data["wines"][0]["region"] == "Coastal"
    assert data["recommendation"]["index"] == 1
    assert data["recommendation"]["why"] == "Dry."
    api.update_intent.assert_called_once()


@pytest.mark.asyncio
async def test_first_readable_correction_generates_a_pick():
    api = MagicMock()
    api.search_wines.return_value = []
    api.list_all_wines.return_value = []
    api.get_taste.return_value = {"summary": "Styles: White (1)"}
    handler = _handler(api)
    handler.set_identify_callback(lambda *a, **k: {
        "name": OLD_WALL, "producer": NORTHRIDGE,
        "grape_variety": "Chenin Blanc", "wine_type": "WH",
    })
    handler.set_winelist_recommend_callback(lambda data, summary: {
        "recommendation": {"index": 0, "name": OLD_WALL, "why": "Dry Chenin."},
        "alternates": [],
    })
    data = {
        "wines": [dict(SHELF["wines"][1])],
        "recommendation": None,
        "alternates": [],
        "corrections": [],
        "scene": "shelf",
    }
    handler._winelists["4242:7"] = {
        "data": data, "time": time.time(), "api": api,
    }
    handler._winelist_corrections["4242"] = {
        "list_key": "4242:7", "index": 0, "wrong_name": NORTHRIDGE,
        "time": time.time(),
    }
    bot = MagicMock()
    bot.edit_message_text = AsyncMock()
    bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=11))
    update = MagicMock()
    update.effective_chat.id = 4242
    update.get_bot.return_value = bot
    update.message.reply_text = AsyncMock(return_value=AsyncMock())

    assert await handler._maybe_correct_winelist_text(update, OLD_WALL) is True
    assert data["recommendation"]["index"] == 0
    assert data["recommendation"]["why"] == "Dry Chenin."
    posted = bot.send_message.call_args.kwargs["text"]
    assert "I'd go for" in posted


@pytest.mark.asyncio
async def test_correction_uses_originating_household_after_a_switch():
    api_home = MagicMock()
    api_home.search_wines.return_value = []
    api_home.list_all_wines.return_value = []
    api_home.get_taste.return_value = {}
    api_home.update_intent.return_value = {"id": 4}
    api_other = MagicMock()
    handler = TelegramBotHandler(
        bot_token="t", chat_ids=["4242"], wine_cellar_api=api_other,
        chat_id_to_api={"4242": api_other}, pending_store={},
    )
    handler.set_identify_callback(lambda *a, **k: {
        "name": HARBOR, "producer": "Harbor Light",
        "grape_variety": "Pinotage", "wine_type": "RE",
    })
    data = {
        "wines": [_readable(OLD_WALL)],
        "recommendation": {"index": 0, "name": OLD_WALL, "why": "x"},
        "alternates": [],
        "corrections": [],
    }
    handler._winelists["4242:7"] = {
        "data": data, "time": time.time(), "api": api_home, "intent_id": 4,
    }
    handler._winelist_corrections["4242"] = {
        "list_key": "4242:7", "index": 0, "wrong_name": OLD_WALL,
        "time": time.time(),
    }
    bot = MagicMock()
    bot.edit_message_text = AsyncMock()
    bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=11))
    update = MagicMock()
    update.effective_chat.id = 4242
    update.get_bot.return_value = bot
    update.message.reply_text = AsyncMock(return_value=AsyncMock())

    assert await handler._maybe_correct_winelist_text(update, HARBOR) is True
    api_home.update_intent.assert_called_once()
    api_other.update_intent.assert_not_called()
    api_home.search_wines.assert_called()


@pytest.mark.asyncio
async def test_failed_save_tells_the_user():
    api = MagicMock()
    api.search_wines.return_value = []
    api.list_all_wines.return_value = []
    api.get_taste.return_value = {}
    api.update_intent.side_effect = RuntimeError("cellar down")
    handler = _handler(api)
    handler.set_identify_callback(lambda *a, **k: {
        "name": HARBOR, "producer": "Harbor Light",
        "grape_variety": "Pinotage", "wine_type": "RE",
    })
    data = {
        "wines": [_readable(OLD_WALL)],
        "recommendation": {"index": 0, "name": OLD_WALL, "why": "x"},
        "alternates": [],
        "corrections": [],
    }
    handler._winelists["4242:7"] = {
        "data": data, "time": time.time(), "api": api, "intent_id": 9,
    }
    handler._winelist_corrections["4242"] = {
        "list_key": "4242:7", "index": 0, "wrong_name": OLD_WALL,
        "time": time.time(),
    }
    bot = MagicMock()
    bot.edit_message_text = AsyncMock()
    bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=11))
    update = MagicMock()
    update.effective_chat.id = 4242
    update.get_bot.return_value = bot
    update.message.reply_text = AsyncMock(return_value=AsyncMock())

    assert await handler._maybe_correct_winelist_text(update, HARBOR) is True
    posted = bot.send_message.call_args.kwargs["text"]
    assert "Couldn't save" in posted
    assert HARBOR in posted


@pytest.mark.asyncio
async def test_empty_update_intent_tells_the_user():
    api = MagicMock()
    api.search_wines.return_value = []
    api.list_all_wines.return_value = []
    api.get_taste.return_value = {}
    api.update_intent.return_value = {}
    handler = _handler(api)
    handler.set_identify_callback(lambda *a, **k: {
        "name": HARBOR, "producer": "Harbor Light",
        "grape_variety": "Pinotage", "wine_type": "RE",
    })
    data = {
        "wines": [_readable(OLD_WALL)],
        "recommendation": {"index": 0, "name": OLD_WALL, "why": "x"},
        "alternates": [],
        "corrections": [],
    }
    handler._winelists["4242:7"] = {
        "data": data, "time": time.time(), "api": api, "intent_id": 9,
    }
    handler._winelist_corrections["4242"] = {
        "list_key": "4242:7", "index": 0, "wrong_name": OLD_WALL,
        "time": time.time(),
    }
    bot = MagicMock()
    bot.edit_message_text = AsyncMock()
    bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=11))
    update = MagicMock()
    update.effective_chat.id = 4242
    update.get_bot.return_value = bot
    update.message.reply_text = AsyncMock(return_value=AsyncMock())

    assert await handler._maybe_correct_winelist_text(update, HARBOR) is True
    posted = bot.send_message.call_args.kwargs["text"]
    assert "Couldn't save" in posted


@pytest.mark.asyncio
async def test_stale_correction_cancel_does_not_clear_a_newer_pending():
    api = MagicMock()
    handler = _handler(api)
    handler._winelist_corrections["4242"] = {
        "list_key": "4242:7",
        "index": 1,
        "prompt_id": 51,
        "wrong_name": STONEKILN,
        "time": time.time(),
    }
    update, query = _cb_update(
        handler, _cb("wlc", page=0), message_id=50,
    )
    await handler._handle_callback(update, MagicMock())
    pending = handler._correction_for(4242)
    assert pending is not None
    assert pending["index"] == 1
    query.answer.assert_any_await(ALREADY_DONE)
    assert query.edit_message_text.call_args.args[0] == "Already done"


@pytest.mark.asyncio
async def test_matching_correction_cancel_clears_pending():
    api = MagicMock()
    handler = _handler(api)
    handler._winelist_corrections["4242"] = {
        "list_key": "4242:7",
        "index": 1,
        "prompt_id": 51,
        "wrong_name": STONEKILN,
        "time": time.time(),
    }
    update, query = _cb_update(
        handler, _cb("wlc", page=1), message_id=51,
    )
    await handler._handle_callback(update, MagicMock())
    assert handler._correction_for(4242) is None
    assert "Cancelled" in query.edit_message_text.call_args.args[0]


def test_out_of_range_correction_price_is_rejected():
    assert _as_money(50000) == 9999.99
    assert _as_money(50000, clamp=False) is None
    assert _as_money(9999.99) == 9999.99
    data = {
        "wines": [_readable(OLD_WALL)],
        "recommendation": {"index": 0, "name": OLD_WALL, "why": "x"},
        "alternates": [],
        "currency": "ZAR",
    }
    data["wines"][0]["list_price"] = 89
    data["wines"][0]["list_price_currency"] = "ZAR"
    entry = list_entry_from_label({
        "name": HARBOR, "producer": "Harbor Light",
        "vintage": 2019, "wine_type": "RE", "grape_variety": "Pinotage",
        "list_price": 50000,
    })
    entry["list_price_currency"] = "ZAR"
    assert entry["list_price"] is None
    apply_winelist_correction(data, 0, entry, OLD_WALL)
    assert data["wines"][0]["list_price"] == 89
    huge = list_entry_from_label({
        "name": HARBOR, "producer": "Harbor Light",
        "vintage": 2019, "wine_type": "RE", "grape_variety": "Pinotage",
    })
    huge["list_price"] = 50000.0
    huge["list_price_currency"] = "ZAR"
    apply_winelist_correction(data, 0, huge, HARBOR)
    assert data["wines"][0]["list_price"] == 89


def test_top_level_json_array_is_treated_as_the_wines_list():
    parsed = _loads_json_content(json.dumps([{
        "name": "Chenin Blanc",
        "producer": NORTHRIDGE,
        "grape": "Chenin Blanc",
        "visible_text": "NORTHRIDGE CHENIN BLANC",
        "confidence": 0.9,
        "legibility": "readable",
    }]))
    assert isinstance(parsed, dict)
    assert len(parsed["wines"]) == 1
    data = normalize_winelist_read(parsed["wines"])
    assert data["wines"][0]["legibility"] == "readable"
    rec = {
        "recommendation": {"index": 0, "name": "Chenin Blanc", "why": "Dry."},
        "alternates": [],
    }
    with patch("integrations.grok_vision.requests.post", side_effect=[
        _completions([{
            "name": "Chenin Blanc",
            "producer": NORTHRIDGE,
            "grape": "Chenin Blanc",
            "visible_text": "NORTHRIDGE CHENIN BLANC",
            "confidence": 0.9,
            "legibility": "readable",
        }]),
        _completions(rec),
    ]):
        read = GrokVisionAPI("k").analyse_wine_list(b"jpeg")
    assert read["wines"][0]["legibility"] == "readable"
    assert read["recommendation"]["index"] == 0


def test_omitted_visible_text_logs_a_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="integrations.grok_vision"):
        normalize_winelist_read({
            "wines": [{
                "name": "Chenin Blanc",
                "producer": NORTHRIDGE,
                "grape": "Chenin Blanc",
                "confidence": 0.9,
                "legibility": "readable",
            }],
        })
    assert "omitted visible_text" in caplog.text


def test_empty_visible_text_does_not_log_omitted(caplog):
    with caplog.at_level(logging.WARNING, logger="integrations.grok_vision"):
        normalize_winelist_read({
            "wines": [{
                "name": "Chenin Blanc",
                "producer": NORTHRIDGE,
                "grape": "Chenin Blanc",
                "visible_text": "",
                "confidence": 0.9,
                "legibility": "readable",
            }],
        })
    assert "omitted visible_text" not in caplog.text


def test_missing_visible_text_is_readable_only_with_high_confidence():
    assert WINELIST_MISSING_VISIBLE_CONFIDENCE == 0.75
    high = normalize_winelist_read({
        "wines": [{
            "name": "Chenin Blanc",
            "producer": NORTHRIDGE,
            "grape": "Chenin Blanc",
            "confidence": 0.9,
            "legibility": "readable",
        }],
    })
    assert high["wines"][0]["legibility"] == "readable"
    low = normalize_winelist_read({
        "wines": [{
            "name": "Chenin Blanc",
            "producer": NORTHRIDGE,
            "grape": "Chenin Blanc",
            "confidence": 0.4,
            "legibility": "readable",
        }],
    })
    assert low["wines"][0]["legibility"] == "partial"
    none = normalize_winelist_read({
        "wines": [{
            "name": "Chenin Blanc",
            "producer": NORTHRIDGE,
            "grape": "Chenin Blanc",
            "legibility": "readable",
        }],
    })
    assert none["wines"][0]["legibility"] == "partial"


def test_bound_pick_always_stores_an_index():
    data = {
        "wines": [_readable(OLD_WALL), _readable(HARBOR, producer="Harbor Light",
                                                 grape="Pinotage", wine_type="RE")],
    }
    bind_winelist_recommendation(data, {
        "recommendation": {"index": 1, "name": HARBOR, "why": "Dark."},
        "alternates": [0],
    })
    assert data["recommendation"]["index"] == 1
    assert isinstance(data["recommendation"]["index"], int)
    assert data["alternates"] == [0]

