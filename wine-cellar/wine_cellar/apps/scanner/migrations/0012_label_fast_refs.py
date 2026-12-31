from django.db import migrations


def seed_label_fast_refs(apps, schema_editor):
    ServiceConfig = apps.get_model("scanner", "ServiceConfig")
    ServiceConfig.objects.get_or_create(
        key="label_fast_refs",
        defaults={
            "value": "on",
            "description": (
                "Start the ratings/price lookup from a quick identity read "
                "while the full label analysis runs. Set to off for the old "
                "sequential flow (no scanner rebuild)."
            ),
        },
    )


class Migration(migrations.Migration):

    dependencies = [
        ("scanner", "0011_telegrambroadcast"),
    ]

    operations = [
        migrations.RunPython(seed_label_fast_refs, migrations.RunPython.noop),
    ]
