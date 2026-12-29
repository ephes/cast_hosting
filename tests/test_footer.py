"""Legal notice and privacy policy: drafts in a new site, links on every page once they are published."""

import re

import pytest
from cast.models import Episode, Podcast, TemplateBaseDirectory, get_template_base_dir_choices
from django.core.exceptions import ValidationError
from wagtail.models import Page, PageViewRestriction

from hosting.models import FooterPage
from hosting.package_format import PackageError
from hosting.site_import import _check_new_site

from .conftest import PASSWORD

ADDRESS = "/impressum/"


@pytest.fixture
def site(setup_instance, client):
    setup_instance()
    client.defaults.update(HTTP_HOST="podcast.example.com", HTTP_X_FORWARDED_PROTO="https")
    return client


def publish(slug: str = "impressum") -> FooterPage:
    page = FooterPage.objects.get(slug=slug)
    page.body = "<p>Eva Beispiel, <b>Musterweg 1</b></p>"
    page.save_revision().publish()
    return page


def links_to(address: str, html: str) -> int:
    return len(re.findall(rf'href="(?:https://podcast\.example\.com)?{address}"', html))


def test_new_site_has_two_drafts_without_a_text(site):
    drafts = FooterPage.objects.order_by("path")
    assert [(page.title, page.slug, page.live, page.body) for page in drafts] == [
        ("Impressum", "impressum", False, ""),
        ("Datenschutz", "datenschutz", False, ""),
    ]
    assert site.get(ADDRESS).status_code == 404
    assert not links_to(ADDRESS, site.get("/show/").text)
    with pytest.raises(ValidationError):
        drafts[0].save_revision()  # as the CMS does it before it publishes


def test_a_site_from_before_stays_as_it_is(setup_instance):
    setup_instance()
    for page in FooterPage.objects.all():
        page.delete()
    Podcast.objects.update(comments_enabled=True)
    setup_instance()
    assert not FooterPage.objects.exists()
    assert Podcast.objects.get().comments_enabled


@pytest.mark.parametrize("only_in_the_version", [False, True])
def test_a_site_with_a_written_draft_is_not_new(site, only_in_the_version):
    """import_site would delete the text."""
    _check_new_site()
    FooterPage.objects.get(slug="datenschutz").delete()
    page = FooterPage.objects.get(slug="impressum")
    page.body = "<p>Eva Beispiel</p>"
    if not only_in_the_version:
        page.save()
    new = page.save_revision()  # as the autosave does it: there is still one version
    page.revisions.exclude(pk=new.pk).delete()
    with pytest.raises(PackageError):
        _check_new_site()


def test_comments_start_switched_off(site):
    podcast = Podcast.objects.get()
    assert not podcast.comments_enabled
    assert not podcast.get_latest_revision_as_object().comments_enabled


@pytest.mark.parametrize("theme", [slug for slug, _label in get_template_base_dir_choices()])
def test_every_page_of_every_theme_links_to_a_published_page(theme, site):
    TemplateBaseDirectory.objects.update(name=theme)
    podcast = Podcast.objects.get()
    episode = Episode(title="Folge 1", slug="folge-1", body=[("overview", [("paragraph", "<p>Hallo</p>")])])
    podcast.add_child(instance=episode)
    publish()

    page = site.get(ADDRESS)
    assert page.status_code == 200
    assert "<b>Musterweg 1</b>" in page.text and len(re.findall(r"<h1[ >]", page.text)) == 1
    assert re.search(r"<title>\s*Impressum", page.text)
    assert "noindex" not in page.text
    for address in (ADDRESS, "/show/", "/show/folge-1/", "/show/feed/", "/nothing-here/"):
        html = site.get(address).text
        assert links_to(ADDRESS, html) == 1, address  # not in the navigation at the top, too
        assert html.index("Impressum</a>") > html.rindex("</main>" if "</main>" in html else "</h1>")
        assert "datenschutz" not in html
    # The next part of the list comes alone.
    part = site.get("/show/", headers={"hx-request": "true", "hx-target": "paging-area"}).text
    assert "<html" in part or not links_to(ADDRESS, part)


def test_a_page_with_a_restriction_has_no_link(site):
    page = publish()
    PageViewRestriction.objects.create(page=page, restriction_type=PageViewRestriction.LOGIN)
    assert not links_to(ADDRESS, site.get("/show/").text)


def test_other_pages_stay_in_the_navigation(site):
    publish()
    blog = Podcast(title="Zweite Sendung", slug="zweite")
    Page.objects.get(slug="start").add_child(instance=blog)
    html = site.get("/show/").text
    assert links_to("/zweite/", html) == 1 and links_to(ADDRESS, html) == 1


def test_the_cms_asks_for_the_texts(site):
    site.post("/cms/login/", {"username": "redaktion", "password": PASSWORD})
    start = site.get("/cms/").text
    for page in FooterPage.objects.all():
        assert f"/cms/pages/{page.pk}/edit/" in start
        assert "Schreibe hier den Text dieser Seite" in site.get(f"/cms/pages/{page.pk}/edit/").text
        publish(page.slug)
    assert "Impressum und Datenschutz" not in site.get("/cms/").text
