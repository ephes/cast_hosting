from django.apps import AppConfig, apps
from django.conf import settings
from django.core import checks
from django.db import DEFAULT_DB_ALIAS
from django.db.models.signals import post_migrate, pre_migrate

CACHE = "guestcache.middleware.GuestCache"
CSRF = "guestcache.csrf.GuestCsrf"
NO_TOKEN = "guestcache.csrf.no_token"


class GuestCacheConfig(AppConfig):
    name = "guestcache"
    verbose_name = "Guest cache"

    def ready(self) -> None:
        checks.register(check_settings)
        # Sent for each app with models, before the first and after the last migration; one app is enough.
        wagtail = apps.get_app_config("wagtailcore")
        pre_migrate.connect(remove_triggers, sender=wagtail)
        post_migrate.connect(install_triggers, sender=wagtail)


def remove_triggers(using: str, **kwargs) -> None:
    from .changes import prepare_migration

    if using == DEFAULT_DB_ALIAS:
        prepare_migration(using)


def install_triggers(using: str, **kwargs) -> None:
    from .changes import install

    if using == DEFAULT_DB_ALIAS:
        install(using)


def check_settings(app_configs, **kwargs) -> list[checks.CheckMessage]:
    found: list[checks.CheckMessage] = []
    middleware = list(settings.MIDDLEWARE)
    if CACHE not in middleware:
        return found
    session = "django.contrib.sessions.middleware.SessionMiddleware"
    if session in middleware and middleware.index(session) < middleware.index(CACHE):
        found.append(checks.Error(f"{CACHE} has to come before {session}.", id="guestcache.E001"))
    engines = [engine for engine in settings.TEMPLATES if engine["BACKEND"].endswith(".DjangoTemplates")]
    if CSRF not in middleware or any(
        NO_TOKEN not in engine.get("OPTIONS", {}).get("context_processors", ()) for engine in engines
    ):
        hint = f"Put {CSRF} in the place of Django's CSRF middleware and add the context processor {NO_TOKEN}."
        found.append(checks.Error("Forms on pages from the cache would not work.", hint=hint, id="guestcache.E002"))
    return found
