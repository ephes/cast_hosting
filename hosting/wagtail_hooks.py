"""What makes the first steps in the CMS easier for a customer who has never seen it."""

from collections.abc import Mapping
from typing import Any

from cast.models import Episode, Podcast
from django.http import HttpRequest
from django.urls import reverse
from wagtail import hooks
from wagtail.admin.ui.components import Component
from wagtail.signals import init_new_page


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
            "audio_url": reverse("castaudio:add"),
            "episode_url": reverse("wagtailadmin_pages:add", args=["cast", "episode", self.podcast.pk]),
        }


@hooks.register("construct_homepage_panels")
def add_first_steps(request: HttpRequest, panels: list[Component]) -> None:
    podcast = Podcast.objects.live().first()
    if podcast and request.user.is_superuser:  # the customer; others may lack a right that one of the steps needs
        panels.append(FirstStepsPanel(podcast))


def fill_new_episode(sender: Any, page: Any, **kwargs: Any) -> None:
    """A new episode starts with a text and a player, because its page has no player without the audio block."""
    if isinstance(page, Episode) and not page.body:
        page.body = [("overview", [("paragraph", ""), ("audio", None)])]


init_new_page.connect(fill_new_episode)
