"""A page disappears as soon as something changes that it may show, whoever changes it."""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from conftest import Process, number
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db import connection, transaction
from django.utils import timezone
from testsite import views
from testsite.models import Remark, Setting, TextPage
from wagtail.contrib.redirects.models import Redirect
from wagtail.embeds.models import Embed
from wagtail.models import PageViewRestriction

from guestcache import changes
from guestcache.changes import prepare_migration
from guestcache.store import Entry, Store

MENTIONS_REMARK = "SELECT count(*) FROM testsite_remark;"

postgres = pytest.mark.skipif("connection.vendor != 'postgresql'", reason="PostgreSQL only")
sqlite = pytest.mark.skipif("connection.vendor != 'sqlite'", reason="SQLite only")


@pytest.fixture
def pages(process, home):
    """Two processes that both keep the same pages."""
    Embed.objects.create(hash="x", url="https://video.example/1", type="video")
    process.other = Process()
    for one in (process, process.other):
        assert one.is_kept("/") and one.is_kept("/probe/")
    return process


def survived(process) -> list[bool]:
    return [
        one.get(path).get("X-Guestcache") == "hit" for one in (process, process.other) for path in ("/", "/probe/")
    ]


def raw_sql(home):
    with connection.cursor() as cursor:
        cursor.execute("UPDATE wagtailcore_page SET title = 'By hand'")


def in_another_process(home):
    """As a task worker or a cron job."""
    code = (
        "import django, sys; django.setup();"
        "from django.db import connection; connection.settings_dict['NAME'] = sys.argv[1];"
        "from testsite.models import Setting; Setting.objects.create(name='worker')"
    )
    command = [sys.executable, "-c", code, str(connection.settings_dict["NAME"])]
    environment = os.environ | {"PYTHONPATH": str(Path(__file__).parent)}
    subprocess.run(command, env=environment, check=True, timeout=60)


@pytest.mark.parametrize(
    "change",
    [
        lambda home: home.save_revision().publish(),
        lambda home: home.unpublish(),
        lambda home: home.add_child(instance=TextPage(title="New", slug="new")),
        lambda home: TextPage.objects.filter(pk=home.pk).update(text="bulk"),
        lambda home: TextPage.objects.filter(pk=home.pk).update(title="bulk"),
        lambda home: TextPage.objects.filter(pk=home.pk).update(text="first"),  # nothing new in the row
        lambda home: Setting.objects.bulk_create([Setting(name="a")], ignore_conflicts=True),
        lambda home: PageViewRestriction.objects.create(page=home, restriction_type="login"),
        lambda home: Embed.objects.update(html="other"),
        lambda home: Embed.objects.all().delete(),
        lambda home: Redirect.objects.create(old_path="/old", redirect_page=home),
        lambda home: get_user_model().objects.create(username="author"),
        lambda home: changes.install("default"),
        raw_sql,
        in_another_process,
    ],
)
def test_change_removes_all_pages_in_all_processes(pages, home, change):
    change(home)
    assert survived(pages) == [False] * 4
    assert survived(pages)[1::2] == [True] * 2


def test_changes_that_nobody_sees(pages, home):
    editor = get_user_model().objects.create_superuser("editor", password="x")
    survived(pages)
    home.text = "draft"
    home.save_revision(user=editor)
    editor.last_login = timezone.now()
    editor.save(update_fields=["last_login"])
    pages.browser().force_login(editor)
    assert survived(pages) == [True] * 4
    editor.first_name = "New"
    editor.save()
    assert survived(pages) == [False] * 4


def test_rollback(pages):
    with pytest.raises(RuntimeError), transaction.atomic():
        Setting.objects.create(name="never")
        raise RuntimeError
    assert survived(pages) == [True] * 4


def test_uncommitted_change_does_not_count_yet(pages):
    with transaction.atomic():
        Setting.objects.create(name="later")
        found = []
        thread = threading.Thread(target=lambda: found.append(pages.store.look(("nothing",))))
        before = pages.store.generation
        thread.start(), thread.join()
        assert pages.store.generation == before
    assert survived(pages) == [False] * 4


def test_remark_removes_only_its_page(pages, home):
    Remark.objects.create(page_pk=home.pk, text="hello")
    assert "hello" in pages.get("/").text
    assert survived(pages) == [True, True, False, True]
    Remark.objects.update(text="edited")
    assert "hello" not in pages.get("/").text
    Remark.objects.update(page_pk="0")  # the page that loses it has to notice as well
    assert "edited" not in pages.get("/").text
    # Texts of visitors must not break the trigger, nor empty the cache.
    survived(pages)
    Remark.objects.create(page_pk="9" * 10_000, text="long")
    Remark.objects.create(page_pk="'; \"$1 %s {row}", text="odd")
    assert survived(pages) == [True] * 4


def test_removed_page_is_gone_from_memory(pages, home):
    Remark.objects.create(page_pk=home.pk, text="insult")
    pages.get("/")
    Remark.objects.all().delete()
    pages.get("/probe/")  # nobody asks for the page itself any more
    assert [entry.page for _, entry in pages.store.entries.values()] == [None]


def test_change_while_the_page_renders(process):
    Setting.objects.create(name="old")
    # Another thread answers somebody else meanwhile, and so takes the report.
    views.during_slow += [lambda: process.get("/probe/"), lambda: Setting.objects.update(name="new")]
    assert "old" in process.get("/slow/").text
    assert "new" in process.get("/slow/").text


def test_every_change_is_seen_at_once(process):
    """The answer after a commit is never the page from before it."""
    setting = Setting.objects.create(name="0")
    others = [process, Process(), Process()]
    for i in range(200):
        Setting.objects.filter(pk=setting.pk).update(name=f"value{i}.")
        for one in others:
            assert f"value{i}." in one.get("/slow/").text


def test_time_to_live(process, monkeypatch):
    kept = number(process.get("/probe/"))
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + 4 * 60 * 60 - 60)
    assert number(process.get("/probe/")) == kept
    monkeypatch.setattr(time, "monotonic", lambda: now + 4 * 60 * 60 + 60)
    assert number(process.get("/probe/")) != kept


def test_memory_is_limited(db):
    store = Store()
    store.max_bytes = 100_000

    def entry(size):
        return Entry(200, (), b"", None, size)

    _, generation = store.look(("a",))
    for i in range(50):
        store.keep((i,), entry(5_000), generation)
        store.look((0,))  # in use, so it stays
    assert store.size == 100_000 and len(store.entries) == 20 and (0,) in store.entries
    store.keep(("huge",), entry(50_000), generation)
    assert ("huge",) not in store.entries
    store.keep((0,), entry(1_000), generation)
    assert store.size == 96_000


def test_missing_trigger_switches_the_cache_off(process, home, caplog):
    assert process.is_kept("/probe/")
    changes.install("default")  # finds everything in place
    with connection.cursor() as cursor:
        if connection.vendor == "postgresql":
            cursor.execute(
                "SELECT tgname FROM pg_trigger WHERE tgrelid = 'testsite_setting'::regclass"
                " AND starts_with(tgname, 'guestcache_')"
            )
            name = cursor.fetchall()[0][0]
            cursor.execute(f"DROP TRIGGER {name} ON testsite_setting")
        else:
            cursor.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'testsite_setting'")
            cursor.execute(f"DROP TRIGGER {cursor.fetchall()[0][0]}")
    try:
        after_restart = Process()
        for _ in range(3):
            after_restart.store.retry = 0
            assert not after_restart.is_kept("/probe/")
        assert "run migrate" in caplog.text and caplog.text.count("not cached") == 1
    finally:
        changes.install("default")
    assert Process().is_kept("/probe/")


def test_changed_rules_replace_the_triggers(process, settings):
    def names():
        with connection.cursor() as cursor:
            table = "pg_trigger" if connection.vendor == "postgresql" else "sqlite_master"
            column = "tgname" if connection.vendor == "postgresql" else "name"
            cursor.execute(f"SELECT {column} FROM {table} WHERE {column} LIKE 'guestcache%'")
            return sorted(row[0] for row in cursor.fetchall())

    before, rules = names(), settings.GUESTCACHE
    try:
        settings.GUESTCACHE = rules | {"IGNORED_TABLES": {"testsite_*"}}
        changes.install("default")
        assert len(names()) < len(before)
        assert Process().is_kept("/probe/")
    finally:
        settings.GUESTCACHE = rules
        changes.install("default")
    assert names() == before


def test_report_in_the_log(process, settings, caplog):
    caplog.set_level("INFO", logger="guestcache")
    process.get("/probe/"), process.get("/probe/"), process.get("/probe/", HTTP_X_ODD="1")
    Setting.objects.create(name="x")
    process.store.reported -= 15 * 60
    process.get("/probe/")
    (report,) = [record.getMessage() for record in caplog.records]
    for part in ("hit 1", "miss 2", "pass header HTTP_X_ODD 1", "cleared by testsite_setting 1", "1 pages"):
        assert part in report


def test_content_types_are_not_content(pages):
    """Rows that a migration or the first use creates; they only cost a page once."""
    ContentType.objects.create(app_label="x", model="y")
    assert survived(pages) == [False] * 4


@postgres
def test_lost_connection(pages):
    listener = pages.store.changes.connection.info.backend_pid
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_terminate_backend(%s, 5000)", [listener])
    Setting.objects.create(name="while nobody listens")
    assert survived(pages)[:2] == [False, False]
    assert survived(pages) == [True] * 4


@postgres
def test_no_connection(pages, monkeypatch):
    import psycopg

    def refuse(**parameters):
        raise psycopg.OperationalError

    pages.store.changes.close()
    monkeypatch.setattr(psycopg, "connect", refuse)
    assert not pages.is_kept("/probe/") and not pages.store.entries


@postgres
def test_truncate(pages):
    with connection.cursor() as cursor:
        cursor.execute("TRUNCATE testsite_setting")
    assert survived(pages) == [False] * 4


@sqlite
def test_restored_database(pages, tmp_path):
    import shutil
    import sqlite3

    path = connection.settings_dict["NAME"]
    with sqlite3.connect(path) as source, sqlite3.connect(tmp_path / "copy") as copy:
        source.backup(copy)
    connection.close()
    shutil.move(tmp_path / "copy", path)
    for _ in range(2):  # and stay so until the site restarts
        assert survived(pages) == [False] * 4
    assert Process().is_kept("/probe/")


@sqlite
def test_migration_rebuilds_a_table(pages, home):
    """SQLite drops the triggers of the table, and refuses it at all while triggers of other tables mention it."""
    with connection.cursor() as cursor:
        cursor.execute(f"CREATE TRIGGER guestcache_x AFTER INSERT ON testsite_setting BEGIN {MENTIONS_REMARK} END")
    prepare_migration("default")
    assert survived(pages) == [False] * 4  # not cached while triggers are missing, also in running processes
    with connection.schema_editor() as editor:
        editor._remake_table(Remark)
    for _ in range(3):  # the next attempts find them missing as well
        pages.store.retry = pages.other.store.retry = 0
        assert survived(pages) == [False] * 4
    changes.install("default")
    for process in (pages, pages.other):
        process.store.retry = 0
    survived(pages)
    assert survived(pages) == [True] * 4
    Remark.objects.create(page_pk=home.pk, text="hello")
    assert "hello" in pages.get("/").text


@sqlite
def test_writer_does_not_block_guests(pages):
    import sqlite3

    blocker = sqlite3.connect(connection.settings_dict["NAME"], isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    start = time.monotonic()
    assert survived(pages) == [True] * 4
    assert time.monotonic() - start < 0.5
    blocker.execute("ROLLBACK")
    blocker.close()
