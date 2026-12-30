# Changelog

## Unreleased

- Uploads wait in `DATA_DIR/tmp/unfinished` until they are complete, no longer in the temporary directory of the system. Where `/tmp` is in memory, a video of 595 MB
  brought a site to its memory limit and ended it. Each process has a directory of its own there, and the next start removes what a killed one has left. A finished file is
  moved to the media instead of copied. `run_conversions` does the same. Backups leave `DATA_DIR/tmp` out already. `sharedparent` calls the new optional function `begin` of a project
  in each site. No new setting, no `migrate`. See "Large uploads" in `docs/deployment.md`.
- With access to a Mediahelm (`CAST_MEDIAHELM_API_BASE`, `CAST_MEDIAHELM_API_KEY`) another machine makes the sizes of the photos and converts the videos,
  no longer the process that answers the visitors. The new command `run_conversions` sends and fetches the files; call it as soon as a site has something to do.
  Without the two variables everything stays as it was. The originals of all photos and videos leave the server for it, also those of drafts and private sites. After a restore
  empty `cast_conversionjob` before the site answers again. No `migrate`, no `collectstatic`. The question whether `run_transcripts` has something to do now
  has to name its queue, because there are two. To go back, take the variables away, or change the code: databases stay as they are. With a server that still asks the
  old question, execute `DELETE FROM django_tasks_database_dbtaskresult WHERE backend_name = 'cast_conversions'`. See "Photos and videos" in `docs/deployment.md`.
- django-cast of 2026-12-30, afternoon: 30 photos with 12 megapixels in **Post photos** no longer bring a site to the end of its memory. A
  process scales one photo at a time. With a limit of 768 MB this needs `MALLOC_MMAP_THRESHOLD_=131072` in the environment of the process as
  well, see "Memory for photos" in `docs/deployment.md`. In Safari on a computer a click on "Publish" is no longer lost while photos are uploading. No
  `migrate`, but `collectstatic`.
- The login from the management site works only for the site that the link was made for. When the name of a removed podcast went to
  somebody else and a backup brought the older one back, the links of the new owner opened it. `PDCST_SITE_ID` says which site this is, and
  the link has to name it (`site_id`); without the variable everything stays as it was. See "Login without a password" in `docs/deployment.md`.
- A site can be private, for a family blog. Under "Settings → Private site" the customer closes it: nobody gets anything any more, no
  page, picture, feed or title, except for the editors and the people they let in. These need no account and no password. They open
  a link from the family group, enter their name and knock; one yes, and their device is known for a year from its last visit. People and devices can
  be removed one by one, with effect at once, and people can get another name. If several people have the name of somebody who knocks,
  nobody is chosen in advance, and the device and the last visit of each tell them apart. A personal link lets somebody in without knocking, once and within a week; a newer one
  ends it, also when both are used at the same moment. Off at first; a
  public site works as before. Needs `migrate` (`hosting.0003`) and `collectstatic`. A private site stays private in a package of
  `export_site`; its guests, their devices and links are not in it. `import_site`, also with `--check`,
  refuses a site that already has some (`not_new`), because it would remove them. Older versions refuse packages of this one. Not with
  `MEDIA_STORAGE=s3`. **An earlier version shows a private site to everybody**: take it offline before going back. See "A private site" in `docs/deployment.md`.
- After a restore the new command `switch_off_restored_accounts` switches off every account of the CMS but that of the owner, because the copy
  brings back editors who were removed since, with their passwords. The owner switches the others on again under "Settings → Users". Call it after
  `migrate` and before the site answers again. See "Accounts after a restore" in `docs/deployment.md`.
- After a restore the new command `close_restored_site` closes a site that was private, removes all devices and personal links and makes a new
  link for the family, because the copy brings back what was removed since. Call it after `migrate` and before the site answers again;
  sites that were never private stay as they are. See "A private site after a restore" in `docs/deployment.md`.
- **Post photos** in the menu of the CMS makes a post of many photos at once, in a few taps on a phone, and galleries in the editor
  take several photos at once. django-cast of 2026-12-30: needs `migrate` (`cast.0111` to `cast.0114`) and `collectstatic`. **To go
  back to the version before**, only change the code and leave the database as it is: it runs with the newer tables. Do not undo the migrations, because
  until the code is changed too, pages and feeds would answer 500. Once the version before is running, execute `DELETE FROM cast_uploadreceipt;`. The table only keeps
  a photo or post from being stored twice, but with its rows that version cannot delete the photos, posts and accounts they belong to. A copy made with this
  version brings the rows back when it is restored. To go back further, change the code first too, then run the `migrate cast …` of the older
  entries with the code of this version, not with the one in between: that one does not know `cast.0111` to `cast.0114`, leaves them recorded, and the way
  forward breaks. Nothing of what the page remembers about uploads is in the package of `export_site`.
- Converted videos follow the pages with the video, like the uploaded files; without this those of drafts and of pages behind a
  login would be public. The sites still convert none. A picture whose upload in the CMS is not finished has no address any more. A
  test finds new kinds of files after an update of django-cast or Wagtail.
- **Programs have to say which recording a transcript belongs to**: `audio` and `base_files_revision`, the `id` and the new
  `files_revision` of the audio from the answers of the API. If the episode has another recording by then, the answer is `409`
  `audio_changed`. Before, a request that was sent twice, or one that arrived while somebody chose another audio, put the transcript
  at the wrong recording. Chapters can be sent with `base_files_revision` too. See `docs/programs.md`.
- When the audio of an episode is replaced, the CMS says that the finished transcript and the chapters were made from the recording before, and
  asks whether to make or upload new ones or to keep them. Visitors get them as before until then. Nothing that is there already is marked.
  Programs see it in `chaptermarks_outdated_since`, `transcript_outdated_since` and `outdated_since`, see `docs/programs.md`.
- A transcript that is being generated stays ended when somebody replaces the audio while `run_transcripts` waits for
  Voxhelm. The late answer brought the order back, and the words of the old recording ended up at the new one.
- `run_transcripts` hands over one new job at most, as the limit for the whole server assumes. A job whose answer got lost counts at once, keeps
  its place and is asked for first, also with `--no-new`. No migration.
- `import_site`, also with `--check`, refuses a site with an access for programs (`not_new`). It deleted the access without a word.
- Programs can write drafts. Under "Settings → Access for programs" the customer creates an access for each program, sees when it
  was used last and revokes it. The key is shown once and stored only as a hash. It works for `/api/editor/` alone, with the
  rights of its account at most, and never publishes, plans or deletes or changes what is online or planned. Audio,
  chapters and finished transcripts can be sent; `docs/programs.md` describes it. Requests to `/api/editor/` without a login
  now end with 401 instead of 403. Nothing of it is in the package of `export_site`.
- django-cast of 2026-12-29, evening. Needs `migrate` (`cast.0110`, a table for converted videos that stays empty here) and
  `collectstatic`. Photos of iPhones (HEIC) and HDR photos can be uploaded, covers in lists are small, and the audio player
  fits on narrow phones. To go back to an earlier version, change the code and then run `migrate cast 0109`
  with the code of the newest version that the database has seen (see **Post photos** above).
- A podcast can get another name without losing its subscribers. The earlier addresses of all its feeds and of the
  transcripts lead to the new ones for good, also after several changes, as those of its pages did already; they ended with 404.
  The new command `feed_addresses` prints the feeds that are really public as JSON. No migration; it also
  works for podcasts that were renamed before.
- `import_site`, also with `--check`, refuses a site whose theme, newsletter, transcripts or collections somebody has
  already set up (`not_new`). It took such a site for new and replaced the settings. Rows with defaults that a look at the CMS leaves
  behind do no harm.
- `import_site` makes the smaller versions of the pictures at its end, so the first visitors do not load them in full size. If one
  fails, the import is valid and a note says so. `sync_renditions` by hand is no longer needed.
- `export_site` leaves a file alone that is already beside the package with the ending `.part`. It deleted such a file, or
  wrote over it on another disk.
- Transcripts at the click of a button, made by a Voxhelm of the host. The click only queues the order; the new command
  `run_transcripts`, which the server calls every minute for sites with something to do, uploads the audio and takes over
  the result. No worker process, nothing is lost by a restart. One job per site at a time, five transcripts and
  eight hours of audio a day, four hours at most for one recording; what is above waits for the next day, and the page of the episode
  says when it goes on, also when Voxhelm cannot be reached. Without `CAST_VOXHELM_API_BASE` and `CAST_VOXHELM_API_KEY` there is
  no button. The key and the address appear nowhere in the CMS, and its page for the settings of Voxhelm is gone, not
  only from the menu. The names of the speakers are in the WebVTT file too. New dependency `django-tasks-db`. Needs
  `migrate` (`cast.0109`, `hosting.0002` and the table of `django_tasks_db`) and new steps on the server: see "Transcripts" in
  `docs/deployment.md`.
- The start page of the CMS says what Apple Podcasts and Spotify still need: cover, category, description, email address
  and a first episode, each with a link to its field. When everything is there, it shows the address of the feed with a
  button to copy it, and how to submit the podcast. With `ACCOUNT_URL` it also leads back to the account of the customer.
- Imprint and privacy policy: `setup_instance` creates both as empty drafts in a new site, the start page of the CMS
  asks for them, and once published they are linked at the bottom of every page in all themes. The site writes no legal
  text. In a site that exists already, add a "Page in the footer" below the start page.
- New podcasts start without comments; they can be switched on for the podcast and for every episode. Existing ones
  stay as they are.
- The menu of the CMS no longer has workflows, groups, sites and Voxhelm. "Submit to Moderators approval" is only
  offered to people who may not publish themselves.
- Needs `migrate` (`hosting.0001`). Packages of `export_site` have a new file `hosting.footerpage`.
- django-cast of 2026-12-29. Every feed has all episodes, each with the file there is: one with an M4A was missing in the
  MP3 feed, which is the one that Apple Podcasts and Spotify get. Addresses and GUIDs stay. The show notes in the feed
  are only the text of the episode, and `itunes:explicit` says `true` or `false`. A new audio has one field for its
  file, whatever the format, and an error shows at once, also on a phone. The feed names only transcripts that exist.
  Needs `migrate` (up to `cast.0108`; `cast.0106` copies the images of galleries to a new table) and `collectstatic`.
- A whole site fits into one file: `export_site` writes it while the site is running, `import_site` puts it into a new
  site. It holds pages with drafts, versions and planned episodes, audio, images, transcripts, chapters, people,
  comments, newsletter, theme and settings, but no passwords and keys. It works between SQLite and PostgreSQL in both
  directions, and a damaged or incomplete file is refused before anything changes. `import_site --check` says whether a
  package fits (version, theme, free space, checksums, content) and writes nothing. Podcasts, blogs and sites with only a
  blog move, also between a local address such as `http://127.0.0.1:8123` and `https`. When other apps of the
  project store something that stays behind, the export says so. Unfinished files are only in `DATA_DIR/tmp`: leave it out
  of backups. `docs/site-package.md` describes the file and the output for programs that call the commands. No migration.
- `setup_instance`, and with it every update of a site, leaves a site alone that has a blog and no podcast. It would have
  added an empty podcast and led the start page to it. The shared parent can be warmed up with such a site too.
- Nothing typed last is lost any more when somebody saves an episode right after the last key, for example with
  Ctrl+S or Cmd+S. Wagtail's text editor gives the text to the form a quarter of a second later; now saving waits for
  that (`hosting/static/hosting/autosave.js`).
- An audio needs a file. A click on "Upload" without one was accepted, and the episode went online without sound
  and without a place in the feed.
- The login page offers "Forgotten password?" only when the site can send mail (`EMAIL_URL`). Without it the page said
  that a link was on its way, but none ever came.
- The answer to a login link that has expired or was used before is in the language of the site.
- A request for a part of a media file with a senselessly long number gets the whole file instead of an error, and
  parts of files can also be sent by servers that do without `sendfile`.
- Two more themes to choose from: Svelte (`svelte`) and Web Components (`webcomponents`). Bootstrap 5, Vue and React
  now come from their `main` branches as well, in their new design. All five have German texts and show the name of
  the podcast's author. A site keeps its theme; one with Vue or React looks different after the update. No migration.
- The themes from 2026-12-29: React shows the pause sign after a jump in Safari, the Web Components list does not
  jump any more when its fonts are late and its player works in Safari, posts with galleries stay inside the page
  there, phones get smaller pictures, and a page keeps working with a broken picture or a deleted audio file.
  The page with the feeds names only formats that have episodes. No migration.
- An episode with a date for its publication shows that date on the site and in the feed when it goes online.
  It had the date on which its draft was started, so podcast apps sorted it below older episodes. A date that
  somebody chose stays, and so do the dates and GUIDs of everything published. Drafts from before this release
  keep their date: check it if they are planned already. Needs django-cast's migration `0105`, which adds an
  empty column; the previous release runs with it. The audio player speaks the language of the page.
- "Publish" and "Save draft" on a new episode no longer end with an error about its slug when somebody clicks while
  Wagtail saves the new page by itself. The click waits for that (`hosting/static/hosting/autosave.js`).
- `import_feed` no longer gives up at five episodes in a row whose files the old host has lost: the older
  episodes behind them never came, however often it ran. Only five timeouts in a row stop it now.
- `setup_instance`, and with it every update of a site, no longer fails when somebody deleted the podcast page:
  the page is created again, without episodes.
- `podcast-feed-reader` reads dates with a colon in the time zone (`+01:00`) right. They were taken for UTC.
- Many sites under the shared parent that are visited at the same moment no longer keep each other waiting. Behind a
  proxy each site kept its place two seconds longer than needed, so more than 20 visited sites
  had waits of many seconds although the processors had nothing to do. Whoever waits longer than ten seconds for a
  place (`--patience`), or for a site that breaks down, now gets a 503 with `Retry-After` instead of waiting without end.
- Audio, video, transcripts and images of drafts are no longer open to everybody who knows the
  address. With files on the local disk only the editors get them until a page with them is
  published; everything published stays open as before (`docs/deployment.md`, "Files of drafts").
- `import_feed` takes over chapters, transcripts and people (`docs/deployment.md`, "Chapters,
  transcripts and people"). Run it again to complete a podcast that moved before. What cannot be
  loaded is named in the new step `extras` and does not stop the move.
- `podcast-feed-reader` reads chapters, transcripts and people of an episode (`chapters`,
  `chapters_url`, `transcripts`, `people`, `read_chapters`). An episode without people of its own
  has those of the podcast.
- A `SCRIPT_NAME` header of a visitor has no effect under the shared parent, even if the reverse
  proxy lets it through. Start gunicorn with `--forwarder-headers=` for the same in a service of
  its own (`docs/deployment.md`).
- The cover of the podcast can be uploaded on its page in the CMS, in a window that explains
  Apple's rules, and its categories come from Apple's list instead of JSON. Stored
  categories and the feed stay the same.
- The menu of the CMS shows pages, images, audio and settings. Everything else is below
  "More", nothing is gone.
- The window for an audio has tabs for searching and uploading.
- Slow listeners no longer hold up the site. With files on the local disk every download kept one of
  the few threads until its end; now the server sends files in the background, in a service of its own
  (`gunicorn.conf.py` chooses the worker, so start gunicorn without `--worker-class`) and under the
  shared parent. Addresses, byte ranges and access rules are the same.
- Several people can work in the CMS of a site with threads at the same moment. Until now the
  editor could show, and then save, the text of another page; a draft being saved could let an
  empty required field through. `hosting/threads.py` corrects Wagtail 8.1 for this.
- `packages/django-shared-parent` runs many sites from one warm parent process: each site is a
  copy with its own user, files and limits, sleeps without visitors and wakes in about 50 ms.
  `hosting/shared.py` says what may differ between the sites (`docs/deployment.md`, "Many
  sites on one machine").
- With https the session and CSRF cookies have `__Host-` names: another site below the same
  domain can no longer plant cookies that sign the editor out. Everybody signs in once more.
- Pages show the author of the podcast instead of the login of the account. A new podcast
  starts with its title as the author, an imported one with the author of its feed.
- The audio of an episode is chosen only once, in a window that also uploads it. The player
  on the page follows this choice.
- "Publish" is the visible button of the editor, and new episodes are not marked as explicit
  unless the podcast is.
- The CMS of a German site is German, with the texts from django-cast. Its migration `0104`
  changes no data.
- `packages/wagtail-guestcache` keeps finished pages in memory for visitors who are not logged
  in. Database triggers (SQLite and PostgreSQL) empty it with every change of the content.
  Instances use it unless `GUESTCACHE=false`; `migrate` creates the triggers, and
  the previous release runs with them.
- The start page of the CMS leads to the first episode.
- Pages of the Bootstrap 5 theme are German on a German site, and the list of episodes has a
  title in the browser.
- The player fits on a phone also for episodes that are longer than an hour, from 320 pixels
  on (`CAST_AUDIO_PLAYER_COMPACT_ON_PHONES` of django-cast).
- `import_feed` counts the episodes of an earlier run in its progress and writes the audio to
  the local disk only once, with 10 MB per second at most, so that a long import does not slow
  down the other sites of the host.
- `import_feed` moves a podcast here from the feed of its old host, with audio, cover and
  unchanged GUIDs. It can run again and goes on after a stop.
- `/pdcst-login/` signs the editor in with a signed link that works once and for one minute
  (`PDCST_LOGIN_PUBLIC_KEY`).
- Episodes with umlauts in the title no longer get an address that breaks the feed.
- `packages/podcast-feed-reader` fetches and reads the podcast feeds of other hosts, with
  protection against internal addresses, huge files and hostile XML.
- Rebuilt from scratch: one podcast per instance on current django-cast, Wagtail 8.1 and
  Django 6.1. The code of 2022 with its Ansible, FastDeploy and Poetry files is gone; there
  is no upgrade path from it.
- All settings of an instance come from environment variables: address, database (SQLite or
  PostgreSQL), media (local or S3), secrets, language and mail (`docs/deployment.md`).
- `setup_instance` sets up an empty instance with title, theme, podcast page and editor
  account, and can safely run again.
- Themes: Bootstrap 5, Vue, React, Bootstrap 4 and plain HTML.
- Media addresses in feeds are complete, also for files on the local disk, and local audio
  can be played from any position (byte ranges).
- SQLite runs in WAL mode with `IMMEDIATE` transactions, so concurrent comments wait instead
  of failing. Connections stay open, a power cut loses no confirmed comment
  (`synchronous=FULL`), and the WAL file shrinks again after a long read.
