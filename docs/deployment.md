# Deploying an instance

One instance is one podcast: its own Linux user, its own data directory and database,
and its own process. Instances on a host may share one read-only copy of the code with
its virtual environment and static files.

## Host requirements

- Python 3.14 or newer and `uv`. The Python that `uv` installs brings a current SQLite;
  with another Python use SQLite 3.51.3 or newer, because older ones can damage a
  database in WAL mode.
- `ffmpeg` with `ffprobe` on the `PATH` of the service. Without it audio uploads are refused.
- A reverse proxy that ends TLS, redirects http to https, passes the `Host` header on and
  sets `X-Forwarded-Proto` and `X-Forwarded-For` itself. The app must only listen on the
  loopback address.

## Variables

| Variable | Default | Meaning |
|---|---|---|
| `SITE_URL` | required | Public address without a path, such as `https://my-podcast.example.com`; https only on port 443. Allowed host, CSRF origin, secure cookies, links and media addresses in the feed follow from it. |
| `DJANGO_SECRET_KEY` | required | Random and different for every instance. |
| `DATA_DIR` | `data/` in the code | Directory for the database, media, cache and private files. It must exist, belong to the user of the instance and never be shared. |
| `DATABASE_URL` | `sqlite:///<DATA_DIR>/db.sqlite3` | Or `postgres://user:password@host/name`. |
| `DJANGO_LANGUAGE_CODE` | `en` | Language of the pages, the CMS and the feed, such as `de`. |
| `DJANGO_TIME_ZONE` | `UTC` | Such as `Europe/Berlin`. |
| `MEDIA_STORAGE` | `local` | `local` (in `DATA_DIR`, served by the app) or `s3`. |
| `S3_BUCKET_NAME`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | required for `s3` | The files must be publicly readable; the app writes no access rules. This includes documents in private collections and [files of drafts](#files-of-drafts). |
| `S3_PREFIX` | empty | Folder of the instance in a shared bucket. |
| `S3_ENDPOINT_URL`, `S3_REGION_NAME` | empty | For services other than AWS. |
| `S3_CUSTOM_DOMAIN` | address of the bucket | Public host of the files, for example a CDN. |
| `EMAIL_URL` | no mail | Such as `smtp+tls://user:password@mail.example.com:587`. Without it, the login page offers no new password by mail, and newsletters send nothing. |
| `DJANGO_DEFAULT_FROM_EMAIL` | `noreply@<host>` | Sender of the mails. |
| `PDCST_LOGIN_PUBLIC_KEY` | empty | Public key of the management site that may sign the editor in, see [Login without a password](#login-without-a-password). |
| `PDCST_SITE_ID` | empty | Which site this is for that management site. With it, only links that name it sign anybody in. |
| `ACCOUNT_URL` | empty | Page of the management site where the customer manages this podcast, such as `https://example.com/podcasts/12/`. The start page of the CMS links to it. |
| `DJANGO_ALLOWED_HOSTS` | empty | More host names, separated by commas, for example `localhost`. |
| `DJANGO_CACHE_LOCATION` | `<DATA_DIR>/cache` | Directory of the file cache. |
| `DJANGO_STATIC_ROOT` | `staticfiles/` in the code | Target of `collectstatic`. |
| `CAST_VOXHELM_API_BASE`, `CAST_VOXHELM_API_KEY` | empty | Address and key of [Voxhelm](https://github.com/ephes/voxhelm). With both the CMS has a button for [transcripts](#transcripts). |
| `CAST_VOXHELM_MODEL` | `cohere` | Model that Voxhelm is asked for. |
| `CAST_VOXHELM_LANGUAGE` | from `DJANGO_LANGUAGE_CODE` | Language of the podcast, such as `de`; `auto` lets the model find out. |
| `CAST_VOXHELM_DIARIZATION_ENABLED` | `true` | Tell the voices apart. |
| `CAST_VOXHELM_PRIORITY` | `low` | Place in Voxhelm's queue: `low`, `normal` or `high`. |
| `CAST_VOXHELM_POLL_TIMEOUT` | `21600` | Seconds until a job is given up, with its time in Voxhelm's queue. |
| `TRANSCRIPTS_PER_DAY`, `TRANSCRIPT_HOURS_PER_DAY` | `5`, `8` | Transcripts and hours of audio that a site gets in a day (of `DJANGO_TIME_ZONE`). |
| `TRANSCRIPT_MAX_HOURS` | `4` | Length of the longest recording. |
| `CAST_MEDIAHELM_API_BASE`, `CAST_MEDIAHELM_API_KEY` | empty | Address and key of a Mediahelm. With both it converts the [photos and videos](#photos-and-videos), not the site; one alone is an error. |
| `GUESTCACHE` | `true` | Visitors without a login get finished pages from memory, at most 16 MB in each process. With PostgreSQL each process holds one more connection, which must not go through a pooler in transaction mode. `false` switches it off after a restart. |
| `DJANGO_DEBUG` | `false` | Only for development. |
| `DJANGO_READ_DOT_ENV_FILE` | `true` | Read `.env` next to `manage.py`; variables of the process win. Set it to `false` when instances share the code. |

## Install a release

Once per copy of the code:

```shell
uv sync --frozen --no-dev
SITE_URL=http://localhost DJANGO_SECRET_KEY=unused .venv/bin/python manage.py collectstatic --noinput
```

## Set up an instance

As the user of the instance and with its variables:

```shell
.venv/bin/python manage.py migrate --noinput
printf '%s\n' "$PASSWORD" | .venv/bin/python manage.py setup_instance \
    --title "My podcast" --theme bootstrap5 --username editor --email editor@example.com --password-stdin
```

`setup_instance` creates the start page, the podcast at `/show/`, the theme setting and
the editor account, and prints the addresses of the site, the feed and the CMS. Either
everything is created or nothing.

A new podcast has comments switched off, and next to it are two empty drafts, imprint and privacy policy, in the language
of the site. The customer writes the text; only then can they be published, and all pages link to them. Later runs create
neither, so a site that was there before, or whose drafts were deleted, stays as it is.

- `--theme` is one of `bootstrap5`, `vue`, `react`, `svelte`, `webcomponents`, `bootstrap4`, `plain`.
- The language comes from `DJANGO_LANGUAGE_CODE`.
- The title is also the author of the podcast at first. The feed and the pages show this
  name; it can be changed on the podcast page.
- The password is read from standard input and never printed. It needs at least twelve
  characters. Without `--password-stdin` the account cannot log in with a password; a
  later run with `--password-stdin` sets one, as long as nobody has logged in.
- The account is a superuser: the customer owns the site, including its settings and users.

The command can run again at any time, for example in every deploy. It then only copies
the address and the language to the database. Title, theme and pages stay as the customer left them, a
chosen password is kept, and there is never a second account. A podcast from before there
was an author gets its title as the author if nobody has edited the page yet. A podcast page
that somebody deleted is created again, without episodes, unless the site has a blog: it may be a
[site that moved here](#move-a-whole-site) and never had a podcast.

## Addresses of the feeds

The feeds have the name of the podcast page in their address, `/show/` at first. When the customer publishes the page under another
name, every earlier address leads to the newest one for good (301): the page, its episodes with their transcripts, and all
feeds in every format, however often the name changes. The GUIDs of the episodes stay, so podcast apps go on without loading
anything twice. Wagtail notes the earlier names in its redirects (in the CMS under "Redirects"), which also move with a
[package](site-package.md); whoever deletes one there gives up this address. A new podcast that takes an old name gets its
address. Wagtail notes nothing while the page is offline: rename it while it is online.

```shell
.venv/bin/python manage.py feed_addresses
```

prints the feeds that everybody can read as one line of JSON, for a management site that shows them:

```json
[{"title": "My podcast", "kind": "podcast",
  "feeds": ["https://my-podcast.example.com/show/feed/podcast/mp3/rss.xml", "https://my-podcast.example.com/show/feed/podcast/mp3/atom.xml"]}]
```

`kind` is `podcast` or `blog`; a site can have several of both, or none. The first of the `feeds` is the one for podcast directories. The list is
empty as long as the podcast has no published episode with an audio, and for a [private site](#a-private-site). What is offline or closed is missing.

## Move a podcast here

After `setup_instance`, also while the site is running:

```shell
.venv/bin/python manage.py import_feed https://old-host.example.com/feed.xml
```

The command reads the feed of the old host and takes over

- subtitle, description, author, mail address, categories, type and cover of the podcast,
  as long as nobody has edited the podcast page. Its title stays as it was set up;
- for each episode the title, date, show notes, length, season, number, type and the audio
  file. The GUID stays the same, so podcast apps do not load the episode again;
- after that the chapters, transcripts and people of the episodes, see below.

Show notes keep text, simple formatting and links; pictures, players and scripts go. The
first paragraph is the text in the list of episodes. Each feed has all episodes, whatever the
format of their audio.

- `--limit 3` takes only the three newest episodes.
- `--dry-run` reads the feed, says what would happen and changes nothing.
- `--progress-json` prints a line of JSON for every step, with `name` (`feed`, `podcast`,
  `episodes`, `extras`), `state` (`running`, `ok`, `failed`), `message`, `current` and `total`.

The command can run again at any time. It never changes what an episode has, and adds the
episodes, chapters, transcripts and people that are missing, so it also goes on after a stop. It ends with an error when a file
or the cover could not be loaded; the other episodes are there then. Episodes without audio
or without a date and those that repeat a GUID are left out and named.

A stop (SIGTERM) ends a download at once, but an episode that is already being stored is
finished first. That can take minutes with a slow storage; a forced kill in this moment can
leave an audio file that no episode uses.

### Chapters, transcripts and people

- **Chapters** come from the feed (`psc:chapters`) or its JSON file (`podcast:chapters`), which
  usually has the links too. Pictures of chapters stay behind: they are only addresses at the old host.
- **Transcripts** (`podcast:transcript`): the site stores three formats, for its player, for apps
  and for its page with the text. All three are made from one file of the old host, which is the
  WebVTT if there is one, then JSON, then SRT. HTML and plain text have no times and cannot be used.
- **People** (`podcast:person`) with name, role, link and picture. The same name is the same
  person, whatever the capitals. An episode without people has those of the podcast, as the format
  says. Only hosts and guests come along, because django-cast knows no other roles.
- The names of speakers in a transcript are visible if they belong to a person of the episode;
  "Eva" is enough for "Eva Alt" if nobody else fits. The editor assigns the others under
  **More → Transcripts**.

An episode gets only a kind that it has nothing of. So the command also completes a site that
moved before it could do this, and what the customer changed stays; chapters, a transcript, all the
people of an episode or the picture of a person come back though if somebody deleted them and the
import runs again. (To hide a person use its **Visible** field.) People are part of the page, so an
episode with an unpublished draft gets them only after that is published, and one that is offline
not at all.

What cannot be loaded does not stop the move and is no error: the step `extras` ends with
`failed`, says how much is missing and names the first five cases, and the next run tries again.
After five timeouts in a row the old host gets no more questions of that kind.

### Limits

Only public addresses, 20 MB for the feed and each picture, 10 MB for a transcript, 2 MB for a
file with chapters, 512 MB (`CAST_AUDIO_UPLOAD_MAX_BYTES`) and ten minutes for an audio file. The
import of the audio stops after five timeouts in a row and when `DATA_DIR` has less than 5 GB of
free space; a file that the old host no longer has does not stop it. It writes audio
with 10 MB per second at most, block by block onto the disk, because it shares the disk with
the other instances of the host.

## Move a whole site

```shell
.venv/bin/python manage.py export_site /path/to/my-podcast.zip   # in the old site, while it is running
.venv/bin/python manage.py import_site --check /path/to/my-podcast.zip   # in a new one, after setup_instance: does it fit?
.venv/bin/python manage.py import_site /path/to/my-podcast.zip
```

One file takes everything along, podcasts and blogs, also drafts, planned episodes, comments and settings, and it does not matter
which of the two databases a site uses. [site-package.md](site-package.md) describes the file, what is not in
it, and the output of the commands for other programs.

## Login without a password

A management site can sign the customer in with a link to
`/pdcst-login/?token=<payload>.<signature>`. Both parts are base64url without padding: the
payload is JSON, the signature is Ed25519 over the ASCII text of the encoded payload.

| Field | Meaning |
|---|---|
| `aud` | has to equal `SITE_URL` |
| `exp` | end in Unix seconds, at most one minute ahead (plus 30 seconds for different clocks) |
| `jti` | random text; each one works once |
| `site_id` | has to equal `PDCST_SITE_ID`; without that variable it is not looked at |

Other fields, such as `iat` and `email`, are ignored.

The link signs in the oldest active superuser, the account that `setup_instance` created, and
leads to the CMS. `PDCST_LOGIN_PUBLIC_KEY` holds the 32 raw bytes of the public key in
standard base64. Without it the address does not exist.

`PDCST_SITE_ID` is any text that no other site ever has, such as a random UUID that the management site gives a podcast once. It keeps
two sites apart that have the same address one after the other: when the name of a removed site belongs to somebody else and a
backup brings the older site back, the links of the new owner do not open it. A copy of a site under another address gets an id of its own.

## Access for programs

The customer lets a program write drafts under **Settings → Access for programs** and can revoke this there. Nothing has to
be set up on the server. Other accounts than superusers see the page with the permission `wagtailcore.add_apitoken`, for programs of
their own. [programs.md](programs.md) describes what programs may do and how.

The reverse proxy has to let `Authorization` through and must not write it into its log. An upload can have 512 MiB
(`CAST_AUDIO_UPLOAD_MAX_BYTES`), see [Large uploads](#large-uploads).
Measured on a Mac with one worker, four threads, SQLite and an MP3 of 216 MB:

| Upload | Time | Memory of the worker | Pages and writing meanwhile |
|---|---|---|---|
| as fast as the machine | 0.3 s | 140 → 146 MB | 53 ms at most |
| 80 Mbit/s | 22 s | 147 → 152 MB | 4 to 10 ms, 46 ms at most |

An upload keeps one of the threads for as long as it takes, and each account gets one at a time.

## Run it

```shell
.venv/bin/gunicorn config.wsgi:application --bind 127.0.0.1:8000 --workers 1 --threads 4 --timeout 600 --forwarder-headers=
```

Start it in the directory of the code: `gunicorn.conf.py` there chooses the worker. The empty
`--forwarder-headers=` keeps a visitor from moving the path of a request with a `SCRIPT_NAME`
header that the reverse proxy lets through. The shared parent sets the same.

With `MEDIA_STORAGE=local` the app delivers the audio itself. Django only decides who gets which
file and writes the headers; then the worker (`packages/django-shared-parent`,
`sharedparent/files.py`) sends it in the background, and the thread is free for the next
visitor. The same holds for documents and static files. Measured with four threads and
listeners at 32 KB/s:

| Listeners | gunicorn's `gthread` | this worker |
|---:|---|---|
| 4 | no page any more | 1 ms for a page |
| 900 | – | 2 ms, 130 MB of memory plus 170 MB for the connections |

Each request asks the database first who may have the file, see
[Files of drafts](#files-of-drafts). With 1000 episodes and 10,000 image sizes that is 5 queries and
1 ms for audio, 8 queries and 2 ms for images.

A process holds at most 1000 connections (`--worker-connections`). Whoever takes nothing for
ten minutes is cut off; podcast apps go on where they stopped. If the proxy compresses answers,
leave audio out: it would lose its length and the parts of a file.

Wagtail 8.1 is not made for threads: its editor can show the text of another page when two are
opened at the same moment. `hosting/threads.py` corrects this and two smaller faults, and
`config/wsgi.py` fills Wagtail's registers before the first thread starts. A server that loads
the site another way has to call `fill_registers()` itself, as `hosting/shared.py` does.

Health check: `GET /health/` with the host name of the site answers `ok` when the database
can be read.

```shell
curl --fail -H "Host: my-podcast.example.com" http://127.0.0.1:8000/health/
```

With SQLite every worker or thread keeps its database connection open, so their number has
to be fixed, as in the command above. An ASGI server or one that starts threads on demand
would open more and more connections.

With https the session and CSRF cookies are named `__Host-sessionid` and `__Host-csrftoken`, the one of a guest of a private site `__Host-guest`.
Browsers take such a name only from the host itself, so sites below one common domain cannot
plant cookies for each other. After the change from the earlier names everybody signs in once
more.

To keep a site out of search engines, let the proxy add `X-Robots-Tag: noindex`.

### Large uploads

An audio file may have 512 MiB (`CAST_AUDIO_UPLOAD_MAX_BYTES`) and a video 2 GiB (`CAST_VIDEO_UPLOAD_MAX_BYTES` of django-cast), in the CMS and for programs. The whole file has to arrive before
the site can say that it is too large. The reverse proxy has to give a slow upload the time.

Until an upload is complete it is in `DATA_DIR/tmp/unfinished`, not in `/tmp`, which is often in memory and then counts for the memory limit of the site. From there it is moved to the media, so it needs its space
only once. With S3 it is sent from there. Each process has a directory of its own, for its user only. An upload that breaks off is removed at once, and what a killed process has left goes when the next one of the
site starts. With a disk too full for a directory the site starts anyway and uses `/tmp`.

### Memory for photos

The process that answers the visitors also scales the uploaded photos, one at a time. If it has a memory limit, set
`MALLOC_MMAP_THRESHOLD_=131072` in its environment (in the unit, not in the `.env` file, which Django reads too late), for the shared parent as
well: without it Linux gets the memory of a photo back late or not at all. Measured with a limit of 768 MB and two people who
posted 30 photos with 12 megapixels each at the same time: with the variable no more than 470 MB, and visitors of this site
waited up to eight seconds for a page while the photos were scaled. Without it a site with a process of its own was killed.

## Files of drafts

With `MEDIA_STORAGE=local` audio, video, transcripts and images are as public as the pages that show
them (`hosting/media_access.py`):

- One published page is enough: everybody gets the file, without a login and without a cookie.
  This changes at the moment when a page is published or taken offline. The address stays the same.
- Without one, only people who are logged in get it, if they may edit the page or see the file in the
  library of the CMS. All others get the same 404 as for a file that does not exist.
- A page behind a password or login (Wagtail's "Privacy") opens its files for those who may read it.
- A new file that no page shows yet counts as part of a draft. So does the new audio of a published
  episode until the change is published, and the old one after that.
- The cover for the apps, pictures of people and of accounts and all files that the database does not
  know are public at once. Documents have rules of their own in Wagtail.

What is not for everybody goes out with `Cache-Control: private, no-store`, and so does every 404.
Images are found through Wagtail's index of references. If images of published pages are missing after
content was written past Wagtail (SQL, a copied database), run `manage.py rebuild_references_index`.

With `MEDIA_STORAGE=s3` files come from the bucket, and everybody who knows an address gets the file.

An episode with a date for its publication needs `manage.py publish_scheduled`, for example every five
minutes; until it ran, the episode and its files stay closed. The command publishes everything whose date has
passed, so a run that was missed is made up for by the next one. It may run while the site does. The
episode then shows the planned date and time, on the site and in the feed, unless somebody chose another
date for it. Drafts from before django-cast's migration `0105` keep the date they have: after that update
look at the date of those that are planned already.

## A private site

A family blog, for example. Under **Settings → Private site** the customer closes the site for everybody whom they have not let in
(`hosting/private_site.py`, `hosting/guests.py`). It is off at first, nothing has to be set up on the server, and a site that never uses
it works as before, with one more query for each request.

- **The link for the family** is any address of the site with `?invite=<key>`. Whoever opens it enters a name and knocks; it allows
  nothing else. The page waits and goes on by itself when an editor has said yes. At most 20 can wait, and who was not answered
  within 30 days has to knock again. A new link ends the old one.
- **A device** that is let in gets a cookie with a random key for one year, which begins again with every visit. The database has only the
  hash. Removing a device or a person works with the next request, for files too.
- **Who is it?** Whoever knocks with the name of somebody on the list is probably that person with another device, so this person is chosen already. If several
  people have the name, the editors have to choose; the list then says which device each of them used last, and when. Names can be changed.
- **A personal link** (`/welcome/<key>/`) lets one person in without waiting, once and within a week. Only its button uses it up, because chats and mail
  programs open links on their own.
- **Editors** come in with their login for the CMS. The login page, the [login without a password](#login-without-a-password), and
  `/health/` answer everybody, so nobody can lock themselves out. Other accounts than superusers need the permission "Can change private
  site" to let people in.
- **Programs** with an access of their own still reach the editor API, and nothing else.

Everybody else gets the same page with status 403 for every address, whether there is something or not: pages, search, feeds, APIs, media,
documents, error pages. It says nothing about the site, so chats and search engines have nothing to show. Podcast apps get nothing either: a podcast
for the public cannot be private, and `feed_addresses` prints an empty list. Links in newsletters lead to the closed door, also those to unsubscribe:
switch the newsletter off first.

The door stands in front of the cache for guests. On a private site nothing comes out of the cache or gets into it, and all answers have
`Cache-Control: private` and `X-Robots-Tag: noindex`. Browsers may keep pictures but ask each time. The reverse proxy must not keep answers
against these headers. Its log has the personal links; they are used up or end after a week.

It needs `MEDIA_STORAGE=local`: everybody can load a file in a bucket who knows its address, so the CMS does not offer the switch there. What was
public before may have been stored by others. No mail tells the editors that somebody is knocking; the start page and the menu of the CMS do.

A check from outside must ask for `/health/`, because `/` answers 403.

**Going back to an earlier version opens every private site**, because that version knows no door. Take such a site offline first, or close it
in the reverse proxy. `migrate hosting 0002` deletes the switch, the people and their devices.

### A private site after a restore

A copy brings back what has changed since it was made: devices that were removed, personal links that were used, the link for the family from
before, and the switch, which may still say that the site is public. So call this after `migrate` and **before the site answers again**:

```shell
.venv/bin/python manage.py close_restored_site             # what the copy says decides
.venv/bin/python manage.py close_restored_site --private   # the site was private at last, whatever the copy says
```

- **The site was private in the copy, or had been before:** the command closes it, removes all devices, those that wait and all personal links, and makes
  a new link for the family. The people stay as names, also those who were removed after the copy. The editors come in with their login, send the new link and let everybody in
  once more, or open the site again if it was open to everybody at last.
- **It was never private in the copy:** nothing changes, and a podcast for the public stays online. The copy cannot know that the site was closed
  after it was made. If the present database is still there, look before you replace it: with a row in `hosting_siteaccess` whose `private` is true, call the command
  with `--private`. If it is lost, ask the owner.

It says in two lines what it did, without the new link, and can run as often as you like. Each time everybody has to knock again, so it does not belong into
an update. If it fails, the exit code is not 0: then do not start the site. The same holds for a copy under another address, whose personal links would work too.
The [accounts of the CMS](#accounts-after-a-restore) and the [access for programs](#access-for-programs) are not its business.

## Accounts after a restore

A copy also brings back accounts of the CMS that were removed or switched off since it was made, with their old passwords. Nobody can tell them
from the others. So call this too, after `migrate` and **before the site answers again**, on every site, public or private:

```shell
.venv/bin/python manage.py switch_off_restored_accounts
```

It switches off every account but that of the owner, the oldest active superuser, whom the [login without a password](#login-without-a-password)
signs in. It says how many, and can run again. If it fails, the exit code is not 0: then do not start the site. Whoever was signed in stays
signed in only as the owner; with another `DJANGO_SECRET_KEY` nobody does, and no access for programs works any more.

**The owner lets the others in again** in the CMS under **Settings → Users**: open the account, tick "Active", save. An account that was
removed since the copy was made is better deleted there. The passwords are those of the time of the copy, the owner's too: whoever has changed theirs since, for example
because somebody else knew it, changes it again. If the key stays the same, the same holds for accesses
for programs: one that the owner has revoked since works again until it is revoked again under **Settings → Access for programs**. "Forgotten password?" on the login page works for accounts that are switched on, if the site can send mail (`EMAIL_URL`).

## Transcripts

With access to a Voxhelm the page of an episode has the button "Generate transcript". Without it there is neither a
button nor an error. The access belongs to the host: the key and the address are only in the environment, and the CMS has no
page for them. All sites of a host can share one key.

A click only writes a line into the database. The work is done by a command that looks at everything once and ends:

```shell
.venv/bin/python manage.py run_transcripts
```

It uploads the audio, also that of a draft, hands the job to Voxhelm, looks after it in later runs and takes over the
result. Call it every minute, as the user of the site and with its variables, in the same way for a site with a
process of its own and for one of a shared parent. No other process has to run.

- **Let it finish.** A run ends within seconds, except for the one that uploads an audio: give it 30 minutes. It must not hold up
  the other sites or `publish_scheduled`. A second run of the same site ends at once.
- **A stop loses nothing.** The next run begins the upload again, and finds a job that Voxhelm already has. After three stops
  during the upload of one audio the customer has to start again.
- **Limits.** One job of a site at a time; what is above the limits of a day waits until the next one, and the page says so. A
  recording that is too long or too large is refused at once. Jobs that failed count too.
- **One new job in a run**, so a server that starts a run for one free place never gives away two. If Voxhelm's answer to a new job gets lost, nobody
  knows whether it has the job. So it counts already while it is sent, and the next runs ask for it first, also with `--no-new`;
  until that is clear no other order of the site begins.
- **The audio is replaced, or a finished transcript arrives, during a run.** The order is over then, whatever Voxhelm answers later.
- **A limit for the whole server.** `run_transcripts --no-new` looks after the running job and starts none; the page then says that it
  goes on tomorrow at the latest. One whose answer got lost has its place already and goes on. The jobs of a site since a moment are
  `SELECT count(*) FROM hosting_transcriptjob WHERE started_at >= …` (UTC).
- **Voxhelm is not there.** The order waits, and the page says so. After `CAST_VOXHELM_POLL_TIMEOUT` it ends with the
  offer to try again. Saving and publishing never wait for Voxhelm. The page has only sentences for the
  customer, the reason of a failure is in the output of the command.

Loading the site takes about two seconds of computing time and 150 MB, so ask first whether there is something to do. That
takes a millisecond with SQLite:

```sql
SELECT EXISTS (
    SELECT 1 FROM django_tasks_database_dbtaskresult
    WHERE backend_name = 'cast_transcripts'
        AND (status = 'RUNNING' OR run_after <= datetime('now') OR run_after >= '9998-01-01')
)
```

With PostgreSQL write `now()` instead of `datetime('now')`.

If nobody calls the command, orders stay "queued" and count as interrupted 15 minutes after `CAST_VOXHELM_POLL_TIMEOUT`. So watch that the
timer runs.

## Photos and videos

Without `CAST_MEDIAHELM_API_BASE` and `CAST_MEDIAHELM_API_KEY` the process that answers the visitors scales the photos, and videos stay as they were
uploaded. With both, another service on another machine does the work: it makes the sizes of every photo (JPEG, PNG, WebP, HEIC, AVIF) and a smaller video that
every browser plays. No migration is needed, and the variables can be [taken away again](#without-the-service-again) at any time.

**What leaves the server.** The whole original of every photo and video, also of drafts and of a [private site](#a-private-site), with everything that a camera
writes into it. The place is removed from photos when they are uploaded, but not from videos. Not its name or title, and nothing about pages, editors or visitors. The service deletes the original once it is converted,
and the results when the site has fetched them, at the latest after a day. Whoever runs the site for others has to tell them where that service is and who runs it.
The access belongs to the host: key and address are only in the environment, no page shows them.

Uploading and publishing only write a line into the database. The work is done by a command that ends by itself:

```shell
.venv/bin/python manage.py run_conversions
```

It sends the originals, waits a few seconds for the results of photos, stores them and ends when nothing is due within ten seconds, at the latest after five
minutes and the piece it is at. What takes longer goes on in the next run. Call it as the user of the site and with its variables, in the same way for a site with a process of
its own and for one of a shared parent. `db_worker --batch` would end after the first look, before the service has converted anything.

Loading the site takes about two seconds of computing time and 150 MB, so ask first when there is something to do. The answer is a time in Unix seconds, or
nothing. With SQLite (3.38 or later):

```sql
SELECT min(unixepoch(CASE WHEN run_after < '9998-01-01' THEN run_after ELSE enqueued_at END))
FROM django_tasks_database_dbtaskresult
WHERE backend_name = 'cast_conversions' AND status = 'READY'
```

With PostgreSQL write `extract(epoch FROM min(CASE … END))` instead of `min(unixepoch(CASE … END))`.

- **Until the results are there** visitors see the photo or video as it was uploaded; in the place of a HEIC, which not every browser can show, a small preview.
- **The service is not there, or full.** Uploading, saving and publishing go on. The orders stay in `cast_conversionjob` with the state `waiting` or `running`
  and are tried again every two minutes. So watch the age of the oldest (`created_at`).
- **A stop loses nothing.** On SIGTERM the command ends its present step, which can take some seconds. After a kill the orders go on ten minutes later.
- **Memory.** The files go through the disk (`DATA_DIR/tmp/unfinished`), so 512 MB are enough; the command still scales the few photos itself that the service does not
  take, such as a PNG that has to stay one.
- **Who may see the results** follows from the pages, as for the originals, see [Files of drafts](#files-of-drafts). On a private site nobody else gets them.
- **Older photos** get their missing sizes when somebody opens a page with them. Older videos stay as they are until somebody presses "Convert again" on the page
  of the video. `manage.py convert_videos` orders all of them at once.

### Without the service again

Take the variables away and restart. New photos get their sizes from the site itself again, and what was converted stays. A photo that was still waiting does not get them by itself:
visitors go on seeing the original. `manage.py sync_renditions` makes the missing sizes of all posts, one photo after the other. The open orders do no harm and go on when the
variables come back.

## Many sites on one machine

A process of its own takes about 130 MB per site. `packages/django-shared-parent` starts the
sites as copies of one warm parent process instead: about 17 MB for a site that was just
opened, 50 MB after a hundred different pages, nothing for one that nobody visits. The user,
directory and variables of a site stay the same, so a site can move from one way to the other
at any time. Its README describes the unit, the records and what a taken-over site cannot do.

For the parent, prepare the data directory of an empty site once per release, with
`SITE_URL=https://template.invalid`: `migrate` and `setup_instance` as above. The parent gets
the variables of this site and `DJANGO_SETTINGS_MODULE=config.settings`; its options are
`--project hosting.shared` and the directories. `hosting/shared.py` lists the settings that may
differ between the sites of a parent. SQLite and the same `MEDIA_STORAGE` for all are required;
a site with a PostgreSQL database needs a process of its own.

- **Pages for guests** live in the memory of a site and are gone when it sleeps. The first
  visitor after that waits about 50 ms, the next ones get finished pages again.
- **S3:** django-storages opens a session for each thread, about 20 MB each. Before sites with
  S3 share a parent, let the threads of a process share one session.

## Update, change, remove

- **New release:** `collectstatic` once, then `migrate` and a restart for each instance.
- **New address or language:** change the variable, run `setup_instance` again with the same
  arguments, restart.
- **Restore:** stop the service and any running `import_feed` or `run_conversions`, delete `db.sqlite3-wal` and
  `db.sqlite3-shm`, put the copy in place, run `migrate`, [`close_restored_site`](#a-private-site-after-a-restore) and
  [`switch_off_restored_accounts`](#accounts-after-a-restore), execute `DELETE FROM cast_conversionjob`, and start the service again. The orders in that table are
  those of the site at the time of the copy; the photos are ordered again when somebody opens their page (a minute after the last order at the earliest). A video that was waiting then is not: visitors
  get it as it was uploaded, and its page in the CMS says "waiting" until somebody cancels the conversion there and starts it again. An old WAL file next to the copy damages it.
- **Backup:** `DATA_DIR` without `cache`, `tmp` and `import.tmp`. The last two have the unfinished files of uploads, exports and
  imports, and one that grows while it is copied can spoil the backup. Copy a running SQLite database with
  `sqlite3 db.sqlite3 ".backup copy.sqlite3"`, not as a file. A PostgreSQL database
  (`pg_dump`) and the files under `S3_PREFIX` need a backup of their own.
- **Remove:** stop the service, then delete `DATA_DIR` and, if used, the PostgreSQL
  database and the `S3_PREFIX` folder.
