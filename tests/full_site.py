"""A site with something in every table of a package, made as the CMS would make it where that matters."""

import io
import json
from datetime import UTC, datetime, time, timedelta
from uuid import uuid4

from cast.comments.models import CommentAuthorMeta
from cast.models import (
    Audio,
    Blog,
    ChapterMark,
    Contributor,
    ContributorLink,
    Episode,
    EpisodeContributor,
    HomePage,
    ItunesArtWork,
    NewsletterDelivery,
    NewsletterIssue,
    NewsletterSettings,
    NewsletterSubscriber,
    Podcast,
    Post,
    PostCategory,
    Season,
    SpamFilter,
    Transcript,
    TranscriptGlossaryTerm,
    TranscriptSpeakerMapping,
    UploadReceipt,
    Video,
    VideoRendition,
    VoxhelmSettings,
)
from cast.models.contributors import ContributorVoiceReference
from django.apps import apps
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.backends.db import SessionStore
from django.core.files.base import ContentFile
from django.utils import timezone
from django_comments.models import CommentFlag
from PIL import Image as Picture
from threadedcomments.models import ThreadedComment
from wagtail.contrib.forms.models import FormSubmission
from wagtail.contrib.redirects.models import Redirect
from wagtail.documents import get_document_model
from wagtail.images import get_image_model
from wagtail.models import (
    APIToken,
    Collection,
    CollectionViewRestriction,
    Comment,
    CommentReply,
    GroupSitePermission,
    ModelLogEntry,
    PageSubscription,
    PageViewRestriction,
    Site,
    Workflow,
    WorkflowContentType,
)
from wagtail.users.models import UserProfile

from hosting.models import Device, FooterPage, Guest, GuestLink, SiteAccess

SECRETS = ["secret-page", "secret-files", "secret-key", "secret-login", "secret-token", "secret-video"]
SECRETS += ["secret-knock", "secret-grandma", "secret-device", "secret-link"]
SILENCE = (b"\xff\xfb\x90\x00" + bytes(413)) * 40


def picture(name: str, color: str) -> ContentFile:
    file = io.BytesIO()
    Picture.new("RGB", (60, 40), color).save(file, "PNG")
    return ContentFile(file.getvalue(), name)


def fill() -> None:
    """After ``setup_instance``."""
    address = "https://a.example.com"
    User, Image = get_user_model(), get_image_model()
    site, podcast = Site.objects.get(), Podcast.objects.get()
    owner = User.objects.get()
    User.objects.filter(pk=owner.pk).update(username="chefin", email="chefin@example.com")
    helper = User(username="redaktion", email="hilfe@example.com", first_name="Hülfe", is_staff=True)
    helper.set_password("secret-login")
    helper.save()
    # A gap in the numbers shows whether they stay.
    User.objects.create(username="gone").delete()
    editors = Group.objects.get(name="Editors")
    helper.groups.add(editors)
    helper.user_permissions.add(Permission.objects.get(codename="add_audio"))
    GroupSitePermission.objects.create(
        group=editors, site=site, permission=Permission.objects.get(codename="change_templatebasedirectory")
    )
    UserProfile.objects.create(user=owner, avatar=picture("me.png", "pink"), dismissibles={"news": True})
    SessionStore().create()
    APIToken.objects.create(user=owner, name="x", key_hash="secret-token", prefix="x")

    SiteAccess.objects.create(knock_key="secret-knock")
    grandma = Guest.objects.create(name="secret-grandma")
    Device.objects.create(key_hash="secret-device", name="secret-grandma", guest=grandma)
    GuestLink.objects.create(key_hash="secret-link", guest=grandma)

    root = Collection.get_first_root_node()
    drafts = root.add_child(name="Entwürfe")
    CollectionViewRestriction.objects.create(
        collection=drafts, restriction_type="password", password="secret-files"
    ).groups.add(editors)
    red = Image.objects.create(title="Rot", file=picture("rot.png", "red"), collection=drafts)
    blue = Image.objects.create(title="Blau", file=picture("blau.png", "blue"))
    red.tags.add("farbe")
    red.get_rendition("width-20")
    document = get_document_model().objects.create(title="Notizen", file=ContentFile(b"notes", "notes.txt"))
    video = Video(user=owner, title="Film", original=ContentFile(b"video", "film.mp4"))
    video.save(poster=False)
    # stays behind, with its file
    VideoRendition.objects.create(video=video, file=ContentFile(b"secret-video", "secret-video.mp4"))
    UploadReceipt.objects.create(user=owner, key=uuid4(), image=red)

    audios = []
    for number in (1, 2):
        audio = Audio(user=owner, title=f"Folge {number}", duration=timedelta(minutes=61, microseconds=5))
        audio.mp3.save(f"folge-{number}.mp3", ContentFile(SILENCE + bytes([number])), save=False)
        audio.save(duration=False, cache_file_sizes=False)
        audio.size_to_metadata()
        audio.save(duration=False, cache_file_sizes=False)
        audios.append(audio)
    ChapterMark.objects.create(audio=audios[0], start=time(0, 1, 2, 345000), title="Anfang", link=f"{address}/a")
    transcript = Transcript.objects.create(
        audio=audios[0],
        podlove=ContentFile(json.dumps({"transcripts": [{"text": "Hallo"}]}).encode(), "t.json"),
        vtt=ContentFile(b"WEBVTT\n\n00:00.000 --> 00:01.000\nHallo\n", "t.vtt"),
        dote=ContentFile(b'{"lines": []}', "t.dote.json"),
        speakers=ContentFile(b"{}", "t.speakers.json"),
    )
    eva = Contributor.objects.create(display_name="Eva Alt", slug="eva-alt", avatar=red)
    link = ContributorLink.objects.create(contributor=eva, service="website", url="https://eva.example.org/")
    ContributorVoiceReference.objects.create(contributor=eva, title="Stimme", clip=ContentFile(SILENCE, "eva.mp3"))
    ContributorVoiceReference.objects.create(
        contributor=eva, title="Ausschnitt", source_audio=audios[0], start_seconds="1.500", end_seconds="9"
    )
    TranscriptSpeakerMapping.objects.create(transcript=transcript, speaker_label="A", contributor=eva)
    TranscriptGlossaryTerm.objects.create(podcast=podcast, term="Wagtail", variants="Wackteil")

    cover = ItunesArtWork(original=picture("cover.png", "green"))
    cover.save()
    podcast.itunes_artwork = cover
    podcast.description = f'<p>Alles auf <a href="{address}/show/">{address}</a> und https://a.example.com.au</p>'
    podcast.save_revision(user=owner).publish()
    notice = FooterPage.objects.get(slug="impressum")
    notice.body = f'<p>Eva Alt, <a href="{address}/show/">zum Podcast</a></p>'
    notice.save_revision(user=owner).publish()
    season = Season.objects.create(podcast=podcast, number=1, name="Eins")

    body = [
        {
            "type": "overview",
            "id": "11111111-1111-4111-8111-111111111111",
            "value": [
                {
                    "type": "paragraph",
                    "id": "22222222-2222-4222-8222-222222222222",
                    "value": f'<p>Grüße 🎙 <a linktype="page" id="{podcast.pk}">hier</a> '
                    f'<a linktype="document" id="{document.pk}">Notizen</a> {address}/media/x</p>',
                },
                {"type": "image", "value": red.pk, "id": "33333333-3333-4333-8333-333333333333"},
                {"type": "gallery", "value": {"layout": "default", "gallery": [{"type": "item", "value": blue.pk}]}},
                {"type": "audio", "value": audios[0].pk, "id": "44444444-4444-4444-8444-444444444444"},
                {"type": "video", "value": video.pk, "id": "55555555-5555-4555-8555-555555555555"},
            ],
        }
    ]
    first = Episode(
        title="Folge Eins",
        slug="folge-eins",
        owner=owner,
        body=json.dumps(body),
        podcast_audio=audios[0],
        external_guid=f"{address}/?p=1",
        visible_date=datetime(2020, 2, 3, 4, 5, 6, 123456, tzinfo=UTC),
        cover_image=blue,
        season=season,
        episode_number=1,
    )
    podcast.add_child(instance=first)
    first.tags.add("wagtail")
    first.categories.add(PostCategory.objects.create(name="Technik", slug="technik"))
    first.contributor_assignments.add(EpisodeContributor(contributor=eva, link=link, role="guest"))
    first.save_revision(user=owner).publish()
    # A block that this version does not know, and one without an id: Wagtail would change both.
    unknown = [*body, {"type": "from-the-future", "value": {"b": 1, "a": 2}}, {"type": "detail", "value": []}]
    table = Episode._meta.get_field("body").model._meta.db_table
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute(f"UPDATE {table} SET body = %s WHERE page_ptr_id = %s", [json.dumps(unknown), first.pk])

    # A version that nobody has published yet, on top of a public one
    first.title = "Folge Eins, besser"
    first.save_revision(user=helper)
    draft = Episode(title="Entwurf", slug="entwurf", owner=helper, live=False, podcast_audio=audios[1])
    podcast.add_child(instance=draft)
    draft.save_revision(user=helper)
    planned = Episode(title="Geplant", slug="geplant", owner=owner, live=False, podcast_audio=audios[1])
    podcast.add_child(instance=planned)
    planned.go_live_at = timezone.now() + timedelta(days=400)
    planned.save_revision(user=owner).publish()
    Workflow.objects.get().start(draft, helper)
    WorkflowContentType.objects.create(
        workflow=Workflow.objects.get(), content_type=ContentType.objects.get_for_model(Contributor)
    )
    PageViewRestriction.objects.create(page=draft, restriction_type="password", password="secret-page").groups.add(
        editors
    )

    note = Comment.objects.create(page=draft, user=owner, text="Kürzer!", contentpath="title")
    CommentReply.objects.create(comment=note, user=helper, text="Ja")
    PageSubscription.objects.create(user=helper, page=draft, comment_notifications=True)
    Redirect.objects.create(old_path="/alt", site=site, redirect_page=first)
    FormSubmission.objects.create(page=first, form_data={"name": "x"})
    ModelLogEntry.objects.log_action(audios[0], "wagtail.edit", user=helper)
    LogEntry.objects.create(user=owner, object_repr="x", action_flag=CHANGE, change_message="[]")

    said = {"content_object": first, "site_id": 1, "ip_address": "192.0.2.7", "submit_date": timezone.now()}
    question = ThreadedComment.objects.create(user_name="Gast", comment=f"Gut! {address}/show/", **said)
    answer = ThreadedComment.objects.create(user=owner, comment="Danke", parent=question, **said)
    CommentFlag.objects.create(user=owner, comment=answer, flag="like")
    CommentAuthorMeta.objects.create(comment_pk=question.pk, edited=True)
    SpamFilter.objects.all().delete()
    SpamFilter.objects.create(name="naive bayes", model={"b": 0.1, "a": 1e-07}, performance={})

    NewsletterSettings.objects.update_or_create(
        site=site, defaults={"enabled": True, "imprint_url": f"{address}/impressum/"}
    )
    reader = NewsletterSubscriber.objects.create(blog=podcast.blog_ptr, email="leser@example.com", status="confirmed")
    issue = NewsletterIssue.objects.create(post=first.post_ptr, blog=podcast.blog_ptr, status="sent")
    NewsletterDelivery.objects.create(issue=issue, subscriber=reader, status="sent")
    VoxhelmSettings.objects.update_or_create(site=site, defaults={"api_token": "secret-key", "language": "de"})


def fill_with_a_blog() -> None:
    """After ``setup_instance``: a site without a podcast."""
    owner, home = get_user_model().objects.get(), HomePage.objects.get()
    blog = Blog(title="Nur Text", slug="blog", owner=owner, author="Eva")
    home.add_child(instance=blog)
    blog.save_revision(user=owner).publish()
    audio = Audio(user=owner, title="Klang", duration=timedelta(seconds=1))
    audio.mp3.save("klang.mp3", ContentFile(SILENCE), save=False)
    audio.save(duration=False, cache_file_sizes=False)
    text = {"type": "paragraph", "value": "<p>Hallo https://a.example.com/blog/</p>"}
    body = [{"type": "overview", "value": [text, {"type": "audio", "value": audio.pk}]}]
    post = Post(title="Erster Beitrag", slug="erster", owner=owner, body=json.dumps(body))
    blog.add_child(instance=post)
    post.save_revision(user=owner).publish()
    draft = Post(title="Entwurf", slug="entwurf", owner=owner, live=False)
    blog.add_child(instance=draft)
    draft.save_revision(user=owner)
    home.alias_for_page = blog
    home.save_revision(user=owner).publish()
    Podcast.objects.get().delete()


def rows() -> dict[str, int]:
    return {
        model._meta.label_lower: model._base_manager.count() for model in apps.get_models(include_auto_created=True)
    }
