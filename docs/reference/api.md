---
sidebar_position: 1
title: API Reference
---

# API Reference

OpenVoiceUI exposes a REST API from its Flask server. All endpoints accept and return JSON unless otherwise noted. The default base URL is `http://localhost:5001`.

## Error Format

All error responses use a consistent JSON shape:

```json
{ "error": "Human-readable error message" }
```

HTTP status codes follow standard conventions: `400` for bad requests, `404` for not found, `413` for payload too large, `415` for unsupported media type, `500` for internal errors, and `502` for upstream failures.

## Quick Reference

| Module | Base Path | Description |
|--------|-----------|-------------|
| [Conversation](#conversation) | `/api/conversation` | Voice conversation, TTS generation |
| [TTS](#tts-text-to-speech) | `/api/tts/*` | Text-to-speech providers, voices, cloning |
| [Canvas](#canvas) | `/api/canvas/*` | Canvas page CRUD, versioning, manifest |
| [Forms](#forms) | `/api/forms/*` | Anonymous canvas-page form capture into a private store |
| [Review links](#review-links) | `/api/review-links`, `/api/review/v1/*` | Per-post visitor review links: a customer approves one post with no login |
| [Music](#music) | `/api/music` | Music player control, uploads, playlists |
| [Suno](#suno-ai-song-generation) | `/api/suno` | AI music generation |
| [Image Generation](#image-generation) | `/api/image-gen` | Image creation, saved designs |
| [Profiles](#profiles) | `/api/profiles` | Agent profile CRUD, activation |
| [Plugins](#plugins) | `/api/plugins` | Plugin install, uninstall, listing |
| [Icons](#icons) | `/api/icons/*` | Icon library, AI icon generation |
| [Vision](#vision) | `/api/vision` | Camera analysis, face recognition |
| [Chat](#chat) | `/api/chat` | Lightweight text completion |
| [Uploads](#uploads) | `/api/upload` | File upload and serving |
| [Greetings](#greetings) | `/api/greetings` | Greeting phrases management |
| [Instructions](#instructions) | `/api/instructions` | Agent instruction file editor |
| [Theme](#theme) | `/api/theme` | Color theme persistence |
| [Transcripts](#transcripts) | `/api/transcripts` | Conversation transcript storage |
| [Onboarding](#onboarding) | `/api/onboarding/state` | Onboarding wizard state |
| [Workspace](#workspace) | `/api/workspace/*` | File browser for agent workspace |
| [ChatGPT Import](#chatgpt-import) | `/api/import/chatgpt` | Import ChatGPT conversation history |
| [ElevenLabs Hybrid](#elevenlabs-hybrid) | `/api/elevenlabs-llm` | ElevenLabs voice bridge |
| [Admin](#admin) | `/api/admin/*` | Gateway RPC, system stats, client list |
| [Refactor Monitoring](#refactor-monitoring) | `/api/refactor/*` | Refactor automation state |
| [Report Issue](#report-issue) | `/api/report-issue` | Bug and feedback reports |
| [Registry](#registry-pinokio) | `/registry/*` | Pinokio check-in and checkpoints |

---

## Conversation

The core voice conversation loop -- speech-to-text transcription arrives from the browser, is forwarded to the OpenClaw Gateway for LLM inference, and the response is synthesized to audio via TTS.

### POST /api/conversation

Main voice conversation endpoint. Sends a transcribed user message through the OpenClaw Gateway and returns the AI response with optional TTS audio.

**Request body:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `message` | string | yes | Typed text or transcribed speech |
| `lane` | string | no | Input source (`text` or `voice`). Stored as transcript metadata independent of reply audio. Missing or invalid values become `null`. Older records may omit the field. |
| `tts_provider` | string | no | `supertonic` or `groq` (default from env) |
| `voice` | string | no | Voice ID, e.g. `M1` (default: `M1`) |
| `session_id` | string | no | Session identifier (default: `default`) |
| `ui_context` | object | no | Canvas/music state from the frontend |

**Response body:**

```json
{
  "response": "AI text response",
  "audio": "base64-encoded WAV audio",
  "timing": {
    "handshake_ms": 120,
    "llm_ms": 2400,
    "tts_ms": 800,
    "total_ms": 3320
  },
  "actions": []
}
```

### POST /api/conversation/abort

Abort the active agent run for the current voice session. Fire-and-forget -- used by push-to-talk interrupt and message interrupt to stop generation.

**Request body:**

| Field | Type | Description |
|-------|------|-------------|
| `source` | string | Label for logging (e.g. `stopVoiceInput`) |
| `text` | string | User text that triggered the abort |

**Response:** `{ "ok": true, "aborted": true }`

### POST /api/conversation/steer

Inject a user message into the active agent run without aborting it. OpenClaw inserts the message at the next tool boundary so the agent pivots immediately.

**Request body:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `message` | string | yes | User text to inject (max 4000 chars) |
| `source` | string | no | Label for logging |

**Response:** `{ "ok": true, "steered": true }`

### POST /api/conversation/reset

Clear in-process conversation history for a session.

**Request body:** `{ "session_id": "default" }`

**Response:** `{ "status": "ok", "message": "Conversation history cleared" }`

### POST /api/session/reset

Hard reset of the OpenClaw session state. Clears the session JSONL file and bumps the voice session key so the next request starts completely fresh. Used by the UI Reset button.

**Response:** `{ "status": "ok", "old": "voice-main-6", "new": "voice-main-7" }`

### POST /api/stt-events

Receive STT error/status events from the browser for session monitoring. Only real errors are sent (no-speech and aborted are filtered client-side).

**Request body:**

| Field | Type | Description |
|-------|------|-------------|
| `error` | string | Error code |
| `message` | string | Human-readable message |
| `provider` | string | STT provider (default: `webspeech`) |
| `source` | string | `stt` or `wake_word` |

---

## TTS (Text-to-Speech)

### GET /api/tts/providers

List all available TTS providers with metadata.

**Response:**

```json
{
  "providers": [
    {
      "provider_id": "supertonic",
      "name": "Supertonic",
      "voices": ["M1", "M2", "F1"],
      "active": true
    }
  ],
  "default_provider": "supertonic"
}
```

### POST /api/tts/generate

Generate speech audio from text using any configured TTS provider.

**Request body:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `text` | string | yes | Text to synthesize (max 2000 chars) |
| `provider` | string | no | Provider ID (default: `supertonic`) |
| `voice` | string | no | Voice ID |
| `lang` | string | no | Language code: `en`, `ko`, `es`, `pt`, `fr`, `zh`, `ja`, `de` |
| `speed` | float | no | Speech speed (0.5 - 2.0) |
| `options` | object | no | Provider-specific options |

**Response:** WAV audio file (`Content-Type: audio/wav`).

### POST /api/tts/clone

Clone a voice from an audio sample. Accepts JSON (with `audio_url`) or multipart form (with audio file upload).

**JSON request body:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `audio_url` | string | yes | URL of audio sample |
| `name` | string | yes | Name for the cloned voice |
| `provider` | string | no | `qwen3`, `elevenlabs`, or `resemble` |
| `reference_text` | string | no | Transcript of the audio sample |

**Response:**

```json
{
  "status": "ok",
  "provider": "qwen3",
  "voice_id": "clone_abc123",
  "name": "My Voice",
  "clone_time_ms": 37000,
  "usage": "Use voice_id \"clone_abc123\" in /api/tts/generate with provider=qwen3"
}
```

### GET /api/tts/voices

List all available voices across all providers, including cloned voices.

**Response:**

```json
{
  "voices": {
    "supertonic": {
      "builtin": ["M1", "M2", "F1"],
      "cloned": []
    },
    "qwen3": {
      "builtin": [],
      "cloned": [{"voice_id": "clone_abc123", "name": "My Voice"}]
    }
  }
}
```

### DELETE /api/tts/voices/\{voice_id\}

Retire a cloned voice embedding. Only voices with the `clone_` prefix can be retired. The voice directory is renamed (not deleted).

**Response:** `{ "status": "ok", "voice_id": "clone_abc123", "action": "retired" }`

### POST /api/tts/preview

Generate a short audio preview for a given TTS voice.

**Request body:**

| Field | Type | Description |
|-------|------|-------------|
| `provider` | string | TTS provider ID (default: `supertonic`) |
| `voice` | string | Voice ID |
| `text` | string | Custom preview text (max 200 chars) |

**Response:**

```json
{
  "audio_b64": "base64-encoded WAV",
  "provider": "supertonic",
  "voice": "M1"
}
```

### POST /api/supertonic-tts

**Deprecated** -- use `/api/tts/generate` instead. Legacy endpoint for Supertonic TTS generation. Returns WAV audio.

---

## Canvas

The canvas system manages HTML pages displayed in the application's iframe panel. Pages are stored on disk and tracked through a manifest that provides metadata, categories, and version history.

### POST /api/canvas/pages

Create or overwrite a canvas page from HTML content.

**Request body:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `html` | string | yes | Full HTML content |
| `filename` | string | no | Target filename (derived from title if omitted) |
| `title` | string | no | Page title (default: `Canvas Page`) |

**Response:**

```json
{
  "filename": "my-dashboard.html",
  "page_id": "my-dashboard",
  "url": "/pages/my-dashboard.html",
  "title": "My Dashboard",
  "category": "dashboards"
}
```

Protected system pages (`desktop.html`, `file-explorer.html`) cannot be overwritten via this endpoint (returns 403).

### POST /api/canvas/update

Forward a display command to the canvas SSE server. Updates the canvas context and sends the command to connected displays.

**Request body:**

```json
{
  "displayOutput": {
    "type": "page",
    "path": "/pages/my-dashboard.html",
    "title": "My Dashboard"
  }
}
```

### POST /api/canvas/show

Quick helper to display a page on the canvas. Delegates to `/api/canvas/update`.

**Request body:** `{ "type": "page", "path": "/pages/my-dashboard.html", "title": "My Page" }`

### POST /api/canvas/context

Update the canvas context (what page is currently displayed).

**Request body:**

| Field | Type | Description |
|-------|------|-------------|
| `page` | string | Page path (e.g. `/pages/dashboard.html`) |
| `title` | string | Display title |
| `content_summary` | string | Brief content summary for the agent |
| `outside` | string | Sent instead of the fields above when an outside website is shown: its domain, or `unknown`. Only counted (`canvas_outside_page` in the server's event file), the context stays as it is |

### GET /api/canvas/context

Return the current canvas context state.

**Response:**

```json
{
  "current_page": "/pages/dashboard.html",
  "current_title": "Dashboard",
  "page_content": "Brief summary...",
  "updated_at": "2026-03-29T12:00:00",
  "all_pages": [{"name": "dashboard.html", "title": "dashboard", "mtime": 1711700000}]
}
```

### GET /api/canvas/manifest

Return the full canvas manifest with all pages and categories. Auto-syncs with the filesystem (throttled to once per 60s). Pass `?sync=1` to force immediate sync.

**Auth:** with `CANVAS_REQUIRE_AUTH=true` this needs a Clerk session (Bearer or `__session` cookie) or the tenant agent key; anonymous callers get 401. The same applies to `GET /api/canvas/manifest/page/{page_id}`, `GET /api/canvas/manifest/category`, `GET /api/canvas/mtime/{filename}` and `GET /api/canvas/storage-findings`.

**Response:** The manifest object containing `pages`, `categories`, `uncategorized`, and `recently_viewed` arrays.

### POST /api/canvas/manifest/sync

Force-sync the manifest with the pages directory. Adds new pages and removes entries for deleted files.

**Response:** `{ "status": "ok", "pages_count": 15, "categories_count": 4 }`

### GET/PATCH/DELETE /api/canvas/manifest/page/\{page_id\}

Manage individual page metadata.

- **GET** -- Return full metadata for a page.
- **PATCH** -- Update metadata fields: `display_name`, `description`, `category`, `tags`, `starred`, `is_public`, `is_locked`, `icon`, `style`, `deliver_to_owner`, `voice_aliases`. `is_public: false` is always applied, whatever else the request holds, so a request that is refused for another reason still makes the page private (the error body then carries `applied: ["is_public"]`). `is_public`, `is_locked` and `deliver_to_owner` take a JSON boolean only; `display_name`, `description`, `category`, `icon` and `style` take a string (`null` is refused); `voice_aliases` takes a list of strings. `deliver_to_owner: false` marks a page as not ready for the owner yet and stays with the page when its file is renamed without a content change; the agent key may set `false` only, `true` needs an admin (403 `admin_only`). Names a manifest entry carries but PATCH does not set (`filename`, `title`, `file`, `id`, `created`, `created_at`, `added`, `modified`, `last_modified`, `access_count`, `icon_gen_failed_at`, `visibility_changed_at`, `visibility_note`, `deliver_hold_sha256`) are skipped and listed in `ignored` on the 200 answer. Any other name (`unknown_field`; `fields` lists up to 20 names of 64 characters, `fields_total` the count), a wrong type (`invalid_type`) or a body that is not a JSON object (`bad_request`) gets a 400 and nothing else is saved. A refused request does not register a page that is not listed yet. A request with no body at all answers 200. Publishing (`is_public: true`) is self-service for the tenant agent on an unlocked page. Error bodies carry a `code` that names the real cause: `page_locked` (403 — admin lock; no credential opens it, ask an admin), `page_lock_unset` (403 — entry has no `is_locked` key, registered outside the app, treated as locked until an admin sets it), `admin_only` (403 — only an admin may change `is_locked`), `publish_cooldown` (429 — within 30 s of creation, `retry_after_seconds` given), `created_unverifiable` (409), `page_not_found` (404 — with `file_on_disk`). `<page_id>.html` is accepted as an alias of `<page_id>`. If the file exists in `canvas-pages/` but has no manifest entry yet, the route discovers it before judging the request, so the first PATCH after writing a file never returns 404.
- **DELETE** -- Archive the page (renames file to `.bak`, removes from manifest).

### GET/POST/PATCH /api/canvas/manifest/category

Manage canvas categories.

- **GET** -- List all categories.
- **POST** -- Create a category. Body: `{ "id": "finance", "name": "Finance", "icon": "...", "color": "#2ecc71" }`
- **PATCH** -- Update a category's `name`, `icon`, or `color`.

### POST /api/canvas/manifest/access/\{page_id\}

Track page access for the recently-viewed list and access count.

### GET /api/canvas/data/\{filename\}

Read a JSON data file from the `canvas-pages/_data/` directory. Returns `{}` if the file does not exist. Only `.json` files are allowed.

### POST /api/canvas/data/\{filename\}

Write a JSON data file to `canvas-pages/_data/`. Used by system pages for shared data (e.g. approval queues, stats).

### GET /api/canvas/mtime/\{filename\}

Return the last-modified time of a canvas page. Used by the frontend to detect changes.

**Response:** `{ "mtime": 1711700000.0, "filename": "dashboard.html" }`

### GET /api/canvas/versions/\{page_id\}

List all saved versions of a canvas page.

**Response:**

```json
{
  "page_id": "my-dashboard",
  "versions": [{"timestamp": 1711700000, "size": 4096}],
  "count": 3
}
```

### GET /api/canvas/versions/\{page_id\}/\{timestamp\}

Preview a specific version's HTML content. Returns raw HTML (`Content-Type: text/html`).

### POST /api/canvas/versions/\{page_id\}/\{timestamp\}/restore

Restore a canvas page to a previous version. The current version is saved before restoring.

### GET /api/canvas/build-log/\{project\}

Return parsed z-code JSONL session activity as human-readable console lines. Used by website build monitor pages.

**Query params:** `?lines=300&since=<iso-timestamp>`

### GET /pages/\{path\}

Serve a canvas HTML page from the pages directory. Handles authentication (when `CANVAS_REQUIRE_AUTH` is enabled), injects base styles and error bridge scripts, and sets no-cache headers.

With login required, a page that is not public needs a signed-in session, and so do the desktop, the file explorer and the terminal. A frame that asks for such a page without a valid sign-in gets a short waiting page (401), which opens it once the app has renewed the sign-in; a browser tab goes to the sign-in and comes back. Without a sign-in, `/pages/<name>` is answered the same way for every name that is not a public page.

### GET /images/\{path\}

Serve image assets from the canvas images directory.

---

## Forms

One common form-capture route (`routes/forms.py`) so a canvas page can collect a sign-up from an anonymous visitor without the data ever touching `/uploads/` (which is served without a login on most installs). Never collect personal data by POSTing a JSON file to `/api/upload`.

Store: `<db dir>/forms/<form_id>.def.json` + `<form_id>.jsonl` — the business backend's durable db dir (`BIZ_DB_DIR`, else the dir of `OVUI_DB_PATH`). Not under any served path; the dir is 0700 and the files 0600. A hosted install with no durable db dir answers 503.

`form_id`: `^[a-z0-9][a-z0-9_-]{0,63}$`.

### PUT /api/forms/\{form_id\}/def

Agent key or Clerk. Create (201) or replace (200) the definition — the field allowlist:

```json
{
  "label": "Group registration",
  "enabled": true,
  "fields": {
    "name":     {"type": "string", "label": "Full name", "required": true, "max_length": 120},
    "phone":    {"type": "phone",  "label": "Mobile",    "required": true, "max_length": 40},
    "email":    {"type": "email",  "label": "Email",     "required": true, "max_length": 254},
    "timezone": {"type": "enum",   "label": "Time zone", "required": true,
                 "values": ["America/New_York", "America/Chicago", "America/Denver",
                            "America/Phoenix", "America/Los_Angeles"]}
  },
  "honeypot": "company_website",
  "max_bytes": 4096,
  "rate_limit": {"per_minute": 5, "per_day": 50, "form_per_day": 1000}
}
```

Field types (business-backend names): `string` (max 1000), `text` (5000, newlines allowed), `email` (320), `phone` (40, needs 7+ digits), `url` (http/https), `enum` (needs `values`), `date` (YYYY-MM-DD), `integer`, `number`, `boolean`. Field keys: `type`, `label`, `description`, `required`, `max_length`, `values`. Field names: `^[a-z][a-z0-9_]{0,40}$`. `honeypot` (default `company_website`) is a field the page renders hidden; it must not be one of the fields. `max_bytes` 256-65536 (default 8192). `rate_limit` defaults shown; caps 60 / 1000 / 10000. Unknown keys → 422.

### POST /api/forms/\{form_id\}

**Public.** `application/json` or `application/x-www-form-urlencoded` (send `new URLSearchParams(new FormData(form))`; multipart → 415). Answers:

| Status | When |
|--------|------|
| 201 `{"ok": true}` | Stored — or the honeypot was filled (nothing stored, same answer) |
| 400 | `unknown_fields` (names only), `validation_failed` (`fields: {name: reason}`), `duplicate_field`, `bad_json` |
| 403 | `origin_mismatch` — Origin (or, without one, Referer) is not this host |
| 404 | `form_not_found` — unknown, disabled, or invalid `form_id` |
| 413 | Body over `max_bytes` |
| 422 | `card_number_refused` |
| 429 | Per-IP per-minute / per-day, or the per-form daily ceiling |

Row: `{"id", "tenant", "form_id", "received_at", "data": {...}, "source": {"channel": "web", "ref": "form:<form_id>"}}`. Logs carry the form_id, counts and status only.

### GET /api/forms/\{form_id\}

Agent key or Clerk. `{"form_id", "count", "rows": [...]}` (newest last; `?limit=` default 500, max 5000).

### GET /api/forms/\{form_id\}/def · GET /api/forms

Agent key or Clerk. The definition; or every form with `enabled`, `label` and its row `count`.

---

## Review links

Per-post visitor review links (`routes/review_links.py`, #769). The owner or agent mints a link carrying a **frozen snapshot of one post** (post id, at most one image/video under `/uploads/`, caption text). A visitor with the link reads that snapshot and can approve, request changes or comment, with no login. Visitor answers are append-only rows beside the link. They never change owner state: the owner's agent reads them here and moves the post itself. When the post changes, revoke the link and mint a new one.

Store: `<db dir>/review-links/` (the same durable db dir as forms; never under a served path; dir 0700, files 0600). `links.json` keeps only the SHA-256 of each token. `actions/<token_id>.jsonl` holds the visitor answers. `audit.jsonl` has one row per visitor write attempt: time, token id, action, keyed IP hash, user agent. Nothing is ever deleted.

### POST /api/review-links

Agent key or Clerk. Mint a link:

```json
{"post_id": "p-123", "media_url": "/uploads/posts/p-123.jpg",
 "caption": "...", "captions": {"Facebook": "...", "Instagram": "..."},
 "title": "optional", "expires_in_days": 14}
```

- `post_id` must match `^[A-Za-z0-9_.-]{1,80}$`.
- `media_url` is optional: ONE existing image or video under `/uploads/`, outside the private areas.
- `caption` / `captions`: at most 5000 chars each, at most 10 platforms.
- `expires_in_days`: from 1/24 to 30, default 14.

`201 {"token", "token_id", "post_id", "link_path": "/review#t=<token>", "expires_at", "content_sha256"}`. **The token is returned only here.** Send the customer `https://<host>/review#t=<token>`: the token sits in the fragment, so it never reaches a server log or a Referer.

### GET /api/review-links · GET /api/review-links/\{token_id\} · POST /api/review-links/\{token_id\}/revoke

Agent key or Clerk.
- **List** (`?post_id=`, `?limit=`): each link's `status` (`active` / `expired` / `revoked`), `stage` (`pending` / `approved` / `changes_requested` / `commented`), `action_count` and `last_action_at`. Never the token or its hash.
- **Detail**: adds the snapshot and every visitor action.
- **Revoke**: takes effect immediately and is idempotent.

Visitor comments are untrusted plain text. Render them with `textContent`, never as HTML. These responses write `<`, `>` and `&` as `\u` escapes.

### GET /review

**Public.** The built-in visitor page. It is static, carries no data, and runs under its own strict CSP (`default-src 'none'`, `script-src 'self'`, no inline script, no third-party script). Its script reads `#t=` and calls the two endpoints below. A `?t=` / `?token=` in the address answers 400.

### GET /api/review/v1/post

**Public.** Header `X-Review-Token: <token>`. Returns `{"post_id", "title", "caption", "captions", "media": {"url", "type"} | null, "expires_at", "stage"}`. The media URL is a `/api/review/v1/media` link that lasts at most 30 minutes.

### GET /api/review/v1/media

**Public.** `?id=<token_id>&exp=<unix>&sig=<hex>`, as returned in `media.url` (an `<img>`/`<video>` cannot send a header). `sig` is an HMAC-SHA256 under a per-tenant key (`review-links/media-sign.key`, never the instance `UPLOADS_SIGNING_KEY`) over the tenant, token id, the link's stored media path, the SHA-256 of the file bytes taken at mint, and `exp`. Refused once the link is revoked or expired (`410`), and `409 media_changed` if the file's bytes no longer match what was minted. Media types: jpg, jpeg, png, gif, webp, avif, mp4, webm, mov only (never svg, html or xml); served with its real type, `X-Content-Type-Options: nosniff` and a no-script CSP. Range requests work.

### POST /api/review/v1/action

**Public.** Header `X-Review-Token: <token>` only; a body `token` answers `400 token_in_body`. JSON body `{"post_id", "action": "approve" | "changes_requested" | "comment", "comment": "<= 2000 chars"}`. The comment is required for `comment` and optional otherwise. Success: `200 {"ok": true, "action", "stage"}`.

Every visitor request except the media link takes **no query string at all**. Unknown tokens count against a per-IP and a tenant-wide limit; past either one an unknown token gets `429`, but a valid token always keeps working.

| Status | When |
|--------|------|
| 400 | `query_refused` (any query string), `bad_json`, `token_in_body` |
| 401 | `token_required` |
| 403 | `wrong_post` (the link is for another post); cross-origin POST |
| 404 | `link_not_found` (unknown token, or another tenant's) |
| 410 | `link_expired` / `link_revoked`, with a plain sentence |
| 413 | Body over 8 KB |
| 415 | Not `application/json` |
| 422 | `bad_action`, `comment_too_long`, `comment_required`, `bad_comment`, `card_number_refused`, `ssn_refused` |
| 429 | `rate_limited`: per token, per IP, tenant-wide, or the unknown-token limit. `action_cap`: 50 answers per link |

Every response carries `X-Robots-Tag: noindex, nofollow, noarchive`, `Cache-Control: no-store` and `Referrer-Policy: no-referrer`.

---

## Music

Server-side music player state and library management. The server tracks playback state, playlists, and track metadata.

### GET /api/music

All-in-one music endpoint controlled by the `action` query parameter.

When login is required (Clerk configured), only `list` (the shared `library` and `generated` lists)
and `latest` answer without a sign-in, and they do not move the player. Every other action, and the
list of an own playlist or of the songs put away, needs a signed-in session or the agent key
(`X-Agent-Key`).

**Query params:**

| Param | Values | Description |
|-------|--------|-------------|
| `action` | `list`, `play`, `pause`, `resume`, `stop`, `skip`, `next`, `next_up`, `volume`, `status`, `shuffle`, `sync`, `confirm`, `spotify` | Action to perform |
| `track` | string | Track name or filename (for `play`) |
| `volume` | 0-100 | Volume level (for `volume` action) |
| `playlist` | `library`, `generated`, `spotify` | Active playlist |

**Response for `action=play`:**

```json
{
  "action": "play",
  "track": {"filename": "track.mp3", "title": "My Song", "artist": "AI DJ"},
  "url": "/music/track.mp3",
  "playlist": "library",
  "duration_seconds": 180,
  "dj_hints": "Title: My Song. Duration: 3:00.",
  "reservation_id": "abc123",
  "response": "Now playing 'My Song'!"
}
```

### POST /api/music/transition

Signal that the current song is ending and pre-queue the next track (DJ transition).

**Request body:** `{ "remaining_seconds": 10 }`

### GET /api/music/transition

Check if a DJ transition is pending. Reading it uses it up. Needs a sign-in or the agent key, and so do
`GET /api/music/playlists` and the two `order` reads.

### POST /api/music/upload

Upload a music file to the library playlist. Accepts multipart form with a `file` field. Allowed formats: `.mp3`, `.wav`, `.ogg`, `.m4a`, `.webm`.

### GET /api/music/playlists

List all available playlists with track counts and total sizes.

**Response:**

```json
{
  "playlists": [
    {"name": "library", "track_count": 5, "total_size_bytes": 25000000, "active": true},
    {"name": "generated", "track_count": 3, "total_size_bytes": 12000000, "active": false},
    {"name": "spotify", "track_count": null, "source": "spotify", "active": false}
  ]
}
```

### DELETE /api/music/track/\{playlist\}/\{filename\}

Delete a track from a playlist.

### PUT /api/music/track/\{playlist\}/\{filename\}/metadata

Update track metadata. Allowed fields: `title`, `artist`, `description`, `duration_seconds`, `phone_number`, `ad_copy`, `fun_facts`, `genre`, `energy`, `dj_intro_hints`.

### GET/POST /api/music/playlist/\{playlist\}/order

- **GET** -- Return the saved track order for the playlist.
- **POST** -- Save a new track order. Body: `{ "order": ["file1.mp3", "file2.mp3"] }`

### GET /music/\{filename\}

Serve a library music file.

### GET /generated_music/\{filename\}

Serve an AI-generated music file.

### GET /generated_music/\{subdir\}/\{filename\}

Serve a generated file that is not a song: `sfx/` (sound effects), `wav/` (WAV conversions) or
`video/` (music videos). `?download=1` saves it instead of playing it.

---

## Suno (AI Song Generation)

Generate songs using the Suno API. Generated songs are saved to the `generated_music/` directory.

### GET/POST /api/suno

Unified Suno endpoint. Action is specified via query param or POST body.

When login is required (Clerk configured), only the read actions `list`, `list_jingles`,
`jingle_styles` and `credits` are public on GET. Every other action spends Suno credits, changes
state or reports on a job (`status`), and needs a signed-in session or the agent key (`X-Agent-Key`)
on GET and POST alike.

**Actions:**

| Action | Description |
|--------|-------------|
| `generate` | Submit a song generation job |
| `status` | Poll job status (auto-downloads when ready) |
| `list` | List all generated songs |
| `credits` | Check remaining API credits |

**Generate request body:**

| Field | Type | Description |
|-------|------|-------------|
| `prompt` | string | Song description or lyrics |
| `style` | string | Musical style |
| `title` | string | Song title |
| `lyrics` | string | Explicit lyrics (enables custom mode) |
| `instrumental` | bool | Instrumental only (default: false) |
| `vocal_gender` | string | `m` or `f` |

**Generate response:**

```json
{
  "action": "generating",
  "job_id": "uuid",
  "task_id": "suno-task-id",
  "response": "Cooking! 'your track' is being generated...",
  "estimated_seconds": 45
}
```

### POST /api/suno/callback

Webhook endpoint for sunoapi.org. Called when song generation completes. Verifies HMAC signature if `SUNO_WEBHOOK_SECRET` is configured.

### GET/POST /api/suno/completed

Both need a sign-in or the agent key (`X-Agent-Key`), as `/api/suno/failed` does.

- **GET** -- Returns completed songs waiting for frontend notification.
- **POST** -- Clear specific song or all from the completed queue. Body: `{ "song_id": "..." }`

### DELETE /api/suno/song/\{filename\}

Archive a generated song file (renames to `.deleted`, never truly removes).

---

## Image Generation

Proxy for image generation APIs (Google Gemini, HuggingFace, Imagen). Every generated image is saved to the server immediately.

Calls carrying `X-Agent-Key` (the tenant agent) to `/api/image-gen`, `/api/image-gen/enhance` and `/api/fal/image` get `403 agent_image_gen_refused`; images are made on the Mac lane. See [Image generation](../features/image-generation.md#agents-do-not-generate-images).

### POST /api/image-gen

Generate an image from a text prompt, optionally with reference images.

**Request body:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `prompt` | string | yes | Image description |
| `images` | array | no | Reference images `[{mime_type, data (base64)}]` |
| `model` | string | no | Model name (default: `nano-banana-pro-preview`). Prefix `hf:` for HuggingFace models. |
| `quality` | string | no | `standard`, `high`, or `ultra` |
| `aspect` | string | no | `1:1`, `16:9`, `9:16`, `4:3`, `3:4`, `3:2`, `2:3` |

**Response:**

```json
{
  "images": [
    {
      "mime_type": "image/png",
      "data": "base64...",
      "url": "/uploads/ai-gen-1711700000.png"
    }
  ],
  "text": ""
}
```

### POST /api/image-gen/enhance

Enhance a rough idea into a detailed image generation prompt using Gemini.

**Request body:** `{ "idea": "spray foam mascot", "quality": "high", "style": "vintage" }`

**Response:** `{ "prompt": "Detailed enhanced prompt text..." }`

### GET /api/image-gen/saved

Return the server-side AI designs manifest (persisted across devices).

### POST /api/image-gen/saved

Add a design entry to the manifest.

**Request body:** `{ "url": "/uploads/ai-gen-123.png", "name": "My Design", "ts": 1711700000 }`

### DELETE /api/image-gen/saved

Remove a design entry from the manifest by URL.

**Request body:** `{ "url": "/uploads/ai-gen-123.png" }`

---

## Profiles

Agent profile management. Profiles control LLM provider, TTS voice, system prompt, and other configuration. Stored as JSON files on the server.

### GET /api/profiles

List all profiles (summary) with the active profile ID. Without a sign-in (Clerk configured) each
profile is only its `id` and `name`.

**Response:**

```json
{
  "profiles": [{"id": "default", "name": "Default", "description": "..."}],
  "active": "default"
}
```

### GET /api/profiles/active

Return the full currently active profile object.

### GET /api/profiles/\{profile_id\}

Return a single profile by ID (full object).

### POST /api/profiles

Create a new profile.

**Required fields:** `id`, `name`, `system_prompt`, `llm.provider`, `voice.tts_provider`

Returns 201 on success, 400 on validation error, 409 if the ID already exists.

### POST /api/profiles/activate

Activate a profile by ID. Persists across service restarts.

**Request body:** `{ "profile_id": "default" }`

**Response:**

```json
{
  "ok": true,
  "active": "default",
  "profile": { "...full profile object..." }
}
```

### PUT /api/profiles/\{profile_id\}

Partial update of an existing profile. Only supplied fields are changed. Sub-objects (`llm`, `voice`, etc.) are merged one level deep.

### DELETE /api/profiles/\{profile_id\}

Delete a profile. The `default` profile is protected and cannot be deleted. Returns 204 on success.

---

## Plugins

Plugin management for face plugins, canvas page plugins, and other extensions.

### GET /api/plugins

List all installed plugins with status.

**Response:**

```json
{
  "plugins": [
    {
      "id": "bighead-avatar",
      "name": "Character Avatar",
      "version": "1.0.0",
      "type": "face",
      "status": "active",
      "faces": ["bighead"],
      "pages": []
    }
  ]
}
```

### GET /api/plugins/available

List catalog plugins that are not yet installed.

### GET /api/plugins/assets

Return script and CSS URLs for installed face plugins. Used by the frontend to dynamically inject plugin scripts.

**Response:**

```json
{
  "scripts": ["/plugins/bighead-avatar/bighead.js"],
  "styles": ["/plugins/bighead-avatar/bighead.css"]
}
```

### POST /api/plugins/\{plugin_id\}/install

Install a plugin from the catalog. Returns 201 on success, 404 if not found, 409 if already installed.

### DELETE /api/plugins/\{plugin_id\}

Uninstall a plugin. Returns 404 if not installed.

---

## Icons

Static icon library (Lucide SVGs) and AI-generated icon creation via Gemini.

### GET /api/icons/library

List all available Lucide icon names.

**Response:** `{ "count": 1500, "icons": ["activity", "airplay", ...] }`

### GET /api/icons/library/search

Search icons by name. Query params: `?q=folder&limit=20`

### GET /api/icons/library/\{name\}.svg

Serve a Lucide SVG icon by name. Cached for 1 day.

### POST /api/icons/generate

Generate a custom icon via Gemini image generation. Background is automatically removed.

**Request body:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `prompt` | string | yes | Description of the icon |
| `name` | string | no | Filename slug |
| `style` | string | no | Style override |

**Response:**

```json
{
  "url": "/api/icons/generated/my-icon.png",
  "name": "my-icon",
  "filename": "my-icon.png",
  "prompt": "folder with documents",
  "size": 24576
}
```

### GET /api/icons/generated

List all user-generated icons with metadata.

### GET /api/icons/generated/\{filename\}

Serve a generated icon file.

---

## Vision

Camera analysis and facial recognition.

### POST /api/vision

Analyze a camera frame with a vision LLM (Groq Llama 4 Scout).

**Request body:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `image` | string | yes | Base64 image or data URI |
| `prompt` | string | no | Analysis prompt (default: "Describe what you see") |
| `model` | string | no | Model override |

**Response:** `{ "description": "I see a person holding...", "model": "glm-4.6v" }`

### POST /api/frame

Store the latest camera frame in memory for use by other endpoints.

**Request body:** `{ "image": "base64-or-data-uri" }` (max 5 MB)

### POST /api/identify

Identify a person from a camera frame using DeepFace (local, no API calls). Uses the SFace model.

**Request body:** `{ "image": "base64-or-data-uri" }` (uses latest frame if omitted)

**Response:** `{ "name": "Mike", "confidence": 87.5 }`

### GET /api/faces

List all registered face directories with photo counts.

**Response:** `{ "faces": [{"name": "Mike", "photo_count": 3}] }`

### POST /api/faces/\{name\}

Register a face photo for a named person.

**Request body:** `{ "image": "base64-or-data-uri" }`

### DELETE /api/faces/\{name\}

Remove all photos for a registered face.

### GET /api/vision/models

List available vision models with the currently active one.

---

## Chat

Lightweight text completion for canvas pages using Groq.

### POST /api/chat

Simple text completion (not voice conversation). Uses Groq `llama-3.3-70b-versatile`.

**Request body:** `{ "message": "Rewrite this text: ..." }`

**Response:** `{ "response": "Rewritten text..." }`

---

## Uploads

File upload and serving.

### POST /api/upload

Upload a file. Accepts multipart form with a `file` field. Files are saved with UUID filenames. Supports text extraction from PDF, DOCX, XLSX, and PPTX files. Max 100 MB.

**Credential (when sign-in is configured):** a Clerk session (Bearer token or `__session` cookie), `X-Agent-Key`, or an
upload grant. A served canvas page (and the app shell) sets the grant for a signed-in viewer as an HttpOnly cookie sent
only to `/api/upload`, so a page's plain `fetch('/api/upload', ...)` keeps working after the 60 s token has run out.
Without a sign-in configured nothing is asked.

**Without a credential** the upload is limited in every mode: 25 MB a file, 100 MB a day per install, `Origin` or
`Referer` must be this site, and none is taken that would leave less than 1 GB of disk free. `UPLOAD_POST_AUTH=log`
(default) stores what passes and writes one line to `uploads/.upload-post-auth.jsonl` (time, mode, outcome, reason,
limit, page, size; no file name or content). `UPLOAD_POST_AUTH=enforce` refuses it. To see what `enforce` would
refuse, look for `"outcome": "let_through"` lines.

**Refusals** are JSON with `error` (words for the person) and `code`: `auth_required` / `not_from_this_site` (401),
`anon_too_large` (413), `anon_daily_limit` (429), `anon_disk_low` / `no_room` (507).

**Response:**

```json
{
  "original_name": "report.pdf",
  "filename": "a1b2c3d4.pdf",
  "url": "/uploads/a1b2c3d4.pdf",
  "type": "file",
  "content_preview": "Extracted text content...",
  "extracted_type": "pdf"
}
```

### GET /uploads/\{filename\}

Serve an uploaded file. Path traversal is guarded.

---

## Greetings

Manage agent greeting messages for session starts.

### GET /api/greetings

Return the full `greetings.json` file.

### GET /api/greetings/random

Return a single random greeting. Pass `?user=mike` for user-specific categories. Queued greetings (set via `/api/greetings/add`) take priority.

**Response:** `{ "greeting": "What can I help with?", "category": "random", "user": "mike" }`

### POST /api/greetings/add

Queue a contextual greeting for the next session start. Max 300 characters. Keeps the last 20 contextual greetings.

**Request body:** `{ "greeting": "Welcome back! I finished that report." }`

---

## Instructions

Live editor for agent instruction files (system prompts, identity, memory, etc.). Changes take effect on the next conversation request -- no restart needed.

### GET /api/instructions

List all registered instruction files with metadata, size, and existence status.

### GET /api/instructions/\{name\}

Read a single instruction file's content.

**Known file names:** `voice-system-prompt`, `soul`, `identity`, `agent`, `client`, `agents`, `user`, `tools`, `memory`, `claude`, `heartbeat`.

### PUT /api/instructions/\{name\}

Write new content to an instruction file.

**Request body:** `{ "content": "New file content..." }`

---

## Theme

Server-side persistence for user theme preferences.

### GET /api/theme

Return current saved theme colors.

**Response:** `{ "primary": "#0088ff", "accent": "#00ffff" }`

### POST /api/theme

Save theme colors.

**Request body:** `{ "primary": "#0088ff", "accent": "#00ffff" }` (hex `#rrggbb` format required)

### POST /api/theme/reset

Reset to default theme colors (`#0088ff` / `#00ffff`).

---

## Transcripts

Save and browse conversation transcripts.

### POST /api/transcripts/save

Save a listen-mode transcript to disk.

**Request body:** `{ "title": "Meeting Notes", "text": "Full transcript text..." }`

**Response:**

```json
{
  "saved": true,
  "path": "transcripts/2026-03-29/14-30-00_meeting-notes.txt",
  "date": "2026-03-29",
  "filename": "14-30-00_meeting-notes.txt",
  "words": 450
}
```

### GET /api/transcripts

List saved transcripts, newest first.

### GET /api/transcripts/\{date\}/\{filename\}

Read one transcript file. Returns plain text (`Content-Type: text/plain`).

---

## Onboarding

Persist onboarding wizard state on the server.

### GET /api/onboarding/state

Read onboarding state from the runtime directory. Returns `null` if no state exists.

### POST /api/onboarding/state

Save onboarding state. Body is the full state object (any JSON shape).

---

## Workspace

File browser for the OpenClaw agent workspace directory.

### GET /api/workspace/browse

List directory contents. Query param: `?path=Agent/memory`

**Response:**

```json
{
  "path": "Agent/memory",
  "entries": [
    {"name": "MEMORY.md", "type": "file", "size": 2048, "modified": 1711700000, "ext": ".md"}
  ]
}
```

### GET /api/workspace/tree

Return directories only (one level deep) for sidebar navigation. Query param: `?path=`

### GET /api/workspace/file

Read a text file's content (max 500 KB). Query param: `?path=Agent/MEMORY.md`

### GET /api/workspace/read

Same answer as above, always from the folder that `browse`, `PUT` and `DELETE` use. `GET /api/workspace/file`
is answered by the code-workspace route, so anything that lists with `browse` should open files here.

### PUT /api/workspace/file

Write content to a file in a writable workspace area.

**Query param:** `?path=Uploads/notes.txt`

**Request body:** `{ "content": "File content..." }`

Optional `base_sha256` (the `sha256` returned by `read`): the save is refused with 409 `{"changed": true}` if the file is no
longer that text.

### DELETE /api/workspace/file

Archive a file in a writable workspace area (renames to `.deleted`).

**Query param:** `?path=Uploads/old-file.txt`

### POST /api/workspace/mkdir

Create a new folder in a writable workspace area.

**Request body:** `{ "path": "Uploads/new-folder" }`

### GET /api/workspace/raw

Serve a raw file (images, audio, video, PDF) with correct content-type. Max 20 MB. Query param: `?path=Uploads/photo.jpg`

### GET /api/workspace/writable

Check if a workspace path is in a writable area. Returns the list of writable top-level areas: `Agent`, `Uploads`, `Canvas`, `Music`, `AI-Music`, `Transcripts`, `Voice-Clones`, `Icons`.

---

## ChatGPT Import

Import conversation history from ChatGPT data exports.

### POST /api/import/chatgpt

Upload and parse a ChatGPT export ZIP file. Conversations are stored as markdown files in the workspace.

**Request:** Multipart form with a `file` field (ZIP only, max 500 MB).

**Response:**

```json
{
  "status": "complete",
  "total": 150,
  "imported": 148,
  "skipped": 2,
  "errors": [],
  "conversations": [...]
}
```

### GET /api/import/chatgpt/conversations

List all imported conversations. Supports `?q=search` text filter and `?topic=python` topic filter.

### GET /api/import/chatgpt/conversation/\{filename\}

Read the markdown content of a single imported conversation.

### GET /api/import/chatgpt/status

Get import status and aggregate statistics (total conversations, word counts, topic distribution).

---

## ElevenLabs Hybrid

Bridge between ElevenLabs Conversational AI (voice layer) and OpenClaw (brain layer). Used when ElevenLabs handles voice I/O and OpenVoiceUI proxies the LLM.

### POST /api/elevenlabs-llm

Custom LLM endpoint for ElevenLabs. Receives OpenAI chat format, extracts the latest user message, streams it through the OpenClaw Gateway, strips canvas markers from the response, and returns clean text as OpenAI-compatible SSE for ElevenLabs TTS.

**Request body (OpenAI format):**

```json
{
  "messages": [
    {"role": "user", "content": "What's the weather?"}
  ]
}
```

**Response:** Server-Sent Events (SSE) stream in OpenAI delta format.

### GET /api/canvas-pending

Return and clear pending canvas commands extracted from OpenClaw responses. Polled by the ElevenLabs hybrid adapter during conversations.

**Response:** `{ "commands": [{"action": "present", "url": "/pages/stats.html"}] }`

---

## Admin

Administrative endpoints for gateway management, monitoring, and server diagnostics.

### GET /api/auth/check

Check if the current Clerk session is on the allowed user list.

**Response (200):** `{ "allowed": true, "user_id": "user_abc" }`
**Response (401):** `{ "allowed": false, "user_id": null, "reason": "not_signed_in" }`
**Response (403):** `{ "allowed": false, "user_id": null, "reason": "not_on_allowlist" }`

### GET /api/admin/gateway/status

Ping the OpenClaw Gateway (connect, handshake, disconnect).

**Response:** `{ "connected": true, "gateway_url": "ws://127.0.0.1:18791" }`

### POST /api/admin/gateway/rpc

Proxy an RPC call to the OpenClaw Gateway. Restricted to an allowlist of methods: `sessions.list`, `sessions.history`, `sessions.abort`, `chat.abort`, `chat.send`, `ping`, `status`, `agent.status`.

**Request body:** `{ "method": "sessions.list", "params": {}, "timeout": 10 }`

**Response:** `{ "ok": true, "result": {...} }` or `{ "ok": false, "error": "reason" }`

### POST /api/admin/install/start

Trigger agent-driven framework installation via the Gateway. Returns an SSE stream of installation progress.

**Request body:** `{ "url": "https://github.com/org/framework" }`

### GET /api/admin/clients

List all client directories under `<clients-root>/` with container status information (JamBot multi-tenant only).

### GET /api/server-stats

VPS resource snapshot -- CPU, RAM, disk, uptime, top processes, gateway status.

**Response:**

```json
{
  "cpu_percent": 15.2,
  "memory": {"used_gb": 8.5, "total_gb": 16.0, "percent": 53.1},
  "disk": {"used_gb": 25.0, "free_gb": 25.0, "total_gb": 50.0, "percent": 50.0},
  "uptime": "5d 3h 20m",
  "top_processes": [{"pid": 1234, "name": "node", "cpu": 5.2, "mem": 3.1}],
  "gateways": [...]
}
```

---

## Refactor Monitoring

Read-only views of refactor automation state files. Used by the refactor-dashboard canvas page.

### GET /api/refactor/status

Return the full `playbook-state.json` (all task statuses, phase gates).

### GET /api/refactor/activity

Return the last 50 entries from `activity-log.jsonl`, newest first.

### GET /api/refactor/metrics

Return `metrics.json` (line counts, test coverage, etc.).

### POST /api/refactor/control

Control the refactor automation: pause, resume, or skip a task.

**Request body:**

```json
{"action": "pause"}
{"action": "resume"}
{"action": "skip", "task_id": "P2-T6"}
```

---

## Report Issue

User-submitted bug and feedback reports. Reports are saved locally and optionally forwarded to the public feedback service.

### POST /api/report-issue

Save an issue report.

**Request body:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `type` | string | no | Issue type (max 50 chars, default: `other`) |
| `description` | string | yes | Description (max 2000 chars) |
| `context` | object | no | Additional context |

**Response:** `{ "ok": true, "saved": "2026-03-29_14-30-00_bug.json" }`

### GET /api/report-issues

List the last 50 issue reports, newest first.

---

## Registry (Pinokio)

Pinokio app registry check-in and checkpoint management.

### GET /registry/checkin

Pinokio check-in page. Renders an HTML page that reads the one-time token from the URL hash, posts a checkpoint snapshot to `api.pinokio.co`, and redirects back to Pinokio.

### POST /checkpoints/snapshot

Create a git snapshot and optionally publish it to the Pinokio registry. Called by the check-in page JavaScript. Requires `X-Registry-Token` header.

### GET /registry/debug

Debug endpoint showing the computed git SHA, canonical URL, and checkpoint hash for the registry.
