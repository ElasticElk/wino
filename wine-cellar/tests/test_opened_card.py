"""Opened-wine card layout: full DM, compact feed/summary, omitted fields."""

from unittest.mock import patch

import pytest
from rest_framework.authtoken.models import Token

from wine_cellar.apps.club.copy import MESSAGES, comment_card_text, opened_text
from wine_cellar.apps.club.models import Club, ClubEvent, ClubMembership
from wine_cellar.apps.club.opened import (
    compact_event_line,
    opened_detail_line,
    snapshot_from_wine,
    wine_title,
)
from wine_cellar.apps.club.sync import sync_opened_events_for_wine
from wine_cellar.apps.scanner.models import Household, HouseholdMembership, TelegramUser
from wine_cellar.apps.storage.models import Storage, StorageItem
from wine_cellar.apps.wine.models import (
    Grape,
    Region,
    Wine,
    WineListItem,
    get_or_create_personal_list,
)


def test_en_and_af_opened_keys_match():
    en = {k for k in MESSAGES["en"] if k.startswith("club.")}
    af = {k for k in MESSAGES["af"] if k.startswith("club.")}
    assert en == af
    assert "club.feed.opened_wine" in en
    assert "club.feed.opened_compact" in en
    assert "club.vote.liked" in en
    assert "club.vote.disliked" in en


def test_title_skips_producer_and_year_already_in_the_name():
    assert wine_title("Mischa", "Mischa Shiraz Estate Wine", 2021) == (
        "Mischa Shiraz Estate Wine 2021"
    )
    assert wine_title("Mischa", "Shiraz Estate Wine 2021", 2021) == (
        "Mischa Shiraz Estate Wine 2021"
    )
    assert wine_title("", "Syrah", 2019) == "Syrah 2019"
    assert wine_title("", "wine", None) == "wine"


def test_detail_omits_unknowns_title_repeats_and_caps_grapes():
    title = wine_title("Mischa", "Shiraz Estate Wine", 2021)
    assert opened_detail_line(
        title, wine_type="RE", grapes=["Shiraz"],
        region="Wellington", country="ZA",
    ) == "Red · Wellington, South Africa"
    assert opened_detail_line(
        "House White 2022", wine_type="WH", grapes=["Chardonnay"],
        region="Stellenbosch", country="ZA",
    ) == "Chardonnay · Stellenbosch, South Africa"
    assert opened_detail_line(
        "House 2022", wine_type="WH", grapes=["Chardonnay"],
        region="Stellenbosch", country="ZA",
    ) == "White · Chardonnay · Stellenbosch, South Africa"
    assert opened_detail_line(
        "Red Blend", wine_type="RE",
        grapes=["Shiraz", "Cabernet Sauvignon", "Merlot", "Petit Verdot"],
        region="Stellenbosch", country="ZA",
    ) == "Shiraz, Cabernet Sauvignon +2 · Stellenbosch, South Africa"
    assert opened_detail_line(
        "Wine", wine_type="", grapes=[], region="South Africa", country="ZA",
    ) == "South Africa"
    assert opened_detail_line("Wine") == ""


def test_full_card_layout_and_escaping():
    text = opened_text(
        "en", "a member", 2021, "Shiraz Estate Wine", "up",
        note="Their shared <b>note</b>",
        producer="Mischa", wine_type="RE", grapes=["Shiraz"],
        region="Wellington", country="ZA",
    )
    lines = text.split("\n")
    assert lines[0] == "\U0001F377 a member opened a wine"
    assert lines[1] == ""
    assert lines[2] == "<b>Mischa Shiraz Estate Wine 2021</b>"
    assert lines[3] == "Red · Wellington, South Africa"
    assert "👍 Liked it" in text
    assert "“Their shared &lt;b&gt;note&lt;/b&gt;”" in text
    assert "price" not in text.lower()
    assert "Vivino" not in text
    bare = opened_text("en", "a member", 2021, "Shiraz Estate Wine", "")
    assert "Liked it" not in bare and "“" not in bare


def test_meh_vote_and_missing_note_are_omitted():
    text = opened_text("en", "a member", None, "Chenin", "meh", producer="Bosman")
    assert "👍" not in text and "👎" not in text
    assert "<b>Bosman Chenin</b>" in text


def test_compact_two_line_form():
    line = compact_event_line(
        "en", "a member",
        {
            "wine_name": "Shiraz Estate Wine",
            "producer": "Mischa",
            "vintage": 2021,
            "wine_type": "RE",
            "grapes": ["Shiraz"],
            "region": "Wellington",
            "country": "ZA",
            "vote": "up",
        },
    )
    parts = line.split("\n")
    assert parts[0] == (
        "\U0001F377 a member opened <b>Mischa Shiraz Estate Wine 2021</b> 👍"
    )
    assert parts[1] == "Red · Wellington, South Africa"


def test_compact_appends_truncated_note():
    line = compact_event_line(
        "en", "a member",
        {"wine_name": "Syrah", "vintage": 2019, "vote": "up"},
        vote="up",
        note="x" * 200,
    )
    assert "…" in line or "x" * 50 in line
    assert "👍" in line.split("\n")[0]


def test_comment_card_keeps_comments_under_the_opened_layout():
    card = comment_card_text(
        "en", "a member", 2019, "Syrah", "up",
        [("a member", "Nice <i>")],
        note="Plums",
        producer="Kanonkop",
    )
    assert "<b>Kanonkop Syrah 2019</b>" in card
    assert "a member: Nice &lt;i&gt;" in card
    assert "“Plums”" in card


def test_afrikaans_opened_a_wine_line():
    text = opened_text(
        "af", "a member", 2021, "Shiraz", "down",
        producer="Mischa", wine_type="RE", region="Wellington", country="ZA",
    )
    assert "het 'n wyn oopgemaak" in text
    assert "👎" in text
    assert "Rooi" in text
    assert "Red" not in text


def test_note_without_vote_has_a_blank_line_before_the_quote():
    text = opened_text(
        "en", "a member", 2021, "Shiraz Estate Wine", "",
        note="Plums and spice",
        producer="Mischa", wine_type="RE", region="Wellington", country="ZA",
    )
    assert "Liked it" not in text
    assert "\n\n“Plums and spice”" in text


@pytest.mark.django_db
def test_snapshot_syncs_want_this_and_skips_retracted_card_refresh(
    django_user_model,
):
    house = Household.objects.create(name="Hillside")
    user = django_user_model.objects.create_user(username="owner", password="pw")
    HouseholdMembership.objects.create(user=user, household=house, role="owner")
    TelegramUser.objects.create(user=user, chat_id="100", display_name="Owner")
    Token.objects.get_or_create(user=user)
    fridge = Storage.objects.create(
        name="Fridge", household=house, user=user, location="F",
    )
    wine = Wine.objects.create(
        name="Estate Wine", producer="Old Name", vintage=2020,
        wine_type="RE", country="ZA", household=house, user=user,
    )
    grape = Grape.objects.create(name="Shiraz", user=user)
    wine.grapes.add(grape)
    region = Region.objects.create(name="Wellington", user=user)
    wine.region = region
    wine.save()
    item = StorageItem.objects.create(storage=fridge, wine=wine, user=user)
    club = Club.objects.create(name="Thursday reds", cellar_visibility="none")
    ClubMembership.objects.create(
        club=club, user=user, role="member", accepted_sharing_version=1,
    )
    open_event = ClubEvent.objects.create(
        club=club, actor=user, kind=ClubEvent.KIND_OPENED,
        wine_name=wine.name, producer=wine.producer, vintage=wine.vintage,
        wine_id=wine.id, item_id=item.id,
        payload={"display": snapshot_from_wine(wine)},
    )
    retracted = ClubEvent.objects.create(
        club=club, actor=user, kind=ClubEvent.KIND_OPENED,
        wine_name=wine.name, producer=wine.producer, vintage=wine.vintage,
        wine_id=wine.id, item_id=item.id + 99,
        retracted_at=item.created,
        payload={"display": snapshot_from_wine(wine)},
    )
    lst = get_or_create_personal_list(user)
    want = WineListItem.objects.create(
        list=lst, name=wine.name, producer=wine.producer, vintage=wine.vintage,
        source="club_feed", added_by=user, payload={"event_id": open_event.id},
    )

    wine.name = "Shiraz Estate Wine"
    wine.producer = "Mischa"
    wine.save()
    with patch("wine_cellar.apps.club.tasks.refresh_opened_cards.delay") as delay:
        n = sync_opened_events_for_wine(wine)
    assert n == 2
    open_event.refresh_from_db()
    retracted.refresh_from_db()
    want.refresh_from_db()
    assert open_event.producer == "Mischa"
    assert open_event.payload["display"]["region"] == "Wellington"
    assert retracted.producer == "Mischa"
    assert want.name == "Shiraz Estate Wine"
    assert want.producer == "Mischa"
    delay.assert_called_once_with(open_event.id)


@pytest.mark.django_db
def test_want_this_sync_caps_column_lengths(django_user_model):
    house = Household.objects.create(name="Hillside")
    user = django_user_model.objects.create_user(username="owner", password="pw")
    HouseholdMembership.objects.create(user=user, household=house, role="owner")
    wine = Wine.objects.create(
        name="A" * 100, producer="B" * 100, vintage=2018,
        wine_type="RE", country="ZA", household=house, user=user,
    )
    wine.grapes.add(Grape.objects.create(name="C" * 80, user=user))
    wine.grapes.add(Grape.objects.create(name="D" * 80, user=user))
    club = Club.objects.create(name="Thursday reds", cellar_visibility="none")
    event = ClubEvent.objects.create(
        club=club, actor=user, kind=ClubEvent.KIND_OPENED,
        wine_name="short", producer="old", vintage=2018,
        wine_id=wine.id, payload={"display": snapshot_from_wine(wine)},
    )
    lst = get_or_create_personal_list(user)
    want = WineListItem.objects.create(
        list=lst, name="short", producer="old", vintage=2018,
        source="club_feed", added_by=user, payload={"event_id": event.id},
    )
    with patch("wine_cellar.apps.club.tasks.refresh_opened_cards.delay"):
        sync_opened_events_for_wine(wine)
    want.refresh_from_db()
    assert len(want.name) == 100
    assert len(want.producer) == 100
    assert len(want.grape) <= 100


@pytest.mark.django_db
def test_older_event_falls_back_to_the_linked_wine(django_user_model):
    from wine_cellar.apps.club.opened import display_fields

    house = Household.objects.create(name="Hillside")
    user = django_user_model.objects.create_user(username="owner", password="pw")
    wine = Wine.objects.create(
        name="Chenin", producer="Bosman", vintage=2019,
        wine_type="WH", country="ZA", household=house, user=user,
    )
    Region.objects.create(name="Wellington", user=user)
    wine.region = Region.objects.get(name="Wellington")
    wine.save()
    wine.grapes.add(Grape.objects.create(name="Chenin Blanc", user=user))
    club = Club.objects.create(name="Thursday whites", cellar_visibility="none")
    event = ClubEvent.objects.create(
        club=club, actor=user, kind=ClubEvent.KIND_OPENED,
        wine_name=wine.name, producer=wine.producer, vintage=wine.vintage,
        wine_id=wine.id, payload={},
    )
    fields = display_fields(event)
    assert fields["wine_type"] == "WH"
    assert fields["grapes"] == ["Chenin Blanc"]
    assert fields["region"] == "Wellington"
    assert fields["country"] == "ZA"
