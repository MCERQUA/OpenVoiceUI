# Changelog

OpenVoiceUI uses calendar versioning (`YYYY.M.D`; a second release on the same day gets `-N`).
Every release is a git tag `vYYYY.M.D` on `main` with a GitHub Release that carries the full
notes. This file is the index: one short summary per release, newest first, linking to the full
notes. See [docs/RELEASING.md](docs/RELEASING.md) for how releases are cut.

## [Unreleased]

- Business store: the health answer says when the last backup was made also after a restart and in every worker; it is read from
  the newest backup file and checked once per file.
- Voice: what you say is sent after 3.5 seconds of quiet, with every speech engine. Deepgram streaming ignored the
  "Silence before sending" setting and sent after 1.2 seconds, in the middle of a sentence. A profile or the setting can
  still make it shorter.
- Voice: words said while the assistant thinks are heard. They go into the reply that is running, or after it. Words from
  just before the voice begins, and the first word after it, are no longer lost.
- Voice: a reply whose sound takes up to 45 seconds to arrive is no longer broken off by words said meanwhile, and words that
  the speech service delivers late are kept.
- Connections: a saved login or key can be removed (plus menu and admin page), not only overwritten. It leaves the
  vault and the settings files it was written to, and what stood there before comes back. Where something cannot be
  cleaned, the answer says so.
- Connections, hosted accounts: a removed key that the app cannot take out itself is marked for the server, which is
  asked to; the row says so until the server has measured that it is gone.
- The admin page no longer stands on "Loading" while the sign-in is slow: its screens open at once, and a request that
  was refused for lack of the sign-in goes once more when it is there.
- Connectors is in the admin menu only when there is something to connect in one click; the logins and keys are under Connections.
- Canvas Pages in the admin: a page's name opens it in a new tab.
- Agent Framework in the admin has "Add new framework": the frameworks that can be installed, with their setup.
- Service Health looks at the voices the way the voice page does: one without a key or with its machine off is no longer "healthy". A service known only by its saved key says "key saved".
- The agent editor lists the frameworks this installation has. A framework missing from its fixed list was shown as OpenClaw, and saving the agent switched it.
- An add-on whose keys the account already has says so in the Plugins list.
- After an update an open page loads itself again when nobody is talking, typing or using it.
- An update no longer puts new ready-made pages on an installation that is in use; it only renews the ones that are there.
  A new installation starts with the tools, without Beat Game, DJ booth, Dance stage and Sing-along. The `EXTRA_PAGES`
  setting names pages an installation wants (`EXTRA_PAGES=dj-booth,sing-along`). A page that is installed stays.
- Desktop, File Explorer, Grid Creator, Image Splitter and Terminal keep their controls clear of the app's own buttons
  when shown in the app's canvas; opened on their own they look as before.
- Audio Clip Creator: closing the canvas now stops a voice sample too, and a sample still being made does not start.
- Music pages in the app: Sing-along, DJ booth, Beat Game and Dance stage keep every control clear of the app's own
  buttons and reachable on small and lying-down phones (the DJ booth's crossfader bar no longer falls off the screen,
  and its tab panels have room).
- Closing the canvas now pauses what a page is playing and keeps the place; it stays paused until you press play. A
  song started in a page pauses the app's own music player.
- Sing-along and Dance stage: a line shown before it is sung is dimmed until its time.
- The unseen face notification no longer takes taps meant for what lies under it.
- New page: Dance stage (`[CANVAS:dance-stage]`). One to five characters dance to one of your songs in time with its beat
  and parts, with the words to sing along. The same song is always danced the same way. "Dance along" names the next
  move. A song without a beat map is swayed to, and the page says so. Calm lights follow the reduced-motion setting.
- Music pages: changing the tempo at the same pitch, or switching "keep pitch", while a song plays no longer leaves a short silence.
- DJ booth: auto mix tapped right after the page opens now waits up to 2 seconds for the tempos before it chooses the next song.
- Music pages: slowed with the same pitch, a loop's later laps and a seek no longer start with a trace of the sound from before them, or with a click.
- Sing-along: on short and lying-down phones the controls, song title and timing label no longer lie on the words; a long line gets smaller letters.
- Sing-along: ordered word timing no longer throws away timing a person pasted or shifted. A copy is kept, and "My timing" switches back to it.
- Sing-along: a song with saved lyric lines but no word timing now gets its "Word timing" button.
- New page: DJ booth (`[CANVAS:dj-booth]`). Two decks with EQ, filter, crossfader and a limiter; tempo and one-tap
  sync; waveforms with beats and parts; loops and jumps; voice or music off per deck when stems are saved (ordering them
  shows the credits before the click); auto mix, which blends into the next song and can keep going; four sound pads.
- Sing-along: word timing that was just ordered now replaces older saved timing, instead of being left unused.
- Music pages: a song slowed with its stems is now made a piece at a time, so it no longer holds the whole slowed song in
  memory. `song-kit.js` also names what pages need: `positionAt`, `heard`, `names`, `buffers`, `output`, `play({lead})`
  and `brake`.
- New ready-made page, Beat Game: a rhythm game played with your own songs, on a phone or a keyboard. Three levels,
  a timing test for Bluetooth headphones, practice at a slower speed, and a chart made from the saved note data, the
  cue sheet, or the recording itself. It works with nothing bought; ordering separate parts shows the credits first.
- Canvas page data: a `?merge=1` save that changes nothing no longer rewrites the file or makes a backup copy.
- Sing-along: with saved stems a "Singer's voice" slider (0 to 100), practice speed 70 to 100 % at the same pitch, tap a
  line to jump, repeat a line or section, and a gentle beat pulse. Ordering stems or word timing now shows the credits
  before the click. New shared script `/pages/_shared/song-kit.js` for music pages.
- Voice: words pushed with a command are answered for too, and words waiting for a touch end: after 10 minutes, or when
  more than three pushed messages wait, they stay on the screen unspoken, and the page and the server log say so.
- Voice: words the browser will not play on an untouched page are tried once and play after a touch, instead of being
  retried thousands of times; a sender that pushes words hears "delivered" only when their voice started.
- Voice: an agent can put the open app to sleep (wake-word mode) and wake it, without a turn that started in the app:
  `[SLEEP]` and `[WAKE]`. An outside command never opens a microphone that was switched off: `[WAKE]` works only out of
  wake-word mode. A heard wake word no longer hangs up a call that began during the camera check. The answer to `[SLEEP]`
  waits until the wake word has really started. `[SLEEP]` no longer cuts off an answer that is still on its way, and
  push-to-talk switched on during the camera check keeps the microphone off.
- Music (Suno): new actions for extending your own audio, mashups, cover pictures, recovering audio links, removing effects,
  MIDI, speech and a new voice check phrase, and `song_kit`, one answer with everything saved for a song. All stems of a
  split are now kept, and so is the second take of each generation. Run against the real API: `song_kit`, `recover_audio`,
  `cover_image`, `midi`, `stem_separate`, `remove_fx`, `speech`, `extend` and `cover`. `upload_extend`, `mashup`,
  `voice_regenerate`, `file_upload` of a local file and the new `generate` fields have only run against a stub.
- Skills: the Suno music guide covers the whole API, with a table from what you want to make to the exact call, and
  detail files under `skills/suno-music/reference/`.
- Voice: what the app says on its own (a song is ready or did not go through, work still running) is one sentence in the
  active assistant's own manner, asked from the quick model; with no answer only the screen says it. A reply that is only
  an action says nothing, and when no answer comes the screen offers "Try again" and the call keeps listening.
- Voice: when the assistant's gateway is busy, nothing is spoken. Your words are sent again after 5, 15 and 30 seconds
  only when the gateway refused them before anything was started; otherwise the screen says it is busy and you decide.
  When it is down, the other model answers.
- Connectors: an answer that carries words about an error is reported as a failed call.
- Uploads and pages: the bulk uploader and the image splitter show a file as saved only when the server's answer says so;
  website setup and the desktop say that a picture is going up; the sign-in message also fits a visitor who was not
  signed in before.
- Ready-made pages: every field, list and button has a name, some technical words are now plain ones, and on narrow
  phones Download and Save stay inside their card.
- The faces have new names: "JamBot Simple" (the eyes, before: AI Eyes), "JamBot Head" (before: AI Eyes Monitor) and "JamBot"
  (the full figure, before: AI Eyes Character). A face you chose stays chosen.
- "JamBot Head" is the 3D character up close: his monitor head, his shoulders, suit and tie, with the same eyes, mouth and
  gestures as the full figure. His head goes with your mouse or finger.
- JamBot counts on his fingers so that you can read it: the fingers that are up are straight and apart, the others folded.
  When he says "two" or "step three" he holds up that many.
- The main screen has its earlier look again: icon buttons at the sides, the call button on the left and the transcript
  button at the lower right. The call and microphone changes that came with the other look are out with it for now.
- A page that is not there says which one is missing and offers a way on.
- The edge around a canvas page has the page's own background colour, also when the active style has another one.
- Saving a profile keeps every setting in its file, also those the profile page does not know (greeting persona, own voice).
- Hub light and dark: the server now keeps each signed-in person's choice (System, Light or Dark) at `/hub/appearance`,
  so it follows them to another device, and the Hub page arrives already in it. The button in the Hub's top bar uses it.
- Several windows behind one address can open the app at the same time: its own files have a limit of their own
  (3000 a minute); `RATELIMIT_DEFAULT` still applies to everything else.
- An agent that acts in the open app can also open a YouTube video there; closing the canvas ends the video.
- Social posts work without a scheduler: when an approved post's time comes it stands under "Time to post" with the words
  for each platform ready to copy and the picture to save; "I posted it" closes it, and can be undone.
- Social posts, with a scheduler: an approved post with a day and time can go out by itself on that day, and can be taken out
  again or moved. Off everywhere until the server names the business in `SOC_POSTIZ_SCHEDULE_TENANTS` and its owner turns
  it on. A post that did not go out says why in plain words. A post that is in the scheduler is shown once in the calendar.
- Hub: a quote that a takeoff filled with measured surfaces, and that has no line items yet, shows them as a table
  (surface, material, thickness, net sq ft, board feet) under "Quantities, not priced yet".
- Maps: the server can look up an address, the roof planes of a building and a satellite picture for a page
  (`/api/maps/geocode`, `/roof`, `/satellite`); `/api/maps/config` follows the normal sign-in, and an optional
  `GOOGLE_MAPS_BROWSER_KEY` is the one handed to pages.
- Addresses in the United States can be looked up through the free Census service (`/api/geo/census`), without a key.
- Push-to-talk with the speech inputs `groq`, `deepgram-batch` and `external`: one hold is one message, also with a pause
  in it or longer than 45 seconds.
- Website setup on a phone: an earlier build no longer covers the form when the page opens, the build monitor stays as
  you have it, and the box for a failed upload stands above the buttons and can be closed.
- Uploads: `POST /api/upload` now asks for a signed-in session, the agent key or an upload grant. Without one an upload is
  limited to 25 MB a file and 100 MB a day, only from this site, and not on a nearly full disk; `UPLOAD_POST_AUTH=enforce`
  refuses it (default `log` stores and records it). A page served to a signed-in viewer keeps uploading after the session
  token runs out. A refused photo is tried again by itself, and the ones that stay missing are named. A full disk gives a
  clear message instead of a half file. Agents and scripts must send `X-Agent-Key`.
- Music: your own songs play after Spotify, SoundCloud or Bandcamp; "play it" plays the new song also when an older one
  has its title; a later command wins over an earlier one; a message sent afterwards can start music, in one window only;
  and when nothing can be heard the screen says why.
- Music: while a song or jingle is still being made, the assistant is told so with each message, so asking for it gets
  "not ready yet" instead of some other track from the library.
- Music with the app open in several windows: a message sent later that says stop reaches all of them, "next" goes to
  the one that is playing, and when such a message starts music in another window, the one that was playing stops once
  the new one plays. Songs you start yourself in two windows both play, with one exception: when a window could not
  play the song a message asked for, the next song started there within 200 seconds still stops the other window.
  A push is no longer lost after the device's clock is changed and the connection is renewed, and the second part of
  an answer can start the same song again.
- The agent can read back the page data it saved, so it can update a saved list instead of being refused.
- The app and the Hub open faster the second time: the browser keeps their scripts and styles and only asks
  whether they changed; the Hub's files are also sent compressed. A new version still arrives at the first visit.
- The Hub's first screen appears sooner on a slow connection: the page names the scripts it needs, so the browser asks
  for them all at once.
- Pictures and videos keep loading after the app is re-created: the key that signs their links is kept with the app's data.
- A new version of a song that changes only later lines is no longer counted as ordering the same song again.
- Saved keys and connected apps say what is true: a custom key, or a key no program loads yet, is shown as stored and
  not in use; a key for an installed add-on that does not take it is no longer a normal save; a value with a line break
  is refused where the app itself writes a settings file or sends a saved key to an add-on (what the add-on install and
  settings forms send on is checked by the host service, not by the app), and a pair is written whole or not at all; a key Supabase no longer knows reads as refused. An error detail beside an error code of
  zero counts as an error. IPv6 addresses, short labels such as "[HD: ...]" in titles and links to pages with brackets
  in their name stay usable, and a message on the connector page no longer covers the agent's notice.
- Saved keys: when a key is stored but could not be written where the app or the agent loads it, the page says it is
  saved and not active yet (also after a reload), instead of reporting a normal save.
- Connected apps: the agent is told which of the owner's connectors are on and how to use them, and which services a check
  found connected already. An error inside an answer with a success code counts as not done. After a refused key the card shows the reason, also on a phone; closing the window drops a key that was not sent.
- 3D character: the mouth on his screen opens as far as he speaks loud (normal speech hardly moved it), and is drawn a
  little bigger. Other faces draw it as before.
- File Explorer: text previews and the folder tree work again. File contents, file names and folder names can no longer
  run script in the page.
- A newer default page no longer overwrites an installed one without keeping the old copy as a page version.
- Workspace files opened directly (`/api/workspace/raw`) can no longer run script in your session (sandboxed, PDF excepted),
  and hidden files are not served.
- Stored sign-ins: the app refuses when the vault key is missing, unset or does not fit what is already stored, instead of
  making a new data key over it or writing plain text next to encrypted entries. Installs without a key behave as before.
- Canvas page PATCH (`/api/canvas/manifest/page/<id>`) no longer answers `ok` while dropping data: an unknown field name, a wrong
  type or an unreadable body is a 400, and manifest names it does not set are listed in `ignored`. `is_public: false` is always
  applied. `deliver_to_owner` (JSON boolean; `true` is admin only) and `voice_aliases` are accepted and saved.
- Connectors: services an account is already connected to (through the platform's own sign-in or a plugin that declares a
  `connection`) are listed as connected, each with the time of its last read-only check. A check that fails says so.
- Admin panel in the JamBot look: the hub's dark colours and blue accent, DM Sans and Epilogue served by the app (`src/fonts/`,
  SIL OFL), one inline line-icon set (Lucide, ISC) instead of emoji, status in words as well as colour, 44px touch targets
  on phones. Profiles says which agent is answering now.
- Admin > Workspace Files opens text files again (they are read from the same folder the list, Save and Delete use, via
  `GET /api/workspace/read`), and a file that could not be opened can no longer be saved over.
- Admin > Workspace Files no longer damages files on save: text that is not UTF-8 is not opened, CRLF stays CRLF, mixed line ends
  and byte-order marks open read only, and a file that changed since it was opened is not overwritten. Late answers and late
  saves no longer replace or discard typed text. File and item names can no longer run script from a button in the panel.
- Connectors show only where they work: the plus menu has a connector part when the account can store a key encrypted (own
  connectors) or a sign-in service is set up, and each appears by itself once that is there. The agent is told how to create a
  connector only on such an account; elsewhere `/mcp/connectors/drafts` answers 503 `not_available`. `CONNECTORS_TEST_VIEW=1`
  lists everything, marked as a test. "Platform Setup" is in the admin menu only for the operator.
- Create a connector: a button in the plus menu and in the connector window lets the owner add any app that takes an API key,
  by voice or by typing. The agent looks up how the app connects and saves a draft (`GET`/`POST /mcp/connectors/drafts`, agent key;
  the answer explains itself). The owner reads on a card which address receives the key and what the agent can do, and enters the
  key; a test call says pass, fail or cannot tell. The connector is then in the same list with the same switch, and its actions come
  through the existing connector proxy: only GET until the owner allows changes. A key is bound to exactly what was confirmed: a
  changed app is a new connector with a key of its own, and takes the place of the old one only after its test passed. Keys are only
  accepted when the vault is encrypted (`VAULT_KEK_PATH`). Apps that only offer a login are noted as not available yet. A connector
  whose test passed also leaves a recipe in `vault/connector-recipes/`: how the app connects, built from an allowlist, without
  anything about the owner; for an app or a word that is not on the list it only says "private". Removing, replacing or switching off
  a connector takes its permission to change things back. A tick box on the card (on by default), and later on the finished connector,
  lets the owner say no to that recipe: without a clear yes, also for a connector saved before the box existed, it only says "private".
- `OWNER_KEY_ORIGIN` (optional, an https origin of its own whose name starts with `keys-`, for example `https://keys-app.example.com`)
  moves entering a key for such a connector, allowing it to change things, and saying yes to its recipe again, to a page on that address that canvas pages cannot
  read, frame or call. The address serves nothing else, and needs the same Clerk instance. Being signed in there lasts 15 minutes and
  ends when signing out of the app. Known limit: a copy of its cookie made before signing out stays valid until the 15 minutes end.
  It signs with a secret derived from the vault key; without a usable vault key it lets nobody enter a key (503). Without the setting the key is entered in the app, as for the other connectors; a canvas page,
  which runs on the app's address, could then read it.
- Security: an id of a credential or connector in an address has exactly one spelling. One with a space, another letter case or an
  encoded character is refused with 400 before anything else is checked, on every `/api/vault/` route; a credential that was saved
  under such a name can still be changed and removed. Switching a connector on or off needs the session
  token in the `Authorization` header, not only the cookie.
- Security: anonymous canvas manifest read closed. With `CANVAS_REQUIRE_AUTH=true`, `GET /api/canvas/manifest`,
  `GET /api/canvas/manifest/page/<id>` (including the desktop layout), `GET /api/canvas/manifest/category`,
  `GET /api/canvas/mtime/<file>` and `GET /api/canvas/storage-findings` now need a Clerk session or the agent key
  (401 otherwise). The desktop shell, public pages and the audited public `_data` files stay open.
- Social posts have one home in two places: a new **Post Feed** desktop page (`/pages/post-feed.html`, seeded on boot) and the
  Hub's Social Media > Approvals and Calendar & Queue now mount the same component (`/jb/v1/social-approvals.js`) on the same
  `/api/biz/v1/soc` records. Approve, ask for changes, add a note, set a date, plan a new post (Facebook first; other platforms
  appear as they are connected) and see it all on a month or week calendar, in the Hub's own style. Hub pin moves to the
  jamdash commit that mounts it (also brings the Hub extension registry).
- Parakeet STT image now bakes the idle-memory fix: `MALLOC_MMAP_THRESHOLD_`/`MALLOC_TRIM_THRESHOLD_` pinned at 128 KiB so the
  model is really returned to the OS after the idle unload, and `PARAKEET_WARM_ON_START=0` so a restart no longer loads ~2 GB
  before anyone asks (first request loads it).
- The chat's plus menu has the same size on a phone as on a desktop. It took the full width there.
- The chat's plus menu, the connector window it opens and their messages show above the chat panel. They opened behind it.
- A page that plays every movement of the 3D JamBot, says in plain words what it should look like and when he does it, and keeps a
  mark (good / needs fixing) with a note (`src/face/mascot/moves/`, canvas page in `tools/face-mascot/canvas/`).
- 3D JamBot's hands touch what they are meant to touch: a clap is two flat palms that meet and part on the beat, and a hand on the
  hip lies on his jacket. His body is solid for his hands. He also sings songs that have no word times, when their sheet knows a singer.
- The music player looks and works as it did before the song manager; the manager opens from one small list button in it.
- After a typed message the status goes back to READY when the answer is complete. It stayed on SPEAKING until a reload, and the 3D
  character neither danced nor sang.
- A new song gets a quick cue sheet seconds after it is saved: tempo, beats, energy and sections, so the 3D character follows it at once.
  Beats that are not certain are left out. The style asked for is now kept with the song. Needs numpy; without it the step stays off.
- Song files: a second delete is refused, unclear paths get a clear answer, and a downloaded song that cannot be saved is kept.
- Songs can be managed in a popup in the music player: search, select several, move them to a playlist or to "Other", rename, delete.
  Nothing is erased: a deleted song goes to "Deleted" and can be put back. "Other" songs stay out of the library and of shuffle.
  Saving song details is safe when several things happen at once, and a late download no longer overwrites a song or its new title.
- 3D JamBot ("AI Eyes Character") dances what real dancers danced: recorded dances (CC BY 4.0, credit in
  `src/face/mascot/NOTICE-dances.md`) are chosen by the song's style, energy and tempo, start at the song's place in the bar and
  stay on its beat. While his hands perform the words a recorded dancer's hips and legs keep moving underneath. The three earlier
  clips are no longer used. The dances load after he is on screen; without them he dances his own moves as before. "Push it" in a
  lyric gets its hip pop, which is also one of his own dance moves.
- Repository organization pass: root docs moved into `docs/`, stale duplicates moved into
  `archive/`, README rewritten, community files added (Code of Conduct, this changelog,
  `.editorconfig`, issue-template config). See [docs/REPO-ORGANIZATION.md](docs/REPO-ORGANIZATION.md).
- Ready-made desktop pages fit a phone and say what the server really did; photos removed at the same moment keep the album record whole.
- The list of saved voice recordings needs a sign-in or the agent's key, like the recordings themselves.
- The app now gives its sign-in pass only to its own pages, and only they can ask it for something: an outside website shown
  in the canvas gets no pass and no answer. The server's own event file counts how often one is shown, by its domain only.
- Where login is required, the desktop, the file explorer and the terminal need the same sign-in as a private page. When
  the app's frame asks for one of them, or for any private page, a moment too early or just after a phone woke up, it
  waits for the fresh sign-in and opens the page without a click, with its query and #... part; the whole app is no
  longer loaded inside its own frame. Without login (the self-hosted default) nothing changes.
- After the sign-in the app always stays on its own address.
- A page inside a page gets the fresh sign-in too. "Please sign in again" is shown only when nobody is signed in; else the
  waiting page offers "Try again". A program that comes with a key gets 401 on the desktop, the file explorer and the
  terminal. Without a sign-in, `/pages/<name>` answers the same for every name that is not a public page.
- Links to uploaded pictures and files carry the address people open the app on, also when the assistant made the upload.
- A ready-made page that carries your own changes (an arranged desktop, a tool your agent improved) stays as it is
  when an update brings a new version; unchanged pages go on being updated. The platform admin can list the pages
  that were left alone.
- Sign-in: the website preview, the page proxy, the checkpoints view and the agent's control page are used with the
  normal sign-in (or the agent's key), and the preview follows its dev server's redirects inside the preview. The music
  player, own playlists, songs put away, the DJ transition, finished and failed Suno songs and job status are used the
  same way. Without a sign-in, the shared songs are listed and the newest is named, and the profile list gives names. A
  sign-in that has just run out brings you back to the page you asked for (a framed page asks the app around it and
  loads again); the player and the profile list renew it and ask once more. A test starts the app and holds the whole
  list of what is public.

## [2026.9.29] - 2026-09-29

- Gateway reconnect window now covers a real gateway restart; boot warm-up retries until the
  gateway answers and the container entrypoint waits for the gateway port.
- One-click vault Connectors (Supabase, GitHub, Netlify) with validate-before-save.
- Suno submit refusals (for example, out of credits) are reported to the user instead of failing
  silently.
- TTS fixes: the end of a reply is no longer cut off, no more double audio from interim TTS;
  push-to-talk works without a running call.
- Auth and canvas hardening; least-privilege permissions on CI workflows.
- Bundles OpenClaw `2026.5.7`.

## [2026.9.7] - 2026-09-07

- On-box speech-to-text (Parakeet) and Pocket TTS as a free local voice-clone provider.
- Opt-in wake-word auto-arm with a tunable wake threshold; faster first audio.
- Audio clip creator, camera capture with job albums, image splitter and grid creator rework.
- Grok/xAI providers and the booking plugin.
- Canvas pages locked by default; canvas data feeds require auth; upload CSP by file type.
- Bundles OpenClaw `2026.5.7`.

## [2026.7.15] - 2026-07-15

- Security hardening pass: upload stored-XSS, OAuth callback CSRF and auth fail-open fixes.
- Real Hume Octave TTS provider and an opt-in xAI Grok Realtime adapter.
- Full Suno suite (stems, personas, voice cloning, uploads) with durable task-id records.
- Canvas Styles (per-instance design-system picker) and a desktop/canvas overhaul.
- Rebuilt admin panel.

## [2026.6.9] - 2026-06-09

- Resemble TTS hardening (chunking, timeouts, retries, no silent voice substitution).
- `/api/auth/me` and `/api/history` endpoints.
- Dependency updates.

## [2026.5.30] - 2026-05-30

- Z.AI-direct slow/empty-turn fallback; persona-driven greetings replace canned fallbacks.
- Story engine API; mic mute held until the response stream ends.
- Dependency updates and community contributions.

## [2026.5.4] - 2026-05-04

- Fixed a cost leak where one song request could fire multiple paid Suno calls.
- Fixed bare "YES"/"NO" replies leaking to the user.
- Made an optional backend import non-fatal so a fresh image build starts cleanly.

## [2026.4.28-1] - 2026-04-28

- Removed the robotic browser speech filler during retry cascades.

## [2026.4.28] - 2026-04-28

- `bump-openclaw-version.sh` keeps the OpenClaw pin in sync across the Docker, Pinokio and native
  installers; the Pi coding agent ships as the default coding CLI.
- Deepgram marked optional in the installer (browser Web Speech is the default STT).

## [2026.4.19] - 2026-04-19

- Session recovery and interrupt handling: context-preserving recovery, empty-reply retries and
  steer-during-inference recovery.

## [2026.4.13] - 2026-04-13

- Deepgram and Web Speech push-to-talk reliability, server-side garbage-STT filter, Resemble TTS
  reliability.

## [2026.4.10] - 2026-04-10

- Plugin config API and settings panel, plugin catalog stubs, custom faces system, page-icon meta
  tags for canvas pages.

## [2026.4.7] - 2026-04-07

- Remote plugin catalog, conversation interject, external STT provider, text/voice mode toggle,
  sub-agent visibility, AI config admin panel.

## [2026.4.2] - 2026-04-02

- External (bring-your-own) STT provider; AI models and API keys admin panel; gateway auth and
  STT accumulation fixes.

## [2026.3.31] - 2026-03-31

- Text/voice mode toggle, sub-agent visibility, canvas screenshots, version display and update
  detection; Docusaurus documentation site.

## [2026.3.29-1] - 2026-03-29

- Re-publish of 2026.3.29 with an updated npm package.

## [2026.3.29] - 2026-03-29

- GLM-5-turbo default, admin panel overhaul, README overhaul; avatar content moved into the
  plugin system.

## [2026.3.28] - 2026-03-28

- Faster installs (heavy face-recognition dependencies made optional), clearer Docker errors,
  Dependabot and security scanning in CI, device-pairing fix for stock installs.

## [2026.3.27] - 2026-03-27

- First official release: one-click self-update, plugin system, canvas pages, voice studio and
  the initial TTS provider set.

[Unreleased]: https://github.com/MCERQUA/OpenVoiceUI/compare/v2026.9.29...HEAD
[2026.9.29]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/v2026.9.29
[2026.9.7]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/v2026.9.7
[2026.7.15]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/v2026.7.15
[2026.6.9]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/v2026.6.9
[2026.5.30]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/v2026.5.30
[2026.5.4]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/v2026.5.4
[2026.4.28-1]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/v2026.4.28-1
[2026.4.28]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/v2026.4.28
[2026.4.19]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/v2026.4.19
[2026.4.13]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/v2026.4.13
[2026.4.10]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/v2026.4.10
[2026.4.7]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/v2026.4.7
[2026.4.2]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/v2026.4.2
[2026.3.31]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/2026.3.31
[2026.3.29-1]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/2026.3.29-1
[2026.3.29]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/2026.3.29
[2026.3.28]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/2026.3.28
[2026.3.27]: https://github.com/MCERQUA/OpenVoiceUI/releases/tag/2026.3.27
