"""Put a package with a whole podcast site into a new site, see docs/site-package.md.

1. Unpack its files next to the data of the site and check all of it. Nothing of the site has changed until here.
2. Move the files to their places. No row knows them yet, and a list on the disk says which ones they are.
3. Replace all rows in one transaction. When it ends, the site is there.
4. Make the smaller pictures for its pages. The site is valid without them.

Whatever stops this before the end of the transaction, the site is as new as before. After a kill the next start
removes the files that are left over.

``check_package`` does the checks of the first step alone and writes nothing.
"""

import hashlib
import json
import logging
import math
import os
import re
import shutil
import struct
import zipfile
import zlib
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from itertools import batched
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from cast.models import (
    Blog,
    NewsletterSettings,
    Podcast,
    Post,
    TemplateBaseDirectory,
    VoxhelmSettings,
    get_template_base_dir_choices,
)
from cast.models.image_renditions import (
    create_missing_renditions_for_images,
    get_obsolete_and_missing_rendition_strings,
)
from cast.private_storage import get_private_media_storage
from django.apps import apps
from django.conf import settings
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import AbstractUser
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.exceptions import MultipleObjectsReturned, ObjectDoesNotExist, ValidationError
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.db import DataError, IntegrityError, connection, transaction
from django.db.models import Field, FileField, ForeignKey, Model
from django.db.models.sql import InsertQuery
from django.utils.crypto import get_random_string
from wagtail.images import get_image_model
from wagtail.models import (
    APIToken,
    Collection,
    CollectionViewRestriction,
    ModelLogEntry,
    Page,
    PageViewRestriction,
    Revision,
    Site,
)

from .feed_import import MIN_FREE_BYTES, DownloadedFile, SteadyWriter
from .management.commands.setup_instance import follow_environment
from .models import Device, FooterPage, Guest, SiteAccess, new_key
from .package_format import (
    FORMAT,
    FORMAT_VERSION,
    LEFT_OUT,
    MANIFEST,
    PACKED,
    SECRET_FIELDS,
    Additions,
    Names,
    PackageError,
    Progress,
    check_path,
    from_json,
    go_on_after,
    in_both_languages,
    one_at_a_time,
    packed_fields,
    packed_models,
    path_of,
    work_directory,
)

logger = logging.getLogger(__name__)

BLOCK = 1024**2
MAX_MANIFEST_BYTES = 64 * 1024**2
MAX_LINE_BYTES = 64 * 1024**2

# What migrate, setup_instance and a first look into the CMS leave, see _changed_settings() for what somebody may have
# set there. Everything else in PACKED has to be empty.
IN_A_NEW_SITE = {
    *("admin.logentry", "auth.group", "auth.group_permissions", "auth.user"),
    *("cast.blog", "cast.homepage", "cast.podcast", "cast.spamfilter", "cast.templatebasedirectory"),
    *("cast.newslettersettings", "cast.voxhelmsettings"),
    *("wagtailcore.collection", "wagtailcore.groupcollectionpermission", "wagtailcore.grouppagepermission"),
    *("wagtailcore.locale", "wagtailcore.modellogentry", "wagtailcore.page", "wagtailcore.pagelogentry"),
    *("wagtailcore.pagesubscription", "wagtailcore.revision", "wagtailcore.site", "wagtailusers.userprofile"),
    *("wagtailcore.workflow", "wagtailcore.workflowpage", "wagtailcore.workflowtask", "wagtailcore.task"),
    *("wagtailcore.groupapprovaltask", "wagtailcore.groupapprovaltask_groups", "hosting.footerpage"),
    "hosting.siteaccess",
}

# Words of visitors, proofs and history stay as they are, also when they name the old address.
KEEP_OLD_ADDRESS = {
    *("admin.logentry", "auth.user", "django_comments.comment", "threadedcomments.threadedcomment"),
    *("cast.newslettersubscriber", "cast.spamfilter", "wagtailcore.modellogentry", "wagtailcore.pagelogentry"),
    *("wagtailforms.formsubmission",),
}

# A blog can have another theme than the site.
THEMES = {TemplateBaseDirectory: ["name"], Blog: ["template_base_dir"]}


def import_site(package: Path, progress: Progress, *, full_speed: bool = False) -> list[dict[str, str]]:
    """Import the package and return what the customer should know about it."""
    with one_at_a_time("import.lock"):  # the one of import_feed
        work = work_directory("import-site")
        _clean_up(work)
        _check_new_site()
        with _open_package(package) as archive:
            content = _first_look(archive, full_speed)
            work.mkdir(mode=0o700)
            try:
                _read_files(content, progress, work, full_speed)
                content.check()
                with _closed_door(content.private, work):
                    _store_files(content, work, progress)
                    try:
                        with transaction.atomic():
                            _check_new_site()  # an import takes its time
                            notes = _replace_rows(content, progress)
                    except (IntegrityError, DataError, ObjectDoesNotExist, MultipleObjectsReturned) as error:
                        raise PackageError("invalid", str(error)) from error
            finally:
                _clean_up(work)
        cache.clear()
        # The site is there, whatever happens from here on.
        try:
            complete = _make_smaller_pictures(content.manifest["missing"])
        except Exception:
            logger.exception("The smaller pictures could not be made; run sync_renditions.")
            complete = False
        return notes if complete else [*notes, in_both_languages("pictures")]


@contextmanager
def _closed_door(private: bool, work: Path) -> Iterator[None]:
    """Close the site before the first file of a private one is there: nobody knows yet whose picture it is.

    Only an error opens it again. After a kill it stays closed until the editors open it.
    """
    before = SiteAccess.current()
    if not private or before.private:
        yield
        return
    SiteAccess.switch(private=True)
    try:
        yield
    except BaseException:
        _clean_up(work)
        SiteAccess.objects.filter(pk=1).delete() if before._state.adding else before.save()
        raise


def check_package(package: Path, progress: Progress, *, full_speed: bool = False) -> list[dict[str, str]]:
    """Say whether the import can work, without writing anything."""
    _check_new_site()
    # The import itself removes what a killed one left.
    work = Path(settings.DATA_DIR, "tmp/import-site")
    left_over = _left_over(work)
    with _open_package(package) as archive:
        content = _first_look(archive, full_speed, _size_on_disk(work, left_over))
        _check_storage(content.files - left_over)
        _read_files(content, progress)
        content.check()
    return _notes_of_package(content)


def _first_look(archive: zipfile.ZipFile, full_speed: bool, soon_free: int = 0) -> Content:
    """What can be said before all of the package is read."""
    content = Content(archive, _read_manifest(archive))  # refuses other versions
    _check_theme(content.manifest["theme"])
    total = sum(file["size"] for file in content.manifest["files"].values())
    if shutil.disk_usage(settings.DATA_DIR).free + soon_free < total + (0 if full_speed else MIN_FREE_BYTES):
        raise PackageError("no_space", f"{total} bytes")
    return content


def _check_theme(theme: str | None) -> None:
    if theme and theme not in dict(get_template_base_dir_choices()):
        raise PackageError("theme", theme=theme[:50])


def _check_new_site() -> None:
    if not Blog.objects.exists():  # a podcast is one too
        raise PackageError("not_set_up", "run setup_instance first")
    used = [
        model._meta.label_lower
        for model in packed_models()
        if model._meta.label_lower not in IN_A_NEW_SITE and model._base_manager.exists()
    ]
    # The start page, the podcast and Wagtail's root, and one version of each of the two. Sites from before there were
    # pages for the footer have none; all others have two drafts without a text, also with one version.
    empty = FooterPage.objects.not_live().filter(body="").select_related("latest_revision")
    drafts = min(sum(not page.get_latest_revision_as_object().body for page in empty), 2)
    pages, versions = Page.objects.count() - drafts, Revision.objects.count() - drafts
    if pages > 3 or versions > 2 or get_user_model().objects.count() > 1:
        used.append("more pages, versions or accounts")
    if not Podcast.objects.exists():
        used.append("a blog instead of the podcast")
    used += sorted(_changed_settings())
    # Not in the package, so nothing would replace it: the import would only take it away.
    if APIToken.objects.filter(revoked_at=None).exists():
        used.append("an access for programs")
    used += _people_let_in()
    if used:
        raise PackageError("not_new", ", ".join(used))


def _changed_settings() -> set[str]:
    """What the import would replace although somebody has set it. A mere look makes rows with nothing but defaults."""
    changed = {
        model._meta.label_lower
        for model in (NewsletterSettings, VoxhelmSettings)
        for row in model.objects.all()
        for field in model._meta.local_concrete_fields
        if not (field.primary_key or field.is_relation) and getattr(row, field.attname) != field.get_default()
    }
    # The theme has no default, it comes from the setup. But the CMS and Django's admin note what somebody saves there.
    for log in (ModelLogEntry, LogEntry):
        saved = log.objects.values_list("content_type__app_label", "content_type__model").distinct()
        changed |= {f"{app}.{model}" for app, model in saved} & (IN_A_NEW_SITE - {"auth.user"})  # the account stays
    if Collection.objects.count() > 1:
        changed.add("wagtailcore.collection")
    return changed


def _people_let_in() -> list[str]:
    """They are in no package, so the import would remove them. Devices and links belong to a guest, except for those
    who are knocking. The switch of a private site alone is no reason, the site stays private."""
    found = {"hosting.guest": Guest.objects, "hosting.device": Device.objects.waiting()}
    return [label for label, rows in found.items() if rows.exists()]


# FILES
# ----------------------------------------------------------------------------
def _clean_up(work: Path) -> None:
    """Remove what an import left, with the files that it moved if no row of the site names them."""
    for path in _left_over(work):
        _storage(path).delete(path.partition("/")[2])
    if work.exists():
        shutil.rmtree(work)


def _left_over(work: Path) -> set[str]:
    stored = work / "stored.json"
    return set(json.loads(stored.read_text(encoding="utf-8"))) - _named_files() if stored.exists() else set()


def _size_on_disk(work: Path, stored: set[str]) -> int:
    places = [path for path in work.rglob("*") if path.is_file()]
    for path in stored:
        with suppress(NotImplementedError):  # a bucket
            places.append(Path(_storage(path).path(path.partition("/")[2])))
    return sum(place.stat().st_size for place in places if place.exists())


def _named_files() -> set[str]:
    return {
        path_of(field, name)
        for model in packed_models()
        for field in packed_fields(model)
        if isinstance(field, FileField)
        for name in model._base_manager.values_list(field.name, flat=True)
        if name
    }


def _storage(path: str) -> Any:
    return default_storage if path.startswith("media/") else get_private_media_storage()


@contextmanager
def _open_package(package: Path) -> Iterator[zipfile.ZipFile]:
    if not zipfile.is_zipfile(package):
        raise PackageError("no_package", str(package))
    with _damage():
        archive = zipfile.ZipFile(package)
    with archive:
        yield archive


@contextmanager
def _damage() -> Iterator[None]:
    try:
        yield
    except FileExistsError as error:
        raise PackageError("damaged", "two names for the same file") from error
    except (zipfile.BadZipFile, zlib.error, struct.error, EOFError, RuntimeError, ValueError) as error:
        raise PackageError("damaged", str(error)) from error


@_damage()
def _read_files(content: Content, progress: Progress, work: Path | None = None, full_speed: bool = False) -> None:
    """Compare every file with the manifest, and put the media into the work directory if there is one."""
    files = content.manifest["files"]
    done, total = 0, sum(file["size"] for file in files.values())
    for path, file in files.items():
        digest, size = hashlib.sha256(), 0
        goal = work / path if work and path in content.files else None
        with content.archive.open(path) as source, _writer(goal, full_speed) as write:
            while block := source.read(BLOCK):
                size += len(block)
                if size > file["size"]:
                    break
                digest.update(block)
                write(block)
                progress("check", done + size, total)
        if size != file["size"] or digest.hexdigest() != file["sha256"]:
            raise PackageError("damaged", f"wrong content: {path}")
        done += size


@contextmanager
def _writer(goal: Path | None, full_speed: bool) -> Iterator[Callable[[bytes], int]]:
    if goal is None:
        yield len  # nowhere
        return
    goal.parent.mkdir(parents=True, exist_ok=True)
    with goal.open("xb") as output:
        writer = SteadyWriter(output, math.inf if full_speed else None)
        yield writer.write
        writer.settle()


@_damage()
def _read_manifest(archive: zipfile.ZipFile) -> dict[str, Any]:
    """Only what the import needs, with ``files`` by their path. The entries are those that it names."""
    entries = {entry.filename: entry.file_size for entry in archive.infolist()}
    if MANIFEST not in entries or entries[MANIFEST] > MAX_MANIFEST_BYTES:
        raise PackageError("no_package", "no manifest")
    try:
        manifest = json.loads(archive.read(MANIFEST))
        if manifest["format"] != FORMAT:
            raise PackageError("no_package", "another format")
        if manifest["format_version"] != FORMAT_VERSION:
            raise PackageError("newer", f"format_version {manifest['format_version']}")
        files = {}
        for file in manifest["files"]:
            check_path(file["path"])
            files[file["path"]] = {"size": int(file["size"]), "sha256": str(file["sha256"])}
        found = {
            "files": files,
            "missing": {str(path) for path in manifest["missing"]},
            "migrations": {(app, name) for app, names in manifest["migrations"].items() for name in names},
            "last_keys": {label: int(key) for label, key in manifest["last_keys"].items()},
            "url": str(manifest["site"]["url"]),
            "language": str(manifest["site"]["language"]),
            "theme": str(manifest["site"]["theme"]),
        }
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
        raise PackageError("damaged", f"manifest: {error!r}") from error
    if len(entries) != len(archive.infolist()) or entries.keys() != files.keys() | {MANIFEST}:
        raise PackageError("damaged", "other files than in the manifest")
    if wrong := [path for path, file in files.items() if entries[path] != file["size"]]:
        raise PackageError("damaged", f"wrong size: {wrong[0]}")
    return found


def _check_storage(paths: set[str]) -> None:
    """Perhaps only the database is new. These files would be lost if the import fails."""
    if there := [path for path in sorted(paths) if _storage(path).exists(path.partition("/")[2])]:
        raise PackageError("not_new", f"already in the storage: {', '.join(there[:5])}")


def _store_files(content: Content, work: Path, progress: Progress) -> None:
    paths = sorted(content.files)
    _check_storage(content.files)
    # First the list, then the files: whatever stops this, the next start knows what to remove.
    with (work / "list").open("w", encoding="utf-8") as output:
        json.dump(paths, output)
        output.flush()
        os.fsync(output.fileno())
    os.replace(work / "list", work / "stored.json")
    for number, path in enumerate(paths, start=1):
        storage, name = _storage(path), path.partition("/")[2]
        with (work / path).open("rb") as file:
            stored = storage.save(name, DownloadedFile(file))
        if stored != name:
            storage.delete(stored)
            raise PackageError("failed", f"the storage calls {name} {stored}")
        progress("files", number, len(paths))


# ROWS
# ----------------------------------------------------------------------------
class Content:
    """The rows of a package."""

    def __init__(self, archive: zipfile.ZipFile, manifest: dict[str, Any]) -> None:
        self.archive = archive
        self.manifest = manifest
        self.files = {path for path in manifest["files"] if not path.startswith("content/")}
        self.additions = Additions(manifest["migrations"])
        self.sizes: dict[str, int] = {}
        self.private = False

    def check(self) -> None:
        """Read everything once, so that nothing surprises later."""
        known = {f"content/{label}.jsonl" for label in PACKED}
        if unknown := self.manifest["files"].keys() - self.files - known:
            raise PackageError("invalid", f"unknown: {', '.join(sorted(unknown))}")
        names = Names()
        keys: dict[str, set[Any]] = {}
        links: dict[tuple[str, str, str], set[Any]] = defaultdict(set)
        used: set[str] = set()
        default_sites = 0
        for model in packed_models():
            label = model._meta.label_lower
            keys[label] = set()
            for row in self.rows(model, names):
                if row[model._meta.pk.name] in keys[label]:
                    raise PackageError("invalid", f"{label}: twice the same key")
                keys[label].add(row[model._meta.pk.name])
                default_sites += model is Site and row["is_default_site"]
                self.private |= model is SiteAccess and row["private"]
                for name in THEMES.get(model, ()):
                    _check_theme(row[name])
                for field in packed_fields(model):
                    value = row[field.name]
                    if isinstance(field, FileField) and value:
                        check_path(path_of(field, value))
                        used.add(path_of(field, value))
                    elif isinstance(field, ForeignKey) and field.db_constraint and value is not None:
                        links[label, field.name, field.remote_field.model._meta.label_lower].add(value)
            self.sizes[label] = len(keys[label])
        if default_sites != 1:
            raise PackageError("invalid", f"{default_sites} default sites")
        for (label, name, target), values in links.items():
            if target in keys and not values <= keys[target]:
                raise PackageError("invalid", f"{label}.{name} leads to nothing")
        if not used <= self.files | self.manifest["missing"] or not self.files <= used:
            raise PackageError("invalid", "files and rows do not fit")
        if self.private and not SiteAccess.possible():
            raise PackageError("private")

    def rows(self, model: type[Model], names: Names) -> Iterator[dict[str, Any]]:
        """The values for the database by the names of the fields, without the secret ones."""
        label = model._meta.label_lower
        fields = packed_fields(model)
        expected = {field.name for field in fields}
        optional = {name for name in expected if (label, name) in self.additions.fields}
        path = f"content/{label}.jsonl"
        if path not in self.manifest["files"]:
            if self.additions.has_model(model):
                return
            raise PackageError("invalid", f"no {path}")
        with self.archive.open(path) as lines:
            number = 0
            while line := lines.readline(MAX_LINE_BYTES + 1):
                number += 1
                try:
                    if len(line) > MAX_LINE_BYTES:
                        raise ValueError("too long")
                    row = json.loads(line)
                    if not isinstance(row, dict) or not expected - optional <= row.keys() <= expected:
                        raise ValueError("other fields")
                    if label not in KEEP_OLD_ADDRESS:
                        row = self._with_new_address(row, fields)
                    yield {field.name: self._value(label, field, row, names) for field in fields}
                except (ValueError, TypeError, ArithmeticError, RecursionError, ValidationError) as error:
                    raise PackageError("invalid", f"{path}, line {number}: {error}") from error

    def _value(self, label: str, field: Field, row: dict[str, Any], names: Names) -> Any:
        if field.name not in row:
            # Not the method of a link: this one belongs to no model yet, and has no other row to look at.
            return Field.get_default(self.additions.fields[label, field.name])
        value = from_json(field, row[field.name], names)
        if field.model is Revision and field.name == "content":
            if not isinstance(value, dict):
                raise TypeError("a version without content")
            if isinstance(value.get("content_type"), str):
                value["content_type"] = names.number(ContentType, value["content_type"])
        return value

    def _with_new_address(self, row: dict[str, Any], fields: list[Field]) -> dict[str, Any]:
        old, new = self.manifest["url"], settings.SITE_URL
        if not old or old == new:
            return row
        address = re.compile(re.escape(old) + r"(?![\w-]|[.:]\w)")

        def replace(value: Any) -> Any:
            match value:
                case str():
                    return address.sub(new, value)
                case list():
                    return [replace(item) for item in value]
                case dict():
                    # Podcast apps would load an episode with another GUID again.
                    return {key: item if key == "external_guid" else replace(item) for key, item in value.items()}
            return value

        changed = replace(row)
        for field in fields:
            value = changed.get(field.name)
            if field.max_length and isinstance(value, str) and len(value) > field.max_length:
                changed[field.name] = row[field.name]
        return changed


def _replace_rows(content: Content, progress: Progress) -> list[dict[str, str]]:
    names = Names(create=True)
    owner = get_user_model().objects.get()
    private = SiteAccess.current().private
    for model in apps.get_models(include_auto_created=True):
        label = model._meta.label_lower
        # The search index is a table of another kind; it gets right below.
        if label in PACKED or (label in LEFT_OUT and model._meta.app_label != "wagtailsearch"):
            model._base_manager.all()._raw_delete(connection.alias)

    models, done, total = packed_models(), 0, sum(content.sizes.values())
    for model in models:
        fields = model._meta.local_concrete_fields
        secret = [field for field in fields if (model._meta.label_lower, field.name) in SECRET_FIELDS]
        size = min(200, connection.ops.bulk_batch_size(fields, range(200)))
        for rows in batched(content.rows(model, names), size, strict=False):
            for row in rows:
                row.update({field.name: _new_secret(model, row) for field in secret})
            objects = [SimpleNamespace(**{field.attname: row[field.name] for field in fields}) for row in rows]
            # Neither save() nor bulk_create(): they send signals, set dates and refuse the tables of a page.
            query = InsertQuery(model)
            query.insert_values(fields, objects, raw=True)
            query.get_compiler(connection.alias).execute_sql()
            done += len(rows)
            progress("content", done, total)
    go_on_after(content.manifest["last_keys"])

    if private:  # a site that somebody has closed does not open by itself
        SiteAccess.switch(private=True)
    _hand_over(owner)
    follow_environment()
    notes = _notes(content)
    NewsletterSettings.objects.update(enabled=False)
    call_command("rebuild_references_index", verbosity=0)
    call_command("update_index", verbosity=0)
    connection.check_constraints()
    return notes


def _new_secret(model: type[Model], row: dict[str, Any]) -> str:
    if model is get_user_model():
        return make_password(None)
    if model is SiteAccess:
        return new_key()
    # A page with a password stays closed; the empty text would open it.
    return get_random_string(32) if row.get("restriction_type") == "password" else ""


def _hand_over(owner: AbstractUser) -> None:
    """The account of the new site takes the place of the package's owner, so the login that is known works."""
    accounts = get_user_model().objects
    before = accounts.filter(is_superuser=True, is_active=True).order_by("pk").first()
    if before is None:
        before, owner.pk = owner, None
    for other in accounts.filter(username=owner.username).exclude(pk=before.pk):
        other.username = f"{other.username[:130]}-{other.pk}"
        other.save(update_fields=["username"])
    for name in ("username", "email", "password", "first_name", "last_name", "last_login"):
        setattr(before, name, getattr(owner, name))
    before.save()


def _make_smaller_pictures(lost: set[str]) -> bool:
    """What sync_renditions does, but a broken picture does not keep the others from theirs."""
    uses: dict[int, set[Any]] = defaultdict(set)
    posts = Post.objects.prefetch_related("images", "gallery_images").iterator(chunk_size=200)
    for use, image in Post.get_all_images_from_queryset(posts):
        if path_of(image._meta.get_field("file"), image.file.name) not in lost:
            uses[image.pk].add(use)
    complete = True
    for key, kinds in uses.items():
        try:
            image = get_image_model().objects.get(pk=key)
            _, missing = get_obsolete_and_missing_rendition_strings([(use, image) for use in kinds])
            create_missing_renditions_for_images(missing, inventoried=image)
        except Exception:
            logger.exception("The smaller versions of image %s could not be made; run sync_renditions.", key)
            complete = False
    return complete


def _notes(content: Content) -> list[dict[str, str]]:
    closed = [
        model.objects.filter(restriction_type="password").count()
        for model in (PageViewRestriction, CollectionViewRestriction)
    ]
    counted = {
        "accounts": get_user_model().objects.count() - 1,
        "closed": sum(closed),
        "newsletter": NewsletterSettings.objects.filter(enabled=True).count(),
        "planned": Page.objects.filter(pk__in=_planned_pages()).count(),
    }
    notes = [in_both_languages(code, count=count) for code, count in counted.items() if count]
    if SiteAccess.current().private:
        notes.append(in_both_languages("guests"))
    return _notes_of_package(content) + notes


def _notes_of_package(content: Content) -> list[dict[str, str]]:
    missing = len(content.manifest["missing"])
    notes = [in_both_languages("missing_files", count=missing)] if missing else []
    if (old := content.manifest["language"]) != settings.LANGUAGE_CODE:
        notes.append(in_both_languages("language", old=old, new=settings.LANGUAGE_CODE))
    return notes


def _planned_pages() -> set[int]:
    planned = Revision.page_revisions.filter(approved_go_live_at__isnull=False)
    return {int(pk) for pk in planned.values_list("object_id", flat=True)}
