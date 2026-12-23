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
  `duration` in seconds, `season`, `number`, `type`, `explicit` and `extras`, which names what
  the feed also has: `chapters`, `transcripts`, `people`.
- What a feed does not say is an empty text or `None`.
- `link`, `image_url` and `audio_url` are complete http or https addresses, but nobody has
  checked where they lead. Fetch them only with `download`.
- `description` and `notes` are HTML of a stranger. Clean them before showing them, and show
  everything else escaped, as Django templates do.
- `FeedError.code`: `invalid_address`, `unsafe_address`, `unreachable`, `too_large`,
  `timeout`, `not_a_feed`.
- `download(url, output, max_bytes=…, seconds=…)` fetches audio and covers with the same
  protection.

A slow server can hold a call of `read_feed` for up to a minute.

## Protection

Only `http` and `https`, and only hosts whose addresses are all public. The connection goes
to exactly the addresses that were checked, also after each of at most ten redirects. Proxy
settings of the environment are ignored. A feed may have 20 MB and take 60 seconds in total,
at most prolonged by one slow name lookup; a server that sends single bytes does not get more
time. XML with a DTD, and so with entities, is refused.
