"""Editing an episode with one choice of the audio, for a customer who has never seen a CMS."""

from typing import Any
from uuid import NAMESPACE_URL, uuid5

from cast.forms import AudioForm
from cast.models import Audio, Episode
from cast.models.pages import CustomEpisodeForm
from cast.widgets import AdminAudioChooser
from django.db.models import ForeignKey
from django.utils.translation import gettext_lazy as _
from wagtail.admin.forms.models import register_form_field_override
from wagtail.signals import init_new_page

# The id of the block with the episode's own audio. The open editor sends it back, so the block is
# known as the player even when a draft was saved with another audio in the meantime.
PLAYER_ID = str(uuid5(NAMESPACE_URL, "https://github.com/ephes/cast_hosting#player"))


class EpisodeForm(CustomEpisodeForm):
    """The text gets the podcast audio as its player, because a page has no player without the block."""

    def clean(self) -> dict[str, Any]:
        cleaned_data = super().clean()
        audio, body = cleaned_data.get("podcast_audio"), cleaned_data.get("body")
        if audio is not None and body is not None:
            block = Episode.body.field.stream_block
            sections = block.get_prep_value(body)
            # The newest draft and the published episode; the open form may still hold the audio of either.
            published = Episode.objects.filter(pk=self.instance.pk).values_list("podcast_audio_id", flat=True)
            put_player(sections, audio.pk, before={self.instance.podcast_audio_id, *published})
            cleaned_data["body"] = block.to_python(sections)
        return cleaned_data


def put_player(sections: list[dict], audio: int, before: set[int | None]) -> None:
    """Let the player follow the podcast audio, and add one to a text without it. Other clips stay."""
    for section in sections:
        for block in section["value"]:
            if block["type"] == "audio" and (block["id"] == PLAYER_ID or block["value"] in before | {audio}):
                block.update(value=audio, id=PLAYER_ID)
                return
    overview = next((section for section in sections if section["type"] == "overview"), None)
    if overview is None:
        overview = {"type": "overview", "value": []}
        sections.insert(0, overview)
    overview["value"].append({"type": "audio", "value": audio, "id": PLAYER_ID})


def fill_new_episode(sender: Any, page: Any, parent: Any, **kwargs: Any) -> None:
    if isinstance(page, Episode) and not page.body:
        page.body = [("overview", [("paragraph", "")])]
        page.explicit = parent.specific.explicit


def simplify_editing() -> None:
    Episode.base_form_class = EpisodeForm
    # A window to search or upload an audio, instead of a list of all of them.
    register_form_field_override(ForeignKey, to=Audio, override={"widget": AdminAudioChooser})
    AudioForm.field_order = ["title", "mp3", "m4a", "oga", "opus"]  # what an upload needs comes first
    AudioForm.base_fields["mp3"].help_text = _("One file is enough. Every app and browser plays MP3.")
    init_new_page.connect(fill_new_episode)
