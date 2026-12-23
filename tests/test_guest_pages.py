"""Finished pages from memory; packages/wagtail-guestcache has the tests of its behaviour."""

from django.conf import settings
from django.urls import get_resolver, reverse
from guestcache.apps import check_settings


def test_settings_fit_together():
    assert check_settings(None) == []


def test_listed_views_exist():
    names = {name.removeprefix("cast:") for name in settings.GUESTCACHE["VIEWS"] if name.startswith("cast:")}
    _, patterns = get_resolver().namespace_dict["cast"]
    assert names <= {name for name in patterns.reverse_dict if isinstance(name, str)}
    assert reverse("home") == "/"
