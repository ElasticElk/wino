"""PATCH /api/wines/<id>/ must persist every field the bot Fix details flow sends."""

from datetime import date
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone
from rest_framework.authtoken.models import Token

from wine_cellar.apps.scanner.models import Household, HouseholdMembership
from wine_cellar.apps.storage.models import Storage, StorageItem
from wine_cellar.apps.wine.models import Attribute, Grape, Region, Wine


def _auth(client, user):
    token, _ = Token.objects.get_or_create(user=user)
    client.defaults["HTTP_AUTHORIZATION"] = f"Token {token.key}"
    return client


def _owner(db, django_user_model, name="Hillside"):
    household = Household.objects.create(name=name)
    user = django_user_model.objects.create_user(username=name.lower(), password="pw")
    HouseholdMembership.objects.filter(user=user).delete()
    HouseholdMembership.objects.create(user=user, household=household, role="owner")
    return user, household


def test_patch_persists_identity_and_notes_fields(client, db, django_user_model):
    user, household = _owner(db, django_user_model)
    wine = Wine.objects.create(
        name="Wrong Read", wine_type="WH", country="ZA", vintage=2019,
        user=user, household=household, producer="Old Estate",
        comment="Notes for the wrong bottle.", barcode="6001240000001",
        rating=8,
    )
    storage = Storage.objects.create(
        name="Fridge", location="Kitchen", rows=0, columns=0,
        user=user, household=household,
    )
    item = StorageItem.objects.create(storage=storage, wine=wine, user=user)
    auth = _auth(client, user)

    response = auth.patch(
        reverse("api-wine-update", kwargs={"pk": wine.pk}),
        data={
            "name": "Jar From Dirt",
            "producer": "Stettyn",
            "vintage": 2023,
            "grape_variety": "Syrah",
            "wine_type": "RE",
            "category": "DR",
            "country": "ZA",
            "region": "Breedekloof",
            "appellation": "WO Western Cape",
            "vineyard": "Jar From Dirt block",
            "description": "Dark fruit, cracked pepper, a dusty farm finish.",
            "food_pairings": ["braai", "lamb"],
            "attributes": ["syrah", "natural"],
            "drink_by": "2030-01-01",
        },
        content_type="application/json",
    )
    assert response.status_code == 200, response.content
    wine.refresh_from_db()
    assert wine.name == "Jar From Dirt"
    assert wine.producer == "Stettyn"
    assert wine.vintage == 2023
    assert wine.wine_type == "RE"
    assert wine.category == "DR"
    assert wine.country == "ZA"
    assert wine.comment == "Dark fruit, cracked pepper, a dusty farm finish."
    assert wine.drink_by == date(2030, 1, 1)
    assert wine.barcode == "6001240000001"
    assert wine.rating == 8
    assert wine.grapes.first().name == "Syrah"
    assert wine.region.name == "Breedekloof"
    assert wine.appellation.name == "WO Western Cape"
    assert wine.vineyard.first().name == "Jar From Dirt block"
    assert set(wine.food_pairings.values_list("name", flat=True)) == {"braai", "lamb"}
    assert set(wine.attributes.values_list("name", flat=True)) == {"syrah", "natural"}
    assert StorageItem.objects.filter(pk=item.pk, deleted=False).exists()


def test_patch_persists_reference_fields(client, db, django_user_model):
    user, household = _owner(db, django_user_model, name="Refs")
    wine = Wine.objects.create(
        name="Chenin", wine_type="WH", country="ZA",
        user=user, household=household,
    )
    auth = _auth(client, user)

    response = auth.patch(
        reverse("api-wine-update", kwargs={"pk": wine.pk}),
        data={
            "name": "Chenin",
            "critic_score": 92,
            "vivino_rating": "4.2",
            "market_price": "189.50",
            "market_price_currency": "ZAR",
            "reference_confidence": "high",
        },
        content_type="application/json",
    )
    assert response.status_code == 200, response.content
    wine.refresh_from_db()
    assert wine.critic_score == 92
    assert wine.vivino_rating == Decimal("4.2")
    assert wine.market_price == Decimal("189.50")
    assert wine.market_price_currency == "ZAR"
    assert wine.reference_confidence == "high"
    assert wine.reference_updated is not None


def test_patch_rejects_low_confidence_reference_when_reasoning_is_sent(
    client, db, django_user_model,
):
    user, household = _owner(db, django_user_model, name="Low")
    wine = Wine.objects.create(
        name="Chenin", wine_type="WH", country="ZA",
        user=user, household=household, critic_score=88,
    )
    auth = _auth(client, user)

    response = auth.patch(
        reverse("api-wine-update", kwargs={"pk": wine.pk}),
        data={
            "name": "Chenin",
            "critic_score": 99,
            "critic_score_confidence": "low",
            "critic_score_reasoning": "typical for this style of chenin",
        },
        content_type="application/json",
    )
    assert response.status_code == 200, response.content
    wine.refresh_from_db()
    assert wine.critic_score == 88


def test_patch_does_not_touch_barcode_when_omitted(client, db, django_user_model):
    user, household = _owner(db, django_user_model, name="Keep")
    wine = Wine.objects.create(
        name="Kept", wine_type="RE", country="FR", barcode="8410591003359",
        user=user, household=household, vintage=2018,
    )
    auth = _auth(client, user)
    auth.patch(
        reverse("api-wine-update", kwargs={"pk": wine.pk}),
        data={"name": "Kept", "vintage": 2019},
        content_type="application/json",
    )
    wine.refresh_from_db()
    assert wine.vintage == 2019
    assert wine.barcode == "8410591003359"


def test_patch_vintage_only_keeps_identity_notes_and_barcode(
    client, db, django_user_model,
):
    """Create-serializer defaults must not wipe fields the bot did not send."""
    user, household = _owner(db, django_user_model, name="Vintage")
    wine = Wine.objects.create(
        name="Jar From Dirt", wine_type="RE", country="ZA", vintage=2023,
        user=user, household=household, producer="Stettyn",
        comment="Dark fruit and cracked pepper.", barcode="6001240000001",
        rating=8, critic_score=91,
    )
    auth = _auth(client, user)
    response = auth.patch(
        reverse("api-wine-update", kwargs={"pk": wine.pk}),
        data={"vintage": 2021},
        content_type="application/json",
    )
    assert response.status_code == 200, response.content
    wine.refresh_from_db()
    assert wine.vintage == 2021
    assert wine.name == "Jar From Dirt"
    assert wine.producer == "Stettyn"
    assert wine.wine_type == "RE"
    assert wine.country == "ZA"
    assert wine.comment == "Dark fruit and cracked pepper."
    assert wine.barcode == "6001240000001"
    assert wine.rating == 8
    assert wine.critic_score == 91


def test_patch_identity_clears_stale_fields_and_refs(client, db, django_user_model):
    user, household = _owner(db, django_user_model, name="Swap")
    grape = Grape.objects.create(name="Chenin Blanc", user=user)
    region = Region.objects.create(name="Stellenbosch", user=user)
    attr = Attribute.objects.create(name="old-style", user=user)
    wine = Wine.objects.create(
        name="Wrong Cuvée", wine_type="WH", country="ZA", vintage=2019,
        user=user, household=household, producer="Old Estate",
        comment="Notes for the wrong bottle.", barcode="6001240000001",
        rating=8, critic_score=91, vivino_rating=Decimal("4.1"),
        market_price=Decimal("180.00"), market_price_currency="ZAR",
        reference_confidence="high", reference_updated=timezone.now(),
        region=region,
    )
    wine.grapes.add(grape)
    wine.attributes.add(attr)
    auth = _auth(client, user)

    response = auth.patch(
        reverse("api-wine-update", kwargs={"pk": wine.pk}),
        data={
            "name": "Jar From Dirt",
            "producer": "Stettyn",
            "vintage": 2023,
            "grape_variety": "",
            "region": "",
            "appellation": "",
            "vineyard": "",
            "description": "",
            "food_pairings": [],
            "attributes": [],
            "critic_score": None,
            "vivino_rating": None,
            "market_price": None,
            "market_price_currency": None,
            "reference_confidence": None,
        },
        content_type="application/json",
    )
    assert response.status_code == 200, response.content
    wine.refresh_from_db()
    assert wine.name == "Jar From Dirt"
    assert wine.producer == "Stettyn"
    assert wine.vintage == 2023
    assert wine.comment == ""
    assert wine.barcode == "6001240000001"
    assert wine.rating == 8
    assert wine.region is None
    assert wine.appellation is None
    assert wine.grapes.count() == 0
    assert wine.vineyard.count() == 0
    assert wine.food_pairings.count() == 0
    assert wine.attributes.count() == 0
    assert wine.critic_score is None
    assert wine.vivino_rating is None
    assert wine.market_price is None
    assert wine.market_price_currency in (None, "")
    assert wine.reference_confidence in (None, "")
    assert wine.reference_updated is None


def test_patch_empty_relational_keys_omitted_leave_existing(
    client, db, django_user_model,
):
    user, household = _owner(db, django_user_model, name="KeepRel")
    grape = Grape.objects.create(name="Syrah", user=user)
    region = Region.objects.create(name="Breedekloof", user=user)
    wine = Wine.objects.create(
        name="Jar From Dirt", wine_type="RE", country="ZA", vintage=2023,
        user=user, household=household, producer="Stettyn",
        comment="Dark fruit and cracked pepper.", region=region,
    )
    wine.grapes.add(grape)
    auth = _auth(client, user)
    response = auth.patch(
        reverse("api-wine-update", kwargs={"pk": wine.pk}),
        data={"vintage": 2021},
        content_type="application/json",
    )
    assert response.status_code == 200, response.content
    wine.refresh_from_db()
    assert wine.vintage == 2021
    assert wine.grapes.first().name == "Syrah"
    assert wine.region.name == "Breedekloof"
    assert wine.comment == "Dark fruit and cracked pepper."


def test_zero_stock_drank_wine_detail_and_patch(client, db, django_user_model):
    """A bottle logged via Drank this (no live stock) is still fetchable and PATCHable."""
    user, household = _owner(db, django_user_model, name="Drank")
    wine = Wine.objects.create(
        name="Wrong Cuvée", wine_type="WH", country="ZA", vintage=2019,
        user=user, household=household, producer="Old Estate",
        comment="Notes for the wrong bottle.", barcode="6001240000001",
        rating=8,
    )
    storage = Storage.objects.create(
        name="Fridge", location="Kitchen", rows=0, columns=0,
        user=user, household=household,
    )
    StorageItem.objects.create(
        storage=storage, wine=wine, user=user, deleted=True,
    )
    auth = _auth(client, user)

    detail = auth.get(reverse("api-wine-detail", kwargs={"pk": wine.pk}))
    assert detail.status_code == 200, detail.content
    body = detail.json()
    assert body["id"] == wine.pk
    assert body["name"] == "Wrong Cuvée"
    assert body["stock_count"] == 0
    assert body["items"] == []

    in_stock = auth.get(reverse("api-wines-in-stock"))
    assert in_stock.status_code == 200
    assert all(w["id"] != wine.pk for w in in_stock.json().get("wines") or [])

    history = auth.get(reverse("api-stock-history"))
    assert history.status_code == 200
    hist_ids = [item["wine_id"] for item in history.json().get("items") or []]
    assert wine.pk in hist_ids

    response = auth.patch(
        reverse("api-wine-update", kwargs={"pk": wine.pk}),
        data={"name": "Jar From Dirt", "producer": "Stettyn", "vintage": 2023},
        content_type="application/json",
    )
    assert response.status_code == 200, response.content
    wine.refresh_from_db()
    assert wine.name == "Jar From Dirt"
    assert wine.producer == "Stettyn"
    assert wine.vintage == 2023
    assert wine.barcode == "6001240000001"
    assert wine.rating == 8
    assert wine.comment == "Notes for the wrong bottle."
    assert not StorageItem.objects.filter(wine=wine, deleted=False).exists()

    after = auth.get(reverse("api-stock-history"))
    names = [item["wine_name"] for item in after.json().get("items") or []]
    assert any(n.startswith("Jar From Dirt") for n in names)
