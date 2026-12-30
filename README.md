# cast_hosting

The podcast site that every customer of a [django-cast](https://github.com/ephes/django-cast)
hosting gets: one installation holds exactly one podcast. The code is the same for
everyone, all differences come from environment variables, and one command sets up
an empty instance.

- Podcast page, episodes, comments and feeds from django-cast, edited in the Wagtail CMS
- Themes: Bootstrap 5 (default), Vue, React, Svelte, Web Components, Bootstrap 4 and plain HTML,
  all in English and German
- SQLite or PostgreSQL, media on the local disk or in an S3 bucket
- A process for each site, or many sites from one warm parent process
  ([docs/deployment.md](docs/deployment.md#many-sites-on-one-machine))

## Try it

You need [uv](https://docs.astral.sh/uv/), [just](https://just.systems/) and
[ffmpeg](https://ffmpeg.org/) (its `ffprobe` reads the length of uploaded audio).

```shell
cp .env.example .env
just install
just manage migrate
echo "a-long-password" | uv run python manage.py setup_instance --title "My podcast" --username editor --password-stdin
just dev
```

The site is at <http://localhost:8000/>, the CMS at <http://localhost:8000/cms/>.

## Post an episode

The start page of the CMS explains the steps (only for superusers).

1. **Create episode**, also under **Pages → your podcast → Add child page → Episode**, and
   enter a title.
2. **Podcast audio → Choose an audio item**: upload the file in this window, or choose one
   that is there. The feed and the player on the page both use it; the player follows when
   you choose another audio.
3. Write a short text under **Body**.
4. **Publish**. The feed at `/show/feed/podcast/mp3/rss.xml` has the episode at once (with
   `GUESTCACHE=false` after up to five minutes). It has all episodes, also those with an M4A, Ogg or
   Opus file, and is the address for Apple Podcasts and Spotify.

Below the steps, **Ready for Apple and Spotify** lists what is still missing, with links to the fields. When
nothing is, it shows the address of the feed and how to submit it.

A new site has two empty drafts, imprint and privacy policy. Write your text and publish them: all pages then link to
them at the bottom. More such pages are **Page in the footer** below the start page.

The name next to the date is the **Author** of the podcast page, or its title when the field
is empty.

The theme is under **Settings → Template base directory**. To look at another one first, add `?theme=svelte`
to the address of the podcast. With Vue, React and Svelte the links of the page keep it.

## Post photos

**Post photos** in the menu makes a post of many photos at once, also on a phone: choose the photos, write a few words, publish.

## A site for the family alone

Under **Settings → Private site** you close the site for everybody whom you have not let in. You send one link to your family group.
Grandma taps on it, enters her name and knocks; you say yes once under **Private site**, and from then on every link opens at once for
her. The page lists all people and their devices, and you can remove each of them. If two have the same name, change one of the names. If knocking does not work, make a personal link, which
lets one person in without waiting, once. Podcast apps get nothing from a private site. [More about it](docs/deployment.md#a-private-site)

## Let a program write drafts

A program that prepares episodes can put them on the site with audio, chapters, transcript and texts. Under **Settings →
Access for programs** enter its name and choose **Create access**. The page shows a key, only this once: copy it into the program.

The program can create and change drafts. It cannot publish, plan or delete anything or change what is online or planned;
you look at the draft and publish it. The list shows when each program was here last. **Revoke** ends its access at once, its
drafts stay. If the site has several accounts, you choose one, and the program may do no more than this account.

For those who write such programs: [docs/programs.md](docs/programs.md).

## Move a podcast here

```shell
just manage import_feed https://old-host.example.com/feed.xml --limit 3
```

This copies texts, cover, episodes, audio, chapters, transcripts and people from the feed of
the old host and keeps the GUIDs. [More about it](docs/deployment.md#move-a-podcast-here)

A whole site goes from one installation to another, also between SQLite and PostgreSQL, in one file:
`export_site` and `import_site` ([docs/site-package.md](docs/site-package.md)).

## Run it for customers

[docs/deployment.md](docs/deployment.md) lists all variables and the commands to set
up, update and move an instance.

## Development

`just check` runs Ruff and the tests. The tests use SQLite in memory; set
`DATABASE_URL=postgres://…` to run them on a PostgreSQL server.
