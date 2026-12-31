from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("wine", "0031_clubcomment_tasteoff_winelist_fk"),
    ]

    operations = [
        migrations.CreateModel(
            name="ReferenceLookupCache",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("key", models.CharField(max_length=64, unique=True)),
                ("payload", models.JSONField(default=dict)),
                ("empty", models.BooleanField(default=False)),
                ("created", models.DateTimeField(auto_now_add=True)),
                ("expires_at", models.DateTimeField()),
            ],
        ),
        migrations.AddIndex(
            model_name="referencelookupcache",
            index=models.Index(
                fields=["expires_at"], name="reflkup_expires_idx",
            ),
        ),
    ]
