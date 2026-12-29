"""The way of a new customer: set up the instance, post an episode, find it in the feed."""

import re
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit
from xml.etree import ElementTree

import pytest
from cast.models import Audio, Episode, HomePage, Podcast, TemplateBaseDirectory, get_template_base_dir_choices
from django.contrib.auth import get_user_model
from django.contrib.sites.models import Site as DjangoSite
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.urls import reverse
from django.utils import timezone
from wagtail.models import Locale, Page, Site
from wagtail.test.utils.form_data import nested_form_data, rich_text, streamfield

from .conftest import PASSWORD

# The same lists are in the tests of the management site and of ops-deploy (cast_tenants): what one takes, all take.
ADDRESSES = [
    "info@bäckerei.de",
    "info@xn--bckerei-5wa.de",
    "info@straße.example",
    "a&b@example.org",
    "o'neil+pod_cast%x@mail.example.co.uk",
    "!#$%&'*+/=?^_`{|}~-@example.org",
    "-x@example.org",
    "info@例え.テスト",
    "info@example.xn--p1ai",
]

FEED = "/show/feed/podcast/mp3/rss.xml"
ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"


@pytest.fixture
def site_client(client):
    """A browser behind the proxy of the site."""
    client.defaults.update(HTTP_HOST="podcast.example.com", HTTP_X_FORWARDED_PROTO="https")
    return client


@pytest.fixture
def post_episode(setup_instance, site_client, silence):
    """Post an episode through the forms of the CMS."""

    def post_episode(**fields) -> Episode:
        setup_instance()
        assert site_client.post("/cms/login/", {"username": "redaktion", "password": PASSWORD}).status_code == 302

        upload = SimpleUploadedFile("folge-1.mp3", silence, content_type="audio/mpeg")
        response = site_client.post(reverse("castaudio:add"), {"title": "Folge 1", "file": upload, "chaptermarks": ""})
        assert response.status_code == 302, response.context["form"].errors
        audio = Audio.objects.get()

        podcast = Podcast.objects.get()
        add_url = f"/cms/pages/add/cast/episode/{podcast.pk}/"
        page = site_client.get(add_url)
        # The browser sends back which date the editor was shown.
        shown = re.search(r'name="initial-visible_date" value="([^"]+)"', page.text)[1]
        form = {
            "title": "Folge 1",
            "slug": "folge-1",
            "visible_date": shown,
            "initial-visible_date": shown,
            "podcast_audio": audio.pk,
            "explicit": 2,
            "episode_type": "",
            "comments_enabled": "on",
            # The page gets its player from the podcast audio.
            "body": streamfield([("overview", streamfield([("paragraph", rich_text("<p>Hallo</p>"))]))]),
            "action-publish": "action-publish",
            **fields,
        }
        formsets = {
            f"{name}-{field}": value
            for name in page.context["form"].formsets
            for field, value in (("TOTAL_FORMS", 0), ("INITIAL_FORMS", 0))
        }
        response = site_client.post(add_url, {**formsets, **nested_form_data(form)})
        assert response.status_code == 302, response.context["form"].errors
        site_client.logout()
        return Episode.objects.get()

    return post_episode


@pytest.fixture
def episode(post_episode):
    return post_episode(visible_date="2026-12-23 12:00")


@pytest.mark.parametrize("chosen", [None, "2026-12-01 08:30"])
def test_planned_episode_has_the_date_of_its_plan_unless_somebody_chose_one(
    chosen, post_episode, site_client, monkeypatch
):
    planned = timezone.localtime().replace(second=0, microsecond=0) + timedelta(hours=2)
    fields = {"go_live_at": f"{planned:%Y-%m-%d %H:%M}"} | ({"visible_date": chosen} if chosen else {})
    episode = post_episode(**fields)
    assert not episode.live
    guid = episode.feed_guid

    monkeypatch.setattr(timezone, "now", lambda: planned + timedelta(minutes=3))  # when the timer ran
    call_command("publish_scheduled")
    [item] = ElementTree.fromstring(site_client.get(FEED).content).iter("item")
    expected = timezone.make_aware(datetime.fromisoformat(chosen)) if chosen else planned
    assert parsedate_to_datetime(item.findtext("pubDate")) == expected
    assert item.findtext("guid") == guid


def test_posted_episode_is_in_the_feed_with_a_full_audio_address(episode, site_client, silence):
    response = site_client.get(FEED)
    assert response.status_code == 200
    channel = ElementTree.fromstring(response.content).find("channel")
    assert channel.findtext("title") == "Testfunk"
    assert channel.findtext("language") == "de"
    assert channel.findtext("link") == "https://podcast.example.com/show/"

    [item] = channel.findall("item")
    assert item.findtext("title") == "Folge 1"
    assert item.findtext("link") == "https://podcast.example.com/show/folge-1/"
    enclosure = item.find("enclosure").attrib
    assert enclosure["url"].startswith("https://podcast.example.com/media/")
    assert (enclosure["type"], enclosure["length"]) == ("audio/mpeg", str(len(silence)))

    # The address leads to the uploaded file.
    audio = site_client.get(urlsplit(enclosure["url"]).path)
    assert audio.status_code == 200
    assert b"".join(audio.streaming_content) == silence


def test_one_feed_has_every_episode_with_the_file_there_is(episode, site_client, silence):
    audio = Audio(title="Folge 2", m4a=SimpleUploadedFile("folge-2.m4a", silence), duration=timedelta(seconds=1))
    audio.save(duration=False)
    second = Episode(title="Folge 2", slug="folge-2", podcast_audio=audio, body=episode.body, explicit=2)
    Podcast.objects.get().add_child(instance=second)
    second.save_revision().publish()

    for address in (FEED, FEED.replace("mp3", "m4a")):
        items = ElementTree.fromstring(site_client.get(address).content).findall("channel/item")
        types = {item.findtext("title"): item.find("enclosure").get("type") for item in items}
        assert types == {"Folge 1": "audio/mpeg", "Folge 2": "audio/mp4"}
        for item in items:
            assert item.findtext("{*}explicit") == "false"
            assert "Hallo" in item.findtext("description") and "Folge" not in item.findtext("description")


@pytest.mark.parametrize("theme", [slug for slug, _label in get_template_base_dir_choices()])
def test_every_theme_shows_the_podcast_and_the_episode(theme, episode, site_client):
    TemplateBaseDirectory.objects.update(name=theme)

    for address in ("/show/", "/show/folge-1/"):
        response = site_client.get(address)
        assert response.status_code == 200
        assert "Folge 1" in response.content.decode()
        if address == "/show/folge-1/":  # django-cast's player or the theme's own
            assert re.search(r"<(cast-audio-player|cast-player|audio)\b|\bc[rv]-player\b", response.content.decode())
        assert any(t.name.startswith(f"cast/{theme}/") for t in response.templates if t.name)
    assert site_client.get("/show/gibt-es-nicht/").status_code == 404


@pytest.mark.parametrize("theme", [slug for slug, _label in get_template_base_dir_choices()])
def test_themes_name_the_author_of_the_podcast_instead_of_the_login(theme, episode, site_client):
    TemplateBaseDirectory.objects.update(name=theme)
    Podcast.objects.update(author="Eva & das Team")  # not "Eva & Das Team"
    by = r"<(span|p)\b[^>]*>\s*Eva &amp; das Team\s*</\1>"  # where visitors read it, not in a <meta>
    pages = {address: site_client.get(address).content.decode() for address in ("/show/", "/show/folge-1/")}
    assert re.search(by, pages["/show/folge-1/"])
    if theme in {"bootstrap5", "bootstrap4", "plain", "svelte"}:  # the others name nobody in the list
        assert re.search(by, pages["/show/"])
    for text in pages.values():
        assert "redaktion" not in text.lower()


def test_author_starts_with_the_title(setup_instance):
    setup_instance()
    podcast = Podcast.objects.get()
    assert (podcast.author, podcast.get_latest_revision_as_object().author) == ("Testfunk", "Testfunk")


def test_older_instance_gets_an_author_unless_somebody_edited_it(setup_instance):
    setup_instance()
    podcast = Podcast.objects.get()

    def forget_author():
        Podcast.objects.update(author=None)
        revision = Podcast.objects.get().latest_revision
        revision.content["author"] = None
        revision.save()

    forget_author()
    setup_instance()
    podcast = Podcast.objects.get()
    assert (podcast.author, podcast.get_latest_revision_as_object().author) == ("Testfunk", "Testfunk")

    podcast.save_revision()
    forget_author()
    setup_instance()
    assert Podcast.objects.get().author is None


def test_start_page_leads_to_the_podcast(setup_instance, site_client):
    setup_instance(theme="vue")

    response = site_client.get("/")
    assert (response.status_code, response["Location"]) == (302, "/show/")
    assert TemplateBaseDirectory.objects.get().name == "vue"
    assert sorted(type(page.specific).__name__ for page in Page.objects.filter(depth__gt=1)) == [
        *("FooterPage", "FooterPage", "HomePage", "Podcast")
    ]


def test_output_leads_to_the_site_without_showing_the_password(setup_instance):
    out = setup_instance()
    assert f"Feed: https://podcast.example.com{FEED}" in out
    assert "CMS: https://podcast.example.com/cms/" in out
    assert PASSWORD not in out


def test_second_run_changes_nothing(setup_instance):
    setup_instance()
    podcast = Podcast.objects.get()
    podcast.title = "Vom Kunden umbenannt"
    podcast.save()
    TemplateBaseDirectory.objects.update(name="react")
    editor = get_user_model().objects.get()
    editor.set_password("chosen-by-the-customer")
    editor.save()

    setup_instance()

    assert Podcast.objects.get().title == "Vom Kunden umbenannt"
    assert HomePage.objects.count() == Site.objects.count() == 1
    assert TemplateBaseDirectory.objects.get().name == "react"
    assert get_user_model().objects.get().check_password("chosen-by-the-customer")


def test_a_deleted_podcast_page_does_not_stop_an_update(setup_instance, site_client):
    setup_instance()
    TemplateBaseDirectory.objects.update(name="plain")
    Podcast.objects.get().delete()

    setup_instance(title="Neu")

    assert site_client.get("/")["Location"] == "/show/"
    assert "Neu" in site_client.get("/show/").content.decode()
    assert HomePage.objects.count() == Site.objects.count() == 1
    assert TemplateBaseDirectory.objects.get().name == "plain"  # what the customer chose stays


def test_a_podcast_that_comes_again_leaves_the_start_page_as_it_is(setup_instance):
    setup_instance()
    start_page = HomePage.objects.get()
    start_page.title = "Entwurf"
    draft = start_page.save_revision()
    HomePage.objects.get().unpublish()
    Podcast.objects.get().delete()

    setup_instance()

    start_page = HomePage.objects.get()
    assert (start_page.live, start_page.latest_revision) == (False, draft)
    assert start_page.alias_for_page.specific == Podcast.objects.get()


def test_second_run_does_not_add_another_account(setup_instance):
    setup_instance()
    get_user_model().objects.update(username="umbenannt")
    assert "not created: redaktion" in setup_instance()
    assert get_user_model().objects.get().username == "umbenannt"


@pytest.mark.parametrize("address", ADDRESSES)
def test_every_real_mail_address_is_taken(setup_instance, address):
    setup_instance(email=address)
    assert get_user_model().objects.get().email == address


def test_account_without_a_password_gets_one_later(setup_instance):
    assert "no password yet" in setup_instance(password=None)
    assert not get_user_model().objects.get().has_usable_password()
    setup_instance()
    assert get_user_model().objects.get().check_password(PASSWORD)


def test_password_login_stays_off_when_the_customer_turned_it_off(setup_instance, site_client):
    setup_instance()
    editor = get_user_model().objects.get()
    site_client.force_login(editor)
    editor.set_unusable_password()
    editor.save(update_fields=["password"])
    setup_instance()
    assert not get_user_model().objects.get().has_usable_password()


def test_new_language_reaches_the_pages(setup_instance, settings):
    setup_instance()
    assert Podcast.objects.get().locale.language_code == "de"
    settings.LANGUAGE_CODE = "en"
    setup_instance()
    assert Podcast.objects.get().locale == Locale.get_default()


def test_new_address_reaches_the_site_tables(setup_instance, settings):
    setup_instance()
    site = Site.objects.get()
    assert (site.root_url, site.site_name) == ("https://podcast.example.com", "Testfunk")

    settings.SITE_URL = "http://localhost:8000"
    setup_instance()
    assert Site.objects.get().root_url == "http://localhost:8000"
    assert DjangoSite.objects.get(pk=settings.SITE_ID).domain == "localhost:8000"


@pytest.mark.parametrize("options", [{"title": ""}, {"username": "not a name"}, {"password": "short"}])
def test_refused_input_leaves_nothing_behind(setup_instance, options):
    with pytest.raises(CommandError):
        setup_instance(**options)
    assert not get_user_model().objects.exists()
    assert not Podcast.objects.exists()
