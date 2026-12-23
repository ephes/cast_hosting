"""What makes the first steps in the CMS easier for a customer who has never seen it."""

from collections.abc import Mapping
from typing import Any

from cast.models import Podcast
from django.http import HttpRequest
from django.urls import reverse
from wagtail import hooks
from wagtail.admin.action_menu import ActionMenuItem
from wagtail.admin.ui.components import Component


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


@hooks.register("construct_homepage_panels")
def add_first_steps(request: HttpRequest, panels: list[Component]) -> None:
    podcast = Podcast.objects.live().first()
    if podcast and request.user.is_superuser:  # the customer; others may lack a right that one of the steps needs
        panels.append(FirstStepsPanel(podcast))


@hooks.register("construct_page_action_menu")
def publish_first(menu_items: list[ActionMenuItem], request: HttpRequest, context: dict[str, Any]) -> None:
    """Make "Publish" the visible button; saving a draft moves to the menu behind the arrow."""
    menu_items.sort(key=lambda item: item.name != "action-publish")
