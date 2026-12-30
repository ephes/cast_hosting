"""The package with a whole podcast site, as docs/site-package.md describes it: what is in it and how it is written."""

import fcntl
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from django.apps import apps
from django.conf import settings
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib.sites.models import Site as DjangoSite
from django.core.files.storage import default_storage
from django.db import connection, migrations, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models import AutoField, Field, FileField, ForeignKey, JSONField, JSONNull, Max, Model
from django.utils.duration import duration_string
from wagtail.fields import StreamField

FORMAT = "podcast-site"
FORMAT_VERSION = 1
MANIFEST = "manifest.json"

# Every installed model is in one of the next three lists; tests/test_site_package.py finds one that is new.
PACKED = tuple(
    f"{app}.{model}"
    for app, models in {
        "admin": "logentry",
        "auth": "group group_permissions user user_groups user_user_permissions",
        "cast": "audio blog chaptermark contributor contributorlink contributorvoicereference episode "
        "episodecontributor homepage itunesartwork newsletterdelivery newsletterissue "
        "newslettersettings newslettersubscriber podcast post post_audios post_categories "
        "post_gallery_images post_images post_videos postcategory posttag season spamfilter "
        "templatebasedirectory transcript transcriptglossaryterm transcriptspeakermapping video voxhelmsettings",
        "cast_comments": "commentauthormeta",
        "django_comments": "comment commentflag",
        "hosting": "footerpage siteaccess",
        "taggit": "tag taggeditem",
        "threadedcomments": "threadedcomment",
        "wagtailcore": "collection collectionviewrestriction collectionviewrestriction_groups comment commentreply "
        "groupapprovaltask groupapprovaltask_groups groupcollectionpermission grouppagepermission "
        "groupsitepermission locale modellogentry page pagelogentry pagesubscription pageviewrestriction "
        "pageviewrestriction_groups revision site task taskstate workflow workflowcontenttype workflowpage "
        "workflowstate workflowtask",
        "wagtaildocs": "document",
        "wagtailforms": "formsubmission",
        "wagtailimages": "image",
        "wagtailredirects": "redirect",
        "wagtailusers": "userprofile",
    }.items()
    for model in models.split()
)
LEFT_OUT = {
    "sessions.session",
    "wagtailadmin.admin",  # only gives a name to a permission
    "wagtailadmin.editingsession",
    "wagtailadmin.formstate",
    "wagtailcore.apitoken",
    "wagtailcore.uploadedfile",
    # transcripts that are being generated, and how many there were today
    "cast.transcriptgeneration",
    # converted videos: the uploaded files are in the package, and the sites convert none
    "cast.videorendition",
    # what the page for posting photos has already got, for a week
    "cast.uploadreceipt",
    # open orders at a service that converts images and videos, which the sites do not use
    "cast.conversionjob",
    "django_tasks_database.dbtaskresult",
    "hosting.transcriptjob",
    # who may see a private site: the people get a new link
    "hosting.guest",
    "hosting.device",
    "hosting.guestlink",
    # Unused since django-cast's migration 0106, which copied them to cast.post_gallery_images
    "cast.gallery",
    "cast.gallery_images",
    "cast.post_galleries",
    # made again when somebody needs them, or by the import
    "wagtailembeds.embed",
    "wagtailimages.rendition",
    "wagtailcore.referenceindex",
    "wagtailsearch.indexentry",
    "wagtailsearch.sqliteftsindexentry",
}
OF_THE_SERVER = {"contenttypes.contenttype", "auth.permission", "sites.site"}

SECRET_FIELDS = {
    ("auth.user", "password"),
    ("hosting.siteaccess", "knock_key"),
    ("cast.voxhelmsettings", "api_token"),
    ("wagtailcore.pageviewrestriction", "password"),
    ("wagtailcore.collectionviewrestriction", "password"),
}

# Migrations with nothing else cannot change what a row of an older package means.
RULES_ONLY = (
    migrations.AlterField,
    migrations.AlterModelOptions,
    migrations.AlterModelManagers,
    migrations.AlterUniqueTogether,
    migrations.AlterIndexTogether,
    migrations.AddIndex,
    migrations.RemoveIndex,
    migrations.RenameIndex,
    migrations.AddConstraint,
    migrations.RemoveConstraint,
)

# Sentences for the customer. The errors say what to do next, because nobody can look into the site for them.
TEXTS = {
    # errors of both commands
    "busy": (
        "Another export or import of this site is still running. Please try again later.",
        "Für diese Seite läuft noch ein anderer Export oder Import. Bitte versuche es später noch einmal.",
    ),
    "no_space": (
        "There is not enough free space on the server.",
        "Auf dem Server ist nicht genug Platz frei.",
    ),
    "not_migrated": (
        "The site is being updated. Please try again later.",
        "Die Seite wird gerade aktualisiert. Bitte versuche es später noch einmal.",
    ),
    "failed": (
        "An unexpected error stopped it. Please try again; if it happens again, write to us.",
        "Ein unerwarteter Fehler hat den Vorgang beendet. Bitte versuche es noch einmal; passiert es wieder, "
        "schreib uns.",
    ),
    # errors of the export
    "target": (
        "The package cannot be written to this place, or a file with this name is already there.",
        "An dieser Stelle lässt sich das Paket nicht speichern, oder es gibt dort schon eine Datei mit diesem Namen.",
    ),
    "changed": (
        "A file was deleted during the export. Please start the export again.",
        "Während des Exports wurde eine Datei gelöscht. Bitte starte den Export noch einmal.",
    ),
    # errors of the import
    "not_set_up": (
        "The new site is not set up yet. Please try again later.",
        "Die neue Seite ist noch nicht fertig eingerichtet. Bitte versuche es später noch einmal.",
    ),
    "not_new": (
        "This site already has content or settings of its own. A package can only go into a new, empty site.",
        "Diese Seite hat schon eigene Inhalte oder Einstellungen. Ein Paket passt nur in eine neue, leere Seite.",
    ),
    "no_package": (
        "This file is no package of a podcast site, or it is incomplete. Please upload it again.",
        "Diese Datei ist kein Paket einer Podcast-Seite, oder sie ist unvollständig. Bitte lade sie noch einmal hoch.",
    ),
    "damaged": (
        "The package is damaged. Please upload it again or make a new export.",
        "Das Paket ist beschädigt. Bitte lade es noch einmal hoch oder mache einen neuen Export.",
    ),
    "invalid": (
        "The content of the package does not fit together. Please make a new export.",
        "Der Inhalt des Pakets passt nicht zusammen. Bitte mache einen neuen Export.",
    ),
    "newer": (
        "The package comes from a newer version than this site has. The site has to be updated first.",
        "Das Paket stammt aus einer neueren Version als diese Seite. Zuerst muss die Seite aktualisiert werden.",
    ),
    "older": (
        "The package comes from an older version that cannot be taken over directly. Please update the old site and "
        "make a new export, or write to us.",
        "Das Paket stammt aus einer älteren Version, die sich nicht direkt übernehmen lässt. Bitte aktualisiere die "
        "alte Seite und mache einen neuen Export, oder schreib uns.",
    ),
    "theme": (
        "The package uses the theme “{theme}”, which this site does not have. Please choose another one on the old "
        "site and make a new export, or write to us.",
        "Das Paket nutzt das Theme „{theme}“, das es auf dieser Seite nicht gibt. Bitte wähle auf der alten Seite ein "
        "anderes und mache einen neuen Export, oder schreib uns.",
    ),
    "private": (
        "The package is from a private site. This one keeps its pictures where everybody can load them.",
        "Das Paket stammt von einer privaten Seite. Diese hier legt ihre Bilder dort ab, wo sie jeder laden kann.",
    ),
    # results
    "exported": ("The package is ready.", "Das Paket ist fertig."),
    "imported": ("The site is here.", "Die Seite ist da."),
    "checked": ("The package fits this site.", "Das Paket passt zu dieser Seite."),
    # what somebody should know about the result
    "missing_files": (
        "Missing files: {count}. The old site had lost them already.",
        "Fehlende Dateien: {count}. Sie waren schon auf der alten Seite verloren.",
    ),
    "other_apps": (
        "Not in the package is what these extensions of the site store: {apps}.",
        "Nicht im Paket ist, was diese Erweiterungen der Seite speichern: {apps}.",
    ),
    "pictures": (
        "Smaller versions of some pictures could not be made, so pages with them load slowly. Publishing such a page "
        "again makes them; if that does not help, write to us.",
        "Von einigen Bildern ließen sich keine verkleinerten Fassungen erzeugen, deshalb laden Seiten mit ihnen "
        "langsam. Veröffentliche so eine Seite noch einmal, dann entstehen sie; hilft das nicht, schreib uns.",
    ),
    "language": (
        "The language of the old site was {old}, here it is {new}.",
        "Die Sprache der alten Seite war {old}, hier ist sie {new}.",
    ),
    "accounts": (
        "Other accounts that need a new password: {count}.",
        "Weitere Konten, die ein neues Passwort brauchen: {count}.",
    ),
    "closed": (
        "Pages or collections with a password: {count}. They stay closed until you set a new one.",
        "Seiten oder Sammlungen mit Passwort: {count}. Sie bleiben geschlossen, bis du ein neues setzt.",
    ),
    "guests": (
        "The site is private. The people whom you let in on the old site need your new link.",
        "Die Seite ist privat. Wen du auf der alten Seite hereingelassen hast, der braucht deinen neuen Link.",
    ),
    "newsletter": (
        "The newsletter is switched off. Switch it on when the old site no longer sends.",
        "Der Newsletter ist ausgeschaltet. Schalte ihn ein, wenn die alte Seite nicht mehr sendet.",
    ),
    "planned": (
        "Pages with a planned date: {count}. As long as the old site runs, it publishes them too.",
        "Seiten mit geplantem Termin: {count}. Solange die alte Seite läuft, veröffentlicht sie diese auch.",
    ),
}

# Name of the step, current, total
Progress = Callable[[str, int, int], None]


class PackageError(Exception):
    """Stops an export or import. The code is a key of TEXTS with these values, the detail is for the log."""

    def __init__(self, code: str, detail: str = "", **values: object) -> None:
        super().__init__(f"{TEXTS[code][0].format(**values)} [{code}{': ' * bool(detail)}{detail}]")
        self.code = code
        self.values = values


def in_both_languages(code: str, **values: object) -> dict[str, str]:
    return {language: text.format(**values) for language, text in zip(("en", "de"), TEXTS[code], strict=True)}


def packed_models() -> list[type[Model]]:
    return [apps.get_model(label) for label in PACKED]


def other_apps() -> list[str]:
    """The names of apps that only this project has and whose rows stay behind."""
    known, tables = {*PACKED, *LEFT_OUT, *OF_THE_SERVER}, set(connection.introspection.table_names())
    found = {
        str(model._meta.app_config.verbose_name)
        for model in apps.get_models(include_auto_created=True)
        if not model._meta.proxy
        and model._meta.label_lower not in known
        and model._meta.db_table in tables
        and model._base_manager.exists()
    }
    return sorted(found)


def packed_fields(model: type[Model]) -> list[Field]:
    """The columns of this model's own table without the secret ones."""
    return [f for f in model._meta.local_concrete_fields if (model._meta.label_lower, f.name) not in SECRET_FIELDS]


def has_any_json(field: Field) -> bool:
    return isinstance(field, JSONField | StreamField)


def path_of(field: FileField, name: str) -> str:
    return f"{'media' if field.storage is default_storage else 'private'}/{name}"


def check_path(path: Any) -> None:
    """Refuse everything that could lead out of the directory for the package."""
    parts = path.split("/") if isinstance(path, str) else []
    if (
        len(parts) < 2
        or parts[0] not in {"content", "media", "private"}
        or any(part in {"", ".", ".."} for part in parts)
        or not path.isprintable()
        or "\\" in path
    ):
        raise PackageError("damaged", f"not allowed as a path: {path!a}")


# VALUES
# ----------------------------------------------------------------------------
class Names:
    """Content types and permissions have other numbers in every database, so a package has their names."""

    def __init__(self, *, create: bool = False) -> None:
        self.create = create
        self.numbers: dict[tuple[type[Model], str], int] = {}
        self.types = {pk: f"{app}.{model}" for pk, app, model in ContentType.objects.values_list()}
        permissions = Permission.objects.values_list("pk", "content_type_id", "codename")
        self.permissions = {pk: f"{self.types[type_pk]}.{codename}" for pk, type_pk, codename in permissions}

    def name(self, model: type[Model], number: int) -> str:
        return (self.types if model is ContentType else self.permissions)[number]

    def number(self, model: type[Model], name: Any) -> int:
        """0 for a name that this database does not know, unless it may be added."""
        if not isinstance(name, str) or name.count(".") < (1 if model is ContentType else 2):
            raise ValueError(f"no name of a {model.__name__}")
        if (model, name) not in self.numbers:
            self.numbers[model, name] = self._find(model, name)
        return self.numbers[model, name]

    def _find(self, model: type[Model], name: str) -> int:
        if model is ContentType:
            app, model_name = name.split(".", 1)
            wanted: dict[str, Any] = {"app_label": app, "model": model_name}
        else:
            app, model_name, codename = name.split(".", 2)
            wanted = {"content_type_id": self.number(ContentType, f"{app}.{model_name}"), "codename": codename}
        row = model._base_manager.filter(**wanted).first()
        if row is None and self.create:  # what is left of an app from earlier
            row = model._base_manager.create(**wanted, **({} if model is ContentType else {"name": codename}))
        return row.pk if row else 0


def to_json(field: Field, value: Any, names: Names) -> Any:
    if value is None or has_any_json(field):
        return value
    if isinstance(field, ForeignKey):
        related = field.remote_field.model
        if related in (ContentType, Permission):
            return names.name(related, value)
        return to_json(field.target_field, value, names)
    match value:
        case datetime():
            return value.astimezone(UTC).isoformat(timespec="microseconds")
        case date() | time():
            return value.isoformat()
        case timedelta():
            return duration_string(value)
        case Decimal() | UUID():
            return str(value)
        case str() | int() | float():
            return value
    raise TypeError(f"{field} has a {type(value).__name__}, which the package has no form for")


def from_json(field: Field, value: Any, names: Names) -> Any:
    """The value for the database. Raises ValueError, TypeError or ValidationError."""
    if value is None:
        if field.null:
            return None
        if has_any_json(field):
            return JSONNull()
        raise ValueError(f"{field.name} is empty")
    if has_any_json(field):
        return value
    if isinstance(value, dict | list):
        raise TypeError(f"{field.name} has a wrong value")
    if isinstance(field, ForeignKey):
        related = field.remote_field.model
        if related in (ContentType, Permission):
            return names.number(related, value)
        if related is DjangoSite:
            return settings.SITE_ID  # there is no other one
        return from_json(field.target_field, value, names)
    if isinstance(field, FileField) and not isinstance(value, str):
        raise TypeError(f"{field.name} is no name of a file")
    return field.to_python(value)


# NUMBERS OF NEW ROWS
# ----------------------------------------------------------------------------
# The database gives no number twice, also when the newest row was deleted. The new site has to go on like this:
# comments and history of a deleted page are still there, and a new page would get them with the number.
def highest_key(model: type[Model]) -> int:
    return model._base_manager.aggregate(highest=Max("pk"))["highest"] or 0


def numbered_models() -> list[type[Model]]:
    return [model for model in packed_models() if isinstance(model._meta.pk, AutoField)]


def last_keys() -> dict[str, int]:
    """The last number of each model whose newest rows are gone."""
    found = {}
    with connection.cursor() as cursor:
        for model in numbered_models():
            table = model._meta.db_table
            if connection.vendor == "sqlite":
                cursor.execute("SELECT seq FROM sqlite_sequence WHERE name = %s", [table])
            else:
                cursor.execute("SELECT pg_get_serial_sequence(%s, %s)", [table, model._meta.pk.column])
                cursor.execute(f"SELECT last_value FROM {cursor.fetchone()[0]} WHERE is_called")
            if (row := cursor.fetchone()) and row[0] > highest_key(model):
                found[model._meta.label_lower] = row[0]
    return found


def go_on_after(last: dict[str, int]) -> None:
    with connection.cursor() as cursor:
        for model in numbered_models():
            table, key = model._meta.db_table, max(highest_key(model), last.get(model._meta.label_lower, 0))
            if connection.vendor == "sqlite":
                cursor.execute("DELETE FROM sqlite_sequence WHERE name = %s", [table])
                cursor.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (%s, %s)", [table, key])
            else:
                place = [table, model._meta.pk.column, max(key, 1), key > 0]
                cursor.execute("SELECT setval(pg_get_serial_sequence(%s, %s), %s, %s)", place)


# SCHEMA
# ----------------------------------------------------------------------------
def schema() -> dict[tuple[str, str], migrations.Migration]:
    """The migrations of all apps with something in the package. The database has to have them all."""
    executor = MigrationExecutor(connection)
    if executor.migration_plan(executor.loader.graph.leaf_nodes()):
        raise PackageError("not_migrated", "run migrate first")
    packed_apps = {label.split(".")[0] for label in PACKED}
    return {key: migration for key, migration in executor.loader.disk_migrations.items() if key[0] in packed_apps}


class Additions:
    """What this site has more than an older package. Refuses a package that does not fit."""

    def __init__(self, theirs: set[tuple[str, str]]) -> None:
        ours = schema()
        replaced = {old for migration in ours.values() for old in migration.replaces}
        if unknown := theirs - set(ours) - replaced:
            raise PackageError("newer", ", ".join(sorted(map(".".join, unknown))))
        self.models: set[str] = set()
        self.fields: dict[tuple[str, str], Field] = {}
        for (app, name), migration in ours.items():
            if (app, name) in theirs or (migration.replaces and set(migration.replaces) <= theirs):
                continue
            for operation in migration.operations:
                if isinstance(operation, migrations.CreateModel):
                    self.models.add(f"{app}.{operation.name_lower}")
                elif isinstance(operation, migrations.AddField):
                    # The default of the migration: a new row may have none.
                    self.fields[f"{app}.{operation.model_name_lower}", operation.name] = operation.field
                elif not isinstance(operation, RULES_ONLY):
                    raise PackageError("older", f"{app}.{name} changes data")

    def has_model(self, model: type[Model]) -> bool:
        """Also a table that only links two models."""
        owner = model._meta.auto_created
        if not owner:
            return model._meta.label_lower in self.models
        label = owner._meta.label_lower
        links = [f.name for f in owner._meta.local_many_to_many if f.remote_field.through is model]
        return label in self.models or any((label, name) in self.fields for name in links)


# BESIDE A RUNNING SITE
# ----------------------------------------------------------------------------
def work_directory(name: str) -> Path:
    """For unfinished files, on the same disk as the media. Backups of the site leave ``tmp`` out."""
    place = Path(settings.DATA_DIR, "tmp")
    place.mkdir(mode=0o700, exist_ok=True)
    return place / name


@contextmanager
def one_at_a_time(lock_name: str) -> Iterator[None]:
    with Path(settings.DATA_DIR, lock_name).open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PackageError("busy") from None
        yield


@contextmanager
def snapshot() -> Iterator[None]:
    """A transaction that sees one moment of the database and keeps nobody from writing."""
    if connection.vendor == "sqlite":
        connection.ensure_connection()
        # The site begins with IMMEDIATE, which takes the only write lock.
        mode, connection.transaction_mode = connection.transaction_mode, "DEFERRED"
        try:
            with transaction.atomic(durable=True):
                yield
        finally:
            connection.transaction_mode = mode
        return
    with transaction.atomic(durable=True):
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        yield
