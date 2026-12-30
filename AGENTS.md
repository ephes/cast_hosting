# Repository guidelines

- One Django project for one podcast per instance. Everything that differs between
  instances is an environment variable, documented in `docs/deployment.md`.
- `config/` holds settings and URLs, `hosting/` the little code of its own: the
  `setup_instance`, `import_feed`, `export_site`, `import_site`, `feed_addresses`, `run_transcripts`, `run_conversions`, `close_restored_site` and `switch_off_restored_accounts` commands, the login from the management site,
  the way from old addresses of a renamed podcast to the new ones (`addresses.py`), feed addresses for local media, media delivery and who may have which file (`media_access.py`),
  where a process keeps unfinished files, so that no upload is in memory (`unfinished.py`),
  what makes the CMS simpler for customers (`episodes.py`, `themes.py`, `wagtail_hooks.py`),
  pages like an imprint and their links in every theme (`models.py`, `footer.py`),
  transcripts by a Voxhelm of the host (`transcripts.py`), whose key and address no page, error or log may show,
  the access for programs that write drafts through django-cast's editor API (`program_access.py`),
  the door of a private site (`private_site.py`) and the page of the CMS for it (`guests.py`), and nothing else,
  and the corrections of Wagtail for threads (`threads.py`) and for its autosave
  (`static/hosting/autosave.js`). Podcast features belong into
  django-cast, looks into the theme packages.
- `packages/podcast-feed-reader` reads feeds without Django and also runs in other projects
  on Python 3.13. It is the only way to fetch an address that a stranger entered.
- `packages/wagtail-guestcache` keeps pages for guests in memory. It works for any Wagtail site
  and must not import django-cast; its names are in `presets.py`. Changes need `just
  test-postgres` too. When in doubt whether an answer is the same for everybody, do not keep it.
- `packages/django-shared-parent` runs many sites from one parent process. It holds the separation of
  the customers: every change needs its tests, which run as root in a virtual machine (its README), and
  a new setting that differs between sites needs an entry in `hosting/shared.py`.
- Sites run with threads, Wagtail's CMS is not made for them. `hosting/threads.py` corrects it; after
  every update of Wagtail `tests/test_threads.py` says which correction can go or no longer works.
- Audio, documents and static files leave through `sharedparent/files.py`, which builds on the inside of
  gunicorn's threaded worker: `tests/test_downloads.py` has to pass after every update of gunicorn. Answer
  with an open file (`FileResponse`), never with a generator that reads it, which would keep a thread.
- On a private site strangers get nothing, not even a title. A view that shall answer them too needs a place in `FOR_STRANGERS`
  (`hosting/private_site.py`) and must show nothing of the site. `tests/test_private_site.py` walks through all routes in all themes, and
  has to learn new kinds of parameters.
- `docs/site-package.md` is the format of the package with a whole site, which other programs read too
  (`package_format.py`, `site_export.py`, `site_import.py`). After an update of django-cast or Wagtail
  `tests/test_site_package.py` finds new models: decide whether they go into the package. Changes need `just test-postgres`.
- After an update of django-cast or Wagtail `tests/test_media_access.py` finds new kinds of files: decide in `media_access.py`
  who may load them.
- After an update of django-cast `tests/test_program_access.py` finds new ways to write in the editor API: a program may only
  change drafts, so each needs a place in its tables.
- This repository is public: no customer names, host details or secrets in code, tests,
  docs or commit messages. Test media is generated, never copied from other podcasts.
- `just check` (Ruff and tests) has to pass before a push. Tests of the CMS upload need
  `ffprobe`.
- django-cast comes from its `develop` branch; `uv.lock` pins the commit. Take a newer one
  with `uv lock --upgrade-package django-cast`.
- Trunk-based: work goes to `main` in small commits. Update docs and the `Unreleased`
  section of `CHANGELOG.md` in the same change.
