"""Export a whole site, import it into a new one, and compare.

The sites are processes of their own with a database on the disk, as on a server. SITE_PACKAGE_TEST_PG, the
directory with the socket of a PostgreSQL server, adds the way over PostgreSQL (``just test-postgres``).
"""

import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from cast.models import (
    Audio,
    Episode,
    NewsletterSettings,
    Podcast,
    Post,
    TemplateBaseDirectory,
    VoxhelmSettings,
)
from cast.models.image_renditions import get_obsolete_and_missing_rendition_strings
from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import Storage, default_storage
from django.core.management import CommandError, call_command
from django.db import migrations
from django.db.models import CASCADE, CharField, ForeignKey
from django.utils import timezone
from wagtail.models import APIToken, Collection, ModelLogEntry, Page, PageViewRestriction, Site
from wagtail.users.models import UserProfile

import hosting
from hosting import package_format, site_export, site_import
from hosting.models import MONTH, Device, Guest, GuestLink, SiteAccess
from hosting.package_format import LEFT_OUT, OF_THE_SERVER, PACKED, TEXTS, PackageError, packed_models
from hosting.site_export import export_site
from hosting.site_import import check_package, import_site

from .conftest import PASSWORD
from .full_site import SECRETS

CODE = Path(__file__).parent.parent
ADDRESS = "https://a.example.com"
POSTGRES = os.environ.get("SITE_PACKAGE_TEST_PG", "")


# SITES OF THEIR OWN
# ----------------------------------------------------------------------------
class SiteOnDisk:
    def __init__(self, directory: Path, database: str = "", address: str = ADDRESS) -> None:
        self.directory = directory
        self.address = address
        self.environment = os.environ | {
            "DJANGO_READ_DOT_ENV_FILE": "false",
            "DJANGO_SETTINGS_MODULE": "config.settings",
            "PYTHONPATH": str(CODE),
            "DJANGO_SECRET_KEY": "test-only",
            "DJANGO_LANGUAGE_CODE": "de",
            "DATA_DIR": str(directory),
            "SITE_URL": address,
            "DATABASE_URL": database or f"sqlite:///{directory / 'db.sqlite3'}",
        }

    def run(self, *command: str, text: str = "", code: int = 0) -> str:
        done = subprocess.run(
            [sys.executable, *command], env=self.environment, cwd=CODE, input=text, capture_output=True, text=True
        )
        assert done.returncode == code, done.stdout + done.stderr
        return done.stdout

    def manage(self, *command: str, **options) -> str:
        return self.run("manage.py", *command, **options)

    def python(self, code: str) -> str:
        return self.run("-c", f"import django; django.setup()\n{code}")

    def set_up(self) -> None:
        self.manage("migrate", "--noinput")
        self.manage(
            "setup_instance", "--title=Neu", "--username=redaktion", "--email=neu@example.com", "--password-stdin",
            text=PASSWORD + "\n",
        )  # fmt: skip

    def export(self, name: str = "site.zip") -> Path:
        package = self.directory / name
        self.manage("export_site", str(package), "--full-speed")
        return package


@pytest.fixture(scope="module")
def new_site(tmp_path_factory):
    """Make new sites from one that is set up only once for each kind of database."""
    templates: dict[str, Path | str] = {}

    def sql(statement: str) -> None:
        import psycopg

        with psycopg.connect(host=POSTGRES, dbname="postgres", autocommit=True) as connection:
            connection.execute(statement)

    def new_site(kind: str = "sqlite", address: str = ADDRESS) -> SiteOnDisk:
        directory = tmp_path_factory.mktemp("site")
        if kind == "sqlite":
            if kind not in templates:
                template = tmp_path_factory.mktemp("template")
                SiteOnDisk(template).set_up()
                templates[kind] = template
            shutil.copytree(templates[kind], directory, dirs_exist_ok=True)
            return SiteOnDisk(directory, address=address)
        if kind not in templates:
            sql("DROP DATABASE IF EXISTS package_template")
            sql("CREATE DATABASE package_template")
            SiteOnDisk(tmp_path_factory.mktemp("template"), f"postgres:///{POSTGRES}/package_template").set_up()
            templates[kind] = "package_template"
        name = f"package_{directory.name}".replace("-", "_").lower()
        sql(f"DROP DATABASE IF EXISTS {name}")
        sql(f"CREATE DATABASE {name} TEMPLATE package_template")
        return SiteOnDisk(directory, f"postgres:///{POSTGRES}/{name}", address)

    return new_site


@pytest.fixture(scope="module")
def old_site(new_site):
    site = new_site()
    site.python("from tests.full_site import fill; fill()")
    return site


@pytest.fixture(scope="module")
def package(old_site) -> Path:
    return old_site.export()


def content(package: Path) -> dict[str, object]:
    """Everything in a package without what docs/site-package.md excepts."""
    with zipfile.ZipFile(package) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        found: dict[str, object] = {file["path"]: file["sha256"] for file in manifest["files"]}
        for path in found:
            if path.startswith("content/"):
                found[path] = [json.loads(line) for line in archive.read(path).splitlines()]
    for account in found["content/auth.user.jsonl"]:
        for name in ("username", "email", "first_name", "last_name", "last_login"):
            del account[name]
    for settings in found["content/cast.newslettersettings.jsonl"]:
        del settings["enabled"]
    return found | {"missing": manifest["missing"], "last_keys": manifest["last_keys"]}


# THE WAY FROM SITE TO SITE
# ----------------------------------------------------------------------------
@pytest.mark.parametrize(
    "way",
    [
        ["sqlite"],
        pytest.param(["postgres", "sqlite"], marks=pytest.mark.skipif(not POSTGRES, reason="no PostgreSQL")),
    ],
)
def test_nothing_is_lost_on_the_way(way, package, new_site):
    first = content(package)
    assert first["last_keys"]["auth.user"] == 3  # deleted
    assert not [path for path, rows in first.items() if path.startswith("content/") and not rows], "nothing to compare"
    for kind in way:
        site = new_site(kind)
        site.manage("import_site", str(package), "--full-speed")
        package = site.export()
        assert content(package) == first
    site.python("from django.contrib.auth.models import User; assert User.objects.create(username='x').pk > 3")


def test_the_new_site_works(package, new_site):
    site = new_site(address="https://b.example.com")
    lines = site.manage("import_site", str(package), "--full-speed", "--progress-json").splitlines()
    steps = [json.loads(line) for line in lines]
    assert [step["name"] for step in steps if step["state"] == "ok"] == ["check", "files", "content", "result"]
    as_import_feed = ["name", "state", "message", "current", "total"]
    assert [list(step)[:5] for step in steps] == [as_import_feed] * len(steps)
    assert {len(step) for step in steps[:-1]} == {5}
    assert steps[-1]["texts"] == {"en": "The site is here.", "de": "Die Seite ist da."}
    assert [note["en"].split(":")[0] for note in steps[-1]["notes"]] == [
        "Other accounts that need a new password",
        "Pages or collections with a password",
        "The newsletter is switched off. Switch it on when the old site no longer sends.",
        "Pages with a planned date",
    ]
    site.python(f"from tests.test_site_package import look_at_new_site; look_at_new_site({PASSWORD!r})")


def look_at_new_site(password: str) -> None:
    """Runs in the new site."""
    from cast.models import NewsletterSettings, VoxhelmSettings

    guest = guest_of("https://b.example.com")
    feed = guest.get("/show/feed/podcast/mp3/rss.xml").content.decode()
    # The GUID of an episode is the same, everything else has the new address.
    assert f">{ADDRESS}/?p=1</guid>" in feed
    assert set(re.findall(r"https://a\.example\.com[^<&\"]*", feed)) == {f"{ADDRESS}/?p=1", "https://a.example.com.au"}
    episode = guest.get("/show/folge-eins/")
    assert episode.status_code == 200
    assert "Grüße 🎙" in episode.content.decode()
    assert guest.get("/media/cast_audio/folge-1.mp3").status_code == 200  # over the index of references, too
    assert guest.get("/media/cast_audio/folge-2.mp3").status_code == 404  # only in drafts
    assert guest.get("/show/entwurf/").status_code == 404
    assert '<a href="https://b.example.com/show/">zum Podcast</a>' in guest.get("/impressum/").text
    assert guest.get("/datenschutz/").status_code == 404
    assert Page.objects.live().search("Eins").count() == 1
    assert Post.objects.get(slug="folge-eins").visible_date.microsecond == 123456

    assert Page.find_problems() == ([], [], [], [], [])
    assert not NewsletterSettings.objects.get().enabled
    assert not VoxhelmSettings.objects.get().api_token
    assert len(PageViewRestriction.objects.get().password) == 32
    User = get_user_model()
    # The known login is the one of the old owner now, and the helper with the same name gets another.
    owner = User.objects.get(username="redaktion")
    assert (owner.pk, owner.email, owner.check_password(password)) == (1, "neu@example.com", True)
    helper = User.objects.exclude(pk=owner.pk).get()
    assert (helper.username, helper.has_usable_password()) == ("redaktion-2", False)
    editor = guest_of("https://b.example.com")
    assert editor.login(username="redaktion", password=password)
    for page in Episode.objects.all():
        assert editor.get(f"/cms/pages/{page.pk}/edit/").status_code == 200


def guest_of(address: str):
    """A client in the process of a site."""
    from django.conf import settings
    from django.test import Client, override_settings

    # The tests need no collectstatic.
    static = {"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
    override_settings(STORAGES=settings.STORAGES | static).enable()
    scheme, _, host = address.partition("://")
    return Client(HTTP_HOST=host, HTTP_X_FORWARDED_PROTO=scheme)


def test_to_a_desktop_app_and_back(package, new_site):
    """The address has another scheme and port there, and nothing of it stays behind on the way back."""
    local = "http://127.0.0.1:8123"
    desktop, server = new_site(address=local), new_site()
    desktop.manage("import_site", str(package), "--full-speed")
    desktop.python(f"from tests.test_site_package import look_at_the_address; look_at_the_address({local!r})")
    package_of_the_desktop = desktop.export()
    site = json.loads(Changed(package_of_the_desktop).files["content/wagtailcore.site.jsonl"])
    assert (site["hostname"], site["port"]) == ("127.0.0.1", 8123)
    server.manage("import_site", str(package_of_the_desktop), "--full-speed")
    back = server.export()
    assert content(back) == content(package)
    with zipfile.ZipFile(back) as archive:
        assert not [name for name in archive.namelist() if local.encode() in archive.read(name)]


def look_at_the_address(address: str) -> None:
    """Runs in the new site."""
    guest = guest_of(address)
    feed = guest.get("/show/feed/podcast/mp3/rss.xml").content.decode()
    assert set(re.findall(r"https://a\.example\.com[^<&\"]*", feed)) == {f"{ADDRESS}/?p=1", "https://a.example.com.au"}
    audio = re.search(r'<enclosure[^>]* url="([^"]+)"', feed)[1]
    assert audio.startswith(f"{address}/")
    assert guest.get(audio.removeprefix(address)).status_code in {200, 302}
    assert f'href="{address}/show/"' in Podcast.objects.get().description
    assert guest.get("/show/folge-eins/").status_code == 200


def test_a_site_with_only_a_blog(new_site):
    old = new_site()
    old.python("from tests.full_site import fill_with_a_blog; fill_with_a_blog()")
    package = old.export()
    assert Changed(package).manifest["site"]["title"] == "Nur Text"
    site = new_site(address="https://b.example.com")
    site.manage("import_site", str(package), "--full-speed")
    again = new_site()
    again.manage("import_site", str(site.export()), "--full-speed")
    assert content(again.export()) == content(package)

    lines = site.manage("import_site", str(package), "--progress-json", code=1).splitlines()
    assert json.loads(lines[-1])["code"] == "not_new"
    look = "from tests.test_site_package import look_at_the_blog; look_at_the_blog()"
    site.python(look)
    # Every deploy does this, and it must not bring the empty podcast back.
    output = site.manage("setup_instance", "--title=Neu", "--username=redaktion")
    assert "Feed: https://b.example.com/blog/feed/rss.xml" in output
    site.python(look)


def look_at_the_blog() -> None:
    """Runs in the new site."""
    assert not Podcast.objects.exists()
    guest = guest_of("https://b.example.com")
    assert guest.get("/show/").status_code == 404
    assert guest.get("/").headers["Location"].endswith("/blog/")
    assert "Erster Beitrag" in guest.get("/blog/").content.decode()
    assert "Hallo https://b.example.com/blog/" in guest.get("/blog/erster/").content.decode()
    assert guest.get("/media/cast_audio/klang.mp3").status_code == 200
    assert guest.get("/blog/entwurf/").status_code == 404
    for kind in ("rss", "atom"):
        feed = guest.get(f"/blog/feed/{kind}.xml")
        assert feed.status_code == 200
        assert "https://b.example.com/blog/erster/" in feed.content.decode()
        assert "a.example.com" not in feed.content.decode()
    editor = guest_of("https://b.example.com")
    editor.force_login(get_user_model().objects.get())
    blog = Page.objects.get(slug="blog")
    pages = [f"/cms/pages/{page.pk}/edit/" for page in Page.objects.filter(depth__gt=1)]
    for address in ["/cms/", f"/cms/pages/{blog.pk}/", f"/cms/pages/add/cast/post/{blog.pk}/", *pages]:
        assert editor.get(address).status_code == 200, address


def test_an_app_that_only_one_site_has(package, new_site):
    """A desktop app brings its own. What it stores stays there, and the export says so."""
    desktop = new_site()
    desktop.environment["DJANGO_SETTINGS_MODULE"] = "tests.settings_with_tour"
    desktop.manage("migrate", "--noinput")
    desktop.manage("import_site", str(package), "--full-speed")
    shutil.rmtree(desktop.directory / "tmp")
    own = desktop.directory / "tmp/own.zip"  # the recommended place, in a site that has never used it
    lines = desktop.manage("export_site", str(own), "--full-speed", "--progress-json").splitlines()
    assert json.loads(lines[-1])["notes"] == []  # nothing stored yet

    desktop.python("from tests.test_site_package import use_the_tour; use_the_tour()")
    more = desktop.directory / "more.zip"
    lines = desktop.manage("export_site", str(more), "--full-speed", "--progress-json").splitlines()
    assert json.loads(lines[-1])["notes"] == [
        {
            "en": "Not in the package is what these extensions of the site store: Tour.",
            "de": "Nicht im Paket ist, was diese Erweiterungen der Seite speichern: Tour.",
        }
    ]
    assert set(Changed(more).manifest["migrations"]) == {label.split(".")[0] for label in PACKED}

    for name in (own, more):
        site = new_site()
        site.manage("import_site", str(name), "--full-speed", "--check")
        site.manage("import_site", str(name), "--full-speed")
        assert content(site.export()) == content(name)
    # A page of the app is there without what the app knew about it, and can be deleted.
    site.python("from tests.test_site_package import delete_the_tour; delete_the_tour()")


def use_the_tour() -> None:
    """Runs in the site with the app."""
    from django.contrib.auth.models import Group, Permission

    from .tour.models import Stop, TourPage

    stop = Stop.objects.create(text="Hier", episode=Episode.objects.first())
    stop.save_revision()
    Group.objects.first().permissions.add(Permission.objects.get(codename="add_stop"))
    page = TourPage(title="Rundgang", slug="rundgang")
    Page.objects.get(depth=2).add_child(instance=page)
    page.save_revision().publish()


def delete_the_tour() -> None:
    """Runs in the site without the app."""
    editor = guest_of(ADDRESS)
    editor.force_login(get_user_model().objects.get(username="redaktion"))
    page = Page.objects.get(slug="rundgang")
    assert editor.get("/show/").status_code == 200
    assert editor.get(f"/cms/pages/{page.get_parent().pk}/").status_code == 200
    assert editor.post(f"/cms/pages/{page.pk}/delete/").status_code == 302
    assert not Page.objects.filter(slug="rundgang").exists()


def test_a_package_has_no_secrets(package):
    with zipfile.ZipFile(package) as archive:
        everything = b"\n".join(archive.read(name) for name in archive.namelist())
        assert archive.testzip() is None
    assert [secret for secret in SECRETS if secret.encode() in everything] == []
    assert b"pbkdf2" not in everything
    assert package.stat().st_mode & 0o777 == 0o600


def test_the_site_goes_on_during_an_export(new_site):
    """Somebody writes and deletes while the export reads, and the package still has one moment of the site."""
    site = new_site()
    site.python("from tests.full_site import fill; fill()")
    site.python("from tests.test_site_package import export_while_writing; export_while_writing()")
    found = content(site.directory / "site.zip")
    assert "media/cast_audio/folge-2.mp3" not in found  # deleted while the rows were read
    assert [row["title"] for row in found["content/cast.audio.jsonl"]] == ["Folge 1"]
    assert "media/cast_audio/folge-1.mp3" in found  # deleted while the files were copied
    assert found["missing"] == []
    new_site().manage("import_site", str(site.directory / "site.zip"), "--full-speed")


def export_while_writing() -> None:
    """Runs in the old site."""
    import threading

    from django.conf import settings
    from django.db import connection

    waiting = {"content": "Folge 2", "files": "Folge 1"}
    deleted = []

    def delete(title: str) -> None:
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA busy_timeout = 0")
        Episode.objects.filter(podcast_audio__title=title).update(podcast_audio=None)
        audio = Audio.objects.get(title=title)
        audio.delete()
        audio.mp3.storage.delete(audio.mp3.name)  # as when somebody replaces a file
        connection.close()

    def progress(step: str, current: int, total: int) -> None:
        if (title := waiting.pop(step, None)) is not None:
            thread = threading.Thread(target=delete, args=[title])
            thread.start()
            thread.join()
            deleted.append(title)

    export_site(Path(settings.DATA_DIR, "site.zip"), progress, full_speed=True)
    assert deleted == ["Folge 2", "Folge 1"]
    assert not Audio.objects.exists()


def test_a_lost_file_does_not_stop_the_move(new_site):
    site = new_site()
    site.python("from tests.full_site import fill; fill()")
    (site.directory / "media/cast_audio/folge-1.mp3").unlink()
    lines = site.manage("export_site", str(site.directory / "site.zip"), "--progress-json").splitlines()
    assert json.loads(lines[-1])["notes"][0]["en"].startswith("Missing files: 1.")
    package = site.directory / "site.zip"
    assert content(package)["missing"] == ["media/cast_audio/folge-1.mp3"]
    lines = new_site().manage("import_site", str(package), "--progress-json", "--full-speed").splitlines()
    assert json.loads(lines[-1])["notes"][0]["de"].startswith("Fehlende Dateien: 1.")


class Bucket(Storage):
    """Has no paths on the disk, as S3."""

    files: dict[str, bytes] = {}

    def _open(self, name, mode="rb"):
        if name not in self.files:
            raise FileNotFoundError(name)
        return ContentFile(self.files[name], name)

    def _save(self, name, content):
        self.files[name] = content.read()
        return name

    def delete(self, name):
        self.files.pop(name, None)

    def exists(self, name):
        return name in self.files

    def size(self, name):
        return self._open(name).size

    def url(self, name):
        return f"https://bucket.example.com/{name}"


def test_files_can_be_in_a_bucket(package, the_site, settings, monkeypatch, tmp_path):
    settings.STORAGES = settings.STORAGES | {"default": {"BACKEND": f"{__name__}.Bucket"}}
    monkeypatch.setattr(Bucket, "files", {})
    put(package)
    assert default_storage.exists("cast_audio/folge-1.mp3")
    export_site(tmp_path / "again.zip", lambda *_: None, full_speed=True)
    assert content(tmp_path / "again.zip") == content(package)

    default_storage.delete("cast_audio/folge-1.mp3")
    export_site(tmp_path / "lost.zip", lambda *_: None, full_speed=True)
    assert content(tmp_path / "lost.zip")["missing"] == ["media/cast_audio/folge-1.mp3"]

    def delete_another(step: str, *_: int) -> None:
        if step == "files":
            default_storage.delete("cast_audio/folge-2.mp3")

    with pytest.raises(PackageError, match="changed"):
        export_site(tmp_path / "changed.zip", delete_another, full_speed=True)
    assert not list(tmp_path.glob("changed*"))


def another_disk(source, target, move=os.replace) -> None:
    if Path(source).parent != Path(target).parent:
        raise OSError(errno.EXDEV, "another disk")
    move(source, target)


def test_no_file_is_overwritten(old_site, tmp_path):
    there = tmp_path / "there.zip"
    there.write_text("mine")
    lines = old_site.manage("export_site", str(there), "--progress-json", code=1).splitlines()
    assert json.loads(lines[-1])["code"] == "target"
    assert there.read_text() == "mine"
    assert not (old_site.directory / "tmp/export-site").exists()


@pytest.mark.parametrize("other_disk", [False, True])
def test_a_file_beside_the_package_stays(other_disk, the_site, monkeypatch, tmp_path):
    there = tmp_path / "site.zip.part"
    there.write_text("mine")
    if other_disk:
        monkeypatch.setattr(site_export.os, "replace", another_disk)
    export_site(tmp_path / "site.zip", lambda *_: None, full_speed=True)
    assert there.read_text() == "mine"
    assert {path.name for path in tmp_path.iterdir()} == {"site.zip", "site.zip.part"}
    assert (tmp_path / "site.zip").stat().st_mode & 0o777 == 0o600


def test_unfinished_files_are_where_no_backup_looks(package, the_site, settings, monkeypatch, tmp_path):
    """A backup fails when a file grows while it copies it. It leaves out ``tmp``."""
    put(package)
    data, seen = Path(settings.DATA_DIR), set()
    left = data / "tmp/export-site/package"
    left.parent.mkdir(parents=True)
    left.write_bytes(b"from a killed export")
    (data / "tmp/of-somebody-else").write_text("x")

    def look(*_) -> None:
        seen.update(path.relative_to(data).parts[0] for path in data.rglob("*") if path.is_file())

    look()
    before = seen | {"export.lock"}
    export_site(data / "site.zip", look, full_speed=True)
    assert seen == before
    assert [path.name for path in (data / "tmp").iterdir()] == ["of-somebody-else"]
    (data / "tmp/of-somebody-else").unlink()
    assert content(data / "site.zip") == content(package)
    (data / "site.zip").unlink()

    # The finished file cannot be moved to another disk.
    monkeypatch.setattr(site_export.os, "replace", another_disk)
    export_site(tmp_path / "site.zip", lambda *_: None, full_speed=True)
    assert content(tmp_path / "site.zip") == content(package)
    assert [path.name for path in tmp_path.iterdir()] == ["site.zip"]


def test_an_import_unpacks_where_no_backup_looks(package, the_site, settings):
    data, before = Path(settings.DATA_DIR), set(the_site()[1])

    def look(step: str, *_: int) -> None:
        if step == "check":
            files = {path for path in data.rglob("*") if path.is_file()}
            assert {path.relative_to(data).parts[0] for path in files - before} <= {
                "tmp",
                "import.lock",
                "export.lock",
            }

    import_site(package, look, full_speed=True)
    assert not list((data / "tmp").iterdir())


def missing_pictures() -> dict[int, set[str]]:
    images = Post.get_all_images_from_queryset(Post.objects.all())
    return get_obsolete_and_missing_rendition_strings(images, check_files=True)[1]


def test_an_import_makes_the_smaller_pictures(package, the_site, capsys):
    call_command("import_site", str(package), "--full-speed", "--progress-json")
    lines = capsys.readouterr().out.splitlines()
    assert {json.loads(line)["name"] for line in lines} == {"check", "files", "content", "result"}
    assert Post.objects.filter(images__isnull=False).exists() and missing_pictures() == {}


def test_an_import_is_valid_without_the_smaller_pictures(package, the_site, monkeypatch, capsys):
    create, broken = site_import.create_missing_renditions_for_images, []

    def one_is_broken(missing, **options) -> None:
        if not broken:
            broken.extend(missing)
            raise OSError("no picture")
        create(missing, **options)

    monkeypatch.setattr(site_import, "create_missing_renditions_for_images", one_is_broken)
    call_command("import_site", str(package), "--full-speed", "--progress-json")
    result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert (result["state"], result["code"]) == ("ok", "imported")
    assert package_format.in_both_languages("pictures") in result["notes"]
    assert Episode.objects.count() == 3
    assert list(missing_pictures()) == broken  # and the others are there


def test_a_lost_picture_is_reported_once(package, the_site, tmp_path):
    changed = Changed(package)
    lost = "media/original_images/rot.png"
    del changed.files[lost]
    changed.manifest["missing"].append(lost)
    notes = put(changed.write(tmp_path / "lost.zip"))
    assert package_format.in_both_languages("missing_files", count=1) in notes
    assert package_format.in_both_languages("pictures") not in notes
    assert len(missing_pictures()) == 1


# PACKAGES THAT ARE REFUSED
# ----------------------------------------------------------------------------
class Changed:
    """A package in memory, to be changed and written again."""

    def __init__(self, package: Path) -> None:
        with zipfile.ZipFile(package) as archive:
            self.files = {name: archive.read(name) for name in archive.namelist()}
        self.manifest = json.loads(self.files.pop("manifest.json"))

    def rows(self, label: str, change) -> None:
        path = f"content/{label}.jsonl"
        rows = [json.loads(line) for line in self.files[path].splitlines()]
        change(rows)
        self.files[path] = b"".join(json.dumps(row).encode() + b"\n" for row in rows)

    def write(self, target: Path) -> Path:
        self.manifest["files"] = [
            {"path": path, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            for path, data in self.files.items()
        ]
        return self.write_as_it_is(target)

    def write_as_it_is(self, target: Path) -> Path:
        with zipfile.ZipFile(target, "w") as archive:
            for path, data in self.files.items():
                archive.writestr(path, data)
            archive.writestr("manifest.json", json.dumps(self.manifest))
        return target


@pytest.fixture
def the_site(setup_instance, settings):
    """The new site in the database of the tests, and what it has."""
    settings.SITE_URL = ADDRESS
    roots = [Path(settings.MEDIA_ROOT), Path(settings.CAST_PRIVATE_MEDIA_ROOT)]
    for root in roots:
        shutil.rmtree(root, ignore_errors=True)
    setup_instance()

    def state() -> object:
        rows = {
            model._meta.label_lower: list(model._base_manager.order_by("pk").values_list(*columns(model)))
            for model in packed_models()
        }
        files = sorted(path for root in roots for path in root.rglob("*") if path.is_file())
        return rows, files, Path(settings.DATA_DIR, "tmp/import-site").exists()

    def columns(model):
        return [field.attname for field in model._meta.local_concrete_fields if field.name != "body"]

    yield state
    for root in roots:
        shutil.rmtree(root, ignore_errors=True)


def put(package: Path) -> list[dict[str, str]]:
    return import_site(package, lambda *_: None, full_speed=True)


AUDIO = "media/cast_audio/folge-1.mp3"


def cut_off(package, target):
    target.write_bytes(package.read_bytes()[:-2000])


def one_wrong_byte(package, target):
    data = bytearray(package.read_bytes())
    data[data.index(b"\xff\xfb\x90\x00") + 1000] ^= 1
    target.write_bytes(data)


def without_a_file(package, target):
    changed = Changed(package)
    del changed.files[AUDIO]
    changed.write_as_it_is(target)


def with_another_file(package, target):
    changed = Changed(package)
    changed.files["media/more.txt"] = b"x"
    changed.write_as_it_is(target)


def with_other_content(package, target):
    changed = Changed(package)
    changed.files[AUDIO] = changed.files[AUDIO][:-1] + b"x"
    changed.write_as_it_is(target)


def with_a_file_nobody_uses(package, target):
    changed = Changed(package)
    changed.files["media/more.txt"] = b"x"
    changed.write(target)


def without_a_file_that_a_row_names(package, target):
    changed = Changed(package)
    del changed.files[AUDIO]
    changed.write(target)


def without_a_model(package, target):
    changed = Changed(package)
    del changed.files["content/cast.audio.jsonl"]
    changed.write(target)


def with_an_unknown_model(package, target):
    changed = Changed(package)
    changed.files["content/sessions.session.jsonl"] = b""
    changed.write(target)


def without_a_manifest(package, target):
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("content/cast.audio.jsonl", "")


def of_a_newer_format(package, target):
    changed = Changed(package)
    changed.manifest["format_version"] = 2
    changed.write(target)


def of_a_newer_version(package, target):
    changed = Changed(package)
    changed.manifest["migrations"]["cast"].append("9999_more")
    changed.write(target)


def of_a_version_with_other_data(package, target):
    changed = Changed(package)
    changed.manifest["migrations"]["cast"].remove("0102_store_transparent_feed_images")
    changed.write(target)


def with_an_unknown_theme(package, target):
    changed = Changed(package)
    changed.manifest["site"]["theme"] = "neon"
    changed.write(target)


def with_a_lost_file_outside(package, target):
    changed = Changed(package)
    changed.rows("cast.audio", lambda rows: rows[0].update(oga="../../db.sqlite3"))
    changed.manifest["missing"].append("media/../../db.sqlite3")
    changed.write(target)


def changed_rows(label, change):
    def write(package, target):
        changed = Changed(package)
        changed.rows(label, change)
        changed.write(target)

    return write


def outside(path):
    def write(package, target):
        changed = Changed(package)
        changed.files[path] = b"x"
        changed.write(target)

    return write


@pytest.mark.parametrize(
    ("write", "code"),
    [
        pytest.param(lambda package, target: target.write_text("no ZIP file"), "no_package", id="no-zip"),
        pytest.param(lambda package, target: None, "no_package", id="no-file"),
        (cut_off, "no_package"),
        (without_a_manifest, "no_package"),
        (one_wrong_byte, "damaged"),
        (without_a_file, "damaged"),
        (with_another_file, "damaged"),
        (with_other_content, "damaged"),
        (with_a_lost_file_outside, "damaged"),
        pytest.param(outside("media/../../db.sqlite3"), "damaged", id="outside"),
        pytest.param(outside("/etc/passwd"), "damaged", id="absolute"),
        pytest.param(outside("cache/x"), "damaged", id="another-directory"),
        pytest.param(outside("media/a\\..\\b"), "damaged", id="backslash"),
        (with_a_file_nobody_uses, "invalid"),
        (without_a_file_that_a_row_names, "invalid"),
        (without_a_model, "invalid"),
        (with_an_unknown_model, "invalid"),
        pytest.param(changed_rows("cast.audio", lambda rows: rows.pop()), "invalid", id="dead-link"),
        pytest.param(changed_rows("cast.audio", lambda rows: rows.append(rows[0])), "invalid", id="twice"),
        pytest.param(changed_rows("cast.audio", lambda rows: rows[0].pop("title")), "invalid", id="no-field"),
        pytest.param(changed_rows("cast.audio", lambda rows: rows[0].update(more=1)), "invalid", id="more-fields"),
        pytest.param(changed_rows("cast.post", lambda rows: rows[0].update(visible_date="x")), "invalid", id="value"),
        pytest.param(
            changed_rows("wagtailcore.site", lambda rows: rows[0].update(is_default_site=False)), "invalid", id="site"
        ),
        (with_an_unknown_theme, "theme"),
        pytest.param(
            changed_rows("cast.blog", lambda rows: rows[0].update(template_base_dir="neon")),
            "theme",
            id="theme-of-blog",
        ),
        (of_a_newer_format, "newer"),
        (of_a_newer_version, "newer"),
        (of_a_version_with_other_data, "older"),
    ],
)
def test_a_bad_package_changes_nothing(write, code, package, the_site, tmp_path):
    before = the_site()
    write(package, tmp_path / "bad.zip")
    with pytest.raises(PackageError) as error:
        put(tmp_path / "bad.zip")
    assert error.value.code == code, error.value
    with pytest.raises(PackageError) as error:
        check_package(tmp_path / "bad.zip", lambda *_: None, full_speed=True)
    assert error.value.code == code, error.value
    assert the_site() == before


def test_a_check_writes_nothing(package, new_site):
    site = new_site()

    def state() -> dict[Path, tuple[int, int]]:
        files = {path: path.stat() for path in site.directory.rglob("*")}
        # Whoever opens the database makes and removes two files beside it.
        return {
            path: (file.st_size, file.st_mtime_ns)
            for path, file in files.items()
            if path.is_file() and not path.name.endswith(("-wal", "-shm"))
        }

    before = state()
    lines = site.manage("import_site", str(package), "--full-speed", "--check", "--progress-json").splitlines()
    assert state() == before
    steps = [json.loads(line) for line in lines]
    assert [step["name"] for step in steps if step["state"] == "ok"] == ["check", "result"]
    assert (steps[-1]["code"], steps[-1]["texts"]["de"]) == ("checked", "Das Paket passt zu dieser Seite.")
    site.manage("import_site", str(package), "--full-speed")
    lines = site.manage("import_site", str(package), "--check", "--progress-json", code=1).splitlines()
    assert json.loads(lines[-1])["code"] == "not_new"


@pytest.mark.parametrize("look", [check_package, import_site])
@pytest.mark.parametrize(("full_speed", "besides"), [(True, 0), (False, site_import.MIN_FREE_BYTES)])
def test_there_has_to_be_enough_space(look, full_speed, besides, package, the_site, monkeypatch):
    size = sum(file["size"] for file in Changed(package).manifest["files"])
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=size + besides - 1))
    steps = []
    with pytest.raises(PackageError) as error:
        look(package, lambda *step: steps.append(step), full_speed=full_speed)
    assert (error.value.code, steps) == ("no_space", [])


def test_an_older_package_gets_the_defaults_of_new_fields(package, the_site, tmp_path):
    changed = Changed(package)
    changed.manifest["migrations"]["cast"].remove("0105_post_automatic_visible_date")
    changed.rows("cast.post", lambda rows: [row.pop("automatic_visible_date") for row in rows])
    put(changed.write(tmp_path / "older.zip"))
    assert set(Post.objects.values_list("automatic_visible_date", flat=True)) == {None}


def test_a_new_field_can_have_a_default_only_for_old_rows(package, the_site, monkeypatch, tmp_path):
    title = migrations.AddField("audio", "title", CharField(default="from before"), preserve_default=False)
    newest = migrations.Migration("9999_audio_title", "cast")
    link = migrations.AddField("episode", "season", ForeignKey("cast.season", null=True, on_delete=CASCADE))
    newest.operations = [title, link]
    changed = Changed(package)
    changed.rows("cast.audio", lambda rows: [row.pop("title") for row in rows])
    changed.rows("cast.episode", lambda rows: [row.pop("season") for row in rows])
    changed.write(tmp_path / "older.zip")
    ours = package_format.schema() | {("cast", "9999_audio_title"): newest}
    monkeypatch.setattr(package_format, "schema", lambda: ours)
    put(tmp_path / "older.zip")
    assert set(Audio.objects.values_list("title", flat=True)) == {"from before"}
    assert set(Episode.objects.values_list("season", flat=True)) == {None}


# A SITE THAT IS NOT NEW, AND WHAT STOPS AN IMPORT
# ----------------------------------------------------------------------------
def refused_as(package: Path, code: str) -> None:
    with pytest.raises(PackageError) as error:
        put(package)
    assert error.value.code == code, error.value


def test_only_a_new_site_takes_a_package(package, the_site, client, settings):
    client.defaults.update(HTTP_HOST="podcast.example.com", HTTP_X_FORWARDED_PROTO="https")
    client.login(username="redaktion", password=PASSWORD)
    podcast = Podcast.objects.get()
    settings_of_the_site = [f"/cms/settings/cast/{name}/" for name in ("templatebasedirectory", "newslettersettings")]
    pages = ["/cms/", "/cms/pages/", f"/cms/pages/{podcast.pk}/edit/", "/cms/account/", "/show/", "/"]
    for address in pages + settings_of_the_site:
        client.get(address, follow=True)  # a look at the site leaves settings and sessions
    assert NewsletterSettings.objects.exists() and UserProfile.objects.exists()
    # The account stays, so its owner may have edited it, and a program may choose a theme while it sets up a site.
    ModelLogEntry.objects.log_action(get_user_model().objects.get(), "wagtail.edit")
    TemplateBaseDirectory.objects.update(name="plain")
    check_package(package, lambda *_: None, full_speed=True)
    put(package)
    assert Episode.objects.count() == 3
    before = the_site()
    refused_as(package, "not_new")
    assert the_site() == before


def test_an_access_for_programs_is_not_taken_away(package, the_site):
    """It is not in the package, so the import would only delete it."""
    token, _value = APIToken.create_token(user=get_user_model().objects.get(), name="Pipeline")
    refused_as(package, "not_new")
    with pytest.raises(PackageError) as error:
        check_package(package, lambda *_: None, full_speed=True)
    assert error.value.code == "not_new" and "access for programs" in str(error.value)
    assert APIToken.objects.filter(pk=token.pk, revoked_at=None).exists()
    token.revoke()
    put(package)
    assert Episode.objects.count() == 3


# A PRIVATE SITE
# ----------------------------------------------------------------------------
@pytest.fixture
def private_package(package, tmp_path) -> Path:
    changed = Changed(package)
    changed.rows("hosting.siteaccess", lambda rows: rows[0].update(private=True))
    changed.write(tmp_path / "private.zip")
    return tmp_path / "private.zip"


def test_a_private_site_stays_private(private_package, the_site, monkeypatch):
    store, seen = site_import._store_files, []

    def look_while_storing(*args):
        store(*args)
        seen.append(guest_of(ADDRESS).get("/media/cast_audio/folge-1.mp3").status_code)

    monkeypatch.setattr(site_import, "_store_files", look_while_storing)
    notes = put(private_package)
    assert any(note["en"].startswith("The site is private.") for note in notes)
    assert seen == [403]  # also while no row knows yet whose file it is
    guest = guest_of(ADDRESS)
    for address in ("/", "/show/folge-eins/", "/media/cast_audio/folge-1.mp3", "/show/feed/podcast/mp3/rss.xml"):
        assert guest.get(address).status_code == 403
    access = SiteAccess.current()
    assert len(access.knock_key) == 32
    assert guest.get(f"/?invite={access.knock_key}").status_code == 200
    assert not Guest.objects.exists() and not Device.objects.exists()


def test_a_failed_import_opens_the_door_again(private_package, the_site, monkeypatch):
    before = the_site()
    monkeypatch.setattr(site_import, "call_command", lambda *_, **__: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        put(private_package)
    assert the_site() == before


def test_a_site_that_is_closed_before_the_import_does_not_open(package, the_site):
    SiteAccess.switch(private=True)
    put(package)
    assert SiteAccess.current().private and len(SiteAccess.current().knock_key) == 32


def let_grandma_in() -> None:
    Device.objects.create(guest=Guest.objects.create(name="Oma"), name="Oma", key_hash="x")


def make_a_personal_link() -> None:
    GuestLink.objects.create(guest=Guest.objects.create(name="Oma"), key_hash="x")


def knock() -> None:
    Device.objects.create(name="Oma", key_hash="x")


@pytest.mark.parametrize("change", [let_grandma_in, make_a_personal_link, knock])
def test_people_who_are_already_let_in_are_not_lost(change, package, the_site):
    """They are in no package, so the import would remove them and say nothing."""
    SiteAccess.switch(private=True)
    change()

    def people() -> list[object]:
        return [list(model.objects.values()) for model in (Guest, Device, GuestLink)]

    before = the_site(), people()
    with pytest.raises(PackageError) as error:
        check_package(package, lambda *_: None, full_speed=True)
    assert error.value.code == "not_new"
    refused_as(package, "not_new")
    assert (the_site(), people()) == before


def test_a_forgotten_knock_does_not_stop_an_import(package, the_site):
    """The CMS no longer shows it, so nobody could remove it."""
    SiteAccess.switch(private=True)
    Device.objects.create(name="Oma", key_hash="x", seen_at=timezone.now() - MONTH)
    check_package(package, lambda *_: None, full_speed=True)
    put(package)
    assert SiteAccess.current().private


def test_no_private_site_with_its_files_in_a_bucket(private_package, the_site, settings):
    settings.MEDIA_STORAGE = "s3"
    for take in (put, lambda path: check_package(path, lambda *_: None)):
        with pytest.raises(PackageError) as error:
            take(private_package)
        assert error.value.code == "private"


def test_files_that_are_already_there_stay(package, the_site):
    """Somebody gave the site a new database, but the old files are still there."""
    default_storage.save("cast_audio/folge-1.mp3", ContentFile(b"the only copy"))
    before = the_site()
    refused_as(package, "not_new")
    assert the_site() == before


def test_an_edited_podcast_is_not_overwritten(package, the_site):
    Podcast.objects.get().save_revision()
    refused_as(package, "not_new")


def choose_a_theme(client) -> None:
    site = Site.objects.get()
    assert client.post(f"/cms/settings/cast/templatebasedirectory/{site.pk}/", {"name": "plain"}).status_code == 302


def set_up_the_newsletter(client) -> None:
    NewsletterSettings.objects.create(site=Site.objects.get(), reply_to="abo@example.org")


def set_up_transcripts(client) -> None:
    VoxhelmSettings.objects.create(site=Site.objects.get(), diarization_enabled=False)


def add_a_collection(client) -> None:
    root = Collection.get_first_root_node()
    assert client.post("/cms/collections/add/", {"name": "Fotos", "parent": root.pk}).status_code == 302


@pytest.mark.parametrize("change", [choose_a_theme, set_up_the_newsletter, set_up_transcripts, add_a_collection])
def test_settings_of_the_customer_are_not_overwritten(change, package, the_site, client):
    client.defaults.update(HTTP_HOST="podcast.example.com", HTTP_X_FORWARDED_PROTO="https")
    client.login(username="redaktion", password=PASSWORD)
    change(client)
    before = the_site()
    with pytest.raises(PackageError) as error:
        check_package(package, lambda *_: None, full_speed=True)
    assert error.value.code == "not_new"
    refused_as(package, "not_new")
    assert the_site() == before


@pytest.mark.django_db
def test_a_site_has_to_be_set_up_first(package):
    refused_as(package, "not_set_up")


@pytest.mark.parametrize("stop", [RuntimeError, SystemExit, KeyboardInterrupt])
def test_a_stop_leaves_a_new_site(stop, package, the_site, monkeypatch):
    before = the_site()

    def broken(*_, **__):
        assert Episode.objects.count() == 3
        raise stop

    monkeypatch.setattr(site_import, "call_command", broken)
    with pytest.raises(stop):
        put(package)
    assert the_site() == before
    monkeypatch.undo()
    put(package)
    assert Episode.objects.count() == 3


def test_a_killed_import_is_cleaned_up_by_the_next(package, the_site, monkeypatch, tmp_path):
    before = the_site()
    # A kill leaves no time to clean up.
    monkeypatch.setattr(site_import, "_replace_rows", lambda *_: (_ for _ in ()).throw(SystemExit))
    monkeypatch.setattr(site_import, "_clean_up", lambda work: None)
    with pytest.raises(SystemExit):
        put(package)
    monkeypatch.undo()
    assert len(the_site()[1]) > 10
    # These files are no reason against another import, and neither is the space that they take.
    size = sum(file["size"] for file in Changed(package).manifest["files"])
    moved = sum(path.stat().st_size for path in the_site()[1])
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=size - moved))
    check_package(package, lambda *_: None, full_speed=True)
    monkeypatch.undo()
    refused_as(tmp_path / "no.zip", "no_package")
    assert the_site() == before


def test_a_kill_after_the_end_does_not_lose_files(package, the_site, monkeypatch, tmp_path):
    clean_up = site_import._clean_up
    monkeypatch.setattr(site_import, "_clean_up", lambda work: None)
    put(package)
    rows, files, _ = the_site()
    monkeypatch.setattr(site_import, "_clean_up", clean_up)
    refused_as(package, "not_new")
    assert the_site() == (rows, files, False)


def test_files_of_a_site_with_hardly_anything_stay(new_site, the_site):
    """The old site had not much more than a new one, and somebody deleted the podcast."""
    site = new_site()
    site.python(
        "from tests.full_site import *; from wagtail.models import Page;"
        "UserProfile.objects.create(user_id=1, avatar=picture('me.png', 'pink'));"
        "Page.objects.get(slug='show').delete()"
    )
    put(site.export())
    assert Podcast.objects.count() == 0
    assert len(the_site()[1]) == 1


def test_one_import_at_a_time(package, the_site):
    with site_import.one_at_a_time("import.lock"):
        refused_as(package, "busy")


def test_errors_in_both_languages(the_site, tmp_path, capsys):
    with pytest.raises(CommandError, match="no_package"):
        call_command("import_site", str(tmp_path / "no.zip"), "--progress-json")
    result = json.loads(capsys.readouterr().out)
    assert (result["name"], result["state"], result["code"]) == ("result", "failed", "no_package")
    assert result["message"] == result["texts"]["de"] == TEXTS["no_package"][1]
    assert result["texts"]["en"] == TEXTS["no_package"][0]


def test_the_error_names_the_theme(package, the_site, tmp_path, capsys):
    with_an_unknown_theme(package, tmp_path / "neon.zip")
    with pytest.raises(CommandError, match="theme “neon”"):
        call_command("import_site", str(tmp_path / "neon.zip"), "--progress-json", "--check")
    texts = json.loads(capsys.readouterr().out)["texts"]
    assert "theme “neon”" in texts["en"] and "Theme „neon“" in texts["de"]


# THE DESCRIPTION
# ----------------------------------------------------------------------------
def test_every_model_has_a_place():
    """A new model of an update has to go into a package or not: decide it here and in docs/site-package.md."""
    installed = {
        model._meta.label_lower
        for model in apps.get_models(include_auto_created=True)
        if not model._meta.proxy and model._meta.app_label not in {"guestcache"}
    }
    lists = [set(PACKED), LEFT_OUT, OF_THE_SERVER]
    assert installed == set.union(*lists)
    assert sum(map(len, lists)) == len(installed)


def test_no_row_depends_on_what_is_left_out():
    links = [
        f"{model._meta.label_lower}.{field.name}"
        for model in packed_models()
        for field in model._meta.local_concrete_fields
        if isinstance(field, ForeignKey) and field.remote_field.model._meta.label_lower in LEFT_OUT
    ]
    assert links == []


def test_the_description_names_every_model():
    text = (CODE / "docs/site-package.md").read_text()
    models = text.split("## What is in it")[1].split("## What is not in it")[0]
    app, named = "", set()
    for name in re.findall(r"`([\w.]+)`", models):
        found_app, _, model = name.partition(".")
        app = found_app or app
        named.add(f"{app}.{model}")
    assert named - {"uuid.", "external_guid."} == set(PACKED)


def test_version():
    assert f'version = "{hosting.__version__}"' in (CODE / "pyproject.toml").read_text()
