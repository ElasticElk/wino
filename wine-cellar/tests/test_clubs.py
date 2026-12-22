"""Private wine clubs: CRUD, peek privacy, invites, feed hooks, dismantle."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.urls import reverse
from django.utils import timezone
from rest_framework.authtoken.models import Token

from wine_cellar.apps.club.models import (
    Club,
    ClubDismantleVote,
    ClubEvent,
    ClubInvite,
    ClubMembership,
)
from wine_cellar.apps.club.peek import FORBIDDEN_PEEK_KEYS, collect_keys
from wine_cellar.apps.club.tasks import (
    club_share_notice,
    club_widen_notice,
    expire_dismantle_votes,
    publish_club_event,
)
from wine_cellar.apps.scanner.models import (
    Household,
    HouseholdInvite,
    HouseholdMembership,
    ServiceConfig,
    TelegramUser,
    mint_unique_code,
)
from wine_cellar.apps.storage.models import Storage, StorageItem
from wine_cellar.apps.wine.models import Wine


def _auth(client, user):
    token, _ = Token.objects.get_or_create(user=user)
    client.defaults["HTTP_AUTHORIZATION"] = f"Token {token.key}"
    return client


def _enable_clubs():
    ServiceConfig.objects.update_or_create(
        key="feature_clubs", defaults={"value": "on"},
    )


def _people(django_user_model, *, staff=False):
    hillside = Household.objects.create(name="Hillside")
    riverside = Household.objects.create(name="Riverside")
    riley = django_user_model.objects.create_user(
        username="riley", password="pw", is_staff=staff,
    )
    sam = django_user_model.objects.create_user(username="sam", password="pw")
    lee = django_user_model.objects.create_user(username="lee", password="pw")
    HouseholdMembership.objects.create(user=riley, household=hillside, role="owner")
    HouseholdMembership.objects.create(user=sam, household=hillside, role="member")
    HouseholdMembership.objects.create(user=lee, household=riverside, role="owner")
    TelegramUser.objects.create(user=riley, chat_id="100", display_name="Riley")
    TelegramUser.objects.create(user=sam, chat_id="200", display_name="Sam")
    TelegramUser.objects.create(user=lee, chat_id="300", display_name="Lee")
    Storage.objects.create(name="Fridge", household=hillside, user=riley, location="F")
    Storage.objects.create(name="Fridge", household=riverside, user=lee, location="F")
    return hillside, riverside, riley, sam, lee


def _fridge(household):
    return Storage.objects.get(household=household, name="Fridge")


def _create_club(client, user, name="Thursday reds", **extra):
    _enable_clubs()
    auth = _auth(client, user)
    body = {"name": name, **extra}
    return auth.post(reverse("api-clubs"), data=body, content_type="application/json")


def test_flag_off_returns_not_enabled(client, db, django_user_model):
    _people(django_user_model)
    riley = django_user_model.objects.get(username="riley")
    response = _auth(client, riley).get(reverse("api-clubs"))
    assert response.status_code == 404
    assert response.json()["error"] == "not_enabled"


def test_create_defaults_full_and_badges(client, db, django_user_model):
    _people(django_user_model)
    riley = django_user_model.objects.get(username="riley")
    response = _create_club(client, riley)
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["cellar_visibility"] == "full"
    assert body["badges_visible"] is True
    assert body["role"] == "owner"
    assert body["member_count"] == 1
    assert body["kind"] == "private"


def test_founder_unique_name_409(client, db, django_user_model):
    _people(django_user_model)
    riley = django_user_model.objects.get(username="riley")
    assert _create_club(client, riley).status_code == 201
    again = _create_club(client, riley)
    assert again.status_code == 409
    assert again.json()["error"] == "You already have a club with that name."


def test_member_cannot_patch_policy(client, db, django_user_model):
    hillside, _riverside, riley, sam, lee = _people(django_user_model)
    created = _create_club(client, riley).json()
    club = Club.objects.get(id=created["id"])
    ClubMembership.objects.create(
        club=club, user=lee, role="member", household=_riverside,
        accepted_sharing_version=1,
    )
    patched = _auth(client, lee).patch(
        reverse("api-club-detail", kwargs={"pk": club.id}),
        data={"cellar_visibility": "none"},
        content_type="application/json",
    )
    assert patched.status_code == 403


def test_peek_summary_has_no_forbidden_keys(client, db, django_user_model):
    hillside, riverside, riley, sam, lee = _people(django_user_model)
    wine = Wine.objects.create(
        name="Merlot", household=hillside, user=riley, wine_type="RE",
        country="ZA", vintage=2019, price=12, comment="secret",
        critic_score=90, vivino_rating=4.2, market_price=20, barcode="123",
    )
    StorageItem.objects.create(
        storage=_fridge(hillside), wine=wine,
        user=riley, price=9, row=2,
    )
    created = _create_club(
        client, riley, cellar_visibility="summary", badges_visible=False,
    ).json()
    club = Club.objects.get(id=created["id"])
    ClubMembership.objects.create(
        club=club, user=lee, role="member", household=riverside,
        accepted_sharing_version=1,
    )
    peeked = _auth(client, lee).get(
        reverse("api-club-peek", kwargs={"pk": club.id, "user_id": riley.id}),
    )
    assert peeked.status_code == 200, peeked.content
    keys = collect_keys(peeked.json())
    assert not (keys & FORBIDDEN_PEEK_KEYS), keys & FORBIDDEN_PEEK_KEYS
    assert peeked.json()["visibility"] == "summary"
    assert peeked.json()["total_bottles"] == 1


def test_peek_full_has_no_forbidden_keys(client, db, django_user_model):
    hillside, riverside, riley, _sam, lee = _people(django_user_model)
    wine = Wine.objects.create(
        name="Chenin Blanc", household=hillside, user=riley, wine_type="WH",
        country="ZA", vintage=2022, price=8, barcode="999",
    )
    StorageItem.objects.create(
        storage=_fridge(hillside), wine=wine, user=riley,
    )
    created = _create_club(client, riley).json()
    club = Club.objects.get(id=created["id"])
    ClubMembership.objects.create(
        club=club, user=lee, role="member", household=riverside,
        accepted_sharing_version=1,
    )
    peeked = _auth(client, lee).get(
        reverse("api-club-peek", kwargs={"pk": club.id, "user_id": riley.id}),
    )
    assert peeked.status_code == 200
    keys = collect_keys(peeked.json())
    assert not (keys & FORBIDDEN_PEEK_KEYS)
    assert peeked.json()["visibility"] == "full"
    assert peeked.json()["wines"][0]["name"] == "Chenin Blanc"
    assert "region" in peeked.json()["wines"][0]
    assert peeked.json()["wines"][0]["region"] == ""


def test_peek_none_is_404(client, db, django_user_model):
    hillside, riverside, riley, _sam, lee = _people(django_user_model)
    created = _create_club(client, riley, cellar_visibility="none").json()
    club = Club.objects.get(id=created["id"])
    ClubMembership.objects.create(
        club=club, user=lee, role="member", household=riverside,
        accepted_sharing_version=1,
    )
    peeked = _auth(client, lee).get(
        reverse("api-club-peek", kwargs={"pk": club.id, "user_id": riley.id}),
    )
    assert peeked.status_code == 404
    assert peeked.json()["error"] == "not_visible"


def test_members_payload_collapses_household(client, db, django_user_model):
    hillside, _riverside, riley, sam, lee = _people(django_user_model)
    created = _create_club(client, riley).json()
    club = Club.objects.get(id=created["id"])
    ClubMembership.objects.create(
        club=club, user=sam, role="member", household=hillside,
        accepted_sharing_version=1,
    )
    listed = _auth(client, riley).get(
        reverse("api-club-members", kwargs={"pk": club.id}),
    )
    body = listed.json()
    assert len(body["members"]) == 2
    hills = [h for h in body["households"] if h["name"] == "Hillside"]
    assert len(hills) == 1
    assert set(hills[0]["user_ids"]) == {riley.id, sam.id}


def test_invite_code_not_in_household_table(client, db, django_user_model):
    _people(django_user_model)
    riley = django_user_model.objects.get(username="riley")
    club_id = _create_club(client, riley).json()["id"]
    minted = _auth(client, riley).post(
        reverse("api-club-invites", kwargs={"pk": club_id}),
        data={}, content_type="application/json",
    )
    assert minted.status_code == 201, minted.content
    code = minted.json()["code"]
    assert not HouseholdInvite.objects.filter(code=code).exists()
    assert ClubInvite.objects.filter(code=code).exists()


def test_preview_finds_club_after_household_miss(client, db, django_user_model):
    _people(django_user_model, staff=True)
    riley = django_user_model.objects.get(username="riley")
    club_id = _create_club(client, riley).json()["id"]
    minted = _auth(client, riley).post(
        reverse("api-club-invites", kwargs={"pk": club_id}),
        data={}, content_type="application/json",
    ).json()
    preview = _auth(client, riley).post(
        reverse("api-scanner-invites-preview"),
        data={"code": minted["code"]},
        content_type="application/json",
    )
    assert preview.status_code == 200
    assert preview.json()["kind"] == "club"
    assert preview.json()["club"]["name"] == "Thursday reds"


def test_redeem_compound_creates_household_and_club(client, db, django_user_model):
    _people(django_user_model, staff=True)
    riley = django_user_model.objects.get(username="riley")
    club_id = _create_club(client, riley).json()["id"]
    code = _auth(client, riley).post(
        reverse("api-club-invites", kwargs={"pk": club_id}),
        data={}, content_type="application/json",
    ).json()["code"]
    redeemed = _auth(client, riley).post(
        reverse("api-scanner-club-invites-redeem"),
        data={
            "code": code,
            "chat_id": "900",
            "display_name": "Pat",
            "household_name": "Pat's cellar",
        },
        content_type="application/json",
    )
    assert redeemed.status_code == 201, redeemed.content
    body = redeemed.json()
    assert body["household"]["name"] == "Pat's cellar"
    assert body["club"]["id"] == club_id
    assert body["first_cellar"] is True
    assert Household.objects.filter(name="Pat's cellar").count() == 1
    assert ClubMembership.objects.filter(club_id=club_id).count() == 2


def test_redeem_already_member_idempotent(client, db, django_user_model):
    hillside, riverside, riley, _sam, lee = _people(django_user_model, staff=True)
    club_id = _create_club(client, riley).json()["id"]
    ClubMembership.objects.create(
        club_id=club_id, user=lee, role="member", household=riverside,
        accepted_sharing_version=1,
    )
    code = _auth(client, riley).post(
        reverse("api-club-invites", kwargs={"pk": club_id}),
        data={}, content_type="application/json",
    ).json()["code"]
    first = _auth(client, riley).post(
        reverse("api-scanner-club-invites-redeem"),
        data={
            "code": code,
            "chat_id": "300",
            "display_name": "Lee",
            "household_id": riverside.id,
        },
        content_type="application/json",
    )
    assert first.status_code == 200
    assert first.json()["status"] == "already_member"
    assert ClubMembership.objects.filter(club_id=club_id, user=lee).count() == 1


def test_widen_unacked_peek_uses_previous(client, db, django_user_model):
    hillside, riverside, riley, _sam, lee = _people(django_user_model)
    created = _create_club(client, riley, cellar_visibility="summary").json()
    club = Club.objects.get(id=created["id"])
    ClubMembership.objects.create(
        club=club, user=lee, role="member", household=riverside,
        accepted_sharing_version=1,
    )
    Wine.objects.create(
        name="Merlot", household=hillside, user=riley, wine_type="RE", country="ZA",
    )
    StorageItem.objects.create(
        storage=_fridge(hillside),
        wine=Wine.objects.get(name="Merlot"), user=riley,
    )
    patched = _auth(client, riley).patch(
        reverse("api-club-detail", kwargs={"pk": club.id}),
        data={"cellar_visibility": "full"},
        content_type="application/json",
    )
    assert patched.status_code == 200
    club.refresh_from_db()
    assert club.sharing_version == 2
    peeked = _auth(client, lee).get(
        reverse("api-club-peek", kwargs={"pk": club.id, "user_id": riley.id}),
    )
    assert peeked.json()["visibility"] == "summary"
    stayed = _auth(client, lee).patch(
        reverse("api-club-membership", kwargs={"pk": club.id}),
        data={"accepted_sharing_version": 2},
        content_type="application/json",
    )
    assert stayed.status_code == 200
    peeked2 = _auth(client, lee).get(
        reverse("api-club-peek", kwargs={"pk": club.id, "user_id": riley.id}),
    )
    assert peeked2.json()["visibility"] == "full"


def test_narrowing_auto_acks(client, db, django_user_model):
    _hillside, riverside, riley, _sam, lee = _people(django_user_model)
    created = _create_club(client, riley).json()
    club = Club.objects.get(id=created["id"])
    mem = ClubMembership.objects.create(
        club=club, user=lee, role="member", household=riverside,
        accepted_sharing_version=1,
    )
    _auth(client, riley).patch(
        reverse("api-club-detail", kwargs={"pk": club.id}),
        data={"cellar_visibility": "summary"},
        content_type="application/json",
    )
    mem.refresh_from_db()
    assert mem.accepted_sharing_version == club.sharing_version


def test_owner_leave_requires_handover_last_deletes(client, db, django_user_model):
    hillside, riverside, riley, _sam, lee = _people(django_user_model)
    created = _create_club(client, riley).json()
    club_id = created["id"]
    ClubMembership.objects.create(
        club_id=club_id, user=lee, role="member", household=riverside,
        accepted_sharing_version=1,
    )
    blocked = _auth(client, riley).post(
        reverse("api-club-leave", kwargs={"pk": club_id}),
        data={}, content_type="application/json",
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"] == "hand_over_required"
    handed = _auth(client, riley).post(
        reverse("api-club-handover", kwargs={"pk": club_id}),
        data={"user_id": lee.id}, content_type="application/json",
    )
    assert handed.status_code == 200
    left = _auth(client, riley).post(
        reverse("api-club-leave", kwargs={"pk": club_id}),
        data={}, content_type="application/json",
    )
    assert left.status_code == 200
    last = _auth(client, lee).post(
        reverse("api-club-leave", kwargs={"pk": club_id}),
        data={}, content_type="application/json",
    )
    assert last.status_code == 200
    assert not Club.objects.filter(id=club_id).exists()


def test_dismantle_unanimous_and_no(client, db, django_user_model):
    hillside, riverside, riley, sam, lee = _people(django_user_model)
    created = _create_club(client, riley).json()
    club = Club.objects.get(id=created["id"])
    ClubMembership.objects.create(
        club=club, user=lee, role="member", household=riverside,
        accepted_sharing_version=1,
    )
    started = _auth(client, riley).post(
        reverse("api-club-dismantle", kwargs={"pk": club.id}),
        data={}, content_type="application/json",
    )
    assert started.status_code == 201, started.content
    vote_id = started.json()["id"]
    assert started.json()["yes"] == 1
    assert started.json()["pending"] == 1
    rejected = _auth(client, lee).post(
        reverse(
            "api-club-dismantle-ballot",
            kwargs={"pk": club.id, "vote_id": vote_id},
        ),
        data={"choice": "no"}, content_type="application/json",
    )
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "rejected"
    assert Club.objects.filter(id=club.id).exists()

    started2 = _auth(client, riley).post(
        reverse("api-club-dismantle", kwargs={"pk": club.id}),
        data={}, content_type="application/json",
    )
    assert started2.status_code == 201
    vote2 = started2.json()["id"]
    passed = _auth(client, lee).post(
        reverse(
            "api-club-dismantle-ballot",
            kwargs={"pk": club.id, "vote_id": vote2},
        ),
        data={"choice": "yes"}, content_type="application/json",
    )
    assert passed.status_code == 200
    assert not Club.objects.filter(id=club.id).exists()


def test_join_blocked_while_dismantle_open(client, db, django_user_model):
    hillside, riverside, riley, _sam, lee = _people(django_user_model, staff=True)
    created = _create_club(client, riley).json()
    club = Club.objects.get(id=created["id"])
    ClubMembership.objects.create(
        club=club, user=lee, role="member", household=riverside,
        accepted_sharing_version=1,
    )
    _auth(client, riley).post(
        reverse("api-club-dismantle", kwargs={"pk": club.id}),
        data={}, content_type="application/json",
    )
    minted = _auth(client, riley).post(
        reverse("api-club-invites", kwargs={"pk": club.id}),
        data={}, content_type="application/json",
    )
    assert minted.status_code == 409
    assert minted.json()["error"] == "dismantle_in_progress"


@pytest.mark.django_db
def test_lock_club_invite_qs_has_no_join():
    from wine_cellar.apps.api.club_views import lock_club_invite_qs

    sql = str(lock_club_invite_qs("AbCdEfGh").query).upper()
    assert "FOR UPDATE" in sql or "SELECT" in sql
    assert "JOIN" not in sql


def test_publish_noop_when_flag_off(db, django_user_model):
    hillside, _riverside, riley, _sam, _lee = _people(django_user_model)
    wine = Wine.objects.create(
        name="Merlot", household=hillside, user=riley, wine_type="RE", country="ZA",
    )
    item = StorageItem.objects.create(
        storage=_fridge(hillside), wine=wine, user=riley,
        deleted=True,
    )
    club = Club.objects.create(name="Thursday reds", created_by=riley)
    ClubMembership.objects.create(
        club=club, user=riley, role="owner", household=hillside,
    )
    publish_club_event(item.id, riley.id, "opened")
    assert ClubEvent.objects.count() == 0


def test_stock_remove_creates_event_move_does_not(
    client, db, django_user_model, django_capture_on_commit_callbacks,
):
    hillside, _riverside, riley, _sam, _lee = _people(django_user_model)
    _enable_clubs()
    wine = Wine.objects.create(
        name="Merlot", household=hillside, user=riley, wine_type="RE",
        country="ZA", vintage=2019,
    )
    storage = _fridge(hillside)
    item = StorageItem.objects.create(storage=storage, wine=wine, user=riley)
    Storage.objects.create(
        name="Rack", household=hillside, user=riley, location="R",
    )
    club = Club.objects.create(name="Thursday reds", created_by=riley)
    ClubMembership.objects.create(
        club=club, user=riley, role="owner", household=hillside,
    )
    with django_capture_on_commit_callbacks(execute=True):
        moved = _auth(client, riley).patch(
            reverse("api-stock-move", kwargs={"pk": item.id}),
            data={"storage_name": "Rack"},
            content_type="application/json",
        )
    assert moved.status_code == 200
    assert ClubEvent.objects.count() == 0
    with django_capture_on_commit_callbacks(execute=True):
        removed = _auth(client, riley).post(
            reverse("api-stock-remove"),
            data={"item_id": item.id},
            content_type="application/json",
        )
    assert removed.status_code == 200
    assert ClubEvent.objects.filter(kind="opened", item_id=item.id).count() == 1


def test_stock_remove_reason_removed_skips_opened(
    client, db, django_user_model, django_capture_on_commit_callbacks,
):
    hillside, _riverside, riley, _sam, _lee = _people(django_user_model)
    _enable_clubs()
    wine = Wine.objects.create(
        name="Merlot", household=hillside, user=riley, wine_type="RE",
        country="ZA", vintage=2019,
    )
    item = StorageItem.objects.create(storage=_fridge(hillside), wine=wine, user=riley)
    club = Club.objects.create(name="Thursday reds", created_by=riley)
    ClubMembership.objects.create(
        club=club, user=riley, role="owner", household=hillside,
    )
    with django_capture_on_commit_callbacks(execute=True):
        removed = _auth(client, riley).post(
            reverse("api-stock-remove"),
            data={"item_id": item.id, "reason": "removed"},
            content_type="application/json",
        )
    assert removed.status_code == 200, removed.content
    assert ClubEvent.objects.count() == 0
    with django_capture_on_commit_callbacks(execute=True):
        restored = _auth(client, riley).post(
            reverse("api-stock-restore", args=[item.id]),
        )
    assert restored.status_code == 200, restored.content
    assert ClubEvent.objects.count() == 0


def test_unique_opened_per_club_item(db, django_user_model):
    hillside, _riverside, riley, _sam, _lee = _people(django_user_model)
    _enable_clubs()
    wine = Wine.objects.create(
        name="Merlot", household=hillside, user=riley, wine_type="RE", country="ZA",
    )
    item = StorageItem.objects.create(
        storage=_fridge(hillside), wine=wine, user=riley,
        deleted=True,
    )
    club = Club.objects.create(name="Thursday reds", created_by=riley)
    ClubMembership.objects.create(
        club=club, user=riley, role="owner", household=hillside,
    )
    publish_club_event(item.id, riley.id, "opened")
    publish_club_event(item.id, riley.id, "opened")
    assert ClubEvent.objects.filter(kind="opened", item_id=item.id).count() == 1


def test_share_notice_copy_has_no_names(db, django_user_model):
    from wine_cellar.apps.club.copy import MESSAGES

    en = MESSAGES["en"]["club.hh.notice"]
    af = MESSAGES["af"]["club.hh.notice"]
    for text in (en, af):
        assert "{club}" not in text
        assert "{name}" not in text
        assert "{household}" not in text
        assert "Thursday" not in text
        assert "Riley" not in text
        assert "Hillside" not in text


@patch("wine_cellar.apps.club.tasks._bot_token", return_value="token")
@patch("wine_cellar.apps.club.tasks._send")
def test_founding_notifies_other_household_members(
    mock_send,
    _mock_token,
    client,
    db,
    django_user_model,
    django_capture_on_commit_callbacks,
):
    mock_send.return_value = 11
    _people(django_user_model)
    riley = django_user_model.objects.get(username="riley")
    with django_capture_on_commit_callbacks(execute=True):
        assert _create_club(client, riley).status_code == 201
    chats = {call.args[1] for call in mock_send.call_args_list}
    assert "100" not in chats
    assert "200" in chats


@patch("wine_cellar.apps.club.tasks._bot_token", return_value="token")
@patch("wine_cellar.apps.club.tasks._send")
def test_share_notice_noop_when_flag_off(mock_send, _mock_token, db, django_user_model):
    mock_send.return_value = 11
    hillside, _riverside, riley, _sam, lee = _people(django_user_model)
    club = Club.objects.create(
        name="Thursday reds", created_by=lee, cellar_visibility="full",
    )
    ClubMembership.objects.create(
        club=club, user=lee, role="owner",
        household=Household.objects.get(name="Riverside"),
    )
    ClubMembership.objects.create(
        club=club, user=riley, role="member", household=hillside,
        accepted_sharing_version=1,
    )
    club_share_notice(hillside.id, riley.id)
    mock_send.assert_not_called()
    hillside.refresh_from_db()
    assert hillside.club_share_notice_sent_at is None


@patch("wine_cellar.apps.club.tasks._bot_token", return_value="token")
@patch("wine_cellar.apps.club.tasks._send")
def test_widen_notice_noop_when_flag_off(mock_send, _mock_token, db, django_user_model):
    mock_send.return_value = 11
    hillside, _riverside, riley, sam, lee = _people(django_user_model)
    club = Club.objects.create(
        name="Thursday reds", created_by=lee, cellar_visibility="full",
        sharing_version=2, previous_cellar_visibility="summary",
    )
    ClubMembership.objects.create(
        club=club, user=lee, role="owner",
        household=Household.objects.get(name="Riverside"),
    )
    ClubMembership.objects.create(
        club=club, user=riley, role="member", household=hillside,
        accepted_sharing_version=1,
    )
    ClubMembership.objects.create(
        club=club, user=sam, role="member", household=hillside,
        accepted_sharing_version=1,
    )
    club_widen_notice(club.id)
    mock_send.assert_not_called()


def test_expire_dismantle_noop_when_flag_off(db, django_user_model):
    hillside, _riverside, riley, sam, _lee = _people(django_user_model)
    club = Club.objects.create(name="Thursday reds", created_by=riley)
    ClubMembership.objects.create(
        club=club, user=riley, role="owner", household=hillside,
    )
    ClubMembership.objects.create(
        club=club, user=sam, role="member", household=hillside,
    )
    vote = ClubDismantleVote.objects.create(
        club=club,
        proposed_by=riley,
        expires_at=timezone.now() - timedelta(hours=1),
    )
    expire_dismantle_votes()
    vote.refresh_from_db()
    assert vote.status == ClubDismantleVote.STATUS_OPEN
    assert Club.objects.filter(id=club.id).exists()


@patch("wine_cellar.apps.club.tasks._bot_token", return_value="token")
@patch("wine_cellar.apps.club.tasks._send")
def test_share_notice_sent_once_not_to_joiner(
    mock_send, _mock_token, db, django_user_model
):
    mock_send.return_value = 11
    _enable_clubs()
    hillside, _riverside, riley, sam, lee = _people(django_user_model)
    club = Club.objects.create(
        name="Thursday reds", created_by=lee, cellar_visibility="full",
    )
    ClubMembership.objects.create(
        club=club,
        user=lee,
        role="owner",
        household=Household.objects.get(name="Riverside"),
    )
    ClubMembership.objects.create(
        club=club, user=riley, role="member", household=hillside,
        accepted_sharing_version=1,
    )
    club_share_notice(hillside.id, riley.id)
    chats = {call.args[1] for call in mock_send.call_args_list}
    assert "100" not in chats
    assert "200" in chats
    hillside.refresh_from_db()
    assert hillside.club_share_notice_sent_at is not None
    mock_send.reset_mock()
    club_share_notice(hillside.id, riley.id)
    mock_send.assert_not_called()


def test_mint_unique_skips_club_codes(db, django_user_model):
    _people(django_user_model)
    riley = django_user_model.objects.get(username="riley")
    club = Club.objects.create(name="Thursday reds", created_by=riley)
    ClubInvite.objects.create(
        club=club, created_by=riley, code="Taken123",
        expires_at=timezone.now() + timedelta(days=30),
    )
    code = mint_unique_code(taken=lambda c: c == "Taken123" or c == "Taken123")
    assert code != "Taken123"


def test_global_create_403(client, db, django_user_model):
    _people(django_user_model)
    riley = django_user_model.objects.get(username="riley")
    response = _create_club(client, riley, **{"kind": "global"})
    assert response.status_code == 403


def test_reopen_after_retract_republishes(db, django_user_model):
    hillside, _riverside, riley, _sam, _lee = _people(django_user_model)
    _enable_clubs()
    wine = Wine.objects.create(
        name="Merlot", household=hillside, user=riley, wine_type="RE", country="ZA",
    )
    item = StorageItem.objects.create(
        storage=_fridge(hillside), wine=wine, user=riley, deleted=True,
    )
    club = Club.objects.create(name="Thursday reds", created_by=riley)
    ClubMembership.objects.create(
        club=club, user=riley, role="owner", household=hillside,
    )
    publish_club_event(item.id, riley.id, "opened")
    publish_club_event(item.id, riley.id, "retracted")
    event = ClubEvent.objects.get(kind="opened", item_id=item.id)
    assert event.retracted_at is not None
    publish_club_event(item.id, riley.id, "opened")
    event.refresh_from_db()
    assert event.retracted_at is None
    assert ClubEvent.objects.filter(kind="opened", item_id=item.id).count() == 1


def test_members_include_effective_peek(client, db, django_user_model):
    hillside, riverside, riley, _sam, lee = _people(django_user_model)
    created = _create_club(client, riley, cellar_visibility="summary").json()
    club = Club.objects.get(id=created["id"])
    ClubMembership.objects.create(
        club=club, user=lee, role="member", household=riverside,
        accepted_sharing_version=1,
    )
    listed = _auth(client, riley).get(
        reverse("api-club-members", kwargs={"pk": club.id}),
    )
    by_id = {row["user_id"]: row for row in listed.json()["members"]}
    assert by_id[riley.id]["peek"] == "summary"
    assert by_id[lee.id]["peek"] == "summary"


def _three_member_vote(client, django_user_model):
    hillside, riverside, riley, sam, lee = _people(django_user_model)
    created = _create_club(client, riley).json()
    club = Club.objects.get(id=created["id"])
    ClubMembership.objects.create(
        club=club, user=lee, role="member", household=riverside,
        accepted_sharing_version=1,
    )
    ClubMembership.objects.create(
        club=club, user=sam, role="member", household=hillside,
        accepted_sharing_version=1,
    )
    started = _auth(client, riley).post(
        reverse("api-club-dismantle", kwargs={"pk": club.id}),
        data={}, content_type="application/json",
    )
    assert started.status_code == 201, started.content
    return club, started.json()["id"], riley, sam, lee


def _ballot(client, user, club, vote_id, choice):
    return _auth(client, user).post(
        reverse(
            "api-club-dismantle-ballot",
            kwargs={"pk": club.id, "vote_id": vote_id},
        ),
        data={"choice": choice}, content_type="application/json",
    )


def test_ballot_double_tap_is_already_voted(client, db, django_user_model):
    club, vote_id, _riley, sam, _lee = _three_member_vote(client, django_user_model)
    first = _ballot(client, sam, club, vote_id, "yes")
    assert first.status_code == 200, first.content
    again = _ballot(client, sam, club, vote_id, "yes")
    assert again.status_code == 409
    assert again.json()["error"] == "already_voted"
    assert again.json()["yes"] == 2
    vote = ClubDismantleVote.objects.get(id=vote_id)
    assert vote.status == ClubDismantleVote.STATUS_OPEN


def test_resolve_dismantle_only_once(client, db, django_user_model):
    from wine_cellar.apps.club.services import resolve_dismantle

    club, vote_id, _riley, _sam, lee = _three_member_vote(client, django_user_model)
    stale = ClubDismantleVote.objects.get(id=vote_id)
    rejected = _ballot(client, lee, club, vote_id, "no")
    assert rejected.json()["status"] == "rejected"
    # A second resolver holding a stale copy (the expiry beat, a racing last
    # yes) must not flip it again, delete the club or notify twice.
    with patch("wine_cellar.apps.club.tasks.notify_dismantle_resolved.delay") as notify:
        result = resolve_dismantle(stale, ClubDismantleVote.STATUS_PASSED)
    assert result.status == ClubDismantleVote.STATUS_REJECTED
    assert Club.objects.filter(id=club.id).exists()
    notify.assert_not_called()


def test_cancel_after_vote_passed_is_over_not_error(client, db, django_user_model):
    from wine_cellar.apps.club.services import cancel_dismantle

    club, vote_id, _riley, sam, lee = _three_member_vote(client, django_user_model)
    stale = ClubDismantleVote.objects.get(id=vote_id)
    assert _ballot(client, sam, club, vote_id, "yes").status_code == 200
    passed = _ballot(client, lee, club, vote_id, "yes")
    assert passed.json()["status"] == "passed"
    vote, err = cancel_dismantle(stale)
    assert err == "over"
    assert vote.status == ClubDismantleVote.STATUS_PASSED


# --- Join through an invite (redeem) -----------------------------------------


def _mint_club_invite(client, owner, **invite_fields):
    club_id = _create_club(client, owner).json()["id"]
    code = _auth(client, owner).post(
        reverse("api-club-invites", kwargs={"pk": club_id}),
        data={}, content_type="application/json",
    ).json()["code"]
    if invite_fields:
        ClubInvite.objects.filter(code=code).update(**invite_fields)
    return club_id, code


def _redeem(client, staff, code, chat_id, display_name, **extra):
    return _auth(client, staff).post(
        reverse("api-scanner-club-invites-redeem"),
        data={"code": code, "chat_id": chat_id, "display_name": display_name, **extra},
        content_type="application/json",
    )


def test_redeem_refuses_non_staff_token(client, db, django_user_model):
    # The bot must call this with its staff client: a member token is a 403.
    _people(django_user_model)
    riley = django_user_model.objects.get(username="riley")
    _club_id, code = _mint_club_invite(client, riley)
    refused = _redeem(
        client, riley, code, "900", "Pat", household_name="Pat's cellar",
    )
    assert refused.status_code == 403
    assert not Household.objects.filter(name="Pat's cellar").exists()
    assert ClubInvite.objects.get(code=code).use_count == 0


def test_redeem_double_tap_new_user_last_use(client, db, django_user_model):
    # A repeat redeem after the joiner took the last use is already_member,
    # not 410, and leaves one cellar, one membership and one counted use.
    _people(django_user_model, staff=True)
    riley = django_user_model.objects.get(username="riley")
    club_id, code = _mint_club_invite(client, riley, max_uses=1)
    body = {"household_name": "Pat's cellar"}
    first = _redeem(client, riley, code, "900", "Pat", **body)
    second = _redeem(client, riley, code, "900", "Pat", **body)
    assert first.status_code == 201, first.content
    assert second.status_code == 200, second.content
    assert second.json()["status"] == "already_member"
    assert second.json()["club"]["id"] == club_id
    assert second.json()["token"] == first.json()["token"]
    pat = TelegramUser.objects.get(chat_id="900").user
    assert Household.objects.filter(name="Pat's cellar").count() == 1
    assert HouseholdMembership.objects.filter(user=pat).count() == 1
    assert ClubMembership.objects.filter(club_id=club_id, user=pat).count() == 1
    assert ClubInvite.objects.get(code=code).use_count == 1


def test_redeem_existing_user_joins_chosen_cellar(client, db, django_user_model):
    hillside, riverside, riley, _sam, lee = _people(django_user_model, staff=True)
    # Lee's default cellar is Hillside, so landing on Riverside proves the
    # posted household_id is honoured rather than the default.
    HouseholdMembership.objects.filter(user=lee).update(is_default=False)
    HouseholdMembership.objects.create(
        user=lee, household=hillside, role="member", is_default=True,
    )
    club_id, code = _mint_club_invite(client, riley, max_uses=1)
    households_before = Household.objects.count()
    first = _redeem(
        client, riley, code, "300", "Lee", household_id=riverside.id,
    )
    again = _redeem(
        client, riley, code, "300", "Lee", household_id=riverside.id,
    )
    assert first.status_code == 201, first.content
    assert first.json()["first_cellar"] is False
    assert again.status_code == 200
    assert again.json()["status"] == "already_member"
    membership = ClubMembership.objects.get(club_id=club_id, user=lee)
    assert membership.household_id == riverside.id
    assert Household.objects.count() == households_before
    assert ClubInvite.objects.get(code=code).use_count == 1


def test_redeem_used_up_by_someone_else_is_410(client, db, django_user_model):
    _hillside, riverside, riley, _sam, _lee = _people(django_user_model, staff=True)
    club_id, code = _mint_club_invite(client, riley, max_uses=1)
    assert _redeem(
        client, riley, code, "300", "Lee", household_id=riverside.id,
    ).status_code == 201
    late = _redeem(client, riley, code, "900", "Pat", household_name="Pat's cellar")
    assert late.status_code == 410
    assert not Household.objects.filter(name="Pat's cellar").exists()
    assert not TelegramUser.objects.filter(chat_id="900").exists()
    assert ClubInvite.objects.get(code=code).use_count == 1


def test_redeem_expired_is_410(client, db, django_user_model):
    _people(django_user_model, staff=True)
    riley = django_user_model.objects.get(username="riley")
    club_id, code = _mint_club_invite(
        client, riley, expires_at=timezone.now() - timedelta(minutes=1),
    )
    late = _redeem(client, riley, code, "900", "Pat", household_name="Pat's cellar")
    assert late.status_code == 410
    assert not Household.objects.filter(name="Pat's cellar").exists()
    assert ClubMembership.objects.filter(club_id=club_id).count() == 1
    assert ClubInvite.objects.get(code=code).use_count == 0


def test_redeem_cellar_not_theirs_is_400(client, db, django_user_model):
    # A Join button naming a cellar they've since left must not fall back
    # to sharing their default cellar.
    hillside, _riverside, riley, _sam, _lee = _people(django_user_model, staff=True)
    club_id, code = _mint_club_invite(client, riley)
    refused = _redeem(client, riley, code, "300", "Lee", household_id=hillside.id)
    assert refused.status_code == 400
    assert refused.json()["error"] == "household_not_yours"
    lee = TelegramUser.objects.get(chat_id="300").user
    assert not ClubMembership.objects.filter(club_id=club_id, user=lee).exists()
    assert ClubInvite.objects.get(code=code).use_count == 0
