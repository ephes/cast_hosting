"""Editing an episode with one choice of the audio, for a customer who has never seen a CMS."""

from typing import Any
from uuid import NAMESPACE_URL, uuid5

from cast.forms import AudioForm, AudioUploadForm
from cast.models import Audio, Episode, Podcast
from cast.models.pages import CustomEpisodeForm
from cast.podcast_form import GuidedPodcastForm
from cast.widgets import AdminAudioChooser
from django.db.models import ForeignKey
from django.utils.translation import gettext_lazy as _
from wagtail.admin.forms.models import register_form_field_override
from wagtail.blocks import StreamValue
from wagtail.signals import init_new_page

# The id of the block with the episode's own audio. Opening an episode sets it, and the open form sends it
# back, so the player stays known although Wagtail saves drafts with another audio in the meantime.
PLAYER_ID = str(uuid5(NAMESPACE_URL, "https://github.com/ephes/cast_hosting#player"))


class EpisodeForm(CustomEpisodeForm):
    """The text gets the podcast audio as its player, because a page has no player without the block."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        episode = kwargs.get("instance")
        if episode is not None and episode.podcast_audio_id:
            episode.body = with_player(episode.body, episode.podcast_audio_id)
        super().__init__(*args, **kwargs)

    def clean(self) -> dict[str, Any]:
        cleaned_data = super().clean()
        audio, body = cleaned_data.get("podcast_audio"), cleaned_data.get("body")
        if audio is not None and body is not None:
            cleaned_data["body"] = with_player(body, audio.pk)
        return cleaned_data


def with_player(body: StreamValue, audio: int) -> StreamValue:
    block = Episode.body.field.stream_block
    sections = block.get_prep_value(body)
    put_player(sections, audio)
    return block.to_python(sections)


def put_player(sections: list[dict], audio: int) -> None:
    """Let the player play the podcast audio, and add one to a text without it. Other clips stay."""
    clips = [block for section in sections for block in section["value"] if block["type"] == "audio"]
    players = [clip for clip in clips if clip["id"] == PLAYER_ID] or [clip for clip in clips if clip["value"] == audio]
    if players:
        players[0].update(value=audio, id=PLAYER_ID)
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


def show_categories() -> None:
    """Move the categories out of the collapsed settings, below the cover."""
    panels = Podcast.content_panels
    for group in panels:
        for panel in list(getattr(group, "children", [])):
            if getattr(panel, "field_name", "") == "itunes_categories":
                group.children.remove(panel)
                names = [getattr(other, "field_name", "") for other in panels]
                panels.insert(names.index("itunes_artwork") + 1, panel)
                return


def ask_for_a_file() -> None:
    """An audio without a file can be published too, and then nobody can hear the episode and no feed has it.

    The form for a new audio has one field for the file, the one for editing has a field for each format.
    """
    AudioUploadForm.base_fields["file"].error_messages["required"] = _("Choose the file with your audio.")
    check_the_rest = AudioForm.clean

    def clean(form: AudioForm) -> dict[str, Any]:
        cleaned_data = check_the_rest(form)
        # A file that was refused has its own error.
        if "mp3" in form.fields and not any(
            form.cleaned_data.get(name) or name in form.errors for name in Audio.audio_formats
        ):
            form.add_error("mp3", _("Choose the file with your audio."))
        return cleaned_data

    AudioForm.clean = clean


def simplify_editing() -> None:
    Podcast.base_form_class = GuidedPodcastForm  # uploads the cover, categories from a list
    show_categories()
    Episode.base_form_class = EpisodeForm
    # A window to search or upload an audio, instead of a list of all of them.
    register_form_field_override(ForeignKey, to=Audio, override={"widget": AdminAudioChooser})
    AudioForm.field_order = ["title", "mp3", "m4a", "oga", "opus"]
    AudioForm.base_fields["mp3"].help_text = _("One file is enough. Every app and browser plays MP3.")
    ask_for_a_file()
    init_new_page.connect(fill_new_episode)
