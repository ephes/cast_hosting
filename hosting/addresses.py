"""Old addresses of a podcast, a blog or an episode that got another name.

Wagtail notes the earlier address of a page when its name changes, and redirects it. The addresses of django-cast
below it, first of all the feeds, find the podcast by its name of today alone: without this, everybody who
subscribed under the old name would hear nothing more.
"""

from collections.abc import Callable

from cast.models import Blog, Post
from django.http import HttpRequest, HttpResponse, HttpResponsePermanentRedirect
from django.urls import reverse
from wagtail.contrib.redirects.models import Redirect
from wagtail.models import Site


def old_addresses_middleware(get_response: Callable[[HttpRequest], HttpResponse]) -> Callable:
    def middleware(request: HttpRequest) -> HttpResponse:
        response = get_response(request)
        if response.status_code == 404 and request.method in {"GET", "HEAD"} and (address := _new_address(request)):
            response = HttpResponsePermanentRedirect(address)
        if response.status_code == 301:
            # Browsers would keep it for good, and go round in circles when a podcast gets its old name back.
            response.headers.setdefault("Cache-Control", "max-age=0")
        return response

    return middleware


def _new_address(request: HttpRequest) -> str | None:
    """Where the feed or transcript is now whose address begins with the earlier one of a page."""
    match = request.resolver_match
    if match is None or match.namespace != "cast":
        return None
    names = [name for name in ("slug", "blog_slug", "episode_slug") if name in match.kwargs]
    if not names:
        return None
    model = Post if "episode_slug" in names else Blog
    path = "".join(f"/{match.kwargs[name]}" for name in names)
    # The page of today has the right to its address. This also means that no redirect leads to another one.
    if model.objects.live().filter(url_path__endswith=f"{path}/").exists():
        return None
    pages = model.objects.live().values("pk")
    redirects = Redirect.get_for_site(Site.find_for_request(request))
    found = redirects.filter(old_path__endswith=path, redirect_page__in=pages).order_by("-pk").first()
    if found is None:
        return None
    page = found.redirect_page
    slugs = [page.slug] if model is Blog else [page.get_parent().slug, page.slug]
    address = reverse(match.view_name, kwargs=match.kwargs | dict(zip(names, slugs, strict=True)))
    query = request.META.get("QUERY_STRING", "")
    return f"{address}?{query}" if query else address
