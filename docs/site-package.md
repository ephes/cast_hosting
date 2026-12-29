# The site package

One file with a whole podcast site, for moving it to another server, to or from a desktop app, or
into the customer's own archive. It holds everything that makes the podcast, does not depend on
the database, and can be opened with any ZIP program.

A package goes only into a **new** site, as `setup_instance` leaves it. It is no way to keep two sites
the same.

**Keep it private.** It has no passwords or keys, but unpublished drafts and private media, and mail and IP
addresses of people who commented or subscribed.

## The file

A ZIP file (ZIP64 when large). Entries are stored or deflated, never encrypted; links and
directories are not allowed. Paths use `/` and UTF-8.

| Path | Content |
|---|---|
| `content/<app>.<model>.jsonl` | the rows of one model, for example `content/cast.episode.jsonl` |
| `media/<name>` | public files, under the name the database has for them |
| `private/<name>` | files that no address leads to: voice samples, and speakers, corrections and earlier versions of transcripts |
| `manifest.json` | what is in the package; written last, so a file that was cut off has none |

`manifest.json`:

```json
{
  "format": "podcast-site",
  "format_version": 1,
  "created_at": "2026-12-29T15:00:00+00:00",
  "software": {"cast_hosting": "0.1.0", "django-cast": "0.2.71", "wagtail": "8.1.1", "django": "6.1.4"},
  "site": {
    "url": "https://my-podcast.example.com", "title": "My podcast",
    "language": "en", "time_zone": "Europe/Berlin", "theme": "bootstrap5"
  },
  "migrations": {"cast": ["0001_initial", "…"], "wagtailcore": ["0001_initial", "…"]},
  "files": [
    {"path": "content/cast.episode.jsonl", "size": 48211, "sha256": "…"},
    {"path": "media/cast_audio/first.mp3", "size": 31457280, "sha256": "…"}
  ],
  "last_keys": {"wagtailcore.page": 57},
  "missing": ["media/cast_audio/lost.mp3"]
}
```

- `files` names every other entry of the ZIP file, with its size in bytes and the SHA-256 of its
  content in hexadecimal. An entry that is not named, or a name without an entry, makes the package invalid.
- `missing` names files that the database of the old site knows and its storage no longer had.
- `last_keys` has the highest primary key that was ever given, for models whose newest rows are deleted. New
  rows go on after it. Otherwise a new page could get the comments and the history of a deleted one.
- `site` is what a new site for this package should be created with.
- `migrations` has the state of the database schema. It decides whether a site can read the package,
  see [Older and newer packages](#older-and-newer-packages). The versions in `software` are for people.
- Readers ignore other keys.

### Rows

Each line is one JSON object: the fields of one row by their Django names, sorted by the primary key.
There is a file for every model in the package, also when it is empty. A page is spread over the files of its
classes as in the database: an episode has a line in `wagtailcore.page`, `cast.post` and `cast.episode`.

**All primary keys stay the same.** A podcast is full of them: in formatted text, in the blocks of a
page, in drafts and in each earlier version. Since the target is empty, nothing has to be rewritten.

| Kind of field | In JSON |
|---|---|
| text, number, yes or no, empty | string, number, `true` or `false`, `null` |
| date and time | ISO 8601 in UTC with microseconds, such as `2026-12-29T15:00:00.123456+00:00` |
| time, decimal number, UUID | string |
| length of time | `[-][days ]HH:MM:SS[.ffffff]` |
| JSON and the body of a page | the JSON value itself, exactly as stored |
| file | its name in the storage; the content is at `media/` or `private/` plus this name |
| link to another row | its primary key |
| link to a content type | `app.model`, because its number differs between databases; also for `content_type` in the content of a version |
| link to a permission | `app.model.codename` |

## What is in it

| Content | Models |
|---|---|
| pages with drafts, versions, planned dates, tags, categories, seasons and people | `wagtailcore.page`, `.revision`, `cast.homepage`, `.blog`, `.podcast`, `.post`, `.episode`, `.season`, `.postcategory`, `.posttag`, `.episodecontributor`, `.post_images`, `.post_videos`, `.post_galleries`, `.post_audios`, `.post_categories`, `taggit.tag`, `.taggeditem`, `wagtailredirects.redirect`, `wagtailforms.formsubmission` |
| identity of the episodes for podcast apps (GUID) | `uuid` in `cast.post`, `external_guid` in `cast.episode` |
| audio, chapters, transcripts | `cast.audio`, `.chaptermark`, `.transcript`, `.transcriptspeakermapping`, `.transcriptglossaryterm` |
| images, galleries, cover, video, documents | `wagtailimages.image`, `cast.gallery`, `.gallery_images`, `.itunesartwork`, `.video`, `wagtaildocs.document`, `wagtailcore.collection` |
| people | `cast.contributor`, `.contributorlink`, `.contributorvoicereference` |
| comments of visitors, what the spam filter learned | `django_comments.comment`, `.commentflag`, `threadedcomments.threadedcomment`, `cast_comments.commentauthormeta`, `cast.spamfilter` |
| newsletter: settings, subscribers with the proof of their consent, what was sent | `cast.newslettersettings`, `.newslettersubscriber`, `.newsletterissue`, `.newsletterdelivery` |
| theme and settings | `cast.templatebasedirectory`, `.voxhelmsettings`, `wagtailcore.site`, `.locale` |
| accounts and their rights | `auth.user`, `.group`, `.user_groups`, `.user_user_permissions`, `.group_permissions`, `wagtailusers.userprofile`, `wagtailcore.grouppagepermission`, `.groupcollectionpermission`, `.groupsitepermission`, `.pageviewrestriction`, `.pageviewrestriction_groups`, `.collectionviewrestriction`, `.collectionviewrestriction_groups` |
| work in the CMS: history, notes, approvals | `wagtailcore.pagelogentry`, `.modellogentry`, `.comment`, `.commentreply`, `.pagesubscription`, `.workflow`, `.workflowtask`, `.workflowpage`, `.workflowcontenttype`, `.workflowstate`, `.task`, `.taskstate`, `.groupapprovaltask`, `.groupapprovaltask_groups`, `admin.logentry` |

## What is not in it

| Left out | After the import |
|---|---|
| passwords of accounts | the owner has the account of the new site, see below; all others need a new password |
| passwords of protected pages and collections | they stay closed, with a random password, until somebody sets a new one |
| access key for the transcription service, API tokens | have to be entered or made again |
| sessions, unsaved forms, temporary uploads | everybody signs in again |
| jobs of the transcription service | finished transcripts are there; one that was in progress has to be started again |
| sizes of images made for the pages, cached embeds | made again when they are needed |
| search index, index of references | built again by the import |
| environment of the site: secret key, mail server, storage | belongs to the server |

The links to confirm or leave the newsletter stay valid. Their random text is in the package: a
link that is no longer known would look as if it had worked, and the mails would go on.

## What the import changes

All other values arrive as they were.

- **Address:** the new site keeps its own. Where texts, links and settings of the site name the old address
  (`site.url`), the new one is put in. The GUIDs of the episodes, the words of visitors, the consent of
  subscribers and the history stay untouched.
- **Owner:** the oldest active superuser of the package gets the name, mail address and password of the account
  that `setup_instance` created, so the known login works. Another account with the same user name gets its
  number as an ending.
- **Language:** that of the new site (`DJANGO_LANGUAGE_CODE`), so create it with `site.language`.
- **Newsletter:** switched off, or two sites would write to the same people. Switch it on when the old
  site no longer sends.

A planned episode is published here at its date too, and by the old site as long as that runs.

Export, import and export again give the same rows and the same media, except for these four points.

## Checks

A package is refused, and nothing changed, if one of these is not true:

1. It is a readable ZIP file with a `manifest.json` of a known `format` and `format_version`.
2. The entries are exactly those in `files`, each once, with the right size and SHA-256.
3. Every path is relative and starts with `content/`, `media/` or `private/`; it has no empty part, `.`, `..`,
   backslash or control character.
4. The schema fits, see below.
5. Every row has the fields of its model with valid values, each primary key exists once, and each link leads to a
   row of the package.
6. Every file that a row names is in `files` or in `missing`, and every file in `media/` and `private/` belongs to a row.

## Older and newer packages

- **Newer `format_version`,** or a migration that the site does not know: refused. Update the site first.
- **Older package,** if the migrations since then only add something (tables, fields with a default) or
  change rules and indexes: imported, new fields get their default.
- **Older package,** if a migration since then changes, renames or removes data: refused, because a wrong guess would
  lose something without a word. The way there: set up a site with the version of the package, import
  it, update that site, export again.

`format_version` goes up when an older reader would misread a package. New models and fields do
not need that; `migrations` covers them.

## The commands

As the user of the site and with its variables, like every command in [deployment.md](deployment.md):

```shell
.venv/bin/python manage.py export_site /path/to/my-podcast.zip
.venv/bin/python manage.py import_site /path/to/my-podcast.zip
```

- **`export_site`** runs beside the site and keeps nobody from writing. All rows come from one moment. The files on
  the disk are held for this moment with hard links in `DATA_DIR/export-site`, so one that is deleted
  meanwhile is still in the package. The package appears under its name when it is complete; until
  then it ends with `.part`. A file that is already there is not overwritten. Only the user of the site can read it.
- **`import_site`** needs a site after `migrate` and `setup_instance`, into which nobody has put anything. A look at the
  CMS does no harm. The directory or bucket for its files has to be new too: it never replaces a file. It unpacks to `DATA_DIR/import-site`, checks everything, moves the files to
  their places and replaces all rows in one transaction. After an error or a stop the site is as new as before. After
  a kill or a power cut the database is unchanged too; the next start removes the files that are left over.
  The site may run, but should not be handed over before the end.
- **Speed and space:** both write 10 MB per second at most and leave 5 GB free, because other sites share the
  disk. With `--full-speed`, for example in a desktop app, they do neither. The export needs the size of the
  media once more, the import too: files are moved to their places, not copied. Memory stays at about 150 MB, however large the files are.
- With `MEDIA_STORAGE=s3` files are read from the bucket and written to it. One at a time goes over the temporary directory of the system. If one is deleted during the export, that
  ends with `changed`.

### For programs that call them

With `--progress-json` each line on standard output is a JSON object, as with `import_feed`: `name`, `state`
(`running`, `ok`, `failed`), `message`, `current`, `total`. At most one line per second and step.

| Command | Steps |
|---|---|
| `export_site` | `content` (tables), `files` (bytes), `result` |
| `import_site` | `check` (bytes), `files` (files), `content` (rows; after the last one the indexes are built), `result` |

The last line is the result:

```json
{"name": "result", "state": "ok", "code": "imported", "message": "The site is here.",
 "texts": {"en": "The site is here.", "de": "Die Seite ist da."},
 "notes": [{"en": "Missing files: 1. The old site had lost them already.", "de": "Fehlende Dateien: 1. Sie waren schon auf der alten Seite verloren."}]}
```

`texts` and `notes` are sentences for the customer; they name no paths. `message` is the text in the language of the site. The
exit code is 0 for `ok` and 1 for everything else. Details for the log are on standard error. Without a result line
the command was stopped from outside.

| `code` | From | What to do |
|---|---|---|
| `exported`, `imported` | | done |
| `busy` | both | another export or import of this site runs: later again |
| `no_space` | both | make space, then again |
| `not_migrated` | both | `migrate`, then again |
| `failed` | both | look into the log |
| `target` | export | another path: there is a file already, or no directory |
| `changed` | export | again |
| `not_set_up` | import | `setup_instance`, then again |
| `not_new` | import | a new site, also with new storage; after a run without a result line it means that this one was finished |
| `no_package`, `damaged` | import | upload again |
| `invalid` | import | new export; look into the log, because an export should never make such a package |
| `newer` | import | update this site, then again |
| `older` | import | see [Older and newer packages](#older-and-newer-packages) |

To create the new site, read `site` from `manifest.json`: `language` and `time_zone` for its variables, `title` and
`theme` for `setup_instance` (the package brings its own title and theme, so any will do).
