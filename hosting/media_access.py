"""Who may load a file from the local disk.

What a page shows is as public as the page: everybody gets it as soon as one published page has it, and nobody
but the editors before that. The rules for a page are those of django-cast (``cast.audio_access``).

- A file is found by the path that the database stores for it, never by the look of its address.
- Audio, video, transcripts and images that no page shows may belong to a draft: Wagtail keeps what somebody
  added to a page after the first save in a revision only. They are for those who see them in the CMS anyway.
- What somebody is just uploading in the CMS is for nobody: the CMS reads it from the disk.
- A file that the database knows as none of these (cover for the apps, picture of an account) is public.
"""

from collections.abc import Iterable
from typing import Any

from cast.audio_access import page_grants_audio_access, page_is_unrestricted_public, request_may_view_page
from cast.media_permissions import audio_permission_policy, get_image_permission_policy, video_permission_policy
from cast.models import Audio, Episode, Post, Transcript, Video, VideoRendition
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db.models import IntegerField, Model, Q, QuerySet
from django.db.models.functions import Cast
from django.http import Http404, HttpRequest
from wagtail.images import get_image_model
from wagtail.models import Page, ReferenceIndex, UploadedFile

Image = get_image_model()
Media = Audio | Video | Image

# Model, its files, and what a page shows if that is not the model itself.
FILES: tuple[tuple[type[Model], tuple[str, ...], str], ...] = (
    (Audio, ("mp3", "m4a", "oga", "opus"), ""),
    (Image.get_rendition_model(), ("file",), "image"),
    (Image, ("file",), ""),
    (Transcript, ("podlove", "vtt", "dote"), "audio"),
    (Video, ("original", "poster"), ""),
    (VideoRendition, ("file",), "video"),
)
# The other models with files below the same address; tests/test_media_access.py finds one that is new.
PUBLIC = {"cast.itunesartwork", "wagtailusers.userprofile"}
FOR_NOBODY = {"wagtailcore.uploadedfile", "wagtaildocs.document"}  # documents have a view of their own


def is_for_everybody(request: HttpRequest, name: str) -> bool:
    """Whether everybody may load this file or only this visitor. Http404 if not even they."""
    media = media_with(name)
    if not media:
        if UploadedFile.objects.filter(file=name).exists():
            raise Http404("an upload that is not finished")
        return True
    pages = pages_with(media)
    if pages is None:
        return True
    # At most two pages at a time: a picture can be on every page.
    public = pages.live().public().iterator(chunk_size=2)
    if any(page_is_unrestricted_public(page) for page in public):
        return True

    # A login and the password of a page are in the session. All others are done after a few simple queries.
    if settings.SESSION_COOKIE_NAME in request.COOKIES and (
        is_in_library_of(request.user, media) or any(may_view(page, media, request) for page in pages.iterator())
    ):
        return False
    raise Http404("no page with this file for this visitor")


def media_with(name: str) -> list[Media]:
    for model, files, shown in FILES:
        rows = model._default_manager.filter(Q(*((file, name) for file in files), _connector=Q.OR)).order_by()
        if found := list(rows.select_related(shown) if shown else rows):
            return [getattr(row, shown) if shown else row for row in found]
    return []


def pages_with(media: list[Media]) -> QuerySet[Page] | None:
    """The pages whose saved content has one of these. None: something that is always public has it."""
    if isinstance(media[0], Audio):
        chosen = Q(pk__in=Episode.objects.filter(podcast_audio__in=media).order_by().values("pk"))
        in_text = Q(pk__in=Post.audios.through.objects.filter(audio__in=media).values("post"))
        return Page.objects.filter(chosen | in_text).order_by()
    if isinstance(media[0], Video):
        posts = Post.videos.through.objects.filter(video__in=media).values("post")
        return Page.objects.filter(pk__in=posts).order_by()

    # Images can be anywhere, also in formatted text. Wagtail notes every use when something is saved, only for
    # galleries django-cast does that itself.
    uses = ReferenceIndex.get_references_to_in_bulk(media)
    page_type = ContentType.objects.get_for_model(Page)
    if uses.exclude(base_content_type=page_type).exists():
        return None  # for example the picture of a person
    pages = uses.filter(base_content_type=page_type).values(page=Cast("object_id", IntegerField()))
    with_gallery = Post.gallery_images.through.objects.filter(image__in=media).values("post")
    return Page.objects.filter(Q(pk__in=pages) | Q(pk__in=with_gallery)).order_by()


def is_in_library_of(user: Any, media: Iterable[Media]) -> bool:
    """Whether the CMS shows one of these to this user, for listening or choosing."""
    policies = {Audio: audio_permission_policy, Video: video_permission_policy, Image: get_image_permission_policy()}
    return any(
        policies[type(item)].user_has_any_permission_for_instance(user, ["choose", "change", "delete"], item)
        for item in media
    )


def may_view(page: Page, media: Iterable[Media], request: HttpRequest) -> bool:
    if any(isinstance(item, Audio) and page_grants_audio_access(page, item, request) for item in media):
        return True
    return not isinstance(next(iter(media)), Audio) and request_may_view_page(page, request)
