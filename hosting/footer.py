"""The links to the legal notice and the privacy policy at the bottom of every page, whatever its theme.

Four themes leave a place for links of the site in their footer, see ``templates/cast/``. The others have no footer,
so ``hosting.themes.Loader`` gives them one.
"""

from collections.abc import Callable
from typing import Any

from cast.models.repository import contexts
from django.http import HttpRequest

Links = list[tuple[str, str]]


def footer_links(request: HttpRequest | None) -> Links:
    """Address and title of the published pages for the footer. Asks the database once for each request."""
    from .models import FooterPage

    links = getattr(request, "_footer_links", None)
    if links is None:
        pages = FooterPage.objects.live().public().order_by("path").only("title", "url_path")
        links = [(page.get_url(), page.title) for page in pages]
        if request is not None:
            request._footer_links = links  # type: ignore[attr-defined]
    return links


def context_processor(request: HttpRequest) -> dict[str, Callable[[], Links]]:
    """A function, so that only templates with a footer ask the database."""
    return {"footer_links": lambda: footer_links(request)}


def keep_out_of_the_navigation() -> None:
    """django-cast puts every page below the start page at the top of all others."""
    all_links = contexts.root_navigation

    def root_navigation(site: Any, request: HttpRequest) -> Links:
        links = all_links(site, request)
        # Without other pages there is nothing to take away.
        return [link for link in links if link not in footer_links(request)] if len(links) > 1 else links

    contexts.root_navigation = root_navigation
