"""What makes the first steps in the CMS easier for a customer who has never seen it."""

from collections.abc import Mapping
from typing import Any

from cast.models import Episode, Podcast
from cast.models.index_pages import normalized_itunes_categories
from cast.views.feed import get_podcast_feed_urls
from django.conf import settings
from django.contrib.auth.models import Permission
from django.db.models import QuerySet
from django.http import HttpRequest
from django.templatetags.static import static
from django.urls import URLPattern, reverse
from django.utils.html import format_html, strip_tags
from django.utils.translation import gettext_lazy as _
from wagtail import hooks
from wagtail.admin.action_menu import ActionMenuItem
from wagtail.admin.menu import Menu, MenuItem, SubmenuMenuItem
from wagtail.admin.ui.components import Component

from . import guests, program_access
from .models import FooterPage, SiteAccess


class FirstStepsPanel(Component):
    """The way to a new episode, on the start page of the CMS that is empty otherwise."""

    name = "first_steps"
    template_name = "hosting/first_steps_panel.html"
    order = 50

    def __init__(self, podcast: Podcast) -> None:
        self.podcast = podcast

    def get_context_data(self, parent_context: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "podcast": self.podcast,
            "podcast_url": reverse("wagtailadmin_pages:edit", args=[self.podcast.pk]),
            "episode_url": reverse("wagtailadmin_pages:add", args=["cast", "episode", self.podcast.pk]),
        }


class PodcastAppsPanel(Component):
    """What Apple Podcasts and Spotify ask for, and when all of it is there, the way to them."""

    name = "podcast_apps"
    template_name = "hosting/podcast_apps_panel.html"
    order = 60

    def __init__(self, podcast: Podcast) -> None:
        self.podcast = podcast

    def get_context_data(self, parent_context: Mapping[str, Any]) -> dict[str, Any]:
        podcast, request = self.podcast, parent_context["request"]
        edit = reverse("wagtailadmin_pages:edit", args=[podcast.pk])

        # In the language in which this process opened the page first.
        first_tab = podcast.get_edit_handler().child_identifiers[0]

        def field(name: str) -> str:
            return f"{edit}#panel-child-{first_tab}-{name}-section"

        episode = Episode.objects.child_of(podcast).order_by("-latest_revision_created_at").first()
        if episode:
            episode_url = reverse("wagtailadmin_pages:edit", args=[episode.pk])
        else:
            episode_url = reverse("wagtailadmin_pages:add", args=["cast", "episode", podcast.pk])
        steps = [
            (_("Cover"), field("itunes_artwork"), podcast.itunes_artwork_id),
            (_("Category"), field("itunes_categories"), normalized_itunes_categories(podcast.itunes_categories)),
            (_("Description"), field("description"), strip_tags(podcast.description).strip()),
            (_("Email address"), field("email"), podcast.email),
            # Only an episode with a file is in a feed.
            (_("First episode, published"), episode_url, get_podcast_feed_urls(podcast, request)),
        ]
        address = reverse("cast:podcast_feed_rss", kwargs={"slug": podcast.slug, "audio_format": "mp3"})
        return {
            "steps": [{"label": label, "url": url, "done": bool(done)} for label, url, done in steps],
            "ready": all(done for _label, _url, done in steps),
            "unpublished": podcast.has_unpublished_changes,
            "podcast_url": edit,
            "podcast_email": podcast.email,
            "feed_url": f"{settings.SITE_URL}{address}",
        }


class FooterPagesPanel(Component):
    """Asks for the texts of the drafts that setup_instance made."""

    name = "footer_pages"
    template_name = "hosting/footer_pages_panel.html"
    order = 70

    def __init__(self, drafts: list[FooterPage]) -> None:
        self.drafts = drafts

    def get_context_data(self, parent_context: Mapping[str, Any]) -> dict[str, Any]:
        return {"drafts": self.drafts}


class AccountPanel(Component):
    """The way back to the management site."""

    name = "account"
    template_name = "hosting/account_panel.html"
    order = 10

    def get_context_data(self, parent_context: Mapping[str, Any]) -> dict[str, Any]:
        return {"account_url": settings.ACCOUNT_URL}


@hooks.register("construct_homepage_panels")
def add_first_steps(request: HttpRequest, panels: list[Component]) -> None:
    private = SiteAccess.current().private
    if private and request.user.has_perm(guests.MANAGE) and (waiting := guests.waiting_devices()):
        panels.append(guests.KnockingPanel(waiting))
    if not request.user.is_superuser:  # the customer; others may lack a right that one of the steps needs
        return
    if settings.ACCOUNT_URL:
        panels.append(AccountPanel())
    if podcast := Podcast.objects.live().first():
        panels.append(FirstStepsPanel(podcast))
        if not private:  # else no app gets the feed
            panels.append(PodcastAppsPanel(podcast))
    if drafts := list(FooterPage.objects.not_live().order_by("path")):
        panels.append(FooterPagesPanel(drafts))


@hooks.register("insert_editor_js")
def wait_for_autosave() -> str:
    return format_html('<script src="{}"></script>', static("hosting/autosave.js"))


@hooks.register("construct_page_action_menu")
def publish_first(menu_items: list[ActionMenuItem], request: HttpRequest, context: dict[str, Any]) -> None:
    """Make "Publish" the visible button; saving a draft moves to the menu behind the arrow.

    Who may publish needs nobody's approval. The others keep the button that asks for it.
    """
    if any(item.name == "action-publish" for item in menu_items):
        menu_items[:] = [item for item in menu_items if item.name != "action-submit"]
    menu_items.sort(key=lambda item: item.name != "action-publish")


# What an episode or a post needs, by the names of the menu items, which stay the same in every language.
MAIN_MENU = {"explorer", "photos", "audio", "images", "private-site", "settings"}


@hooks.register("construct_main_menu", order=1000)  # after everything that adds or removes an item
def move_the_rest_to_more(request: HttpRequest, menu_items: list[MenuItem]) -> None:
    """Nothing is lost: what a beginner does not need, also from other apps, is one click further away."""
    rest = [item for item in menu_items if item.name not in MAIN_MENU]
    if rest:
        menu_items[:] = [item for item in menu_items if item.name in MAIN_MENU]
        more = Menu(items=rest)
        menu_items.append(SubmenuMenuItem(_("More"), more, name="more", icon_name="list-ul", order=20000))


@hooks.register("register_admin_urls")
def own_urls() -> list[URLPattern]:
    return [*program_access.urlpatterns, *guests.urlpatterns]


@hooks.register("register_permissions")
def private_site_permission() -> QuerySet[Permission]:
    """For the form of a group, so that a second account can let people in too."""
    return Permission.objects.filter(content_type__app_label="hosting", codename="change_siteaccess")


@hooks.register("register_admin_menu_item")
def private_site_menu_item() -> MenuItem:
    return guests.PrivateSiteMenuItem(main=True)


@hooks.register("register_settings_menu_item")
def private_site_settings_item() -> MenuItem:
    return guests.PrivateSiteMenuItem(main=False)


@hooks.register("register_settings_menu_item")
def program_access_menu_item() -> MenuItem:
    return program_access.ProgramsMenuItem()


# There is one site, whose address comes from the environment, and one customer who may do everything.
# The pages stay where they are for whoever knows their address.
NOT_FOR_CUSTOMERS = {"groups", "sites", "workflows", "workflow-tasks"}


@hooks.register("construct_settings_menu")
@hooks.register("construct_reports_menu")
def hide_technical_settings(request: HttpRequest, menu_items: list[MenuItem]) -> None:
    menu_items[:] = [item for item in menu_items if item.name not in NOT_FOR_CUSTOMERS]
