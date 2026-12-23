"""Two people in the CMS at the same moment. Each fault of Wagtail is shown without its correction too.

If a test fails for ``corrected=False``, Wagtail has fixed the fault: remove the correction. If one fails for
``corrected=True``, the correction in ``hosting/threads.py`` no longer reaches the place.
"""

import json
import os
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from types import SimpleNamespace

import pytest
from cast.models import Episode
from django.core.exceptions import ValidationError
from wagtail.admin.menu import DismissibleMenuItem, DismissibleMenuItemMixin, MenuItem
from wagtail.admin.rich_text.converters.contentstate import ContentstateConverter
from wagtail.admin.rich_text.converters.html_to_contentstate import HtmlToContentStateHandler
from wagtail.blocks import FieldBlock
from wagtail.blocks.base import BlockField

both_ways = pytest.mark.parametrize("corrected", [True, False])


@pytest.fixture
def switch(monkeypatch):
    """Run something in a second thread in the middle of the first call of a method, where Python may switch too."""
    with ThreadPoolExecutor(1) as second_thread:

        def switch(owner: type, name: str, action: Callable[[], object], has_to_wait: bool = False) -> list[Future]:
            original, started = getattr(owner, name), []

            def method(*args):
                if not started:
                    started.append(None)  # first: the action calls the method as well
                    started[0] = second_thread.submit(action)
                    if has_to_wait:  # for a lock that this thread holds
                        wait(started, timeout=0.5)
                    else:
                        started[0].exception(timeout=30)  # a slow machine is a TimeoutError, not a result
                return original(*args)

            monkeypatch.setattr(owner, name, method)
            return started

        yield switch


def without_correction(monkeypatch, owner: type, name: str) -> None:
    monkeypatch.setattr(owner, name, getattr(owner, name).__wrapped__)


@both_ways
def test_editor_shows_only_the_text_of_its_own_page(monkeypatch, switch, corrected):
    if not corrected:
        without_correction(monkeypatch, ContentstateConverter, "from_database_format")
    editor = Episode.body.field.stream_block.child_blocks["overview"].child_blocks["paragraph"].field.widget

    def texts(name: str) -> list[str]:
        value = editor.format_value(f"<p>{name} one</p><p>{name} two</p>")
        return [block["text"] for block in json.loads(value)["blocks"]]

    second = switch(HtmlToContentStateHandler, "handle_data", lambda: texts("Berta"))
    try:
        first = texts("Anna")
    except AssertionError, AttributeError, IndexError:  # the other way in which the shared parser fails
        first = None
    assert (first == ["Anna one", "Anna two"]) is corrected
    assert second[0].result() == ["Berta one", "Berta two"]


@both_ways
def test_nobody_publishes_empty_fields_while_a_draft_is_saved(monkeypatch, switch, corrected):
    if not corrected:
        without_correction(monkeypatch, BlockField, "clean")
    body = Episode.body.field.stream_block

    def episode(source: str):
        code = {"type": "code", "value": {"language": "python", "source": source}}
        return body.to_python([{"type": "overview", "value": [code]}])

    def publish() -> str:
        try:
            BlockField(body).clean(episode(""))
        except ValidationError:
            return "refused"
        return "published"

    assert publish() == "refused"
    draft = BlockField(body)
    draft.is_deferred_validation = True
    second = switch(FieldBlock, "clean", publish, has_to_wait=corrected)
    draft.clean(episode(""))
    assert second[0].result() == ("refused" if corrected else "published")


@both_ways
def test_read_news_are_read_for_one_user_only(monkeypatch, switch, corrected):
    if not corrected:
        without_correction(monkeypatch, DismissibleMenuItemMixin, "render_component")
    news = DismissibleMenuItem("News", "/news/", name="news")

    def is_read(**read: bool) -> bool:
        request = SimpleNamespace(user=SimpleNamespace(wagtail_userprofile=SimpleNamespace(dismissibles=read)))
        return "data-w-dismissible-dismissed-value" in news.render_component(request).attrs

    second = switch(MenuItem, "render_component", lambda: is_read(news=True))
    assert is_read() is not corrected
    assert second[0].result() is True


REGISTERS = """
{start}
from wagtail import hooks, log_actions, rich_text
from wagtail.admin import action_menu
from wagtail.users.views import groups

print(all([
    hooks._searched_for_hooks,
    rich_text.features.has_scanned_for_features,
    rich_text.get_rewriter.cache_info().currsize == 1,
    log_actions.registry.has_scanned_for_actions,
    groups._permission_panel_classes is not None,
    action_menu.BASE_PAGE_ACTION_MENU_ITEMS is not None,
]))
"""


@pytest.mark.parametrize(
    ("start", "full"),
    [
        ("import config.wsgi", True),
        ("from django.core.wsgi import get_wsgi_application; get_wsgi_application()", False),
    ],
)
def test_registers_are_full_before_the_server_starts_its_threads(start, full):
    env = os.environ | {"DJANGO_SETTINGS_MODULE": "tests.settings"}
    done = subprocess.run(
        [sys.executable, "-c", REGISTERS.format(start=start)], env=env, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == str(full)
