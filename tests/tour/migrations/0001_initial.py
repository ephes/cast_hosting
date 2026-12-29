from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("cast", "0105_post_automatic_visible_date"), ("wagtailcore", "0098_apitoken")]
    operations = [
        migrations.CreateModel(
            "TourPage",
            [
                (
                    "page_ptr",
                    models.OneToOneField(
                        "wagtailcore.page", models.CASCADE, auto_created=True, parent_link=True, primary_key=True
                    ),
                )
            ],
            bases=("wagtailcore.page",),
        ),
        migrations.CreateModel(
            "Stop",
            [
                ("id", models.BigAutoField(primary_key=True)),
                ("text", models.CharField(max_length=100)),
                ("episode", models.ForeignKey("cast.episode", models.CASCADE, null=True)),
                ("latest_revision", models.ForeignKey("wagtailcore.revision", models.SET_NULL, null=True)),
            ],
        ),
    ]
