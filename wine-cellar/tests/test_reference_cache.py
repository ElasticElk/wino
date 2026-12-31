"""Shared reference-lookup cache: identity, TTL, currency, empty vs failure."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.db import IntegrityError
from django.urls import reverse
from django.utils import timezone

from wine_cellar.apps.scanner.models import Household, HouseholdMembership
from wine_cellar.apps.wine.identity import cache_key, fold_identity
from wine_cellar.apps.wine.models import ReferenceLookupCache
from wine_cellar.apps.wine.refcache import (
    EMPTY_TTL,
    FAILURE_TTL,
    HIT_TTL,
    PARTIAL_TTL,
    lookup_cached,
    store_cached,
)
from wine_cellar.apps.wine.references import perform_reference_lookup

URL = "api-reference-lookup"

HIT = {
    "updated": True,
    "confidence": "high",
    "critic_score": 92,
    "vivino_rating": 4.1,
    "category_rating": 89,
    "market_price": 240.0,
    "market_price_currency": "ZAR",
    "details": {},
}


@pytest.fixture
def household(db):
    return Household.objects.create(name="Hillside")


@pytest.fixture
def user(db, django_user_model, household):
    u = django_user_model.objects.create_user(username="look", password="pw")
    HouseholdMembership.objects.filter(user=u).delete()
    HouseholdMembership.objects.create(user=u, household=household, role="owner")
    return u


def test_fold_and_cache_key_are_strict_on_missing_fields():
    assert fold_identity("Bosman Family Vineyards") == "bosman family vineyards"
    a = cache_key("Old Vine Chenin", "Bosman", 2020, "ZAR", "ZA")
    b = cache_key("old-vine chenin", "BOSMAN", "2020", "zar", "za")
    assert a == b
    assert cache_key("Old Vine Chenin", "Bosman", None, "ZAR", "ZA") != a
    assert cache_key("Old Vine Chenin", "", 2020, "ZAR", "ZA") != a
    assert cache_key("Old Vine Chenin", "Bosman", 2020, "GBP", "ZA") != a
    assert cache_key("Old Vine Chenin", "Bosman", 2020, "ZAR", "GB") != a
    thin = cache_key(
        "Hillside Ridge", "Stone Creek", 2021, "ZAR", "ZA", grape="",
    )
    rich = cache_key(
        "Hillside Ridge", "Stone Creek", 2021, "ZAR", "ZA", grape="Shiraz",
    )
    assert thin != rich
    assert cache_key(
        "Hillside Ridge", "Stone Creek", 2021, "ZAR", "ZA", region="Swartland",
    ) != thin


@pytest.mark.django_db
def test_hit_is_reused_for_seven_days_then_refreshed():
    store_cached(
        "Old Vine Chenin", HIT, producer="Bosman", vintage=2020,
        currency="EUR", country="",
    )
    payload, kind = lookup_cached(
        "old vine chenin", "bosman", 2020, "EUR", "",
    )
    assert kind == "hit"
    assert payload["critic_score"] == 92
    row = ReferenceLookupCache.objects.get()
    row.expires_at = timezone.now() - timedelta(seconds=1)
    row.save()
    assert lookup_cached("Old Vine Chenin", "Bosman", 2020, "EUR", "") == (None, None)


@pytest.mark.django_db
def test_empty_and_failure_expire_sooner_than_hits():
    store_cached(
        "Unknown", {"updated": False}, producer="X", vintage=2019,
        currency="EUR", country="", empty=True,
    )
    store_cached(
        "Broken", {"updated": False, "error": "Grok request failed"},
        producer="Y", vintage=2018, currency="EUR", country="", failed=True,
    )
    empty = ReferenceLookupCache.objects.get(
        key=cache_key("Unknown", "X", 2019, "EUR", ""),
    )
    failed = ReferenceLookupCache.objects.get(
        key=cache_key("Broken", "Y", 2018, "EUR", ""),
    )
    now = timezone.now()
    assert EMPTY_TTL < HIT_TTL and FAILURE_TTL < EMPTY_TTL
    assert abs((empty.expires_at - now - EMPTY_TTL).total_seconds()) < 5
    assert abs((failed.expires_at - now - FAILURE_TTL).total_seconds()) < 5
    _, kind = lookup_cached("Unknown", "X", 2019, "EUR", "")
    assert kind == "empty_hit"


@pytest.mark.django_db
def test_partial_hits_expire_sooner_than_full_hits():
    store_cached(
        "Estate",
        {
            "updated": True, "critic_score": None, "vivino_rating": None,
            "market_price": 18.0, "market_price_currency": "EUR",
        },
        producer="Mischa", vintage=2021, currency="EUR", country="",
    )
    row = ReferenceLookupCache.objects.get()
    now = timezone.now()
    assert PARTIAL_TTL < HIT_TTL
    assert abs((row.expires_at - now - PARTIAL_TTL).total_seconds()) < 5


@pytest.mark.django_db
def test_store_cached_retries_after_integrity_error():
    calls = {"n": 0}
    real = ReferenceLookupCache.objects.update_or_create

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise IntegrityError("duplicate key")
        return real(*a, **k)

    with patch.object(
        ReferenceLookupCache.objects, "update_or_create", side_effect=flaky,
    ):
        store_cached(
            "Estate", HIT, producer="Mischa", vintage=2021,
            currency="EUR", country="",
        )
    assert calls["n"] == 2
    assert ReferenceLookupCache.objects.count() == 1


@pytest.mark.django_db
def test_perform_lookup_stores_and_reuses_without_a_second_grok_call():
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
        first = perform_reference_lookup("Estate Wine", producer="Mischa", vintage=2021)
        second = perform_reference_lookup(
            "estate wine", producer="mischa", vintage=2021,
        )
    assert fetch.call_count == 1
    assert first["cache"] == "miss" and first["updated"] is True
    assert second["cache"] == "hit" and second["critic_score"] == 90


@pytest.mark.django_db
def test_post_returns_a_cache_hit_without_queueing(client, user):
    store_cached(
        "Old Vine Chenin", HIT, producer="Bosman", vintage=2020,
        currency="EUR", country="",
    )
    client.force_login(user)
    with patch("wine_cellar.apps.wine.tasks.lookup_wine_references.delay") as delay:
        response = client.post(
            reverse(URL),
            data={"name": "Old Vine Chenin", "producer": "Bosman", "vintage": 2020},
            content_type="application/json",
        )
    assert response.status_code == 200
    assert response.json()["cache"] == "hit"
    assert response.json()["critic_score"] == 92
    delay.assert_not_called()


@pytest.mark.django_db
def test_cache_payload_has_no_household_or_wine_id():
    store_cached(
        "Estate", HIT, producer="Mischa", vintage=2021, currency="ZAR", country="ZA",
    )
    payload, _ = lookup_cached("Estate", "Mischa", 2021, "ZAR", "ZA")
    blob = str(payload)
    assert "household" not in blob.lower()
    assert "wine_id" not in blob
    assert "chat" not in blob.lower()
