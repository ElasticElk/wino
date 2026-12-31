"""Quick-read identity matching and the operator switch."""

import asyncio
import inspect
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from integrations.label_identity import identities_match
from integrations.telegram_bot import (
    ADD_TO_CELLAR,
    READING_HEADER,
    TelegramBotHandler,
)
from integrations.wine_cellar_api import WineCellarAPI


def test_identities_match_is_strict_on_producer_name_vintage():
    a = {"name": "Shiraz Estate Wine", "producer": "Mischa", "vintage": 2021}
    assert identities_match(a, {"name": "shiraz estate wine", "producer": "MISCHA", "vintage": "2021"})
    assert not identities_match(a, {**a, "vintage": 2020})
    assert not identities_match(a, {**a, "producer": "Other"})
    assert not identities_match(a, {**a, "name": "Cabernet"})
    assert not identities_match(a, {"name": "Shiraz Estate Wine", "producer": "", "vintage": 2021})
    assert not identities_match({"name": ""}, {"name": ""})
    assert identities_match(
        {"name": "Chenin", "producer": "", "vintage": None},
        {"name": "chenin", "producer": "", "vintage": None},
    )


def test_lookup_polls_every_second_by_default():
    params = inspect.signature(WineCellarAPI.lookup_references).parameters
    assert params["poll_seconds"].default == 1
    assert params["wait_seconds"].default == 120
    refresh = inspect.signature(WineCellarAPI.refresh_references).parameters
    assert refresh["poll_seconds"].default == 5


def test_operator_switch_turns_the_quick_read_off():
    handler = TelegramBotHandler(
        bot_token="t", chat_ids=["1"], wine_cellar_api=MagicMock(), pending_store={},
    )
    handler.set_identity_callback(lambda *a, **k: {"type": "label", "name": "X"})
    assert handler._fast_refs_enabled() is True
    handler.set_flags({"label_fast_refs": "off"})
    assert handler._fast_refs_enabled() is False
    handler.set_flags({"label_fast_refs": "on"})
    assert handler._fast_refs_enabled() is True
    handler.set_identity_callback(None)
    assert handler._fast_refs_enabled() is False


@pytest.mark.asyncio
async def test_analysis_first_does_not_wait_for_the_quick_read():
    api = MagicMock()
    api.lookup_references.return_value = {"updated": False}
    handler = TelegramBotHandler(
        bot_token="t", chat_ids=["1"], wine_cellar_api=api, pending_store={},
    )
    handler.set_identity_callback(
        lambda *a, **k: (time.sleep(0.4), {"type": "label", "name": "Slow"})[1]
    )
    t0 = time.monotonic()
    result, lookup_task, _, timings = await handler._triage_with_early_refs(
        b"img", "ZAR", "ZA", api, t0,
        lambda: {"type": "label", "name": "Shiraz", "producer": "Mischa"},
    )
    elapsed = time.monotonic() - t0
    assert result["name"] == "Shiraz"
    assert elapsed < 0.2
    assert timings["mode"] == "fast"
    leftover = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    for task in leftover:
        task.cancel()
    if leftover:
        await asyncio.gather(*leftover, return_exceptions=True)


@pytest.mark.asyncio
async def test_classic_mode_does_not_start_lookup_before_the_card():
    api = MagicMock()
    handler = TelegramBotHandler(
        bot_token="t", chat_ids=["1"], wine_cellar_api=api, pending_store={},
    )
    handler.set_flags({"label_fast_refs": "off"})
    handler.set_identity_callback(lambda *a, **k: {"type": "label", "name": "X"})
    result, lookup_task, identity, timings = await handler._triage_with_early_refs(
        b"img", "ZAR", "ZA", api, 0.0,
        lambda: {"type": "label", "name": "Shiraz", "producer": "Mischa"},
    )
    assert result["name"] == "Shiraz"
    assert lookup_task is None
    assert timings["mode"] == "classic"


@pytest.mark.asyncio
async def test_mismatch_drops_the_quick_lookup_and_does_not_paint_it():
    api = MagicMock()
    api.lookup_references.return_value = {"updated": False}
    api.list_all_wines.return_value = []
    handler = TelegramBotHandler(
        bot_token="t", chat_ids=["1"], wine_cellar_api=api, pending_store={},
    )
    status = AsyncMock()
    status.chat_id = 1
    status.message_id = 9
    timings = {"t0": 0.0}
    identity = {"name": "Wrong Wine", "producer": "Other", "vintage": 2010}
    analysis = {
        "type": "label", "name": "Shiraz Estate Wine", "producer": "Mischa",
        "vintage": 2021,
    }
    done = asyncio.get_event_loop().create_future()
    done.set_result({
        "updated": True, "critic_score": 99, "vivino_rating": 4.9,
    })
    await handler._attach_or_apply_lookup(
        status, analysis, api, "", None, "_label_1",
        done, identity, timings,
    )
    await asyncio.sleep(0)
    tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    if tasks:
        await asyncio.gather(*tasks)
    assert timings["identity_match"] == "no"
    painted = " ".join(str(c.args[0]) for c in status.edit_text.call_args_list)
    assert "99" not in painted


@pytest.mark.asyncio
async def test_mismatch_with_empty_lookup_still_searches_the_real_wine():
    api = MagicMock()
    api.lookup_references.return_value = {
        "updated": True, "critic_score": 88, "vivino_rating": 4.0,
    }
    api.list_all_wines.return_value = []
    handler = TelegramBotHandler(
        bot_token="t", chat_ids=["1"], wine_cellar_api=api, pending_store={},
    )
    status = AsyncMock()
    status.chat_id = 1
    status.message_id = 9
    analysis = {
        "type": "label", "name": "Shiraz Estate Wine", "producer": "Mischa",
        "vintage": 2021,
    }
    done = asyncio.get_event_loop().create_future()
    done.set_result({"updated": False})
    await handler._attach_or_apply_lookup(
        status, analysis, api, "", None, "_label_1",
        done, {"name": "Wrong", "producer": "Other", "vintage": 2010},
        {"t0": 0.0},
    )
    tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    if tasks:
        await asyncio.gather(*tasks)
    assert api.lookup_references.called
    assert api.lookup_references.call_args.args[0] == "Shiraz Estate Wine"


@pytest.mark.asyncio
async def test_quick_identity_missing_producer_redoes_with_analysis():
    api = MagicMock()
    api.lookup_references.return_value = {
        "updated": True, "critic_score": 88, "vivino_rating": 4.0,
    }
    api.list_all_wines.return_value = []
    handler = TelegramBotHandler(
        bot_token="t", chat_ids=["1"], wine_cellar_api=api, pending_store={},
    )
    status = AsyncMock()
    status.chat_id = 1
    status.message_id = 9
    analysis = {
        "type": "label", "name": "Hillside Ridge", "producer": "Stone Creek",
        "vintage": 2021, "grape_variety": "Shiraz", "region": "Swartland",
        "country": "ZA",
    }
    done = asyncio.get_event_loop().create_future()
    done.set_result({"updated": False})
    await handler._attach_or_apply_lookup(
        status, analysis, api, "", None, "_label_1",
        done, {"name": "Hillside Ridge", "producer": "", "vintage": 2021},
        {"t0": 0.0},
    )
    tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    if tasks:
        await asyncio.gather(*tasks)
    assert api.lookup_references.called
    args, kwargs = api.lookup_references.call_args
    assert args[0] == "Hillside Ridge"
    assert args[1] == "Stone Creek"
    assert kwargs.get("grape") == "Shiraz"
    assert kwargs.get("region") == "Swartland"


@pytest.mark.asyncio
async def test_all_null_quick_lookup_redoes_when_analysis_adds_grape():
    api = MagicMock()
    api.lookup_references.return_value = {
        "updated": True, "critic_score": 90, "vivino_rating": 4.1,
    }
    api.list_all_wines.return_value = []
    handler = TelegramBotHandler(
        bot_token="t", chat_ids=["1"], wine_cellar_api=api, pending_store={},
    )
    status = AsyncMock()
    status.chat_id = 1
    status.message_id = 9
    thin = {
        "name": "Hillside Ridge", "producer": "Stone Creek", "vintage": 2021,
    }
    analysis = {
        "type": "label", **thin, "grape_variety": "Shiraz", "region": "Swartland",
        "country": "ZA",
    }
    done = asyncio.get_event_loop().create_future()
    done.set_result({"updated": False})
    await handler._attach_or_apply_lookup(
        status, analysis, api, "", None, "_label_1",
        done, thin, {"t0": 0.0},
    )
    tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    if tasks:
        await asyncio.gather(*tasks)
    assert api.lookup_references.called
    kwargs = api.lookup_references.call_args.kwargs
    assert kwargs.get("grape") == "Shiraz"
    assert kwargs.get("region") == "Swartland"


@pytest.mark.asyncio
async def test_committed_all_null_redoes_with_richer_live_identity():
    api = MagicMock()
    api.household_id = 1
    api.lookup_references.return_value = {
        "updated": True, "critic_score": 90, "vivino_rating": 4.1,
        "details": {
            "critic_score": {"value": 90, "confidence": "high"},
            "vivino_rating": {"value": 4.1, "confidence": "high"},
        },
    }
    api.apply_references.return_value = {"updated": True}
    handler = TelegramBotHandler(
        bot_token="t", chat_ids=["1"], wine_cellar_api=api, pending_store={},
    )
    status = AsyncMock()
    status.chat_id = 1
    status.message_id = 9
    thin = {
        "name": "Hillside Ridge", "producer": "Stone Creek", "vintage": 2021,
    }
    live = {
        "type": "label", **thin, "grape_variety": "Shiraz", "region": "Swartland",
        "country": "ZA",
    }
    handler._label_cards["1:9"] = {
        "committed": True, "wine_id": 5, "pending_key": "_label_1",
        "grok_data": live, "item_id": 11, "wine_name": "Hillside Ridge",
        "drunk": False, "stock_count": 1,
    }
    handler.pending_store["_label_1"] = {
        "grok_merged": live, "committed": True, "wine_id": 5,
        "household_id": 1, "barcode": "_label_1", "time": time.time(),
    }
    done = asyncio.get_event_loop().create_future()
    done.set_result({"updated": False})
    await handler._attach_or_apply_lookup(
        status, live, api, "", None, "_label_1",
        done, thin, {"t0": 0.0},
    )
    tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    if tasks:
        await asyncio.gather(*tasks)
    assert api.lookup_references.called
    kwargs = api.lookup_references.call_args.kwargs
    assert kwargs.get("grape") == "Shiraz"
    assert kwargs.get("region") == "Swartland"
    api.apply_references.assert_called()
    assert api.apply_references.call_args.args[0] == 5


@pytest.mark.asyncio
async def test_identity_preview_is_read_only():
    handler = TelegramBotHandler(
        bot_token="t", chat_ids=["1"], wine_cellar_api=MagicMock(), pending_store={},
    )
    status = AsyncMock()
    status.chat_id = 1
    status.message_id = 4
    await handler._show_identity_preview(status, {
        "type": "label", "name": "Shiraz Estate Wine", "producer": "Mischa",
        "vintage": 2021,
    })
    kwargs = status.edit_text.call_args.kwargs
    assert kwargs.get("reply_markup") is None
    text = status.edit_text.call_args.args[0]
    assert "Reading the label" in text
    assert ADD_TO_CELLAR not in text
    assert "Drank this" not in text
    assert handler.pending_store == {}
    assert handler._label_cards["1:4"].get("preview") is True
    assert "pending_key" not in handler._label_cards["1:4"]


def test_reading_header_is_a_progress_line():
    assert "Reading the label" in READING_HEADER
