"""The page of the CMS for a private site: the switch, who is knocking, who may come in, and the links for them."""

from collections.abc import Iterable, Mapping
from typing import Any

from cast.models import Podcast, Post
from django.conf import settings
from django.db import transaction
from django.db.models import Prefetch
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST
from wagtail.admin import messages
from wagtail.admin.auth import permission_required
from wagtail.admin.menu import MenuItem
from wagtail.admin.ui.components import Component
from wagtail.admin.ui.sidebar import LinkMenuItem
from wagtail.models import Page

from .models import Device, Guest, GuestLink, SiteAccess, hash_of, new_key
from .private_site import INVITATION, clean_name

MANAGE = "hosting.change_siteaccess"  # one right for everything here


def invitation(page: Page | None = None) -> str:
    """The address of a page, or of the site, with the key to knock."""
    address = (page.get_full_url() if page else None) or f"{settings.SITE_URL}/"
    return f"{address}?{INVITATION}={SiteAccess.current().knock_key}"


def waiting_devices() -> list[Device]:
    return list(Device.objects.waiting().order_by("created_at"))


def guests() -> list[Guest]:
    """With their devices, and whether somebody else has the same name."""
    devices = Prefetch("devices", Device.objects.let_in().order_by("-seen_at"))
    people = sorted(Guest.objects.prefetch_related(devices), key=lambda guest: (guest.name.casefold(), guest.pk))
    for guest in people:
        guest.has_namesake = len(named(guest.name, people)) > 1  # type: ignore[attr-defined]
    return people


def named(name: str, people: Iterable[Guest]) -> list[Guest]:
    return [guest for guest in people if guest.name.casefold() == name.casefold()]


@permission_required(MANAGE)
def private_site(request: HttpRequest) -> HttpResponse:
    access = SiteAccess.current()
    context: dict[str, Any] = {"private": access.private, "possible": SiteAccess.possible()}
    if access.private:
        people, waiting = guests(), waiting_devices()
        for device in waiting:  # perhaps the second device of somebody
            device.same_name = named(device.name, people)  # type: ignore[attr-defined]
        posts = Post.objects.live().order_by("-visible_date")[:5]
        context |= {
            "waiting": waiting,
            "guests": people,
            "link": invitation(),
            "posts": [(post, invitation(post)) for post in posts],
        }
    else:
        context["has_podcast"] = Podcast.objects.live().exists()
    return TemplateResponse(request, "hosting/private_site.html", context)


def confirm(request: HttpRequest, title: str, text: str, button: str) -> HttpResponse:
    context = {"title": title, "text": text, "button": button}
    return TemplateResponse(request, "hosting/private_site_confirm.html", context)


@permission_required(MANAGE)
@require_POST
def close(request: HttpRequest) -> HttpResponse:
    if SiteAccess.possible():
        SiteAccess.switch(private=True)
        messages.success(request, gettext("Your site is private now."))
    return redirect("private_site")


@permission_required(MANAGE)
def open_for_everybody(request: HttpRequest) -> HttpResponse:
    if request.method != "POST":
        return confirm(
            request,
            gettext("Open the site for everybody?"),
            gettext("Everybody can then see all published posts and pictures, and search engines can find them."),
            gettext("Open for everybody"),
        )
    SiteAccess.switch(private=False)
    messages.success(request, gettext("Your site is open for everybody now."))
    return redirect("private_site")


@permission_required(MANAGE)
def renew(request: HttpRequest) -> HttpResponse:
    if request.method != "POST":
        return confirm(
            request,
            gettext("Make a new link?"),
            gettext(
                "Nobody can knock with the old link any more, also not with the one in earlier messages. "
                "Whoever is already in stays in."
            ),
            gettext("Make a new link"),
        )
    SiteAccess.objects.filter(pk=1).update(knock_key=new_key())
    messages.success(request, gettext("This is your new link. Send it to your family."))
    return redirect("private_site")


# WHO IS KNOCKING
# ----------------------------------------------------------------------------
@permission_required(MANAGE)
@require_POST
def let_in(request: HttpRequest, pk: int) -> HttpResponse:
    chosen = request.POST.get("guest", "")
    with transaction.atomic():
        device = Device.objects.waiting().select_for_update().filter(pk=pk).first()
        if device is None:  # the second tap on the button, or somebody else was faster
            messages.warning(request, gettext("Nobody is waiting here any more."))
            return redirect("private_site")
        if not chosen and len(named(device.name, Guest.objects.all())) > 1:
            messages.error(request, gettext("Please choose who it is."))
            return redirect("private_site")
        known = get_object_or_404(Guest, pk=chosen) if chosen.isdecimal() else None
        guest = known or Guest.objects.create(name=device.name)
        Device.objects.filter(pk=pk).update(guest=guest, seen_at=timezone.now())
    messages.success(request, gettext("%(name)s can see your site now.") % {"name": guest.name})
    return redirect("private_site")


@permission_required(MANAGE)
@require_POST
def refuse(request: HttpRequest, pk: int) -> HttpResponse:
    Device.objects.filter(pk=pk, guest=None).delete()
    return redirect("private_site")


@permission_required(MANAGE)
@require_POST
def refuse_all(request: HttpRequest) -> HttpResponse:
    Device.objects.filter(guest=None).delete()
    return redirect("private_site")


# WHO MAY COME IN
# ----------------------------------------------------------------------------
@permission_required(MANAGE)
@require_POST
def add_guest(request: HttpRequest) -> HttpResponse:
    name = clean_name(request.POST.get("name", ""))
    if not name:
        messages.error(request, gettext("Please enter a name."))
        return redirect("private_site")
    return new_link(request, Guest.objects.create(name=name))


@permission_required(MANAGE)
@require_POST
def rename_guest(request: HttpRequest, pk: int) -> HttpResponse:
    guest = get_object_or_404(Guest, pk=pk)
    if name := clean_name(request.POST.get("name", "")):
        Guest.objects.filter(pk=pk).update(name=name)
        messages.success(request, gettext("%(old)s is now called %(new)s.") % {"old": guest.name, "new": name})
    else:
        messages.error(request, gettext("Please enter a name."))
    return redirect("private_site")


@permission_required(MANAGE)
@require_POST
def link_for_guest(request: HttpRequest, pk: int) -> HttpResponse:
    return new_link(request, get_object_or_404(Guest, pk=pk))


def new_link(request: HttpRequest, guest: Guest) -> HttpResponse:
    """The only page that ever shows the link. An earlier one no longer works."""
    key = new_key()
    GuestLink.objects.update_or_create(guest=guest, defaults={"key_hash": hash_of(key), "created_at": timezone.now()})
    context = {"guest": guest, "link": f"{settings.SITE_URL}{reverse('welcome', args=[key])}"}
    return TemplateResponse(request, "hosting/private_site_link.html", context)


@permission_required(MANAGE)
def remove_guest(request: HttpRequest, pk: int) -> HttpResponse:
    guest = get_object_or_404(Guest, pk=pk)
    if request.method != "POST":
        return confirm(
            request,
            gettext("Remove %(name)s?") % {"name": guest.name},
            gettext("%(name)s can then no longer see your site, on no device. This works at once.")
            % {"name": guest.name},
            gettext("Remove"),
        )
    guest.delete()
    messages.success(request, gettext("%(name)s can no longer see your site.") % {"name": guest.name})
    return redirect("private_site")


@permission_required(MANAGE)
def remove_device(request: HttpRequest, pk: int) -> HttpResponse:
    device = get_object_or_404(Device.objects.exclude(guest=None).select_related("guest"), pk=pk)
    names = {"name": device.guest.name, "device": device.kind or gettext("Unknown device")}
    if request.method != "POST":
        return confirm(
            request,
            gettext("Remove this device of %(name)s?") % names,
            gettext("%(device)s: your site can then no longer be seen there. Other devices stay as they are.") % names,
            gettext("Remove"),
        )
    device.delete()
    messages.success(request, gettext("The device of %(name)s is removed.") % names)
    return redirect("private_site")


urlpatterns = [
    path("private-site/", private_site, name="private_site"),
    path("private-site/close/", close, name="private_site_close"),
    path("private-site/open/", open_for_everybody, name="private_site_open"),
    path("private-site/renew/", renew, name="private_site_renew"),
    path("private-site/waiting/<int:pk>/let-in/", let_in, name="private_site_let_in"),
    path("private-site/waiting/<int:pk>/refuse/", refuse, name="private_site_refuse"),
    path("private-site/waiting/refuse-all/", refuse_all, name="private_site_refuse_all"),
    path("private-site/guests/add/", add_guest, name="private_site_add_guest"),
    path("private-site/guests/<int:pk>/rename/", rename_guest, name="private_site_rename_guest"),
    path("private-site/guests/<int:pk>/link/", link_for_guest, name="private_site_link"),
    path("private-site/guests/<int:pk>/remove/", remove_guest, name="private_site_remove_guest"),
    path("private-site/devices/<int:pk>/remove/", remove_device, name="private_site_remove_device"),
]


# THE WAY THERE
# ----------------------------------------------------------------------------
class PrivateSiteMenuItem(MenuItem):
    """Among the settings as long as the site is public, in the main menu when it is private."""

    def __init__(self, *, main: bool) -> None:
        self.main = main
        address = reverse("private_site")
        super().__init__(_("Private site"), address, name="private-site", icon_name="lock", order=640)

    def is_shown(self, request: HttpRequest) -> bool:
        return request.user.has_perm(MANAGE) and SiteAccess.current().private == self.main

    def render_component(self, request: HttpRequest) -> LinkMenuItem:
        # A component of its own: the item belongs to all users and threads.
        component = super().render_component(request)
        if self.main and (count := Device.objects.waiting().count()):
            component.label = gettext("Private site (%(count)s)") % {"count": count}
        return component


class KnockingPanel(Component):
    """Who is waiting, first of all on the start page of the CMS."""

    name = "knocking"
    template_name = "hosting/knocking_panel.html"
    order = 5

    def __init__(self, waiting: list[Device]) -> None:
        self.waiting = waiting

    def get_context_data(self, parent_context: Mapping[str, Any]) -> dict[str, Any]:
        return {"waiting": self.waiting}
