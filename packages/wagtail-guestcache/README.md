# wagtail-guestcache

Keeps the finished pages of a Wagtail site in the memory of each server process and hands them to
visitors who are not logged in. SQLite and PostgreSQL (with psycopg 3), WSGI, no further dependencies.

- **Nothing about a visitor can get into a shared page.** A page for guests is rendered from a request of
  its own without cookies, referrer, browser, language, address and unknown parameters. The key of the page
  is everything that is left of the request.
- **The database empties the cache.** Triggers report each change of the content when it is committed: from
  the CMS, the Django admin, `update()`, a cron job, a task worker or SQL by hand. All processes see it, and
  no request that begins after the commit gets the old page.
- **What nobody listed is not cached.** An unknown cookie, header or parameter, a view that is not on the
  list, an answer that sets a cookie or says `private`: all these go to Django as if this package were not
  there.

```toml
wagtail-guestcache = { git = "https://github.com/ephes/cast_hosting", subdirectory = "packages/wagtail-guestcache" }
```

## Settings

```python
INSTALLED_APPS += ["guestcache"]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "guestcache.middleware.GuestCache",  # before everything that looks at the visitor
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "guestcache.csrf.GuestCsrf",  # instead of django.middleware.csrf.CsrfViewMiddleware
    ...,
]
TEMPLATES[0]["OPTIONS"]["context_processors"].append("guestcache.csrf.no_token")

GUESTCACHE = {"ENABLED": env.bool("DJANGO_GUESTCACHE", default=True)}
```

Then run `migrate`: it creates the triggers, and checks them after every later migration. While one is
missing the cache stays off and says so in the log.

`ENABLED: False` is the way back. Then the middleware is not loaded and `GuestCsrf` works like Django's.
The triggers stay. On PostgreSQL they do no harm, also for older code: they send a notification that nobody
hears. On SQLite leave `guestcache` in `INSTALLED_APPS`: it takes the triggers away before each migration,
because SQLite refuses to rebuild a table that a trigger of another table mentions.

| Name | Default | Meaning |
|---|---|---|
| `ENABLED` | `True` | |
| `TTL` | 4 hours | Longest time a page is kept without any change. |
| `MAX_BYTES` | 32 MB | Per server process, for packed pages. The page that was not used for the longest time goes first. |
| `REPORT_SECONDS` | 15 minutes | How often each process logs its counters (logger `guestcache`, level `INFO`), 0 for never. |
| `VIEWS` | `wagtail_serve` | Names of the views whose answer is the same for every guest. |
| `PARAMS` | `page` | Query parameters that these views know. |
| `EMPTY_PARAMS` | `q`, `query`, `search` | Parameters that only an empty value makes harmless. |
| `IGNORED_PARAMS` | `utm_*`, `fbclid`, … | Removed before the page renders. |
| `IGNORED_COOKIES` | CSRF cookie | Any other cookie means: not a guest. Add those of your analytics script. |
| `HEADERS` | none | Request headers that change the page, with the values worth keeping, as in `{"HTTP_HX_REQUEST": {"true"}}`. |
| `IGNORED_HEADERS` | the usual ones | Headers that do not change the page. |
| `IGNORED_TABLES` | sessions, drafts, logs, … | Tables that no page shows. Every other table empties the cache. |
| `IGNORED_INSERTS` | renditions, embeds | Tables that pages fill while they render. Changed and removed rows empty the cache. |
| `IGNORED_COLUMNS` | drafts, locks | Columns that no page shows. |
| `PAGE_TABLES` | none | Tables whose rows belong to one page, with an SQL expression for its id. |

Sets and dictionaries extend the defaults. A name with `*` at its end stands for all that begin with it.
A forgotten entry makes the site slower, never wrong; **a wrong one in `VIEWS`, `IGNORED_*` or
`PAGE_TABLES` can show old or foreign content.**

### django-cast

`guestcache.presets.DJANGO_CAST` has the views, parameters and tables of django-cast. Its feed cache has to
be off, and comment forms have to live longer than a page in the cache:

```python
from guestcache.presets import DJANGO_CAST

GUESTCACHE = {**DJANGO_CAST, "ENABLED": env.bool("DJANGO_GUESTCACHE", default=True)}
COMMENTS_TIMEOUT = 24 * 60 * 60
if GUESTCACHE["ENABLED"]:
    CACHES["feeds"] = {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}
    CACHE_MIDDLEWARE_ALIAS = "feeds"
```

## Which views may be on the list

The answer must be the same for every visitor without a cookie. A visitor gets a page of their own, rendered a
second time, and nothing is kept, if the answer sets a cookie, says `private`, `no-store` or `no-cache`, or names
in `Vary` a header that the visitor sent. Exempt are `Cookie`, `Accept-Encoding`, the names in `HEADERS`, and
`Accept-Language` with Django's `LocaleMiddleware`: then each language has its own page. Pages that
differ by address, browser or chance (tests with variants, personal greetings) do not belong on the list.
Access rules by address or password in front of the site (Basic Auth) have to be in the reverse proxy.

## Forms

A shared page has no CSRF token. `GuestCsrf` accepts a form without one if the visitor is not logged in and
the browser says that the form comes from the same site: `Sec-Fetch-Site: same-origin`, or a matching
`Origin` from older browsers. Browsers send the first one only over https and to localhost. Everybody else
needs the token as before: whoever is logged in, and browsers that say nothing.

## What visitors notice

- A link that a page builds from the referrer or from unknown parameters loses them. In django-cast the link
  from a post back to the list leads to its first page.
- Pages carry an `ETag`. Browsers ask each time and get a short `304` if nothing has changed.
- `If-Modified-Since` alone never gives a `304`, because the date of a feed does not move when an old entry
  changes.
- `Cache-Control: no-cache` on every shared answer, also where the view allowed some minutes: a page that was
  taken away shall be gone from browsers, too.
- `X-Guestcache: hit` or `miss` on answers for guests; no such header means that Django answered as always.

## Limits

- Each process has its own pages. A new page is rendered once per process, and a restart begins empty. So a
  deploy with new templates needs no further step.
- PostgreSQL: one more connection per process, directly or through a pooler in session mode. One short
  question to the database per request of a guest, also for pages from the cache.
- Only the database `default` is watched. A file that changes in the storage without its row in the database
  is noticed after `TTL`.
- Restoring a dump into the running database (`pg_restore --clean`) fires no triggers: restart the site. The
  same goes for a replaced SQLite file; the cache notices it and stays off until then. In WAL mode SQLite
  itself demands that the site is stopped before.
- `PAGE_TABLES` is right only if nothing else shows these rows. A list of the latest comments on other pages
  would stay old until `TTL`.

## Tests

`just test` in the root of the repository runs them on SQLite, `just test-postgres` on a PostgreSQL server
of its own.
