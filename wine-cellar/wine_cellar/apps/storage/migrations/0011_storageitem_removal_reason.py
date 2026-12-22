from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("storage", "0010_storageitem_removed_at"),
    ]

    operations = [
        migrations.AddField(
            model_name="storageitem",
            name="removal_reason",
            field=models.CharField(
                blank=True,
                choices=[
                    ("drank", "Drank"),
                    ("removed", "Removed"),
                ],
                max_length=16,
                null=True,
            ),
        ),
    ]
