"""Reference search identity: place-like names, retry broadening, cache slots."""

import logging
from unittest.mock import patch

import pytest
from django.urls import reverse

from wine_cellar.apps.scanner.models import (
    Household,
    HouseholdMembership,
    ServiceConfig,
)
from wine_cellar.apps.wine.grok_references import (
    _build_prompt,
    _query_terms,
    fetch_references,
)
from wine_cellar.apps.wine.identity import cache_key, name_looks_like_place
from wine_cellar.apps.wine.refcache import lookup_cached, store_cached
from wine_cellar.apps.wine.references import perform_reference_lookup


def test_place_like_name_is_a_site_not_a_cuvee():
    assert name_looks_like_place("Silvervlei")
    assert name_looks_like_place("Quarryheuwel", producer="Stone Creek")
    assert name_looks_like_place(
        "Swartland", region="Swartland", producer="Stone Creek",
    )
    assert name_looks_like_place(
        "Hillside Ridge", vineyard="Hillside Ridge", producer="Stone Creek",
    )
    assert not name_looks_like_place("Cedar Ridge")
    assert not name_looks_like_place("Meadow Estate")
    assert not name_looks_like_place("Stone Mountain Vineyards")
    assert not name_looks_like_place("Cedar Hill")
    assert not name_looks_like_place("Old Quarry Farm")
    assert not name_looks_like_place("Hillside Ridge")
    assert not name_looks_like_place("Old Vine Chenin", producer="Stone Creek")
    assert not name_looks_like_place("Night Orchard", producer="Stone Creek")
    assert not name_looks_like_place("Quarryheuwel", producer="Quarryheuwel")
    assert not name_looks_like_place("Stone Creek", producer="Stone Creek")


def test_query_puts_producer_before_a_place_name():
    terms = _query_terms("Hillside Ridge", "Stone Creek", "Shiraz", 2021)
    assert terms[0] == "Stone Creek"
    assert "Hillside Ridge" in terms
    assert "Shiraz" in terms
    assert "2021" in terms


def test_place_name_prompt_says_origin_not_cuvee():
    prompt = _build_prompt(
        "Hillside Ridge", "Stone Creek", 2021, "ZA", "Swartland", "",
        "Shiraz", "Hillside Ridge", "ZAR", "ZA", wine_type="RE",
    )
    assert (
        "Search for this exact bottle: Stone Creek Hillside Ridge Shiraz 2021"
        in prompt
    )
    assert "producer: Stone Creek" in prompt
    assert "grape: Shiraz" in prompt
    assert "name as read: Hillside Ridge (may be a vineyard/place)" in prompt
    assert "none read" not in prompt
    assert "Do not search the place name on its own" in prompt
    assert "wine type: red" in prompt


def test_distinctive_name_still_includes_producer_in_the_search_line():
    prompt = _build_prompt(
        "Old Vine Chenin", "Stone Creek", 2020, "ZA", "", "",
        "Chenin Blanc", "", "ZAR", "ZA",
    )
    assert "Stone Creek Old Vine Chenin" in prompt
    assert "2020" in prompt
    assert "not a distinctive wine cuvée" not in prompt


def test_retry_prompt_drops_vintage_and_keeps_the_name():
    first = _build_prompt(
        "Hillside Ridge", "Stone Creek", 2021, "ZA", "", "",
        "Shiraz", "Hillside Ridge", "ZAR", "ZA", attempt=1,
    )
    second = _build_prompt(
        "Hillside Ridge", "Stone Creek", None, "ZA", "", "",
        "Shiraz", "Hillside Ridge", "ZAR", "ZA", attempt=2,
    )
    assert "2021" in first
    assert "2021" not in second
    assert "broader retry" in second
    assert "Stone Creek Hillside Ridge Shiraz" in second
    assert "Hillside Ridge" in second
    assert 'Search "Stone Creek Shiraz"' not in second


@pytest.mark.django_db
def test_thin_identity_empty_cache_does_not_block_richer_lookup():
    store_cached(
        "Hillside Ridge",
        {"updated": False, "confidence": "low"},
        producer="Stone Creek", vintage=2021, currency="EUR", country="",
        grape="", empty=True,
    )
    payload, kind = lookup_cached(
        "Hillside Ridge", "Stone Creek", 2021, "EUR", "", grape="Shiraz",
    )
    assert payload is None and kind is None
    empty, empty_kind = lookup_cached(
        "Hillside Ridge", "Stone Creek", 2021, "EUR", "", grape="",
    )
    assert empty_kind == "empty_hit"
    assert cache_key(
        "Hillside Ridge", "Stone Creek", 2021, "EUR", "", grape="",
    ) != cache_key(
        "Hillside Ridge", "Stone Creek", 2021, "EUR", "", grape="Shiraz",
    )


@pytest.mark.django_db
def test_perform_lookup_passes_full_identity_to_grok(caplog):
    caplog.set_level(logging.INFO)
    grok = {
        "critic_score": 90,
        "critic_score_confidence": "high",
        "critic_score_reasoning": "A named report gave 90",
        "vivino_rating": 4.0,
        "vivino_rating_confidence": "medium",
        "vivino_rating_reasoning": "Vivino page average 4.0",
        "market_price": 18,
        "market_price_currency": "EUR",
        "market_price_confidence": "high",
        "market_price_reasoning": "Listed at three merchants",
    }
    with patch(
        "wine_cellar.apps.wine.references.fetch_references", return_value=grok,
    ) as fetch:
        result = perform_reference_lookup(
            "Hillside Ridge",
            producer="Stone Creek",
            vintage=2021,
            country="ZA",
            region="Swartland",
            grape="Shiraz",
            wine_type="RE",
        )
    assert result["updated"] is True
    kwargs = fetch.call_args.kwargs
    assert kwargs["producer"] == "Stone Creek"
    assert kwargs["grape"] == "Shiraz"
    assert kwargs["region"] == "Swartland"
    assert kwargs["country"] == "ZA"
    assert kwargs["wine_type"] == "RE"
    assert kwargs["vintage"] == 2021
    assert "producer='Stone Creek'" in caplog.text
    assert "grape='Shiraz'" in caplog.text


class _FakeResp:
    def __init__(self, body):
        self._body = body

    def raise_for_status(self):
        return None

    def json(self):
        return self._body


def _null_body():
    return {
        "output": [{
            "type": "message",
            "content": [{
                "type": "output_text",
                "text": (
                    '{"critic_score": null, "vivino_rating": null, '
                    '"market_price": null}'
                ),
            }],
        }],
    }


def _hit_body():
    return {
        "output": [{
            "type": "message",
            "content": [{
                "type": "output_text",
                "text": (
                    '{"critic_score": 91, "critic_score_confidence": "high", '
                    '"critic_score_reasoning": "A named report gave 91", '
                    '"vivino_rating": 4.0, "vivino_rating_confidence": "medium", '
                    '"vivino_rating_reasoning": "Vivino page average 4.0", '
                    '"market_price": 18, "market_price_currency": "EUR", '
                    '"market_price_confidence": "high", '
                    '"market_price_reasoning": "Listed at three merchants"}'
                ),
            }],
        }],
    }


@pytest.mark.django_db
def test_fetch_retry_rebuilds_prompt_without_vintage():
    ServiceConfig.objects.update_or_create(
        key="grok_api_key", defaults={"value": "test-key"},
    )
    prompts = []

    def fake_post(url, headers=None, json=None, timeout=None):
        prompts.append(json["input"][0]["content"])
        body = _null_body() if len(prompts) == 1 else _hit_body()
        return _FakeResp(body)

    with patch(
        "wine_cellar.apps.wine.grok_references.requests.post",
        side_effect=fake_post,
    ):
        data = fetch_references(
            "Hillside Ridge",
            producer="Stone Creek",
            vintage=2021,
            grape="Shiraz",
            country="ZA",
            region="Swartland",
            target_currency="EUR",
        )
    assert data["critic_score"] == 91
    assert len(prompts) == 2
    assert "2021" in prompts[0]
    assert (
        "Search for this exact bottle: Stone Creek Hillside Ridge Shiraz 2021"
        in prompts[0]
    )
    assert "2021" not in prompts[1].split("Identity", 1)[0]
    assert "broader retry" in prompts[1]
    assert "Hillside Ridge" in prompts[1]


@pytest.mark.django_db
def test_post_cache_hit_is_keyed_by_grape(client, django_user_model):
    household = Household.objects.create(name="Hillside")
    user = django_user_model.objects.create_user(username="look2", password="pw")
    HouseholdMembership.objects.filter(user=user).delete()
    HouseholdMembership.objects.create(user=user, household=household, role="owner")
    store_cached(
        "Hillside Ridge",
        {
            "updated": True, "confidence": "high", "critic_score": 90,
            "vivino_rating": 4.0, "category_rating": 87, "market_price": 18,
            "market_price_currency": "EUR", "details": {},
        },
        producer="Stone Creek", vintage=2021, currency="EUR", country="",
        grape="",
    )
    client.force_login(user)
    with patch("wine_cellar.apps.wine.tasks.lookup_wine_references.delay") as delay:
        delay.return_value.id = "task-rich"
        thin = client.post(
            reverse("api-reference-lookup"),
            data={
                "name": "Hillside Ridge", "producer": "Stone Creek",
                "vintage": 2021,
            },
            content_type="application/json",
        )
        rich = client.post(
            reverse("api-reference-lookup"),
            data={
                "name": "Hillside Ridge", "producer": "Stone Creek",
                "vintage": 2021, "grape": "Shiraz",
            },
            content_type="application/json",
        )
    assert thin.status_code == 200
    assert thin.json()["critic_score"] == 90
    assert rich.status_code == 202
    delay.assert_called_once()
    assert delay.call_args.kwargs["grape"] == "Shiraz"
