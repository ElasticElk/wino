import importlib
import logging
from unittest.mock import patch

import pytest
from django.apps import apps
from django.contrib.admin.sites import site
from django.db import connection

from wine_cellar.apps.scanner.models import (
    ServiceConfig,
    TelegramBroadcast,
    TelegramUser,
)
from wine_cellar.apps.scanner.tasks import send_telegram_broadcasts
from wine_cellar.conf.celery import celery_app

SEND = "wine_cellar.apps.scanner.tasks._send_telegram"
SLEEP = "wine_cellar.apps.scanner.tasks.time.sleep"


def _token(value="test-token"):
    ServiceConfig.objects.update_or_create(
        key="bot_token", defaults={"value": value},
    )


def _chat(user, chat_id, is_active=True):
    return TelegramUser.objects.create(
        user=user,
        chat_id=chat_id,
        display_name=user.username,
        is_active=is_active,
    )


def _broadcast(**kwargs):
    kwargs.setdefault("message", "<b>Release</b>")
    return TelegramBroadcast.objects.create(**kwargs)


@pytest.mark.django_db
def test_staff_recipients_exclude_non_staff_and_inactive(user_factory):
    staff = user_factory(is_staff=True)
    member = user_factory(is_staff=False)
    inactive_staff = user_factory(is_staff=True)
    staff_chat = _chat(staff, "10")
    _chat(member, "20")
    _chat(inactive_staff, "30", is_active=False)

    ids = list(
        TelegramBroadcast(target=TelegramBroadcast.TARGET_STAFF)
        .recipients()
        .values_list("id", flat=True)
    )
    assert ids == [staff_chat.id]


@pytest.mark.django_db
def test_non_staff_recipients_exclude_staff_and_inactive(user_factory):
    staff = user_factory(is_staff=True)
    member = user_factory(is_staff=False)
    inactive_member = user_factory(is_staff=False)
    _chat(staff, "10")
    member_chat = _chat(member, "20")
    _chat(inactive_member, "30", is_active=False)

    ids = list(
        TelegramBroadcast(target=TelegramBroadcast.TARGET_NON_STAFF)
        .recipients()
        .values_list("id", flat=True)
    )
    assert ids == [member_chat.id]


@pytest.mark.django_db
def test_all_recipients_are_active_only_ordered_by_id(user_factory):
    staff = user_factory(is_staff=True)
    member = user_factory(is_staff=False)
    inactive = user_factory(is_staff=False)
    first = _chat(member, "20")
    second = _chat(staff, "10")
    _chat(inactive, "30", is_active=False)

    ids = list(
        TelegramBroadcast(target=TelegramBroadcast.TARGET_ALL)
        .recipients()
        .values_list("id", flat=True)
    )
    assert ids == [first.id, second.id]


@pytest.mark.django_db
@patch(SLEEP)
@patch(SEND, return_value=True)
def test_task_sends_only_to_staff_target(send, sleep, user_factory):
    _token()
    staff = user_factory(is_staff=True)
    member = user_factory(is_staff=False)
    _chat(staff, "10")
    _chat(member, "20")
    _broadcast(target=TelegramBroadcast.TARGET_STAFF)

    send_telegram_broadcasts()

    send.assert_called_once_with(
        "test-token", "10", "<b>Release</b>", purpose="release_note",
    )
    sleep.assert_not_called()


@pytest.mark.django_db
@patch(SLEEP)
@patch(SEND, return_value=True)
def test_task_sends_to_all_active_with_rate_limit(send, sleep, user_factory):
    _token()
    staff = user_factory(is_staff=True)
    member = user_factory(is_staff=False)
    _chat(staff, "10")
    _chat(member, "20")
    _broadcast(target=TelegramBroadcast.TARGET_ALL, purpose="announce")

    send_telegram_broadcasts()

    chats = [call.args[1] for call in send.call_args_list]
    assert chats == ["10", "20"]
    assert send.call_args.kwargs["purpose"] == "announce"
    sleep.assert_called_once_with(0.1)


@pytest.mark.django_db
@patch(SEND, return_value=True)
def test_running_the_task_twice_does_not_resend(send, user_factory):
    _token()
    staff = user_factory(is_staff=True)
    _chat(staff, "10")
    row = _broadcast()

    send_telegram_broadcasts()
    send_telegram_broadcasts()

    row.refresh_from_db()
    assert send.call_count == 1
    assert row.status == TelegramBroadcast.STATUS_SENT
    assert row.sent_count == 1
    assert row.failed_count == 0
    assert row.started_at is not None
    assert row.completed_at is not None


@pytest.mark.django_db
@patch(SEND, return_value=True)
def test_sending_row_is_not_claimed(send, user_factory):
    _token()
    staff = user_factory(is_staff=True)
    _chat(staff, "10")
    row = _broadcast(status=TelegramBroadcast.STATUS_SENDING)

    send_telegram_broadcasts()

    send.assert_not_called()
    row.refresh_from_db()
    assert row.status == TelegramBroadcast.STATUS_SENDING
    assert row.completed_at is None


@pytest.mark.django_db
@patch(SLEEP)
@patch(SEND, side_effect=[True, False])
def test_partial_delivery_is_sent_with_counts(send, sleep, user_factory):
    _token()
    staff = user_factory(is_staff=True)
    other = user_factory(is_staff=True)
    _chat(staff, "10")
    _chat(other, "20")
    row = _broadcast(target=TelegramBroadcast.TARGET_STAFF)

    send_telegram_broadcasts()

    row.refresh_from_db()
    assert row.status == TelegramBroadcast.STATUS_SENT
    assert row.sent_count == 1
    assert row.failed_count == 1
    assert row.error_message == ""
    sleep.assert_called_once_with(0.1)


@pytest.mark.django_db
@patch(SEND, return_value=False)
def test_all_recipients_failed_marks_failed(send, user_factory):
    _token()
    staff = user_factory(is_staff=True)
    _chat(staff, "10")
    row = _broadcast()

    send_telegram_broadcasts()

    row.refresh_from_db()
    assert row.status == TelegramBroadcast.STATUS_FAILED
    assert row.sent_count == 0
    assert row.failed_count == 1
    assert row.error_message == "all recipients failed"


@pytest.mark.django_db
@patch(SEND, side_effect=RuntimeError("boom"))
def test_unexpected_exception_marks_failed(send, user_factory):
    _token()
    staff = user_factory(is_staff=True)
    _chat(staff, "10")
    row = _broadcast()

    send_telegram_broadcasts()

    row.refresh_from_db()
    assert row.status == TelegramBroadcast.STATUS_FAILED
    assert row.error_message == "RuntimeError: boom"
    assert row.completed_at is not None


@pytest.mark.django_db
@patch(SEND)
def test_missing_bot_token_marks_failed_without_sending(send, user_factory):
    staff = user_factory(is_staff=True)
    _chat(staff, "10")
    row = _broadcast()

    send_telegram_broadcasts()

    send.assert_not_called()
    row.refresh_from_db()
    assert row.status == TelegramBroadcast.STATUS_FAILED
    assert row.error_message == "bot_token missing"
    assert row.sent_count == 0
    assert row.failed_count == 0


@pytest.mark.django_db
@patch(SEND)
def test_empty_queue_is_quiet_noop(send, caplog):
    with caplog.at_level(logging.INFO, logger="wine_cellar.apps.scanner.tasks"):
        send_telegram_broadcasts()
    send.assert_not_called()
    assert caplog.records == []
    assert TelegramBroadcast.objects.count() == 0


@pytest.mark.django_db
@patch(SEND, return_value=True)
def test_empty_recipient_list_is_sent(send):
    _token()
    row = _broadcast()

    send_telegram_broadcasts()

    send.assert_not_called()
    row.refresh_from_db()
    assert row.status == TelegramBroadcast.STATUS_SENT
    assert row.sent_count == 0
    assert row.failed_count == 0


@pytest.mark.django_db
@patch(SEND, return_value=True)
def test_processes_pending_rows_one_at_a_time(send, user_factory):
    _token()
    staff = user_factory(is_staff=True)
    _chat(staff, "10")
    first = _broadcast(message="one")
    second = _broadcast(message="two")

    send_telegram_broadcasts()

    first.refresh_from_db()
    second.refresh_from_db()
    assert first.status == TelegramBroadcast.STATUS_SENT
    assert second.status == TelegramBroadcast.STATUS_SENT
    texts = [call.args[2] for call in send.call_args_list]
    assert texts == ["one", "two"]


@pytest.mark.django_db
def test_raw_sql_insert_uses_database_defaults():
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO scanner_telegrambroadcast (message, target) "
            "VALUES (%s, %s)",
            ["<b>Hello</b>", "staff"],
        )
    row = TelegramBroadcast.objects.get()
    assert row.message == "<b>Hello</b>"
    assert row.target == TelegramBroadcast.TARGET_STAFF
    assert row.purpose == "release_note"
    assert row.status == TelegramBroadcast.STATUS_PENDING
    assert row.sent_count == 0
    assert row.failed_count == 0
    assert row.error_message == ""
    assert row.created_at is not None
    assert row.started_at is None
    assert row.completed_at is None


@pytest.mark.django_db
def test_orm_defaults_match_raw_sql_defaults():
    row = TelegramBroadcast.objects.create(message="hi")
    assert row.target == TelegramBroadcast.TARGET_STAFF
    assert row.purpose == "release_note"
    assert row.status == TelegramBroadcast.STATUS_PENDING
    assert row.sent_count == 0
    assert row.failed_count == 0
    assert row.error_message == ""


def _broadcast_migration():
    return importlib.import_module(
        "wine_cellar.apps.scanner.migrations.0011_telegrambroadcast",
    )


class _SchemaEditor:
    """Quote names without opening Django's schema_editor() (SQLite + atomic)."""

    def __init__(self, conn):
        self.connection = conn

    def quote_name(self, name):
        return self.connection.ops.quote_name(name)


@pytest.mark.django_db
def test_migration_grant_functions_run_cleanly():
    migration = _broadcast_migration()
    editor = _SchemaEditor(connection)
    migration.grant_grok_ro(apps, editor)
    migration.revoke_grok_ro(apps, editor)


@pytest.mark.django_db
def test_grok_ro_grants_select_insert_not_update_or_delete():
    if connection.vendor != "postgresql":
        pytest.skip("postgres-only privilege check")

    migration = _broadcast_migration()
    created = False
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = 'grok_ro'")
        exists = cursor.fetchone() is not None
        if not exists:
            try:
                cursor.execute("CREATE ROLE grok_ro NOLOGIN")
                created = True
            except Exception:
                pytest.skip("cannot create grok_ro role")

    table = TelegramBroadcast._meta.db_table
    editor = _SchemaEditor(connection)
    try:
        migration.grant_grok_ro(apps, editor)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT has_table_privilege(%s, %s, 'SELECT'), "
                "has_table_privilege(%s, %s, 'INSERT'), "
                "has_table_privilege(%s, %s, 'UPDATE'), "
                "has_table_privilege(%s, %s, 'DELETE')",
                [
                    "grok_ro", table, "grok_ro", table,
                    "grok_ro", table, "grok_ro", table,
                ],
            )
            select, insert, update, delete = cursor.fetchone()
            assert select is True
            assert insert is True
            assert update is False
            assert delete is False
            cursor.execute(
                "SELECT pg_get_serial_sequence(%s, 'id')", [table],
            )
            seq = cursor.fetchone()[0]
            if seq:
                cursor.execute(
                    "SELECT has_sequence_privilege(%s, %s, 'USAGE'), "
                    "has_sequence_privilege(%s, %s, 'SELECT'), "
                    "has_sequence_privilege(%s, %s, 'UPDATE')",
                    ["grok_ro", seq, "grok_ro", seq, "grok_ro", seq],
                )
                usage, seq_select, seq_update = cursor.fetchone()
                assert usage is True
                assert seq_select is True
                assert seq_update is False
    finally:
        migration.revoke_grok_ro(apps, editor)
        if created:
            with connection.cursor() as cursor:
                cursor.execute("DROP ROLE grok_ro")


def test_broadcast_is_on_beat_schedule():
    entry = celery_app.conf.beat_schedule["send_telegram_broadcasts"]
    assert entry["task"] == "send_telegram_broadcasts"


def test_broadcast_is_registered_in_admin():
    assert TelegramBroadcast in site._registry
