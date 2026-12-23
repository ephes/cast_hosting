import re
from unittest import mock

import pytest
from django.core.signals import setting_changed
from django.test import Client
from django.test.client import ClientHandler
from wagtail.models import Locale, Page, Site

from guestcache.conf import config
from guestcache.store import Store

setting_changed.connect(lambda **kwargs: config.cache_clear(), weak=False)

# These name themselves, so that a leak shows up as this text in the answer of somebody else.
NOSY = {
    "HTTP_REFERER": "http://testserver/?q=secret-words",
    "HTTP_USER_AGENT": "secret-browser",
    "HTTP_ACCEPT_LANGUAGE": "secret-language",
    "HTTP_X_FORWARDED_FOR": "203.0.113.77",
    "HTTP_X_FORWARDED_HOST": "secret-host",
    "REMOTE_ADDR": "203.0.113.78",
}


def number(response) -> str:
    """Of the rendering, so that two answers from one rendering can be told from two renderings."""
    return re.search(r"\[(\d+)\]", response.text)[1]


stores: list[Store] = []


@pytest.fixture(autouse=True)
def close_connections():
    """PostgreSQL does not drop the test database while somebody listens."""
    yield
    while stores:
        if (changes := stores.pop().changes) is not None:
            changes.close()


class Process:
    """One server process: its own handler, so its own middleware and its own store."""

    def __init__(self) -> None:
        self.handler = ClientHandler(enforce_csrf_checks=True)
        self.store = None
        with mock.patch("guestcache.middleware.Store", self._create_store):
            self.handler.load_middleware()

    def _create_store(self) -> Store:
        self.store = Store()
        stores.append(self.store)
        return self.store

    def browser(self, **headers) -> Client:
        client = Client(**headers)
        client.handler = self.handler
        return client

    def get(self, path: str, **headers):
        return self.browser().get(path, **headers)

    def is_kept(self, path: str, **headers) -> bool:
        first, second = self.get(path, **headers), self.get(path, **headers)
        return number(first) == number(second)


@pytest.fixture
def process(transactional_db, settings) -> Process:
    return Process()


@pytest.fixture
def home(transactional_db) -> Page:
    from testsite.models import TextPage

    Locale.objects.get_or_create(language_code="en")
    root = Page.objects.filter(depth=1).first() or Page.add_root(title="Root", slug="root")
    page = root.add_child(instance=TextPage(title="Welcome", slug="welcome", text="first"))
    Site.objects.all().delete()
    Site.objects.create(hostname="testserver", root_page=page, is_default_site=True)
    return page
