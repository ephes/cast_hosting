"""Write a whole podcast site into one file, see docs/site-package.md.

The rows come from one moment of the database, and in this moment every file on the disk gets a second name (a hard
link). So the package fits together, although the site goes on and may delete files while they are copied.
"""

import errno
import hashlib
import json
import math
import os
import shutil
import stat
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

import cast
import django
import wagtail
from cast.models import Blog, Podcast, TemplateBaseDirectory
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.files.storage import Storage
from django.db.models import F, FileField, JSONField, Model
from django.db.models.functions import Cast
from wagtail.fields import StreamField
from wagtail.models import ModelLogEntry, Site

from . import __version__
from .feed_import import MIN_FREE_BYTES, SteadyWriter
from .package_format import (
    FORMAT,
    FORMAT_VERSION,
    MANIFEST,
    PackageError,
    Progress,
    check_path,
    in_both_languages,
    last_keys,
    one_at_a_time,
    other_apps,
    packed_fields,
    packed_models,
    path_of,
    schema,
    snapshot,
    to_json,
    work_directory,
)
from .package_format import Names as NamesOfTypes

BLOCK = 1024**2

# Path in the package: storage and name there
Files = dict[str, tuple[Storage, str]]


def export_site(target: Path, progress: Progress, *, full_speed: bool = False) -> list[dict[str, str]]:
    """Write the package and return what the customer should know about it."""
    work = work_directory("export-site")  # first, because the package may go beside it
    if target.exists() or not target.parent.is_dir():
        raise PackageError("target", str(target))
    migrations: dict[str, list[str]] = {}
    for app, name in sorted(schema()):
        migrations.setdefault(app, []).append(name)

    with one_at_a_time("export.lock"):
        try:
            lost: set[str] = set()
            while True:
                shutil.rmtree(work, ignore_errors=True)  # also what a killed export left
                work.mkdir(mode=0o700)
                with snapshot():
                    site = _describe_site()
                    files = _write_rows(work, progress)
                    keys = last_keys()
                    others = other_apps()
                    missing = _hold_files(files, work)
                if missing <= lost:
                    break
                # Deleted since the snapshot, or lost for good? The next one knows.
                lost |= missing
            manifest = {
                "format": FORMAT,
                "format_version": FORMAT_VERSION,
                "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "software": {
                    "cast_hosting": __version__,
                    "django-cast": cast.__version__,
                    "wagtail": wagtail.__version__,
                    "django": django.__version__,
                },
                "site": site,
                "migrations": migrations,
                "last_keys": keys,
                "missing": sorted(missing),
            }
            for path in missing:
                del files[path]
            _pack(target, work, files, manifest, progress, full_speed)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    notes = [in_both_languages("missing_files", count=len(missing))] if missing else []
    return [*notes, in_both_languages("other_apps", apps=", ".join(others))] if others else notes


def _describe_site() -> dict[str, str]:
    site = Site.objects.get(is_default_site=True)
    show = Podcast.objects.first() or Blog.objects.first()
    theme = TemplateBaseDirectory.objects.filter(site=site).first()
    return {
        "url": settings.SITE_URL,
        "title": show.title if show else site.site_name,
        "language": settings.LANGUAGE_CODE,
        "time_zone": settings.TIME_ZONE,
        "theme": theme.name if theme else "",
    }


def _write_rows(work: Path, progress: Progress) -> Files:
    """Write the file of every model and return the files that the rows name."""
    names = NamesOfTypes()
    files: Files = {}
    models = packed_models()
    (work / "content").mkdir()
    for number, model in enumerate(models):
        progress("content", number, len(models))
        with (work / f"content/{model._meta.label_lower}.jsonl").open("w", encoding="utf-8", newline="\n") as output:
            for row in _rows(model, names, files):
                json.dump(row, output, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
                output.write("\n")
    progress("content", len(models), len(models))
    return files


def _rows(model: type[Model], names: NamesOfTypes, files: Files) -> Any:
    fields = packed_fields(model)
    # The body of a page goes past Wagtail, which drops blocks that it does not know and gives others a new id.
    columns = [Cast(f.name, JSONField()) if isinstance(f, StreamField) else F(f.attname) for f in fields]
    rows = model._base_manager.order_by("pk")
    if model is ModelLogEntry:
        # Wagtail's command api_tokens notes there how a token begins.
        rows = rows.exclude(content_type__app_label="wagtailcore", content_type__model="apitoken")
    for values in rows.values_list(*columns).iterator(chunk_size=200):
        row = {field.name: to_json(field, value, names) for field, value in zip(fields, values, strict=True)}
        if model._meta.label_lower == "wagtailcore.revision":
            number = row["content"].get("content_type")
            if number in names.types:
                row["content"]["content_type"] = names.name(ContentType, number)
        for field in fields:
            if isinstance(field, FileField) and row[field.name]:
                path = path_of(field, row[field.name])
                check_path(path)
                files[path] = (field.storage, row[field.name])
        yield row


def _hold_files(files: Files, work: Path) -> set[str]:
    """Keep the files until they are copied, and return those that are not there."""
    missing = set()
    for path, (storage, name) in files.items():
        try:
            source = storage.path(name)
        except NotImplementedError:  # a bucket
            if not storage.exists(name):
                missing.add(path)
            continue
        link = work / path
        link.parent.mkdir(parents=True, exist_ok=True)
        try:
            if stat.S_ISREG(os.stat(source).st_mode):
                os.link(source, link)
            else:
                missing.add(path)
        except FileNotFoundError:
            missing.add(path)
        except OSError:
            pass  # this disk has no hard links: read it from its place, and hope that nobody deletes it
    return missing


def _pack(
    target: Path, work: Path, files: Files, manifest: dict[str, Any], progress: Progress, full_speed: bool
) -> None:
    content = sorted((work / "content").iterdir())
    sizes = {f"content/{path.name}": path.stat().st_size for path in content}
    for path, (storage, name) in sorted(files.items()):
        held = work / path
        with _deleted_meanwhile():
            sizes[path] = held.stat().st_size if held.exists() else storage.size(name)
    total = sum(sizes.values())
    if shutil.disk_usage(target.parent).free < total + (0 if full_speed else MIN_FREE_BYTES):
        raise PackageError("no_space", f"{total} bytes")

    unfinished = _place_for_unfinished(target, work)
    listed, done = [], 0
    try:
        # Only for the account of the site: there are drafts and addresses in it.
        with os.fdopen(os.open(unfinished, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as file:
            output = SteadyWriter(file, math.inf if full_speed else None)
            with zipfile.ZipFile(output, "w") as package:
                for path, size in sizes.items():
                    entry = _entry(path, compress=path.startswith("content/"))
                    held = work / path
                    digest, copied = hashlib.sha256(), 0
                    with (
                        _open(held, *files.get(path, (None, ""))) as source,
                        package.open(entry, "w", force_zip64=size >= 2**31) as goal,
                    ):
                        while block := source.read(BLOCK):
                            goal.write(block)
                            digest.update(block)
                            copied += len(block)
                            progress("files", done + copied, total)
                    done += copied
                    listed.append({"path": path, "size": copied, "sha256": digest.hexdigest()})
                package.writestr(
                    _entry(MANIFEST, compress=True), json.dumps(manifest | {"files": listed}, ensure_ascii=False)
                )
            output.settle()
        os.replace(unfinished, target)
    finally:
        unfinished.unlink(missing_ok=True)


def _place_for_unfinished(target: Path, work: Path) -> Path:
    """In the work directory, where no backup takes it and the next export finds what a killed one left."""
    inside = work / "package"
    inside.touch()
    # A name that nobody has yet: a file beside the target may belong to somebody else.
    descriptor, name = tempfile.mkstemp(prefix=f"{target.name}.", suffix=".part", dir=target.parent)
    os.close(descriptor)
    beside = Path(name)
    try:
        os.replace(inside, beside)
    except OSError as error:
        if error.errno == errno.EXDEV:
            return beside  # another disk, to which a finished file cannot be moved
        beside.unlink()
        raise
    beside.unlink()
    return inside


def _open(held: Path, storage: Storage | None, name: str) -> BinaryIO:
    if storage is None or held.exists():
        return held.open("rb")
    with _deleted_meanwhile():
        return storage.open(name, "rb")


@contextmanager
def _deleted_meanwhile() -> Iterator[None]:
    """Only without hard links, for example in a bucket."""
    try:
        yield
    except FileNotFoundError as error:
        raise PackageError("changed", str(error)) from error


def _entry(path: str, *, compress: bool) -> zipfile.ZipInfo:
    entry = zipfile.ZipInfo(path, datetime.now().timetuple()[:6])
    entry.compress_type = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
    entry.external_attr = 0o600 << 16
    return entry
