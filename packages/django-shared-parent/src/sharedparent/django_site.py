"""Django in the parent and in the site.

The parent loads the project with the settings of an empty template site and renders its pages once. A site then
reads its own environment and puts its own values into the finished settings.
"""

import contextvars
import gc
import importlib.util
import os
import sys
import warnings
from typing import Any

from django.conf import global_settings, settings
from django.core.handlers.wsgi import WSGIHandler
from django.core.signals import setting_changed


def load(project: str) -> WSGIHandler:
    """Load everything and use it once, so that the sites share the memory. Leaves no connection and no content."""
    import django

    django.setup()
    # Django's own way to let caches of settings go. Their receivers are only loaded for tests otherwise.
    importlib.import_module("django.test.signals")
    # In a context of its own: what the pages leave in context variables goes with it.
    contextvars.copy_context().run(use, project)
    gc.collect()  # closes what the used middleware still had open
    # Its middleware is new and has never seen a request.
    return WSGIHandler()


def use(project: str) -> None:
    from django.test import Client

    client = Client(headers={"host": settings.ALLOWED_HOSTS[0]}, raise_request_exception=False)
    importlib.import_module(project).warm_up(client)
    forget_content()  # in the same context, others do not see the open connections and caches


def forget_content() -> None:
    """Nothing that came out of the template's database may reach a site."""
    from django.apps import apps
    from django.core.cache import caches
    from django.core.cache.backends.locmem import LocMemCache
    from django.db import connections

    connections.close_all()
    for alias in list(connections):
        del connections[alias]
    for cache in caches.all(initialized_only=True):
        if isinstance(cache, LocMemCache):
            cache.clear()  # its content would outlive the object
        cache.close()
    setting_changed.send(sender=None, setting="CACHES", value=settings.CACHES, enter=True)
    for label in ("contenttypes.ContentType", "sites.Site"):
        if apps.is_installed(f"django.contrib.{label.partition('.')[0]}"):
            apps.get_model(label).objects.clear_cache()


def freeze() -> None:
    """The garbage collector writes to every object it looks at, and a written page is no longer shared."""
    gc.collect()
    gc.disable()
    gc.freeze()
    gc.collect()  # sets its counters back


def read_settings() -> dict[str, Any]:
    """The names of the settings module with their values for the current environment, untouched by Django."""
    spec = importlib.util.find_spec(settings.SETTINGS_MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return vars(module)


def become(env: dict[str, str], project: str, template: dict[str, Any]) -> None:
    """Put the values of a site into the settings, as far as they differ from those of the template.

    Also turns the garbage collector on again, lets the values of the template go and calls ``begin`` of the project.
    """
    gc.enable()
    os.environ.clear()
    os.environ.update(env, DJANGO_SETTINGS_MODULE=settings.SETTINGS_MODULE)
    site = read_settings()
    for name in template.keys() - site.keys():
        if name.isupper():
            site[name] = getattr(global_settings, name, None)  # what Django does without the setting
    names = [name for name in site if name.isupper()]
    changed = [name for name in names if name not in template or site[name] != template[name]]
    module = importlib.import_module(project)
    if refused := set(changed) - module.MAY_DIFFER:
        raise SystemExit(f"these settings must be the same for all sites of a parent: {', '.join(sorted(refused))}")
    for name in changed:
        setattr(settings, name, site[name])
    template.clear()
    vars(sys.modules[settings.SETTINGS_MODULE]).update(site)  # for code that imports from it
    with warnings.catch_warnings(action="ignore"):
        for name in changed:
            setting_changed.send(sender=None, setting=name, value=site[name], enter=True)
    if hasattr(module, "begin"):
        module.begin()
