# podcast-feed-reader

Fetches a podcast feed from an address that a stranger typed in, and reads what a move to
another host needs. No Django; the only dependency is `defusedxml`.

```toml
podcast-feed-reader = { git = "https://github.com/ephes/cast_hosting", subdirectory = "packages/podcast-feed-reader" }
```

```python
from podcast_feed_reader import FeedError, read_feed

try:
    feed = read_feed("https://podcast.example.com/feed.xml")
except FeedError as error:
    print(error.code, error)  # one sentence for the customer, in English
else:
    print(feed.title, feed.image_url, len(feed.episodes))
    print([episode.title for episode in feed.episodes if not episode.audio_url])
```

- `Feed`: `title`, `subtitle`, `description`, `language`, `link`, `author`, `email`,
  `image_url`, `categories`, `type`, `explicit` and `episodes`, newest first.
- `Episode`: `guid`, `title`, `published_at`, `notes`, `audio_url`, `audio_size`,
  `duration` in seconds, `season`, `number`, `type`, `explicit`, `chapters`, `chapters_url`,
  `transcripts` and `people`. `extras` names which of `chapters`, `transcripts` and `people` it has.
- `Chapter`: `start` in seconds, `title`, `link`. They stand in the feed (`chapters`, from
  `psc:chapters`) or in a file of their own (`chapters_url`, from `podcast:chapters`), which
  `read_chapters(url)` fetches. The file often has more, such as links; many feeds have both.
- `Transcript`: `url`, `type` and `has_times`, which is false for HTML and plain text. A feed often
  has the same text in several formats.
- `Person`: `name`, `role`, `link`, `image_url`. The role is `host` (also without a role and for
  a co-host), `guest` or another one of the
  [Podcast Taxonomy](https://podcasttaxonomy.com/) in lower case. An episode without people of
  its own has those of the podcast.
- What a feed does not say is an empty text or `None`.
- `link`, `image_url`, `audio_url` and all other addresses are complete http or https addresses, but nobody has
  checked where they lead. Fetch them only with `download`.
- `description` and `notes` are HTML of a stranger. Clean them before showing them, and show
  everything else escaped, as Django templates do.
- `FeedError.code`: `invalid_address`, `unsafe_address`, `unreachable`, `too_large`,
  `timeout`, `not_a_feed`, `not_chapters`.
- `download(url, output, max_bytes=…, seconds=…)` fetches audio, pictures and transcripts with
  the same protection.

A slow server can hold a call of `read_feed` for up to a minute.

## Protection

Only `http` and `https`, and only hosts whose addresses are all public. The connection goes
to exactly the addresses that were checked, also after each of at most ten redirects. Proxy
settings of the environment are ignored. A feed may have 20 MB and take 60 seconds in total,
at most prolonged by one slow name lookup; a server that sends single bytes does not get more
time. XML with a DTD, and so with entities, is refused. A file with chapters may have 2 MB, 1000
chapters and take 30 seconds.
