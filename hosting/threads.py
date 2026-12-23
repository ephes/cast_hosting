"""Wagtail's CMS in several threads: up to 8.1 it keeps values of one request on objects that all threads share.

Visitors who load audio occupy a thread each, so a site needs threads, and two of them can be in the CMS at once.
``tests/test_threads.py`` shows every fault without its correction, so it also tells when a new Wagtail needs one
no longer or makes one ineffective.
"""

import copy
from functools import wraps
from threading import RLock
from typing import Any

from django.http import HttpRequest
from django.urls import get_resolver
from wagtail.admin.action_menu import _get_base_page_action_menu_items
from wagtail.admin.menu import DismissibleMenuItemMixin
from wagtail.admin.rich_text.converters.contentstate import ContentstateConverter
from wagtail.admin.rich_text.converters.html_to_contentstate import HtmlToContentStateHandler
from wagtail.blocks.base import BlockField
from wagtail.log_actions import registry as log_actions
from wagtail.rich_text import features, get_rewriter


def correct_wagtail() -> None:
    """Each original stays reachable as ``__wrapped__``."""
    convert = ContentstateConverter.from_database_format
    clean = BlockField.clean
    render = DismissibleMenuItemMixin.render_component
    one_at_a_time = RLock()

    @wraps(convert)
    def convert_with_own_parser(self: ContentstateConverter, html: str) -> str:
        # With one parser for all, the editor shows text of another page, and saving keeps it. Fixed in Wagtail 8.2.
        own = copy.copy(self)
        own.html_to_contentstate_handler = HtmlToContentStateHandler(self.features)
        return convert(own, html)

    @wraps(clean)
    def clean_alone(self: BlockField, value: Any) -> Any:
        # Saving a draft makes the fields of the shared blocks optional for a moment. Somebody who publishes in
        # this moment would get through with empty ones, and two drafts can leave a field optional for good.
        # Wagtail cleans forms before it opens a transaction, so nobody waits here with SQLite's write lock.
        with one_at_a_time:
            return clean(self, value)

    @wraps(render)
    def render_own_item(self: DismissibleMenuItemMixin, request: HttpRequest) -> Any:
        # Whether this user has read the news is written on the item in the menu of all users.
        own = copy.copy(self)
        own.attrs = dict(self.attrs)
        return render(own, request)

    ContentstateConverter.from_database_format = convert_with_own_parser
    BlockField.clean = clean_alone
    DismissibleMenuItemMixin.render_component = render_own_item


def fill_registers() -> None:
    """Fill the lists that Wagtail builds at their first use, while there is only one thread.

    Two threads would both add to them, or one would see half a list, until the next restart.
    """
    get_resolver().url_patterns  # noqa: B018 - loads the views and with them every wagtail_hooks
    from wagtail.users.views.groups import get_permission_panel_classes  # needs the loaded apps

    features.get_default_features()
    get_rewriter()
    log_actions.scan_for_actions()
    get_permission_panel_classes()
    _get_base_page_action_menu_items()
