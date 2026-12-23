from django.core.cache import caches
from django.test import Client

MAY_DIFFER = {"SITE_NAME", "SECRET_KEY", "ALLOWED_HOSTS"}


def warm_up(client: Client) -> None:
    caches["memory"].set("template", "value")
    assert client.get("/").status_code == 200
