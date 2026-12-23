"""Ask the database what changed instead of trusting every code path to tell.

Triggers on the content tables report each change when its transaction commits. They also see bulk updates,
raw SQL, the Django admin, cron jobs and task workers, and a rollback reports nothing.

A report is the name of the table, or ``page:7`` for tables whose rows belong to one page.

    PostgreSQL  the trigger calls pg_notify, each server process listens on a connection of its own
    SQLite      the trigger advances a counter in the table guestcache_change

``read()`` of both readers returns what was reported since the last call, and ``None`` if that is not known,
for example after a lost connection. Once a change is committed, every later ``read()`` returns it.
"""

import hashlib
import logging
import os
import sqlite3
from collections.abc import Iterable, Iterator
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from django.contrib.auth import get_user_model
from django.db import DatabaseError, connections, transaction

from .conf import Names, config

logger = logging.getLogger("guestcache")

CHANNEL = "guestcache"


class Unavailable(Exception):
    """Nobody can tell at the moment whether the pages in the cache are still right."""


def _is_watched(table: str) -> bool:
    return table not in Names(config()["IGNORED_TABLES"])


def _ignored_columns(table: str) -> set[str]:
    ignored = config()["IGNORED_COLUMNS"].get(table, set())
    # Every login writes this row, and pages may show the name in it.
    return ignored | {"last_login", "password"} if table == get_user_model()._meta.db_table else ignored


def _row_events(table: str) -> list[str]:
    return ["UPDATE", "DELETE"] if table in config()["IGNORED_INSERTS"] else ["INSERT", "UPDATE", "DELETE"]


def _digest(*texts: str) -> str:
    """Goes into the names of triggers, so that a changed rule is a missing trigger."""
    return hashlib.sha256("\0".join(texts).encode()).hexdigest()[:12]


# POSTGRESQL
# ----------------------------------------------------------------------------
_PG_TRIGGERS = """
    SELECT c.relname, t.tgname
    FROM pg_class c
    LEFT JOIN pg_trigger t ON t.tgrelid = c.oid AND NOT t.tgisinternal AND t.tgenabled IN ('O', 'A')
        AND starts_with(t.tgname, 'guestcache_')
    WHERE c.relnamespace = current_schema()::regnamespace AND c.relkind IN ('r', 'p') AND NOT c.relispartition
"""
_PG_FUNCTIONS = """
    SELECT proname FROM pg_proc
    WHERE pronamespace = current_schema()::regnamespace AND starts_with(proname, 'guestcache_')
"""


def _pg_function(table: str) -> tuple[str, str]:
    """Name and definition of the function that reports a changed row of this table."""
    body = f"PERFORM pg_notify('{CHANNEL}', TG_TABLE_NAME);"
    if page := config()["PAGE_TABLES"].get(table):
        # The text comes from visitors in some tables; pg_notify refuses more than 8000 bytes.
        report = f"PERFORM pg_notify('{CHANNEL}', coalesce('page:' || left(({page})::text, 100), TG_TABLE_NAME));"
        body = f"""
            IF TG_OP IN ('INSERT', 'UPDATE') THEN {report.replace("{row}", "NEW")} END IF;
            IF TG_OP IN ('UPDATE', 'DELETE') THEN {report.replace("{row}", "OLD")} END IF;"""
    name = f"guestcache_{_digest(body)}"
    return name, (
        f"CREATE OR REPLACE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $guestcache$\n"
        f"BEGIN {body} RETURN NULL; END $guestcache$"
    )


def _pg_expected(tables: Iterable[str]) -> dict[tuple[str, str], str]:
    """The triggers that have to exist, by table and name."""
    whole_table, _ = _pg_function("")
    expected = {}
    for table in filter(_is_watched, tables):
        function, _ = _pg_function(table)
        # Also an update that changes nothing counts: the file of the row may be a new one with the old name.
        events = _row_events(table)
        clauses = [("AFTER TRUNCATE", f"FOR EACH STATEMENT EXECUTE FUNCTION {whole_table}()")]
        if columns := _ignored_columns(table):
            events.remove("UPDATE")
            ignored = "'{" + ",".join(sorted(columns)) + "}'::text[]"
            when = f"WHEN (to_jsonb(OLD) - {ignored} IS DISTINCT FROM to_jsonb(NEW) - {ignored})"
            clauses.append(("AFTER UPDATE", f"FOR EACH ROW {when} EXECUTE FUNCTION {function}()"))
        clauses.append((f"AFTER {' OR '.join(events)}", f"FOR EACH ROW EXECUTE FUNCTION {function}()"))
        for event, action in clauses:
            name = f"guestcache_{_digest(event, action)}"
            expected[table, name] = f'CREATE TRIGGER {name} {event} ON "{table}" {action}'
    return expected


def _pg_compare(rows: Iterable[tuple[str, str | None]]) -> tuple[dict[tuple[str, str], str], set[tuple[str, str]]]:
    """The triggers that are missing, and those that nobody needs any more."""
    rows = list(rows)
    expected = _pg_expected({table for table, _ in rows})
    present = {(table, name) for table, name in rows if name}
    return {key: sql for key, sql in expected.items() if key not in present}, present - expected.keys()


def _pg_install(cursor: Any) -> None:
    # Wait only shortly for a table that somebody uses, because the visitors of the site queue up behind us.
    cursor.execute("SET LOCAL lock_timeout = '5s'")
    cursor.execute(_PG_TRIGGERS)
    missing, needless = _pg_compare(cursor.fetchall())
    for table, name in needless:
        cursor.execute(f'DROP TRIGGER {name} ON "{table}"')
    if missing or needless:
        functions = dict(_pg_function(table) for table in ("", *config()["PAGE_TABLES"]))
        for sql in functions.values():
            cursor.execute(sql)
        for sql in missing.values():
            cursor.execute(sql)
        cursor.execute(_PG_FUNCTIONS)
        for (name,) in cursor.fetchall():
            if name not in functions:
                cursor.execute(f"DROP FUNCTION {name}()")
    # Migrations also change content without touching rows, for example with a new default.
    cursor.execute(f"SELECT pg_notify('{CHANNEL}', 'migrate')")


class PostgresChanges:
    """Listens on a connection of its own; not through a pooler that hands out connections per transaction."""

    def __init__(self, alias: str) -> None:
        self.alias = alias
        self.connection: Any = None

    def read(self) -> set[str] | None:
        import psycopg

        if self.connection is not None:
            try:
                # The server sends all reports of committed transactions before it answers this. An answer also
                # proves that the connection still works.
                result = self.connection.pgconn.exec_(b"SELECT 1")
                if result.status == psycopg.pq.ExecStatus.TUPLES_OK:
                    return set(self._reports())
            except psycopg.Error:
                pass
            self.close()
        try:
            self._connect()
        except psycopg.Error as error:
            self.close()
            raise Unavailable(f"no connection to the database: {type(error).__name__}") from error
        return None

    def _reports(self) -> Iterator[str]:
        while (report := self.connection.pgconn.notifies()) is not None:
            yield report.extra.decode()

    def _connect(self) -> None:
        import psycopg

        parameters = {"connect_timeout": 3, **connections[self.alias].get_connection_params(), "autocommit": True}
        self.connection = psycopg.connect(**parameters)
        self.connection.execute(f"LISTEN {CHANNEL}")
        with self.connection.cursor() as cursor:
            missing, _ = _pg_compare(cursor.execute(_PG_TRIGGERS).fetchall())
        if missing:
            self.close()
            raise Unavailable(f"triggers are missing on {_some(table for table, _ in missing)}, run migrate")

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None


# SQLITE
# ----------------------------------------------------------------------------
_LITE_TABLES = """
    SELECT name FROM pragma_table_list
    WHERE schema = 'main' AND type = 'table' AND name NOT LIKE 'sqlite!_%' ESCAPE '!'
"""
_LITE_TRIGGERS = "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'guestcache!_%' ESCAPE '!'"


def _lite_advance(table: str, row: str) -> str:
    """Plain statements without ON CONFLICT: the conflict rule of the statement that fires a trigger overrides it."""
    if not (page := config()["PAGE_TABLES"].get(table)):
        return f"UPDATE guestcache_change SET n = n + 1 WHERE tag = '{table}';"
    tag = f"coalesce('page:' || substr({page.replace('{row}', row)}, 1, 100), '{table}')"
    return (
        f"INSERT INTO guestcache_change (tag, n) SELECT {tag}, 0"
        f" WHERE NOT EXISTS (SELECT 1 FROM guestcache_change WHERE tag = {tag});"
        f" UPDATE guestcache_change SET n = n + 1 WHERE tag = {tag};"
    )


def _lite_expected(tables: dict[str, list[str]]) -> dict[str, str]:
    """The triggers that have to exist, by name; ``tables`` maps each table to its columns."""
    expected = {}
    for table, columns in tables.items():
        if not _is_watched(table):
            continue
        for event in _row_events(table):
            rows = {"INSERT": ("NEW",), "UPDATE": ("OLD", "NEW"), "DELETE": ("OLD",)}[event]
            when = ""
            if event == "UPDATE" and (ignored := _ignored_columns(table)):
                compared = (f'OLD."{column}" IS NOT NEW."{column}"' for column in columns if column not in ignored)
                when = f"WHEN {' OR '.join(compared)}"
            # Both rows of a plain table report the same.
            statements = " ".join(dict.fromkeys(_lite_advance(table, row) for row in rows))
            action = f'AFTER {event} ON "{table}" {when} BEGIN {statements} END'
            name = f"guestcache_{_digest(action)}"
            expected[name] = f"CREATE TRIGGER {name} {action}"
    return expected


def _lite_compare(cursor: Any) -> tuple[list[str], dict[str, str], set[str]]:
    """The tables, the triggers that are missing, and those that nobody needs any more."""
    tables = {}
    for (table,) in cursor.execute(_LITE_TABLES).fetchall():
        tables[table] = [row[1] for row in cursor.execute(f'PRAGMA table_info("{table}")').fetchall()]
    expected = _lite_expected(tables)
    present = {name for name, _ in cursor.execute(_LITE_TRIGGERS).fetchall()}
    return list(tables), {n: sql for n, sql in expected.items() if n not in present}, present - expected.keys()


def _lite_uninstall(cursor: Any) -> None:
    """Before migrations: SQLite refuses to rebuild a table that a trigger of another table mentions."""
    for name, _ in cursor.execute(_LITE_TRIGGERS).fetchall():
        cursor.execute(f"DROP TRIGGER {name}")


def _lite_install(cursor: Any) -> None:
    cursor.execute("CREATE TABLE IF NOT EXISTS guestcache_change (tag TEXT PRIMARY KEY, n INTEGER NOT NULL)")
    tables, missing, needless = _lite_compare(cursor)
    for name in needless:
        cursor.execute(f"DROP TRIGGER {name}")
    for table in tables:
        cursor.execute(f"INSERT OR IGNORE INTO guestcache_change VALUES ('{table}', 0)")
    for sql in missing.values():
        cursor.execute(sql)
    cursor.execute("INSERT OR IGNORE INTO guestcache_change VALUES ('migrate', 0)")
    cursor.execute("UPDATE guestcache_change SET n = n + 1 WHERE tag = 'migrate'")


class SqliteChanges:
    """Reads the counters; SQLite says cheaply whether anything was committed at all."""

    def __init__(self, alias: str) -> None:
        self.path = str(connections[alias].settings_dict["NAME"])
        self.connection: sqlite3.Connection | None = None
        self.file = self.schema = self.version = None
        self.counters: dict[str, int] = {}

    def read(self) -> set[str] | None:
        try:
            status = os.stat(self.path)
            file = (status.st_dev, status.st_ino)
            if self.file not in (None, file):
                # Django may still read from the old file as long as this process lives.
                raise Unavailable("somebody replaced the file of the database, restart the site")
            self.file = file
            if self.connection is not None and (reports := self._reports()) is not None:
                return reports
            self._connect()
            return None
        except (sqlite3.Error, OSError) as error:
            self.close()
            raise Unavailable(f"cannot read the database: {type(error).__name__}") from error
        except Unavailable:
            self.close()  # an open connection is one whose triggers were checked
            raise

    def _reports(self) -> set[str] | None:
        assert self.connection is not None
        ((version,),) = self.connection.execute("PRAGMA data_version").fetchall()
        if version == self.version:
            return set()
        ((schema,),) = self.connection.execute("PRAGMA schema_version").fetchall()
        if schema != self.schema:
            return None  # a migration may have taken triggers away
        before, self.counters = self.counters, dict(self.connection.execute("SELECT tag, n FROM guestcache_change"))
        self.version = version
        return {tag for tag in before.keys() | self.counters.keys() if before.get(tag) != self.counters.get(tag)}

    def _connect(self) -> None:
        self.close()
        # The store calls from one thread at a time. While somebody blocks the file nobody may wait for us.
        uri = f"{Path(self.path).absolute().as_uri()}?mode=rw"
        self.connection = sqlite3.connect(uri, uri=True, timeout=0.1, check_same_thread=False, isolation_level=None)
        ((self.schema,),) = self.connection.execute("PRAGMA schema_version").fetchall()
        _, missing, _ = _lite_compare(self.connection.cursor())
        if missing:
            raise Unavailable(f"{len(missing)} triggers are missing, run migrate")
        self.version = None
        self._reports()

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None


# BOTH
# ----------------------------------------------------------------------------
_VENDORS = {"postgresql": (PostgresChanges, _pg_install), "sqlite": (SqliteChanges, _lite_install)}


def _some(names: Iterable[str]) -> str:
    unique = sorted(set(names))
    return ", ".join(unique[:3]) + (f" and {len(unique) - 3} more" if len(unique) > 3 else "")


def changes_of(alias: str) -> PostgresChanges | SqliteChanges:
    vendor = connections[alias].vendor
    if vendor not in _VENDORS or (vendor == "postgresql" and find_spec("psycopg") is None):
        raise Unavailable(f"no support for {vendor} without triggers and psycopg 3")
    reader, _ = _VENDORS[vendor]
    return reader(alias)


def prepare_migration(alias: str) -> None:
    if connections[alias].vendor == "sqlite":
        with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
            _lite_uninstall(cursor)


def install(alias: str) -> None:
    """Create the triggers that are missing; repeatable. Runs after every migrate."""
    if connections[alias].vendor not in _VENDORS:
        return
    _, install_triggers = _VENDORS[connections[alias].vendor]
    try:
        with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
            install_triggers(cursor)
    except DatabaseError:
        # The site works without them, and the cache stays off as long as one is missing.
        logger.exception("guestcache: no triggers, pages are not cached")
