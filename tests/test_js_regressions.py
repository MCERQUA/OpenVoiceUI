"""Browser-provider regression tests in tests/js/ that must run in CI, not only by hand.

tests/js/deepgram-streaming-ptt.test.js covers push-to-talk in DeepgramStreamingSTT. Switching
PTT mode on before a call left the whole call with no mic stream: every hold opened a Deepgram
socket, sent zero audio, and nothing reached the agent (measured 2026-09-14 in Chromium against
live Deepgram). A node test that only runs by hand would not catch that coming back, so pytest
runs it.

tests/js/ptt-button-standalone.test.js covers PTT with no call running: it must send the
words the same way the transcript text box does, then give the mic back. Before, such a press
only changed the button colour.

tests/js/upload-body-ios.test.js covers uploads from iPhones. On tenant-i 2026-09-30, 19 uploads from
Safari 26.6.2 reached the server as multipart with content_length=0 (WebKit bugs 319396/319985):
static/sw.js re-issued every POST through respondWith(fetch(...)), and the bulk upload path sent
the picker's disk-backed File instead of bytes the page had read. The test fails on both.

tests/js/transcript-panel-input.test.js covers the chat panel text box: it must be a form so Enter, a phone's
Send key and the send icon all submit once, every other button in it must be type="button", it opens by
default and can grow to the top of the screen, and dock() must undo a detach completely.

tests/js/safe-redirect.test.js covers the post-login ?redirect= target. The login shell sends a
browser back there after it refreshes a stale session, and a bare startsWith('/') check let
protocol-relative targets ('//host', '/\\host', '/<tab>/host') send it to another origin.

tests/js/push-channel.test.js covers the proactive-push socket. It rode only on /ws/clawdbot, which
the app opened only on a voice-mode SWITCH; the default mode never switched, so no browser on any
tenant ever connected and every background-job result logged "no connected browsers" (2026-11-14).
init() must open /ws/push itself and the channel must reconnect on its own.

tests/js/hold-speech-while-thinking.test.js covers speech said while the agent is thinking. WebSpeechSTT
is deaf from the moment it hands over a transcript until the reply's TTS has played; on a comms-brain tenant
2026-11-14 (replies take 15-30 s to start) everything the owner said in that window was lost. With the profile
opt-in conversation.hold_speech_while_thinking the words are held and sent once the reply is over. The test
fails on an app.js without the change.

tests/js/proactive-canvas-url.test.js covers a PUSHED [CANVAS_URL:...] (an agent the owner texted while the
app was open on a TV pushes a YouTube embed). The push handler stripped the tag and never opened it while the
reply path did (2026-11-24). All three paths now share one handler, openCanvasUrlTag, and the private-URL block
still applies. The test fails on an app.js without the change.

tests/js/canvas-page-case.test.js covers [CANVAS:<id>] for a mixed-case page (yt-EFdA5duvOas-b.html). The
menu lowercased the id, missed the manifest key and loaded a lowercased filename that 404s (2026-11-24,
809 mixed-case page files on the fleet). Ids keep their case; a case-insensitive match is used only when it is
unique. The test fails on an app.js without the change.

tests/js/transcript-attach-flow.test.js covers attaching a photo to a chat message on a phone (test-dev
2026-12-05): the photo went up only on Send with nothing on screen, the text vanished, a second line went
out first without the photo, and the photo message then hit /interject mid-reply and was dropped. The photo
now uploads on attach with progress on a thumbnail chip, text and chip stay until it was handed over, and a
mid-reply photo message goes as its own turn. The test fails on an app.js without the change.

tests/js/interject-not-delivered.test.js covers a message sent while a reply is still coming: what the
server could not deliver goes out as the next turn, once. A hang-up drops only what was spoken (typed words
and pictures still go). A change of agent or session drops all that waits, but only once it worked, and
nothing waiting is sent while it runs; the two agent switches and the two resets are all run. What is
dropped is marked at that message in the transcript. The test fails on an app.js without the change.

tests/js/music-player.test.js covers what the player plays and what it says when it cannot: an own song after
Spotify or SoundCloud (it answered "No music files" where every song is generated), two commands close
together, and a browser that wants a tap, a missing file or a song still being made (nothing was shown).

tests/js/song-banner-head.test.js covers the "song in the making" banner on a phone: the face area the 3D
character is drawn in has to keep the top of his head under it.

tests/js/canvas-own-pages-only.test.js covers who may talk with the app through the canvas frame, which can show
an outside website too: only our own pages get the sign-in pass, and only they can ask the app for something. The
test fails on an app.js without the change.

tests/js/owner-problems-are-said.test.js covers what the app says when something does not work: a refused or
missing microphone, an answer that does not come, a sign-in that could not be checked. It also covers that a call and
Listen mode go on while the microphone is gone, and that the card about it goes away by itself. It runs the real
conversation class, mode manager, transcript and buttons over a small page (app-harness.js, mini-dom.js). It fails
on an app.js without the change.

tests/js/owner-answers-and-files.test.js covers how an answer is shown (links, code to copy, lists, own pictures,
and that no text ever becomes a tag), how an attached file looks to the owner and what the agent gets, the reasons
why a file did not go, and Send as Stop. It fails on an app.js without the change.

tests/js/owner-one-thing.test.js covers what happens on a phone when something is opened: it gets the screen, the
transcript and the side buttons step back and come back untouched, and the browser's Back closes one thing per press
and leaves the app only when nothing is open. It runs the app's real page control, transcript, console and panels
with a made-up browser history. It fails on an app.js without the change.

tests/js/owner-first-minute.test.js covers what someone meets who opens the app for the first time: Talk and Type in
words, a name for a screen reader on every button, box and list, answers that are announced, a player that says why
there is no song, and a connector list that says it did not come. It fails on an app.js without the change.

tests/js/owner-menus.test.js covers the menus: the gear menu starts with what an owner uses and keeps the rest under one
closed entry, every entry opens a place that is there (held against src/admin.html and the settings window), and an owner
reads plain words in the settings and the report form. It fails on an app.js without the change.

tests/js/quick-answer.test.js covers a spoken call right after the assistant's voice: a quick answer is heard and sent,
the assistant's own words are not, and the call never goes deaf. The same after Stop. voice-room.js is the room: a voice
that sounds, a person who says one word after the other, a microphone that hears only while it is started. It fails on an
app.js without the change. voice-speed-fixes.test.js covers the start of a call and streamed voices.

tests/js/push-to-talk-call.test.js covers the push-to-talk button, and a key for it, during a call: everything that was
said while it was held is sent once, whenever the text is there, and the microphone is shut again afterwards.

tests/js/push-to-talk-off.test.js covers push-to-talk being switched off: the microphone opens in a call and in listen
mode only, and the wake word gets it back.

tests/js/listen-mode.test.js covers Listen mode where it meets a call, the wake word, push-to-talk, the assistant's voice
and a page that is still loading: one recogniser for all of them, and what is said is written down once.

tests/js/microphone-asked.test.js covers the time while the browser still asks for the microphone: a call that is ended,
begun again or left for Listen mode, and the wake word switched on just before. What was chosen last has the microphone,
and nothing else keeps it open.

tests/js/ptt-long-hold.test.js covers one push-to-talk hold in the three speech inputs that record first and send
afterwards: a pause or 45 seconds do not end it, a release that never arrives does after five minutes, and hands-free
listening ends its turns as before.

tests/js/website-setup-phone.test.js covers the website setup page on a phone: a build found when the page opens shows
only its title bar, one just started opens the monitor, and the box for a failed upload stands above the buttons and closes.

Skips only when node is absent, and the skip is visible in pytest output. CI (ubuntu-latest)
always has node.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

JS_TESTS = Path(__file__).resolve().parent / "js"


@pytest.mark.parametrize("name", [
    "deepgram-streaming-ptt.test.js",
    "ptt-button-standalone.test.js",
    "transcript-panel-input.test.js",
    "upload-body-ios.test.js",
    "safe-redirect.test.js",
    "profile-no-stale-restore.test.js",
    "push-channel.test.js",
    "app-control.test.js",
    "music-player.test.js",
    "song-banner-head.test.js",
    "song-jobs.test.js",
    "hold-speech-while-thinking.test.js",
    "typed-reply-status.test.js",
    "player-playlist-select.test.js",
    "proactive-canvas-url.test.js",
    "canvas-page-case.test.js",
    "canvas-own-pages-only.test.js",
    "transcript-attach-flow.test.js",
    "takeoffs-previous.test.js",
    "takeoffs-proofs-answers.test.js",
    "connectors-plus-menu.test.js",
    "create-connector.test.js",
    "find-app.test.js",
    "interject-not-delivered.test.js",
    "owner-problems-are-said.test.js",
    "owner-answers-and-files.test.js",
    "owner-one-thing.test.js",
    "owner-first-minute.test.js",
    "owner-menus.test.js",
    "quick-answer.test.js",
    "push-to-talk-call.test.js",
    "push-to-talk-off.test.js",
    "listen-mode.test.js",
    "microphone-asked.test.js",
    "voice-speed-fixes.test.js",
    "ptt-long-hold.test.js",
    "website-setup-phone.test.js",
])
def test_js_regression_suite(name: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    proc = subprocess.run(
        [node, str(JS_TESTS / name)], capture_output=True, text=True, timeout=120
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
