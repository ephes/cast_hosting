# Programs that write drafts

A program can put an episode on the site as a draft; a person looks at it and publishes it. It uses the
[editor API of django-cast](https://django-cast.readthedocs.io/en/latest/reference/api.html), which describes all fields and answers. This
page says what holds for the sites here.

## Access

The customer creates an access in the CMS under **Settings → Access for programs** and copies its key into the program. The
key is shown once; the site stores only a hash. Send it with every request, always over https:

```
Authorization: Token wagtail_…
```

- It works for addresses below `/api/editor/`. Everywhere else the header means nothing: the request is one of a guest.
- It belongs to an account of the site, whose rights apply as well. If the account is switched off, the access does not work.
- It has the scope `write`, never `publish` or `delete`. What is online or planned stays as it is, also when a draft shares its audio.
- The customer can revoke it at any time. There is no expiry.
- It works on a [private site](deployment.md#a-private-site) too.

| Answer | Meaning |
|---|---|
| `401` `invalid_token` | The key is wrong, was revoked, or its account is switched off. Ask for a new one, do not try again. |
| `403` `insufficient_scope` | Publishing is not possible with this access. |
| `403` `permission_denied` | The account may not do this. |
| `409` `published_post`, `scheduled_post` | The episode, or another post with the same audio, is online or planned. Nothing was changed. |
| `409` `revision_conflict` | Somebody changed it in the meantime. Nothing was changed. |
| `409` `audio_changed` | The episode has another recording than the one that the chapters or the transcript were made from. Nothing was changed. Do not send the same again with new values; see [below](#chapters-and-transcripts-belong-to-one-recording). |
| `409` `generation_active` | The site is making a transcript for this audio, which can take hours. Send yours later. |
| `429` `rate_limited` | Another upload of this account is still running. |

## From the file to the draft

```shell
SITE=https://my-podcast.example.com
AUTH="Authorization: Token $KEY"

# Where may I write? The id of the podcast is the "parent" below.
curl -H "$AUTH" $SITE/api/editor/parents/

# One audio file, with its chapters. The answer has the "id" of the audio and its "files_revision".
curl -H "$AUTH" -F title="Episode 12" -F "chaptermarks=<chapters.txt" -F "mp3=@12.mp3;type=audio/mpeg" $SITE/api/editor/media/audios/

# More formats for the same audio, each in a request of its own. Each answer has a new "files_revision": keep the last one.
curl -X PATCH -H "$AUTH" -F "m4a=@12.m4a;type=audio/mp4" $SITE/api/editor/media/audios/7/
curl -X PATCH -H "$AUTH" -F "oga=@12.ogg;type=audio/ogg" $SITE/api/editor/media/audios/7/
curl -X PATCH -H "$AUTH" -F "opus=@12.opus;type=audio/ogg" $SITE/api/editor/media/audios/7/

# The draft. The answer has its "id", "latest_revision_id" and "edit_url" for the person who publishes it.
curl -H "$AUTH" -H "Content-Type: application/json" $SITE/api/editor/episodes/ -d '{
  "parent": {"id": 4}, "title": "Episode 12", "slug": "episode-12", "podcast_audio": {"id": 7},
  "overview": [{"type": "paragraph", "value": "<p>What it is about</p>"}]}'

# A finished transcript: WebVTT, SRT, Podlove or PodcastIndex JSON, with the "id" and the last "files_revision" of the audio
curl -X PUT -H "$AUTH" -F audio=7 -F base_files_revision=5e884898da280471… -F base_revision= -F "transcript=@12.vtt" \
  $SITE/api/editor/episodes/31/transcript/
```

- The CMS has one field for an audio file, the API has one for each format. One is enough: all feeds have all episodes.
- Name the content type of a file. `text/plain` is refused.
- Limits: 512 MiB for an audio file, 10 MiB for a transcript, 30 MiB for an image. Allow ten minutes for an upload.
- Before a second run look for the draft with `GET /api/editor/posts/?parent=4&slug=episode-12`, change it with `PATCH` and
  `base_revision_id`, and for an audio send `base_metadata_revision`. Then nobody's corrections get lost.

## Chapters and transcripts belong to one recording

A transcript takes a while to make, and meanwhile somebody may choose another recording for the episode or replace the file. Then
its words and times fit no longer. So a program says from which recording it made something:

- **Remember `id` and `files_revision`** of the audio when you upload it, or when you load the file from the site
  (`GET /api/editor/media/audios/7/` has them beside the addresses of the files). `files_revision` changes when a file is added, replaced or
  removed, and with nothing else.
- **A transcript** needs both, as `audio` and `base_files_revision`. Without them the answer is `400`.
- **Chapters that you send later** get `base_files_revision` too:
  `curl -X PATCH -H "$AUTH" -F "chaptermarks=<chapters.txt" -F base_files_revision=5e884898da280471… $SITE/api/editor/media/audios/7/`
- **When somebody replaces the file of an audio** that has chapters or a transcript already, the site keeps them, still shows them to visitors and
  asks the editors. Three fields tell a program since when they may not fit any longer, with the time of the replacement; `null` means that they fit:

  | Field | In the answers of | Says it about |
  |---|---|---|
  | `chaptermarks_outdated_since` | `/api/editor/media/audios/` and `…/audios/7/` | the chapters of this audio |
  | `transcript_outdated_since` | the same | the transcript of this audio; also `null` when it has none |
  | `outdated_since`, within `transcript` | `/api/editor/episodes/31/transcript/` | the transcript of the episode's audio |

  Send chapters or a transcript made from the recording that is there now, even if they are the same as before: then the field is `null` again. Another
  format next to the first file is no replacement.
- **If the answer gets lost**, send the same request again. It is stored once: `"changed": false` says that it was already there.
- **After `409` `audio_changed`** make the transcript or the chapters again from the recording that is there now, or ask a person.
  Never fetch the new values only to send the old transcript with them: that puts it at the wrong recording.
