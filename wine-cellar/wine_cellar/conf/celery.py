import os

from celery import Celery
from celery.schedules import crontab

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "wine_cellar.config.settings")

celery_app = Celery()
celery_app.config_from_object("django.conf:settings", namespace="CELERY")
celery_app.autodiscover_tasks()

celery_app.conf.beat_schedule = {
    "drink_by_reminder": {
        "task": "drink_by_reminder",
        "schedule": crontab(minute="30", hour="2"),
    },
    "empty_cellar_nudge": {
        "task": "empty_cellar_nudge",
        "schedule": crontab(minute="0", hour="10"),
    },
    "expire_dismantle_votes": {
        "task": "expire_dismantle_votes",
        "schedule": crontab(minute="*/15"),
    },
    "flush_club_notices": {
        "task": "flush_club_notices",
        "schedule": crontab(minute="*"),
    },
    "send_club_summaries": {
        "task": "send_club_summaries",
        "schedule": crontab(minute="*"),
    },
    "close_stale_tasteoffs": {
        "task": "close_stale_tasteoffs",
        "schedule": crontab(minute="15", hour="3"),
    },
    "send_telegram_broadcasts": {
        "task": "send_telegram_broadcasts",
        "schedule": crontab(minute="*"),
    },
}
