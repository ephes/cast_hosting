"""Nobody may see anything of another visitor, and everybody gets the answer that Django would give."""

import gzip
import io

import pytest
from conftest import NOSY, Process, number
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, override_settings
from testsite.models import TextPage
from wagtail.models import PageViewRestriction


def test_second_guest_gets_the_page_from_the_cache(process):
    first, second = process.get("/probe/"), process.get("/probe/")
    assert (first["X-Guestcache"], second["X-Guestcache"]) == ("miss", "hit")
    assert first.content == second.content


def test_page_holds_nothing_of_its_first_visitor(process):
    browser = process.browser()
    browser.cookies["csrftoken"] = "c" * 32
    browser.get("/probe/", {"utm_source": "secret-campaign"}, **NOSY)
    text = process.get("/probe/").text
    assert process.get("/probe/")["X-Guestcache"] == "hit"
    assert "secret" not in text and "203.0.113" not in text and "c" * 32 not in text


def test_request_of_the_server_keeps_its_headers(process):
    """The access log of Gunicorn reads the browser from the same dictionary."""
    response = process.get("/probe/", **NOSY)
    assert response.wsgi_request.META["HTTP_USER_AGENT"] == "secret-browser"
    assert response.wsgi_request.META["REMOTE_ADDR"] == "203.0.113.78"


@pytest.mark.parametrize(
    "cookie",
    [
        "sessionid=abc",
        "a=1; sessionid=abc",
        "a=1;sessionid=abc",
        "csrftoken=1,sessionid=abc",
        'csrftoken="sessionid=abc"',
        "messages=abc",
        "django_language=de",
        "unknown=1",
        "broken",
    ],
)
def test_any_personal_cookie_passes_by(process, cookie):
    assert process.is_kept("/probe/")
    response = process.get("/probe/", HTTP_COOKIE=cookie)
    assert "X-Guestcache" not in response
    assert not process.is_kept("/probe/", HTTP_COOKIE=cookie)


@pytest.mark.parametrize(
    "headers",
    [
        {"HTTP_AUTHORIZATION": "Basic eDp5"},
        {"HTTP_X_API_KEY": "1"},
        {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
        {"HTTP_HX_REQUEST": "maybe"},
        {"HTTP_HX_REQUEST": "true", "HTTP_HX_TARGET": "elsewhere"},
        {"HTTP_HX_REQUEST": "true", "HTTP_HX_PROMPT": "words"},
        {"HTTP_HOST": "marked.example"},
        {"REMOTE_USER": "somebody"},
        {"CONTENT_LENGTH": "3"},
    ],
)
def test_what_nobody_listed_passes_by(process, headers):
    assert "X-Guestcache" not in process.get("/probe/", **headers)
    assert not process.is_kept("/probe/", **headers)


def test_logged_in_visitor_gets_own_page_and_leaves_nothing(process):
    editor = get_user_model().objects.create_superuser("secret-editor", password="x")
    browser = process.browser()
    browser.force_login(editor)
    assert "user=secret-editor" in browser.get("/probe/").text
    assert "secret-editor" not in process.get("/probe/").text
    assert "user=secret-editor" in browser.get("/probe/").text
    assert process.get("/probe/")["X-Guestcache"] == "hit"


def test_fragments_and_pages_are_kept_apart(process):
    fragment = {"HTTP_HX_REQUEST": "true", "HTTP_HX_TARGET": "list"}
    assert process.is_kept("/probe/") and process.is_kept("/probe/", **fragment)
    assert "HX_TARGET" in process.get("/probe/", **fragment).text
    assert "HX_TARGET" not in process.get("/probe/").text


def test_scheme_and_host_are_part_of_the_key(process):
    assert "address=http://testserver/" in process.get("/probe/").text
    assert "address=https://testserver:80/" in process.get("/probe/", HTTP_X_FORWARDED_PROTO="https").text
    assert "address=http://b.example/" in process.get("/probe/", HTTP_HOST="b.example").text
    assert process.get("/probe/", HTTP_HOST="other.example").text == "another site"
    assert process.get("/probe/", HTTP_HOST="other.example")["X-Guestcache"] == "hit"


def test_forwarded_host_is_part_of_the_key_where_django_reads_it(transactional_db):
    with override_settings(USE_X_FORWARDED_HOST=True):
        process = Process()
        assert "address=http://a.example/" in process.get("/probe/", HTTP_X_FORWARDED_HOST="a.example").text
        assert "address=http://b.example/" in process.get("/probe/", HTTP_X_FORWARDED_HOST="b.example").text


def test_parameters(process):
    page = number(process.get("/probe/?tag=b&tag=a"))
    for same in ("utm_source=x&tag=b&tag=a", "tag=b&tag=a&search=", "tag=b&&=&tag=a", "tag=b&tag=a&amp;x=1"):
        assert number(process.get(f"/probe/?{same}")) == page, same
    for other in ("tag=a&tag=b", "tag=b", "tag=b&tag=a&page=2", "tag=b&tag=a&page="):
        assert number(process.get(f"/probe/?{other}")) != page, other
    # Django takes the last value.
    assert "tag=b&amp;tag=a" in process.get("/probe/?tag=b&tag=a").text.replace("&tag", "&amp;tag")
    for passes in ("search=words", "unknown=1", "tag=a&utmost=1"):
        response = process.get(f"/probe/?{passes}")
        assert passes in response.text and not process.is_kept(f"/probe/?{passes}")


@pytest.mark.parametrize("path", ["/", "/über-uns/", "/łódź/", "/%C3%BCber-uns/", "/a%2520b/", "/kaputt-%FF/"])
def test_paths_reach_django_unchanged(process, home, settings, path):
    settings.WAGTAIL_ALLOW_UNICODE_SLUGS = True
    for slug in ("über-uns", "łódź"):
        home.add_child(instance=TextPage(title=f"Title of {slug}", slug=slug))
    session = {"HTTP_COOKIE": "sessionid=none"}  # Django as it was
    before, first, second = process.get(path, **session), process.get(path), process.get(path)
    assert "X-Guestcache" not in before
    assert before.status_code == first.status_code == second.status_code
    if first.status_code == 200:
        assert second["X-Guestcache"] == "hit"
        title = before.text.partition("<title>")[2].partition("</title>")[0]
        assert title and f"<title>{title}</title>" in second.text


def test_missing_pages_are_kept_by_address(process, home):
    assert process.get("/nothing/").status_code == process.get("/nothing/").status_code == 404
    assert process.get("/nothing/")["X-Guestcache"] == "hit"
    assert "X-Guestcache" not in process.get("/no-pattern.php")


def test_only_listed_views(process):
    assert "X-Guestcache" not in process.get("/private/")
    assert "secret-browser" in process.get("/private/", **NOSY).text


@pytest.mark.parametrize(
    "odd",
    ["cookie", "cookie-header", "private", "no-store", "nonce", "vary", "vary-all", "error", "redirect", "stream"]
    + ["token"],
)
def test_answers_that_are_not_for_everybody(process, odd):
    first, second = process.get(f"/probe/?tag={odd}"), process.get(f"/probe/?tag={odd}")
    assert first["X-Rendered"] != second["X-Rendered"]
    assert "X-Guestcache" not in second


def test_visitor_is_asked_again_if_the_answer_depends_on_what_was_taken_away(process):
    assert process.get("/probe/?tag=vary").text == "nothing"
    assert process.get("/probe/?tag=vary", HTTP_ACCEPT="text/calendar").text == "text/calendar"


def test_token_of_the_visitor_survives_a_view_that_needs_it(process):
    browser = process.browser()
    browser.cookies["csrftoken"] = secret = "c" * 32
    answer = browser.get("/probe/?tag=token")
    assert answer.cookies.get("csrftoken") is None or answer.cookies["csrftoken"].value == secret


def test_protected_page(process, home):
    page = home.add_child(instance=TextPage(title="Diary", slug="diary", text="secret"))
    assert process.is_kept("/diary/")
    restriction = PageViewRestriction.objects.create(page=page, restriction_type="password", password="open")
    answer = process.get("/diary/")
    assert "secret" not in answer.text and "X-Guestcache" not in answer
    # The password form works, and what it opens stays with this visitor.
    browser = process.browser()
    form = f"/_util/authenticate_with_password/{restriction.pk}/{page.pk}/"
    sent = {"password": "open", "return_url": "/diary/"}
    assert browser.post(form, sent, HTTP_SEC_FETCH_SITE="cross-site").status_code == 403
    assert browser.post(form, sent, HTTP_SEC_FETCH_SITE="same-origin").status_code == 302
    assert "secret" in browser.get("/diary/").text
    assert "secret" not in process.get("/diary/").text


def test_draft_and_preview(process, home):
    assert process.is_kept("/")
    kept = number(process.get("/"))
    draft = TextPage.objects.get(pk=home.pk)
    draft.text = "secret draft"
    draft.save_revision()
    assert number(process.get("/")) == kept  # saving a draft changes nothing for guests
    for original in (None, process.get("/").wsgi_request):  # without and with the request of a visitor
        assert "secret draft" in draft.make_preview_request(original).text
        assert "secret draft" in draft.make_preview_request(original).text
        assert "secret draft" not in process.get("/").text


def test_compression_and_revalidation(process):
    plain = process.get("/probe/")
    packed = process.get("/probe/", HTTP_ACCEPT_ENCODING="br, gzip")
    refused = process.get("/probe/", HTTP_ACCEPT_ENCODING="br, gzip;q=0")
    assert packed["Content-Encoding"] == "gzip" and gzip.decompress(packed.content) == plain.content
    assert "Content-Encoding" not in refused and refused.content == plain.content
    assert int(packed["Content-Length"]) == len(packed.content)
    assert "Accept-Encoding" in plain["Vary"] and plain["Cache-Control"] == "no-cache"
    assert process.get("/probe/", HTTP_IF_NONE_MATCH=plain["ETag"]).status_code == 304
    # Alone it proves nothing: the date of a feed does not move when an old entry changes.
    assert process.get("/probe/", HTTP_IF_MODIFIED_SINCE="Fri, 01 Jan 2038 00:00:00 GMT").status_code == 200
    assert process.get("/probe/", HTTP_RANGE="bytes=0-9").status_code == 200


def test_view_keeps_its_own_etag(process):
    for _ in range(2):
        response = process.get("/probe/?tag=max-age")
        assert response["Cache-Control"] == "no-cache" and response["ETag"] == 'W/"own"'
    assert process.get("/probe/?tag=max-age", HTTP_IF_NONE_MATCH='"own"').status_code == 304


def test_head(process):
    get, head = process.get("/probe/"), process.browser().head("/probe/")
    assert head.status_code == 200 and head["Content-Length"] == get["Content-Length"]
    assert process.get("/probe/").content == get.content


def test_language_is_part_of_the_key(transactional_db, settings):
    settings.MIDDLEWARE = [*settings.MIDDLEWARE, "django.middleware.locale.LocaleMiddleware"]
    process = Process()
    german = process.get("/probe/", HTTP_ACCEPT_LANGUAGE="de-AT,de;q=0.9")
    assert german["Content-Language"] == "de"
    assert process.get("/probe/", HTTP_ACCEPT_LANGUAGE="fr")["Content-Language"] == "fr"
    again = process.get("/probe/", HTTP_ACCEPT_LANGUAGE="de")
    assert again["Content-Language"] == "de" and again["X-Guestcache"] == "hit"


# FORMS


def test_shared_page_has_no_token(process, home):
    assert "csrfmiddlewaretoken" not in process.get("/").text
    assert "csrfmiddlewaretoken" in process.get("/", HTTP_COOKIE="sessionid=x").text


@pytest.mark.parametrize(
    "headers, status",
    [
        ({"HTTP_SEC_FETCH_SITE": "same-origin"}, 200),
        ({"HTTP_SEC_FETCH_SITE": "same-origin", "HTTP_ORIGIN": "http://testserver"}, 200),
        ({"HTTP_ORIGIN": "http://testserver"}, 200),
        ({"HTTP_SEC_FETCH_SITE": "cross-site"}, 403),
        ({"HTTP_SEC_FETCH_SITE": "same-site"}, 403),
        ({"HTTP_SEC_FETCH_SITE": "none"}, 403),
        ({"HTTP_SEC_FETCH_SITE": "same-origin", "HTTP_ORIGIN": "http://evil.example"}, 403),
        ({"HTTP_SEC_FETCH_SITE": "cross-site", "HTTP_ORIGIN": "http://testserver"}, 403),
        ({"HTTP_ORIGIN": "http://evil.example"}, 403),
        ({"HTTP_ORIGIN": "null"}, 403),
        ({}, 403),
    ],
)
def test_form_without_token(process, headers, status):
    assert process.browser().post("/send/", **headers).status_code == status


def test_anonymous_session_needs_no_token_but_login_does(process):
    browser = process.browser()
    session = browser.session
    session["theme"] = "plain"
    session.save()
    assert browser.post("/send/", HTTP_SEC_FETCH_SITE="same-origin").status_code == 200
    browser.force_login(get_user_model().objects.create_superuser("editor", password="x"))
    assert browser.post("/send/", HTTP_SEC_FETCH_SITE="same-origin").status_code == 403


def test_login_form_of_the_cms(process, home):
    browser = process.browser()
    page = browser.get("/cms/login/")
    assert "X-Guestcache" not in page and "csrftoken" in browser.cookies
    assert "csrfmiddlewaretoken" in page.text


# SETTINGS


def test_switched_off_is_plain_django(transactional_db, settings, home):
    settings.GUESTCACHE = settings.GUESTCACHE | {"ENABLED": False}
    process = Process()
    assert not process.is_kept("/probe/")
    assert "secret-browser" in process.get("/probe/", **NOSY).text
    assert "csrfmiddlewaretoken" in process.get("/").text
    assert process.browser().post("/send/", HTTP_SEC_FETCH_SITE="same-origin").status_code == 403


def test_unknown_setting(settings):
    settings.GUESTCACHE = {"VIEW": {"home"}}
    with pytest.raises(ValueError, match="VIEW"):
        Client().get("/probe/")


def test_checks(settings):
    call_command("check", stdout=io.StringIO())
    from guestcache.apps import CACHE, CSRF, check_settings

    others = [name for name in settings.MIDDLEWARE if name != CACHE]
    settings.MIDDLEWARE = [*others, CACHE]
    assert [found.id for found in check_settings(None)] == ["guestcache.E001"]
    settings.MIDDLEWARE = [CACHE, *(name for name in others if name != CSRF)]
    assert [found.id for found in check_settings(None)] == ["guestcache.E002"]
    settings.MIDDLEWARE = others
    assert check_settings(None) == []
