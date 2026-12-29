"""A private site: strangers get nothing of it, whatever they ask for.

``door`` stands in front of the cache for guests and of everything that looks at the address. As long as the site
is public it only reads the switch. On a private site it lets three kinds of visitors in:

- whoever is signed in to the CMS,
- browsers of people whom the editors have let in; a cookie with a random key tells them,
- programs with an access of their own, but only to the editor API (``program_access.py``).

All others get the same page for every address, whether there is something or not. With the link for the family
they can knock there, and the editors open (``guests.py``). A few pages have to answer strangers, first of all the
login (``FOR_STRANGERS``); their errors are replaced, because the error pages of the themes name the site.
"""

import logging
from collections.abc import Callable
from datetime import timedelta
from importlib import import_module

from django.conf import settings
from django.contrib.auth import get_user
from django.core.exceptions import SuspiciousOperation
from django.db import transaction
from django.db.models import Q
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.http.response import HttpResponseBase
from django.template.loader import render_to_string
from django.urls import Resolver404, ResolverMatch, resolve, reverse
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.crypto import constant_time_compare
from django.utils.http import urlencode
from django.views.decorators.http import require_http_methods

from .models import MONTH, WEEK, YEAR, Device, GuestLink, SiteAccess, hash_of, new_key
from .program_access import ONLY_FOR

logger = logging.getLogger(__name__)

GetResponse = Callable[[HttpRequest], HttpResponseBase]

INVITATION = "invite"  # parameter with the key of the family, on any address of the site
MAX_WAITING = 20
DAY = timedelta(days=1)

# Views that answer strangers too. None of them shows anything of the site.
FOR_STRANGERS = {
    "health",
    "pdcst-login",
    "welcome",
    "wagtailadmin_login",
    "wagtailadmin_logout",
    "wagtailadmin_password_reset",
    "wagtailadmin_password_reset_done",
    "wagtailadmin_password_reset_confirm",
    "wagtailadmin_password_reset_complete",
    # scripts and icons of these pages
    "wagtailadmin_javascript_catalog",
    "wagtailadmin_sprite",
}


def door(get_response: GetResponse) -> GetResponse:
    def middleware(request: HttpRequest) -> HttpResponseBase:
        # In each error Django would answer with an error page of the theme.
        try:
            # Wagtail sends a preview through the middleware once more, on behalf of a visitor who is already inside.
            private = not getattr(request, "is_dummy", False) and SiteAccess.current().private
        except Exception:
            logger.exception("Nobody knows whether the site is private.")
            return protect(request, page("broken", status=500))
        if not private:
            return get_response(request)
        try:
            response = answer(request, get_response)
        except SuspiciousOperation:
            response = page("closed", status=400)
        except Exception:
            logger.exception("The door of the private site failed.")
            response = page("broken", status=500)
        return protect(request, response)

    return middleware


def answer(request: HttpRequest, get_response: GetResponse) -> HttpResponseBase:
    key = request.COOKIES.get(settings.GUEST_COOKIE_NAME, "")
    device = Device.objects.filter(key_hash=hash_of(key)).first() if key else None
    inside = device is not None and device.guest_id and device.seen_at > timezone.now() - YEAR
    # The cache for guests does not touch a request with an attribute that it does not know.
    request.let_in = bool(inside or is_editor(request))  # type: ignore[attr-defined]
    if not request.let_in:
        return answer_stranger(request, get_response, device)
    response = get_response(request)
    if inside and device.seen_at < timezone.now() - DAY:
        # The year begins again. Once a day is enough, and the pictures of a page come at the same moment.
        unchanged = Device.objects.filter(pk=device.pk, seen_at=device.seen_at)
        if unchanged.update(seen_at=timezone.now()):
            remember(response, key)
    return response


def is_editor(request: HttpRequest) -> bool:
    """Whether the session belongs to somebody who may open the CMS. The session middleware comes later."""
    key = request.COOKIES.get(settings.SESSION_COOKIE_NAME)
    if not key:
        return False
    visitor = HttpRequest()
    visitor.session = import_module(settings.SESSION_ENGINE).SessionStore(key)
    return get_user(visitor).has_perm("wagtailadmin.access_admin")


def protect(request: HttpRequest, response: HttpResponseBase) -> HttpResponseBase:
    try:
        is_file = resolve(request.path_info).view_name == "media"
    except Resolver404:
        is_file = False
    if is_file and response.status_code in {200, 206, 304} and not response.has_header("Cache-Control"):
        # The browser may keep pictures, but has to ask each time whether it may still show them.
        response.headers["Cache-Control"] = "private, no-cache"
    else:
        response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Robots-Tag"] = "noindex"
    response.headers["Referrer-Policy"] = "same-origin"  # addresses may have a key
    patch_vary_headers(response, ["Cookie"])
    return response


# STRANGERS
# ----------------------------------------------------------------------------
def answer_stranger(request: HttpRequest, get_response: GetResponse, device: Device | None) -> HttpResponseBase:
    try:
        match = resolve(request.path_info)
    except Resolver404:
        match = None
    if match and (match.view_name in FOR_STRANGERS or is_program(request, match)):
        response = get_response(request)
        if response.status_code < 400 or getattr(response, "for_strangers", False):
            return response
        if response.get("Content-Type", "").startswith("application/json"):
            return response  # to a program
        return page("closed", status=response.status_code)
    # As Wagtail does it: the scripts of the CMS notice by the status that the login has ended.
    if match and match.route.startswith(("cms/", "admin/")) and "X-Requested-With" not in request.headers:
        return HttpResponseRedirect(login_address(request))
    return knock(request, device)


def is_program(request: HttpRequest, match: ResolverMatch) -> bool:
    """The editor API checks the key itself and refuses everybody without one."""
    return match.route.startswith(ONLY_FOR) and request.headers.get("Authorization", "").startswith("Token ")


def knock(request: HttpRequest, device: Device | None) -> HttpResponse:
    access = SiteAccess.current()
    invitation = request.GET.get(INVITATION, "")
    invited = bool(invitation) and constant_time_compare(invitation, access.knock_key)
    login = login_address(request)
    if device is not None and device.guest_id is None and device.seen_at > timezone.now() - MONTH:
        return page("waiting", status=403, name=device.name, login=login)
    if not invited:
        return page("closed", status=403, old_link=bool(invitation), login=login)
    if request.method != "POST":  # a preview in a chat gets here too, and shows only what this page says
        return page("knock", login=login)
    if request.content_type != "application/x-www-form-urlencoded" or is_from_elsewhere(request):
        return page("knock", status=400, login=login)
    name = clean_name(request.POST.get("name", ""))
    if not name:
        return page("knock", status=400, no_name=True, login=login)
    with transaction.atomic():
        SiteAccess.objects.select_for_update().get(pk=access.pk)  # one after the other, or there would be 21
        now = timezone.now()
        Device.objects.filter(Q(guest=None, seen_at__lte=now - MONTH) | Q(seen_at__lte=now - YEAR)).delete()
        if Device.objects.waiting().count() >= MAX_WAITING:
            return page("full", status=429, login=login)
        key = add_device(request, name=name)
    response = HttpResponseRedirect(request.get_full_path())
    remember(response, key)
    return response


def is_from_elsewhere(request: HttpRequest) -> bool:
    """These forms are answered before Django checks where they come from. Old browsers do not say it."""
    return request.headers.get("Sec-Fetch-Site", "none") not in {"none", "same-origin"}


def clean_name(text: str) -> str:
    return " ".join("".join(char if char.isprintable() else " " for char in text).split())[:40].strip()


def login_address(request: HttpRequest) -> str:
    return f"{reverse('wagtailadmin_login')}?{urlencode({'next': request.get_full_path()})}"


def page(state: str, *, status: int = 200, request: HttpRequest | None = None, **context: object) -> HttpResponse:
    """One of the pages for strangers. The template must not get anything of the site."""
    text = render_to_string("hosting/door.html", {"state": state, **context}, request)
    # For the script of a page that waits.
    return HttpResponse(text, status=status, headers={"X-Door": state})


# DEVICES
# ----------------------------------------------------------------------------
KINDS = (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"))
KINDS += (("Macintosh", "Mac / iPad"), ("CrOS", "Chromebook"), ("Linux", "Linux"))  # an iPad calls itself a Mac
BROWSERS = (("Edg", "Edge"), ("SamsungBrowser", "Samsung Internet"), ("Firefox", "Firefox"), ("FxiOS", "Firefox"))
BROWSERS += (("CriOS", "Chrome"), ("Chrome", "Chrome"), ("Safari", "Safari"))


def kind_of_device(user_agent: str) -> str:
    found = [next((name for part, name in names if part in user_agent), "") for names in (KINDS, BROWSERS)]
    return ", ".join(filter(None, found))


def add_device(request: HttpRequest, **fields: object) -> str:
    """Return its key, which is nowhere but in the cookie."""
    key = new_key()
    kind = kind_of_device(request.headers.get("User-Agent", ""))
    Device.objects.create(key_hash=hash_of(key), kind=kind, **fields)
    return key


def remember(response: HttpResponseBase, key: str) -> None:
    response.set_cookie(
        settings.GUEST_COOKIE_NAME,
        key,
        max_age=YEAR,
        secure=settings.SESSION_COOKIE_SECURE,
        httponly=True,
        samesite="Lax",  # not Strict: every visit begins with a link in a chat
    )


@require_http_methods(["GET", "HEAD", "POST"])
def welcome(request: HttpRequest, key: str) -> HttpResponse:
    """The link for one person. Only the button uses it up: chats and mail programs open links on their own."""
    if getattr(request, "let_in", True):  # also on a public site
        return HttpResponseRedirect("/")
    links = GuestLink.objects.filter(key_hash=hash_of(key), created_at__gt=timezone.now() - WEEK)
    if request.method == "POST":
        with transaction.atomic():
            link = links.select_related("guest").first()
            # With the key once more: the editors may have made a new link since, which has to stay.
            if link is not None and links.filter(pk=link.pk).delete()[0]:
                old = request.COOKIES.get(settings.GUEST_COOKIE_NAME, "")
                Device.objects.filter(key_hash=hash_of(old), guest=None).delete()  # has knocked before
                response = HttpResponseRedirect("/")
                remember(response, add_device(request, name=link.guest.name, guest=link.guest))
                return response
    if not links.exists():
        response = page("used", status=403)
        response.for_strangers = True  # type: ignore[attr-defined]
        return response
    return page("welcome", request=request)
