# Changelog

## Unreleased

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
  of failing.
