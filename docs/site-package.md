# The site package

One file with a whole site, for moving it to another server, to or from a desktop app, or
into the customer's own archive. The site can have a podcast, a blog or both, also several of them. The file holds
everything that makes the site, does not depend on the database, and can be opened with any ZIP program.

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
- `site` is what a new site for this package should be created with. `title` is that of the podcast, or of the blog
  if there is no podcast.
- `migrations` has the state of the database schema, only for the apps with a model in the package
  ([What is in it](#what-is-in-it)). Other apps of a site are not named. It decides whether a site can read the package, see [Older and newer packages](#older-and-newer-packages). The versions in `software` are for people.
- Readers ignore other keys.

### Rows

Each line is one JSON object: the fields of one row by their Django names, sorted by the primary key.
There is a file for every model in the package, also when it is empty. A page is spread over the files of its
classes as in the database: an episode has a line in `wagtailcore.page`, `cast.post` and `cast.episode`.

**All primary keys stay the same.** A site is full of them: in formatted text, in the blocks of a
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
| pages with drafts, versions, planned dates, tags, categories, seasons and people | `wagtailcore.page`, `.revision`, `cast.homepage`, `.blog`, `.podcast`, `.post`, `.episode`, `.season`, `.postcategory`, `.posttag`, `.episodecontributor`, `.post_images`, `.post_videos`, `.post_gallery_images`, `.post_audios`, `.post_categories`, `taggit.tag`, `.taggeditem`, `wagtailredirects.redirect`, `wagtailforms.formsubmission` |
| identity of the episodes for podcast apps (GUID) | `uuid` in `cast.post`, `external_guid` in `cast.episode` |
| pages in the footer, such as the legal notice | `hosting.footerpage` |
| whether the site is [private](deployment.md#a-private-site) | `hosting.siteaccess` |
| audio, chapters, transcripts | `cast.audio`, `.chaptermark`, `.transcript`, `.transcriptspeakermapping`, `.transcriptglossaryterm` |
| images, cover, video, documents | `wagtailimages.image`, `cast.itunesartwork`, `.video`, `wagtaildocs.document`, `wagtailcore.collection` |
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
| access key for the transcription service, [access for programs](programs.md) and its history | have to be entered or made again |
| who may see a private site, their devices and links, and the key in the link for the family | the site stays private and has a new link; everybody knocks again |
| sessions, unsaved forms, temporary uploads | everybody signs in again |
| jobs of the transcription service, and how many there were | finished transcripts are there; one that was in progress has to be started again |
| tables for galleries that django-cast no longer reads (`cast.gallery`) | not needed: the pages hold their galleries, `cast.post_gallery_images` their images |
| converted videos, and open orders at a service that converts images and videos | the uploaded files are there. A site with [Mediahelm](deployment.md#photos-and-videos) shows videos as they were uploaded until somebody converts them on their page in the CMS |
| what the page "Post photos" remembers for a week so that a repeated upload stores nothing twice | not needed |
| sizes of images made for the pages, cached embeds | the import makes the sizes for all posts at its end, the rest is made when it is needed |
| search index, index of references | built again by the import |
| environment of the site: secret key, mail server, storage | belongs to the server |
| what other apps store that only this project has, for example those of a desktop app | not there; the export names these apps in a note |

A page of a type that such an app brought is in the package like every page, but without the app's own fields. A site
without the app shows it empty; it can be deleted there, not edited.

The links to confirm or leave the newsletter stay valid. Their random text is in the package: a
link that is no longer known would look as if it had worked, and the mails would go on.

## What the import changes

All other values arrive as they were.

- **Podcast of the new site:** `setup_instance` made an empty one, and it goes, with the two empty drafts for legal notice and privacy. A site with only a blog has no podcast after
  the import, and running `setup_instance` again, as every deploy does, does not bring it back.
- **Address:** the new site keeps its own, whatever scheme and port the two have, such as `http://127.0.0.1:8123`
  and `https://my-podcast.example.com`. Where texts, links and settings of the site name the old address
  (`site.url`), the new one is put in. The GUIDs of the episodes, the words of visitors, the consent of
  subscribers and the history stay untouched.
- **Owner:** the oldest active superuser of the package gets the name, mail address and password of the account
  that `setup_instance` created, so the known login works. Another account with the same user name gets its
  number as an ending.
- **Language:** that of the new site (`DJANGO_LANGUAGE_CODE`), so create it with `site.language`.
- **Private site:** stays private, also while the import runs: it closes the new site before the first file is there and opens it again
  only if the import fails. After a kill it stays closed until somebody opens it in the CMS. A new site that was closed before the import
  stays closed, whatever the package says.
- **Newsletter:** switched off, or two sites would write to the same people. Switch it on when the old
  site no longer sends.

A planned episode is published here at its date too, and by the old site as long as that runs.

Export, import and export again give the same rows and the same media, except for these points.

## Checks

A package is refused, and nothing changed, if one of these is not true. `import_site --check` tests them alone:

1. It is a readable ZIP file with a `manifest.json` of a known `format` and `format_version`.
2. The entries are exactly those in `files`, each once, with the right size and SHA-256.
3. Every path is relative and starts with `content/`, `media/` or `private/`; it has no empty part, `.`, `..`,
   backslash or control character.
4. The schema fits, see below, and the new site has the themes that the package uses. A private site needs `MEDIA_STORAGE=local`.
5. There is enough free space for all files of the package.
6. Every row has the fields of its model with valid values, each primary key exists once, and each link leads to a
   row of the package. Exactly one row of `wagtailcore.site` is the default site.
7. Every file that a row names is in `files` or in `missing`, and every file in `media/` and `private/` belongs to a row.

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
.venv/bin/python manage.py import_site --check /path/to/my-podcast.zip   # only look
.venv/bin/python manage.py import_site /path/to/my-podcast.zip
```

- **`export_site`** runs beside the site and keeps nobody from writing. All rows come from one moment. The files on
  the disk are held for this moment with hard links in `DATA_DIR/tmp/export-site`, so one that is deleted
  meanwhile is still in the package. The package appears under its name when it is complete; until
  then it is in that directory too, or, if the target is on another disk, beside the target under its name with a random part and the ending `.part`. No file that is already there is overwritten or removed. After a kill delete that `.part` by hand. Only the user of the site can read it.
- **`import_site`** needs a site after `migrate` and `setup_instance`, into which nobody has put anything. A look at the
  CMS does no harm, and neither do changes of the own account, which stays. But a theme that somebody chose there, settings of the newsletter or of transcripts, and
  collections of the customer would be lost, so the site counts as not new (`not_new`). The same holds for an
  [access for a program](programs.md), which is not in the package: revoke it first, and create a new one after the import. It holds as well for a [private site](deployment.md#a-private-site) with
  people who were let in, have a personal link or are knocking: remove them there first, or let them in after the import. The CMS lists them only while the site is private, so
  close a site that was opened again to see them. That the site is private is no obstacle. The directory or bucket for its files has to be new too: it never replaces a file. It unpacks the media to `DATA_DIR/tmp/import-site`, checks everything, moves the files to
  their places and replaces all rows in one transaction. After an error or a stop the site is as new as before. After
  a kill or a power cut the database is unchanged too; the next start removes the files that are left over.
  The site may run, but should not be handed over before the end.
  Last it makes the smaller versions of the pictures for the pages. If that fails, the import is still valid and a note says so; `manage.py sync_renditions` makes them later.
- **`import_site --check`** reads the whole package and says whether the import can work: a new site, version, theme, space,
  checksums, rows and links. It writes nothing, takes no lock and leaves the site as it is. Two things show only later: what the
  database itself refuses, such as two pages with the same path (`invalid`), and on a disk that takes `A.jpg` and `a.jpg` for the same
  file, as on most Macs, a package with both (`damaged`). The import changes nothing then either. The
  import does the same checks by itself, those of version, theme and space before it writes the first byte.
- **Unfinished files** of both commands are only in `DATA_DIR/tmp`. Leave this directory out of backups: a file that grows while it is
  copied can spoil one. Put the package there too (create the directory with mode `0700` if it is missing; not into the two directories above, which the commands empty) or outside of
  `DATA_DIR`, and delete it when it is no longer needed; the commands never do. After an error or a stop they remove their
  files, and after a kill the next start of the same command does, except for a `.part` on another disk.
- **Speed and space:** both write 10 MB per second at most and leave 5 GB free, because other sites share the
  disk. With `--full-speed`, for example in a desktop app, they do neither. The export needs the size of the
  media once more, the import too: files are moved to their places, not copied. Memory stays at about 150 MB, however large the files are, except for the smaller pictures at the end of an import: they need as much as an upload of the picture does, about 550 MB for one of 24 megapixels.
- With `MEDIA_STORAGE=s3` files are read from the bucket and written to it. One at a time goes over the temporary directory of the system. If one is deleted during the export, that
  ends with `changed`.

### For programs that call them

With `--progress-json` each line on standard output is a JSON object with the same five keys as those of `import_feed`: `name`,
`state` (`running`, `ok`, `failed`), `message`, `current`, `total`. At most one line per second and step.

| Command | Steps |
|---|---|
| `export_site` | `content` (tables), `files` (bytes), `result` |
| `import_site` | `check` (bytes), `files` (files), `content` (rows; after the last one the indexes and the smaller pictures are made), `result` |
| `import_site --check` | `check` (bytes), `result` |

The last line is the result, with three more keys:

```json
{"name": "result", "state": "ok", "message": "The site is here.", "current": null, "total": null, "code": "imported",
 "texts": {"en": "The site is here.", "de": "Die Seite ist da."},
 "notes": [{"en": "Missing files: 1. The old site had lost them already.", "de": "Fehlende Dateien: 1. Sie waren schon auf der alten Seite verloren."}]}
```

`texts` and `notes` are sentences for the customer; they name no paths. `message` is the text in the language of the site. The
exit code is 0 for `ok` and 1 for everything else. Details for the log are on standard error. Without a result line
the command was stopped from outside.

| `code` | From | What to do |
|---|---|---|
| `exported`, `imported` | | done |
| `checked` | `--check` | the package fits: import it |
| `busy` | both | another export or import of this site runs: later again |
| `no_space` | both | make space, then again |
| `not_migrated` | both | `migrate`, then again |
| `failed` | both | look into the log |
| `target` | export | another path: there is a file already, or no directory |
| `changed` | export | again |
| `not_set_up` | import | `setup_instance`, then again |
| `not_new` | import | a new site, also with new storage, without guests of a private site and without an access for programs; after a run without a result line it means that this one was finished |
| `no_package`, `damaged` | import | upload again |
| `invalid` | import | new export; look into the log, because an export should never make such a package |
| `private` | import | the site keeps its files in a bucket, where everybody can load them: take a site with `MEDIA_STORAGE=local` |
| `theme` | import | another theme in the old site and a new export, or install the theme here |
| `newer` | import | update this site, then again |
| `older` | import | see [Older and newer packages](#older-and-newer-packages) |

To create the new site, read `site` from `manifest.json`: `language` and `time_zone` for its variables, `title` and
`theme` for `setup_instance` (the package brings its own title and theme, so any will do).
