"""A private site: strangers get nothing, whatever they ask for, and grandma gets in."""

import html
import json
import re
from collections.abc import Iterator
from datetime import timedelta
from urllib.parse import quote, unquote

import pytest
from cast.models import (
    Contributor,
    Podcast,
    Post,
    TemplateBaseDirectory,
    Video,
    VideoRendition,
    get_template_base_dir_choices,
)
from django.apps import apps
from django.conf import settings as site_settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.db import OperationalError, connection
from django.db.models import FileField
from django.test import Client
from django.urls import Resolver404, get_resolver, resolve
from django.utils import timezone
from django.utils.formats import date_format
from wagtail.models import APIToken, Page

from hosting.models import MONTH, WEEK, YEAR, Device, Guest, GuestLink, SiteAccess
from hosting.private_site import MAX_WAITING, clean_name, kind_of_device

from .conftest import PASSWORD
from .full_site import fill

HOST = {"HTTP_HOST": "podcast.example.com", "HTTP_X_FORWARDED_PROTO": "https"}
IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/26.0 Mobile/15E148 Safari/604.1"
)
THEMES = [name for name, _label in get_template_base_dir_choices()]


def browser(**extra) -> Client:
    return Client(**HOST, raise_request_exception=False, **extra)


@pytest.fixture(autouse=True)
def site(setup_instance, settings, tmp_path):
    settings.DATA_DIR, settings.MEDIA_ROOT = tmp_path, tmp_path / "media"
    settings.CAST_PRIVATE_MEDIA_ROOT = str(tmp_path / "private-media")
    setup_instance(title="Bei Familie Mustermann")


@pytest.fixture
def parents():
    client = browser()
    client.force_login(get_user_model().objects.get(is_superuser=True))
    return client


@pytest.fixture
def private(parents) -> str:
    """Closed with the button of the CMS. Returns the link for the family."""
    assert "ist jetzt privat" in parents.post("/cms/private-site/close/", follow=True).text
    return f"/?invite={SiteAccess.current().knock_key}"


@pytest.fixture
def grandma(private):
    """Knocks and is let in."""
    client = knock(private, HTTP_USER_AGENT=IPHONE)
    device = Device.objects.get()
    device.guest = Guest.objects.create(name=device.name)
    device.save()
    return client


def knock(link: str, name: str = "Oma Inge", **extra) -> Client:
    client = browser(**extra)
    response = post(client, link, {"name": name})
    assert response.status_code == 302, response.text
    return client


def post(client: Client, address: str, data: dict[str, str]):
    """As a browser sends a form."""
    text = "&".join(f"{name}={quote(value)}" for name, value in data.items())
    return client.post(address, text, "application/x-www-form-urlencoded")


def body_of(response) -> str:
    content = b"".join(response.streaming_content) if response.streaming else response.content
    return content.decode(errors="replace")


# STRANGERS
# ----------------------------------------------------------------------------
def fill_private_site() -> None:
    fill()
    podcast = Podcast.objects.get()
    film = Video.objects.get()
    film.poster.save("strandposter.png", ContentFile(b"poster"))
    VideoRendition.objects.update(source_name=film.original.name)
    for number in range(2):  # a list with more than one page of the theme
        text = [("overview", [("paragraph", "<p>Geheimer Ausflug ans Meer</p>")])]
        post = Post(title=f"Strandtag {number}", slug=f"strandtag-{number}", body=text, owner=podcast.owner)
        podcast.add_child(instance=post)
        post.save_revision().publish()
    SiteAccess.switch(private=True)


def files() -> list[str]:
    """The names of all files with an address, whatever model has them."""
    return [
        name
        for model in apps.get_models(include_auto_created=True)
        for field in model._meta.local_fields
        if isinstance(field, FileField) and field.storage is default_storage
        for name in model._base_manager.values_list(field.name, flat=True)
        if name
    ]


def words_of_the_site() -> set[str]:
    """What a stranger must not find anywhere: titles, names, texts and the names of files."""
    pages = Page.objects.filter(depth__gt=1)
    words = {*pages.values_list("title", flat=True), *pages.values_list("draft_title", flat=True)}
    words |= {*pages.filter(depth__gt=2).values_list("slug", flat=True)} - {"show"}
    words |= {name.rpartition("/")[2] for name in files()}
    words |= {*Contributor.objects.values_list("display_name", flat=True)}
    words |= {
        "Bei Familie Mustermann",
        "Geheimer Ausflug",
        "Grüße 🎙",
        "Alles auf",
        "Danke",
        "chefin",
        "secret-grandma",
    }
    return words


def patterns(resolver=None, before: str = "") -> Iterator[tuple[str, str]]:
    """Every route of the site with the name of its view."""
    for entry in (resolver or get_resolver()).url_patterns:
        route = before + str(entry.pattern)
        if hasattr(entry, "url_patterns"):
            yield from patterns(entry, route)
        else:
            yield route, entry.name or ""


def addresses_of(route: str) -> list[str]:
    """Addresses that lead to this route, with everything there is for its parameters."""
    slugs = list(Page.objects.filter(depth__gt=2).values_list("slug", flat=True))
    numbers = [str(number) for number in range(1, 9)]
    values = {
        "slug": slugs,
        "cast_page_slug": slugs,
        "audio_format": ["mp3", "m4a"],
        "template_base_dir": THEMES,
        "path": files() + ["gibt/es/nicht.jpg"],
        "uuid": ["11111111-1111-4111-8111-111111111111"],
        "int": numbers,
        "str": ["x"],
    }
    inside = route.startswith(("cms/", "admin/"))  # one of each is enough

    def choices(kind: str, name: str) -> list[str]:
        found = values.get(name) or values.get(kind) or ["x"]
        return found[:1] if inside else found

    if "((?:[\\w\\-]+/)*)$" in route:  # Wagtail's pages
        prefix = route.partition("^")[0]
        pages = [page.url.lstrip("/") for page in Page.objects.filter(depth__gt=1).specific() if page.url]
        return [f"/{prefix}{page}" for page in [*pages, "gibt-es-nicht/"]]
    text = re.sub(r"\(\?:post/\(\?P<post_id>\\d\+\)/\)\?", "", route)
    text = re.sub(r"\(\?P<(\w+)>\\d\+\)|\(\\d\+\)", "<int:pk>", text)
    text = re.sub(r"\(\?P<key>[^)]*\)", "x" * 32, text)
    text = re.sub(r"\(\?P<\w+>(\w+)(\|[\w\\+]+)+\)", r"\1", text).replace("\\.", ".")
    text = re.sub(r"\(\?P<(\w+)>[^)]*\)|\((\.[*+])\)", "<str:any>", text)
    text = re.sub(r"(/)\?\$|[\^$]", r"\1", text)
    found = [""]
    parts = re.split(r"<(?:(\w+):)?(\w+)>", text)
    for index in range(0, len(parts), 3):
        found = [address + parts[index] for address in found]
        if index + 2 < len(parts):
            found = [
                address + value for address in found for value in choices(parts[index + 1] or "str", parts[index + 2])
            ]
    return [f"/{address}" for address in found]


def all_addresses() -> list[str]:
    unknown = []
    found = {"/robots.txt": None, "/sitemap.xml": None, "/favicon.ico": None, "/alt": None, "/show": None}
    for route, name in patterns():
        addresses = addresses_of(route)
        # Whoever adds a route with a new kind of parameter has to teach this test about it.
        if name and not any(leads_to(address, name) for address in addresses):
            unknown.append(route)
        found |= dict.fromkeys(addresses)
    assert not unknown
    return list(found)


def leads_to(address: str, name: str) -> bool:
    try:
        return resolve(address).view_name.endswith(name)
    except Resolver404:
        return False


def leaks(response, address: str, words: set[str]) -> set[str]:
    """What the answer says about the site, apart from what the stranger has asked for."""
    text = body_of(response) + "".join(f"{name}: {value}\n" for name, value in response.items())
    for _ in range(2):
        text = html.unescape(unquote(text))
    text = text.replace(unquote(address), "")
    return {word for word in words if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text)}


@pytest.mark.parametrize("theme", THEMES)
def test_strangers_find_nothing_at_any_address(theme, parents):
    fill_private_site()
    TemplateBaseDirectory.objects.update(name=theme)
    words, addresses = words_of_the_site(), all_addresses()
    assert len(addresses) > 900 and len(words) > 30

    invited = f"?invite={SiteAccess.current().knock_key}"
    former = knock(f"/{invited}")
    Device.objects.filter(guest=None).delete()
    waiting = knock(f"/{invited}")
    listener = get_user_model().objects.create_user("ohne-rechte")
    login = browser()
    login.force_login(listener)
    strangers = {"new": browser(), "waiting": waiting, "removed": former, "login without rights": login}
    strangers["program"] = browser(HTTP_AUTHORIZATION="Token wagtail_gibtesnicht")

    for number, address in enumerate(addresses):
        in_cms = address.startswith(("/cms/", "/admin/"))
        # All of them ask for everything outside of the CMS once, and take turns in it and in the other themes.
        all_of_them = theme == THEMES[0] and not in_cms
        clients = strangers.values() if all_of_them else [list(strangers.values())[number % 5]]
        for client in clients:
            response = client.get(address)
            assert not leaks(response, address, words), address
            kind = response.headers.get("Content-Type", "").partition("/")[0]
            assert kind not in {"image", "audio", "video"} or address == "/cms/sprite/", address  # icons of the CMS
            assert response["Cache-Control"] == "private, no-store" and response["X-Robots-Tag"] == "noindex"
        response = strangers["new"].post(address, {"username": "x", "search": "Strandtag"})
        assert not leaks(response, address, words), address
        if not in_cms:
            for response in (
                strangers["new"].get(address + invited),
                strangers["new"].options(address),
                strangers["new"].get(address, headers={"range": "bytes=0-9", "hx-request": "true"}),
            ):
                assert not leaks(response, address, words), address


def test_the_walk_would_find_it(grandma):
    """Somebody who is in finds nearly all of it on the same way, so the words are the right ones."""
    fill_private_site()
    words, found = words_of_the_site(), set()
    for address in all_addresses():
        if not address.startswith(("/cms/", "/admin/")):
            found |= leaks(grandma.get(address), address, words)
    drafts = {"Datenschutz", "Entwurf", "Folge Eins, besser", "Geplant", "datenschutz", "entwurf", "geplant"}
    assert words - found == drafts | {"folge-2.mp3", "chefin", "secret-grandma"}


@pytest.mark.parametrize("theme", THEMES)
def test_error_pages_of_the_theme_stay_inside(theme, private):
    """They have the title of the site and its navigation. Strangers reach a few views, and can break them."""
    fill_private_site() if not Contributor.objects.exists() else None
    TemplateBaseDirectory.objects.update(name=theme)
    words, stranger = words_of_the_site(), Client(**HOST, enforce_csrf_checks=True, raise_request_exception=False)
    many = "&".join("a" * 1100)
    pages = ["/cms/login/", "/cms/password_reset/", "/pdcst-login/", "/health/", f"/welcome/{'x' * 32}/", "/", private]
    answers = [stranger.post(address, {"a": 1}) for address in pages]
    answers += [stranger.get(f"{address.partition('?')[0]}?{many}") for address in pages]
    answers += [stranger.get(address, HTTP_HOST="boese.example.org") for address in pages]
    answers += [stranger.get(address, HTTP_COOKIE=f"{name}=\x00") for address in pages for name in ("__Host-guest",)]
    answers.append(stranger.post(private, many, "application/x-www-form-urlencoded"))
    answers.append(stranger.post(private, "x" * 3_000_000, "application/x-www-form-urlencoded"))
    assert {400, 403, 404} <= {answer.status_code for answer in answers}
    for answer in answers:
        assert not leaks(answer, "", words), (answer.status_code, answer.text[:300])


def test_an_error_of_the_door_itself_closes_it(private, monkeypatch, caplog):
    monkeypatch.setattr("hosting.private_site.is_editor", lambda request: 1 / 0)
    response = browser().get("/show/")
    assert response.status_code == 500 and "Mustermann" not in response.text
    assert "ZeroDivisionError" in caplog.text


def test_the_same_answer_whether_there_is_something_or_not(private):
    there, not_there = browser().get("/show/"), browser().get("/shoe/")
    assert there.status_code == not_there.status_code == 403
    assert there.text.replace("show", "shoe") == not_there.text
    assert there.headers == not_there.headers


# INSIDE
# ----------------------------------------------------------------------------
def test_family_and_parents_see_everything(grandma, parents):
    fill_private_site()
    post = Post.objects.get(slug="strandtag-0")
    addresses = [
        "/show/",
        post.url,
        "/show/folge-eins/",
        "/show/feed/podcast/mp3/rss.xml",
        "/show/?search=Strandtag",
    ]
    addresses += ["/api/wagtail/pages/?type=cast.Post&fields=*", "/impressum/"]
    addresses += [f"/media/{name}" for name in files() if "folge-1" in name or "blau" in name or "film" in name]
    for client in (grandma, parents):
        for address in addresses:
            response = client.get(address)
            assert response.status_code == 200, address
            assert response["Cache-Control"] == ("private, no-cache" if "/media/" in address else "private, no-store")
            assert response["X-Robots-Tag"] == "noindex" and "Cookie" in response["Vary"]
    assert "Geheimer Ausflug" in grandma.get(post.url).text
    # Drafts are still for the editors alone.
    assert [client.get("/media/cast_audio/folge-2.mp3").status_code for client in (grandma, parents)] == [404, 200]
    assert "/cms/login/" in grandma.get("/cms/")["Location"]
    assert parents.get("/cms/").status_code == 200


def test_a_picture_can_stay_in_the_browser_but_has_to_be_asked_for(grandma):
    fill_private_site()
    address = next(f"/media/{name}" for name in files() if "blau" in name)
    first = grandma.get(address)
    again = {"if-modified-since": first["Last-Modified"]}
    assert grandma.get(address, headers=again).status_code == 304
    Device.objects.all().delete()
    assert grandma.get(address, headers=again).status_code == 403


def test_a_public_site_works_as_before(parents, django_assert_num_queries):
    guest = browser(HTTP_COOKIE="__Host-guest=abc")
    response = guest.get("/show/")
    assert response.status_code == 200
    assert not response.has_header("X-Robots-Tag") and not response.has_header("Cache-Control")
    assert "__Host-guest" not in response.cookies
    assert guest.get(f"/welcome/{'x' * 32}/")["Location"] == "/"
    assert not SiteAccess.objects.exists()
    with django_assert_num_queries(2):  # the switch, and the one of the health check
        guest.get("/health/")
    assert "/cms/private-site/" in parents.get("/cms/").text  # among the settings
    assert not SiteAccess.objects.exists()  # looking changes nothing


def test_programs_write_drafts_on_a_private_site(private):
    _token, key = APIToken.create_token(user=get_user_model().objects.get(is_superuser=True), name="Studio")
    program = browser(HTTP_AUTHORIZATION=f"Token {key}")
    parent = Podcast.objects.get().pk
    draft = {"title": "Entwurf", "parent": {"id": parent}, "overview": [{"type": "paragraph", "value": "<p>x</p>"}]}
    response = program.post("/api/editor/posts/", json.dumps(draft), "application/json")
    assert response.status_code == 201, response.text
    preview = program.get(f"/api/editor/posts/{response.json()['id']}/preview/")
    assert preview.status_code == 200, preview.text
    # Nothing else, as on every site.
    for address in ("/show/", "/api/wagtail/pages/", "/api/audios/", "/cms/"):
        assert program.get(address).status_code in {302, 403}
    refused = browser(HTTP_AUTHORIZATION="Token nein").get("/api/editor/parents/")
    assert refused.status_code == 401 and refused.json()["code"] == "invalid_token"


def test_preview_in_the_cms(private, parents):
    post = Post(title="Entwurf", slug="entwurf", live=False, body=[("overview", [("paragraph", "<p>Vorschau</p>")])])
    Podcast.objects.get().add_child(instance=post)
    post.save_revision()
    response = parents.get(f"/cms/pages/{post.pk}/view_draft/")
    assert response.status_code == 200 and "Vorschau" in response.text


def test_feeds_of_a_private_site_are_not_public(private, capsys):
    call_command("feed_addresses")
    assert json.loads(capsys.readouterr().out) == []


# KNOCKING
# ----------------------------------------------------------------------------
def test_from_the_link_in_the_chat_to_the_post(private, parents):
    fill_private_site()
    post_url = Post.objects.get(slug="strandtag-0").url
    link = f"{post_url}{SiteAccess.current().knock_key and private[1:]}"
    grandma, chat = browser(HTTP_USER_AGENT=IPHONE), browser()

    # A chat looks at the link for its preview. That is no knock.
    preview = chat.get(link)
    assert preview.status_code == 200 and "<title>Eine private Seite</title>" in preview.text and not preview.cookies
    assert not Device.objects.waiting()

    assert "Wer bist du?" in grandma.get(link).text
    answer = post(grandma, link, {"name": "  Oma\n Inge "})
    cookie = answer.cookies["__Host-guest"]
    assert answer["Location"] == link
    assert cookie["httponly"] and cookie["secure"] and cookie["samesite"] == "Lax" and cookie["path"] == "/"
    assert not cookie["domain"] and int(cookie["max-age"]) == YEAR.total_seconds()
    assert cookie.value not in str(Device.objects.values())
    waiting = grandma.get(link)
    assert waiting.status_code == 403 and waiting["X-Door"] == "waiting" and "Hallo Oma Inge!" in waiting.text
    # Also at other addresses, without the key of the family. Nobody sees more by knocking alone.
    assert grandma.get("/show/")["X-Door"] == "waiting"

    assert "Oma Inge" in parents.get("/cms/").text
    page = parents.get("/cms/private-site/").text
    assert "Es klopft jemand an" in page and "iPhone, Safari" in page
    device = Device.objects.waiting().get()
    done = parents.post(f"/cms/private-site/waiting/{device.pk}/let-in/", follow=True)
    assert "Oma Inge kann deine Seite jetzt sehen" in done.text and "Es klopft jemand an" not in done.text
    assert "Geheimer Ausflug" in grandma.get(link).text
    assert "Geheimer Ausflug" in grandma.get(post_url).text  # every other link
    assert "X-Door" not in grandma.head(post_url)
    # Forwarded, the link only lets somebody knock.
    assert "Wer bist du?" in browser().get(link).text


def test_nobody_knocks_without_the_key_of_the_family(private, parents):
    for address in ("/", "/show/", "/?invite=", "/?invite=falsch", "/?invite=%C3%A4"):
        response = post(browser(), address, {"name": "Fremd"})
        assert response.status_code == 403 and "Diese Seite ist privat" in response.text, address
    assert not Device.objects.exists()
    parents.post("/cms/private-site/renew/")
    assert "Dieser Link gilt nicht mehr" in browser().get(private).text
    assert post(browser(), private, {"name": "Fremd"}).status_code == 403


def test_at_most_twenty_wait(private, parents):
    old = knock(private, "Vergessen")
    Device.objects.update(seen_at=timezone.now() - MONTH)
    assert old.get("/")["X-Door"] == "closed"
    for number in range(MAX_WAITING):
        knock(private, f"Gast {number}")
    assert Device.objects.count() == MAX_WAITING  # the forgotten one is gone
    response = post(browser(), private, {"name": "Noch einer"})
    assert response.status_code == 429 and not response.cookies
    parents.post("/cms/private-site/waiting/refuse-all/")
    assert not Device.objects.exists()
    knock(private, "Oma")


def test_names(private):
    assert clean_name(" Oma\t\u202eInge\x00 ") == "Oma Inge"
    assert len(clean_name("x" * 100)) == 40
    for name in ("", "  ", "\u202e"):
        response = post(browser(), private, {"name": name})
        assert response.status_code == 400 and "Bitte schreib deinen Namen" in response.text
    knock(private, "<script>alert(1)</script>")
    assert "<script>alert" not in browser().get(private).text


def test_other_sites_cannot_knock_for_somebody(private):
    client = browser(HTTP_SEC_FETCH_SITE="cross-site")
    assert post(client, private, {"name": "Oma"}).status_code == 400
    assert not Device.objects.exists()
    knock(private, HTTP_SEC_FETCH_SITE="same-origin")


@pytest.mark.parametrize(
    ("user_agent", "kind"),
    [
        (IPHONE, "iPhone, Safari"),
        ("Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 Chrome/142.0 Mobile Safari/537.36", "Android, Chrome"),
        ("Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/142.0 Safari/537.36 Edg/142.0", "Windows, Edge"),
        (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:145.0) Gecko/20100101 Firefox/145.0",
            "Mac / iPad, Firefox",
        ),
        ("curl/8", ""),
    ],
)
def test_kinds_of_devices(user_agent, kind):
    assert kind_of_device(user_agent) == kind


# THE PEOPLE
# ----------------------------------------------------------------------------
def test_a_second_device_of_the_same_person(grandma, private, parents):
    knock(private, "oma inge", HTTP_USER_AGENT="Mozilla/5.0 (iPad) Safari")
    knock(private, "Opa")
    page = parents.get("/cms/private-site/").text
    guest = Guest.objects.get()
    assert "Oma Inge steht schon auf deiner Liste: iPhone, Safari, zuletzt hier am" in re.sub(r"\s+", " ", page)
    assert page.count(f'<option value="{guest.pk}" selected>Oma Inge') == 1
    second, third = Device.objects.waiting().order_by("pk")
    parents.post(f"/cms/private-site/waiting/{second.pk}/let-in/", {"guest": guest.pk})
    parents.post(f"/cms/private-site/waiting/{third.pk}/let-in/", {"guest": ""})
    parents.post(f"/cms/private-site/waiting/{third.pk}/let-in/", {"guest": ""})  # tapped twice
    assert [(person.name, person.devices.count()) for person in Guest.objects.order_by("pk")] == [
        ("Oma Inge", 2),
        ("Opa", 1),
    ]


def options(page: str) -> dict[str, bool]:
    """What can be chosen for the only one who is knocking, and whether it is chosen already."""
    select = re.search(r"<select.*?</select>", page, re.DOTALL)[0]
    found = re.findall(r"<option([^>]*)>(.*?)</option>", select, re.DOTALL)
    return {" ".join(html.unescape(text).split()): "selected" in attributes for attributes, text in found}


def test_two_people_with_the_same_name(private, parents):
    """The parents say who it is, and see the devices to tell them apart. Nothing is chosen for them."""
    day = timezone.now() - timedelta(days=40)
    first, second, _other = (Guest.objects.create(name=name) for name in ("Oma", "oma", "Opa"))
    Device.objects.create(guest=first, name="Oma", kind="iPad, Safari", key_hash="1", seen_at=day)
    Device.objects.create(guest=first, name="Oma", kind="iPhone, Safari", key_hash="2")
    knock(private, "Oma", HTTP_USER_AGENT="Mozilla/5.0 (Windows) Firefox")
    page = parents.get("/cms/private-site/").text
    today = date_format(timezone.localtime(), "SHORT_DATE_FORMAT")
    assert options(page) == {
        "Bitte auswählen": True,
        "Eine neue Person": False,
        f"Oma (iPhone, Safari, zuletzt hier am {today})": False,
        "oma (Noch kein Gerät)": False,
        "Opa": False,
    }
    assert "Mehrere Personen haben diesen Namen" in page and "iPad, Safari, zuletzt hier am" in page

    device = Device.objects.waiting().get()
    let_in = f"/cms/private-site/waiting/{device.pk}/let-in/"
    for data in ({"guest": ""}, {}):  # an old browser does not insist on a choice
        assert "Bitte wähle aus, wer es ist" in parents.post(let_in, data, follow=True).text
    assert Device.objects.waiting().exists() and Guest.objects.count() == 3
    parents.post(let_in, {"guest": second.pk})
    assert Device.objects.get(pk=device.pk).guest == second

    knock(private, "Oma")
    parents.post(f"/cms/private-site/waiting/{Device.objects.waiting().get().pk}/let-in/", {"guest": "new"})
    assert Guest.objects.filter(name="Oma").count() == 2


def test_another_name_for_somebody(grandma, private, parents):
    guest = Guest.objects.get()
    rename = f"/cms/private-site/guests/{guest.pk}/rename/"
    assert f'action="{rename}"' in parents.get("/cms/private-site/").text
    page = parents.post(rename, {"name": "  Oma\n Hamburg "}, follow=True).text
    assert "Oma Inge heißt jetzt Oma Hamburg." in page and "<b>Oma Hamburg</b>" in page
    assert grandma.get("/show/").status_code == 200
    assert "Bitte gib einen Namen ein" in parents.post(rename, {"name": " "}, follow=True).text
    guest.refresh_from_db()
    assert guest.name == "Oma Hamburg"


def test_remove_a_device_or_a_person(grandma, private, parents):
    fill_private_site()
    picture = next(f"/media/{name}" for name in files() if "blau" in name)
    guest = Guest.objects.get(name="Oma Inge")
    tablet = knock(private, HTTP_USER_AGENT="Mozilla/5.0 (iPad) Safari")
    parents.post(f"/cms/private-site/waiting/{Device.objects.waiting().get().pk}/let-in/", {"guest": guest.pk})
    assert [client.get(picture).status_code for client in (grandma, tablet)] == [200, 200]

    phone = guest.devices.get(kind__startswith="iPhone")
    remove = f"/cms/private-site/devices/{phone.pk}/remove/"
    assert "iPhone, Safari" in parents.get(remove).text and grandma.get(picture).status_code == 200  # asks first
    parents.post(remove)
    assert [client.get(picture).status_code for client in (grandma, tablet)] == [403, 200]

    remove = f"/cms/private-site/guests/{guest.pk}/remove/"
    assert "Oma Inge entfernen?" in parents.get(remove).text and tablet.get(picture).status_code == 200
    parents.post(remove)
    assert [client.get(address).status_code for client in (grandma, tablet) for address in ("/", picture)] == [403] * 4


def test_refused(private, parents):
    stranger = knock(private, "Wer?")
    parents.post(f"/cms/private-site/waiting/{Device.objects.get().pk}/refuse/")
    assert stranger.get("/")["X-Door"] == "closed" and not Device.objects.exists()


def test_every_visit_prolongs_the_year(grandma, django_assert_num_queries):
    assert not grandma.get("/health/").cookies  # once a day is enough
    before = timezone.now() - YEAR + timedelta(days=1)
    Device.objects.update(seen_at=before)
    cookie = grandma.get("/").cookies["__Host-guest"]
    assert int(cookie["max-age"]) == YEAR.total_seconds()
    assert Device.objects.get().seen_at > before + timedelta(days=363)
    with django_assert_num_queries(3):  # the switch, the device, and the one of the health check
        grandma.get("/health/")
    Device.objects.update(seen_at=timezone.now() - YEAR)
    assert grandma.get("/")["X-Door"] == "closed"  # also if a browser keeps the cookie longer


def personal_link(parents, address: str = "/cms/private-site/guests/add/", **data) -> str:
    page = parents.post(address, data)
    return re.search(r'value="https://podcast\.example\.com(/welcome/\w+/)"', page.text)[1]


def test_nobody_knows_whether_it_is_private(private, parents, monkeypatch):
    def broken():
        raise OperationalError("disk I/O error")

    monkeypatch.setattr(SiteAccess, "current", broken)
    for visitor in (browser(), parents):
        response = visitor.get("/show/")
        assert response.status_code == 500 and "Bitte versuch es später" in response.text
        assert "Mustermann" not in response.text and response["Cache-Control"] == "private, no-store"


def test_personal_link(private, parents):
    link = personal_link(parents, name="Onkel Kurt")
    assert link.split("/")[2] not in str(GuestLink.objects.values()) + parents.get("/cms/private-site/").text
    chat, uncle, stranger = browser(), browser(), browser()
    for _ in range(3):
        page = chat.get(link)
        assert page.status_code == 200 and "Schön, dass du da bist" in page.text and "Kurt" not in page.text
    assert chat.get("/").status_code == 403 and not Device.objects.exists()

    assert uncle.post(link)["Location"] == "/"
    assert uncle.get("/show/").status_code == 200
    assert uncle.post(link)["Location"] == "/"  # the second tap
    assert stranger.get(link).status_code == stranger.post(link).status_code == 403
    assert "Dieser Link gilt nicht mehr" in stranger.get(link).text
    assert [device.guest.name for device in Device.objects.all()] == ["Onkel Kurt"]


def test_personal_links_end(private, parents):
    first = personal_link(parents, name="Onkel Kurt")
    guest = Guest.objects.get()
    second = personal_link(parents, f"/cms/private-site/guests/{guest.pk}/link/")
    assert browser().post(first).status_code == 403
    GuestLink.objects.update(created_at=timezone.now() - WEEK)
    assert browser().post(second).status_code == 403
    third = personal_link(parents, f"/cms/private-site/guests/{guest.pk}/link/")
    assert parents.post(third)["Location"] == "/" and GuestLink.objects.exists()  # tried out by the parents
    guest.delete()
    assert browser().post(third).status_code == 403


def test_a_new_personal_link_at_the_same_moment(private, parents):
    """The parents make a new one after the old one was looked up and before it is used up. PostgreSQL allows that."""
    old, new = personal_link(parents, name="Onkel Kurt"), []
    renew = f"/cms/private-site/guests/{Guest.objects.get().pk}/link/"

    def renew_in_between(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if not new and sql.startswith("SELECT") and "hosting_guestlink" in sql:
            new.append("")  # not once more for the queries of the new link
            new[0] = personal_link(parents, renew)
        return result

    with connection.execute_wrapper(renew_in_between):
        assert browser().post(old).status_code == 403
    assert not Device.objects.exists()
    assert browser().post(new[0]).status_code == 302


def test_a_personal_link_for_somebody_who_is_waiting(private, parents):
    uncle = knock(private, "Kurt")
    assert uncle.post(personal_link(parents, name="Onkel Kurt")).status_code == 302
    assert uncle.get("/show/").status_code == 200 and not Device.objects.waiting().exists()


# AFTER A RESTORE
# ----------------------------------------------------------------------------
def close_restored_site(capsys, *options: str) -> str:
    capsys.readouterr()
    call_command("close_restored_site", *options)
    return capsys.readouterr().out


@pytest.mark.parametrize("private_in_the_copy", [True, False])
def test_a_restored_site_forgets_who_was_let_in(private_in_the_copy, grandma, private, parents, capsys):
    """The copy knows devices that were removed since, links that were used since, and an old switch."""
    link = personal_link(parents, name="Onkel Kurt")
    waiting = knock(private, "Opa")
    SiteAccess.switch(private=private_in_the_copy)

    said = close_restored_site(capsys)
    assert "Devices removed: 2" in said and "Personal links removed: 1" in said and "People kept as names: 2" in said
    assert SiteAccess.current().knock_key not in said
    for client in (grandma, waiting, browser()):
        assert client.get("/show/")["X-Door"] == "closed"
        assert "Dieser Link gilt nicht mehr" in client.get(private).text
    assert browser().post(link).status_code == 403
    assert parents.get("/show/").status_code == 200
    page = parents.get("/cms/private-site/").text
    assert "Oma Inge" in page and "Onkel Kurt" in page and page.count("Noch kein Gerät") == 2

    # As often as you like. Whoever has the new link knocks again.
    key = SiteAccess.current().knock_key
    assert "Devices removed: 0" in close_restored_site(capsys)
    assert SiteAccess.current().private and SiteAccess.current().knock_key != key
    knock(f"/?invite={SiteAccess.current().knock_key}")


def test_a_restored_site_that_was_never_private_stays_open(capsys):
    assert "nothing changed" in close_restored_site(capsys)
    assert browser().get("/show/").status_code == 200 and not SiteAccess.objects.exists()
    # It was closed after the copy was made, which only the caller can know.
    assert "is closed" in close_restored_site(capsys, "--private")
    assert browser().get("/show/").status_code == 403


# THE PARENTS
# ----------------------------------------------------------------------------
def test_parents_come_in_with_their_login(private):
    client = browser()
    closed = client.get("/show/")
    login = html.unescape(re.search(r'href="(/cms/login/[^"]+)"', closed.text)[1])
    assert "Anmelden" in client.get(login).text
    answer = client.post("/cms/login/", {"username": "redaktion", "password": PASSWORD, "next": "/show/"})
    assert answer["Location"] == "/show/"
    assert client.get("/show/").status_code == 200
    client.logout()
    assert client.get("/show/").status_code == 403


def test_scripts_of_the_cms_notice_the_end_of_the_login(private):
    assert browser().get("/cms/photos/")["Location"] == "/cms/login/?next=%2Fcms%2Fphotos%2F"
    assert browser().post("/cms/photos/upload/", headers={"x-requested-with": "XMLHttpRequest"}).status_code == 403


def test_open_again(grandma, private, parents):
    assert "Die Seite für alle öffnen?" in parents.get("/cms/private-site/open/").text
    assert browser().get("/show/").status_code == 403
    parents.post("/cms/private-site/open/")
    assert browser().get("/show/").status_code == 200
    assert parents.get("/cms/private-site/").status_code == 200
    parents.post("/cms/private-site/close/")
    assert grandma.get("/show/").status_code == 200  # still known


def test_only_who_has_the_right_opens_the_door(private, parents):
    group = Group.objects.get(name="Editors")
    editor = get_user_model().objects.create_user("autorin")
    editor.groups.add(group)
    client = browser()
    client.force_login(editor)
    knock(private)
    device = Device.objects.get()
    assert client.get("/show/").status_code == 200
    client.post(f"/cms/private-site/waiting/{device.pk}/let-in/")
    client.post("/cms/private-site/open/")
    assert Device.objects.waiting().exists() and SiteAccess.current().private
    assert "Oma Inge" not in client.get("/cms/").text

    permission = Permission.objects.get(codename="change_siteaccess")
    assert f'value="{permission.pk}"' in parents.get(f"/cms/groups/edit/{group.pk}/").text
    group.permissions.add(permission)
    client.post(f"/cms/private-site/waiting/{device.pk}/let-in/")
    assert not Device.objects.waiting().exists()


def test_what_the_cms_says(parents):
    page = parents.get("/cms/private-site/").text
    assert "Podcast-Apps, Apple Podcasts und Spotify bekommen von einer privaten Seite nichts mehr" in page
    assert "Bereit für Apple und Spotify" in parents.get("/cms/").text
    parents.post("/cms/private-site/close/")
    assert "Bereit für Apple und Spotify" not in parents.get("/cms/").text
    knock(f"/?invite={SiteAccess.current().knock_key}")
    assert "Private Seite (1)" in json.dumps(parents.get("/cms/").text, ensure_ascii=False)


def test_the_way_from_new_photos_to_the_chat(private, parents):
    post = Post(title="Strandtag", slug="strandtag")
    Podcast.objects.get().add_child(instance=post)
    post.save_revision().publish()
    link = f'value="https://podcast.example.com/show/strandtag{private}"'
    assert link in parents.get(f"/cms/photos/done/{post.pk}/").text
    assert link in parents.get("/cms/private-site/").text
    SiteAccess.switch(private=False)
    assert "invite=" not in parents.get(f"/cms/photos/done/{post.pk}/").text


def test_not_with_files_in_a_bucket(parents, settings):
    settings.MEDIA_STORAGE = "s3"
    page = parents.get("/cms/private-site/").text
    assert "Das geht hier nicht" in page and "Seite privat machen" not in page
    parents.post("/cms/private-site/close/")
    assert not SiteAccess.current().private


def test_the_cookie_belongs_to_this_host_alone():
    assert site_settings.GUEST_COOKIE_NAME == "__Host-guest"
