"""Quick-read identity matching and the operator switch."""

import asyncio
import inspect
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from integrations.label_identity import identities_match
from integrations.telegram_bot import (
    READING_HEADER,
    TelegramBotHandler,
    _merge_analysis_onto_committed,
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


def test_committed_merge_never_swaps_the_bottle():
    saved = {"name": "Shiraz", "producer": "Mischa", "vintage": 2021}
    same = _merge_analysis_onto_committed(
        saved, {**saved, "description": "Red berries.", "wine_type": "RE"},
    )
    assert same["description"] == "Red berries."
    swapped = _merge_analysis_onto_committed(
        saved, {"name": "Cabernet", "producer": "Other", "vintage": 2019, "abv": 13.5},
    )
    assert swapped["name"] == "Shiraz" and swapped["producer"] == "Mischa"
    assert swapped["vintage"] == 2021
    assert swapped["abv"] == 13.5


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


def test_reading_header_is_a_progress_line():
    assert "Reading the label" in READING_HEADER
