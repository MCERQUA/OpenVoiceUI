---
sidebar_position: 5
title: Voice & STT
---

# Voice & STT

OpenVoiceUI is a voice-first interface. The full pipeline runs: **microphone -> STT -> AI gateway -> TTS -> speaker**. This page documents the speech-to-text (STT) side of that pipeline and the voice session lifecycle that ties it all together.

For agent-side processing (prompt construction, tool execution, response generation), see the [OpenClaw documentation](https://openclaw.org).

## On the Screen

| Button | What it does |
|--------|--------------|
| **Talk** (lower edge) | Starts a call. While a call starts or runs it is red and says **End**. |
| **Type** (beside it) | Opens the transcript with the cursor in the message box. |
| **Wake**, **Mode**, **Hold** (left) | The wake word, the conversation mode, and push-to-talk, described below. |
| **Settings** (top) | The agent, the voice service and the voice. On a computer also a key to hold while you speak. |
| Round button (top right) | Settings, connectors, pages, music, a problem to report, sign out. Everything else is under **Advanced**. |

The dot beside "Settings" is grey while nothing runs, green while it listens, yellow while the agent works and light blue while it speaks.

## Voice Session Lifecycle

A voice session is managed by `VoiceSession` (`src/core/VoiceSession.js`). The session coordinates STT input, AI communication, and TTS output in a continuous loop:

1. **Session starts** -- STT begins listening, greeting is sent to AI
2. **User speaks** -- STT transcribes speech, accumulates text across Chrome results
3. **Silence detected** -- after a configurable delay with no new speech, the accumulated text is sent to the AI gateway
4. **AI responds** -- response text is sent to TTS for synthesis
5. **TTS plays** -- microphone is muted to prevent echo capture
6. **TTS ends** -- after a settling delay, microphone resumes listening
7. Repeat from step 2

## STT Modes

OpenVoiceUI supports three input modes, selectable per-profile or toggled at runtime:

### Continuous Listening

The default mode. STT runs continuously, transcribing everything the user says. Silence detection determines when the user has finished speaking and triggers the send.

The silence timer resets on every speech recognition result (interim or final), so it only fires when the user truly stops talking.

### Push-to-Talk (PTT)

The user holds a button to speak, releases to send. When PTT is active:

- Mic is muted by default (recognition is stopped)
- **Press**: `pttActivate()` -- clears mute, starts recognition
- **Release**: `pttRelease()` -- stops recognition, sends everything that was said during the hold, and only then re-mutes

PTT bypasses silence detection entirely. Chrome writes the last words down only after `recognition.stop()` and then fires `end`. The message goes out at that moment (after four seconds at the latest), also with the words that never became final. A recogniser that stops by itself while the button is held, as a phone's does after every pause, is started again. The app's voice waits until the button is released and the message is out. A hold ends by itself after five minutes (`maxHoldMs`): the browser can lose the moment of the release.

Switched off again, push-to-talk opens the microphone where it is expected and nowhere else: in a call (there at the end of the app's voice, if that sounds just then) and in Listen mode. The wake word does not listen while push-to-talk is on. It comes back when push-to-talk is switched off, or with the end of the call if there is one.

### Listen Mode

Listen mode (`ModeSelector` and `ListenPanel` in `src/app.js`) writes down what is said and sends nothing by itself. **It uses the same recogniser object as calls and push-to-talk.** With two objects every start pushes the other one out, and nobody is heard.

- `ModeManager.clawdbotMode.stt` is that object. The page makes a first one at once and replaces it in `ModeManager.attachSTT()`, as soon as the server has said which speech service is set. The first one is never started. Push-to-talk or Listen mode chosen before that begin with the right one. `window._sttInstance` can still be the first one, so do not start or stop that.
- The wake word waits until Listen mode is over.
- Chosen during a call, Listen mode writes down what is said until it is left; then the call hears the person again. A call that starts ends Listen mode.
- On a phone a page or a panel may lie over it. It writes on, and the bar at the lower edge says "Listening": a tap shows the panel, another one what was in front (`src/ui/OneThing.js`).
- When the assistant speaks, the microphone is shut. It opens again with the end of the answer, as in a call, and also a second after each sentence while the assistant works on.

### Wake Word

A passive listening mode that waits for a trigger phrase before starting a full conversation:

1. `WakeWordDetector` runs in the background, checking all speech (interim + final) for wake words
2. Default wake word: `"wake up"` (configurable per-profile)
3. When detected, the wake word detector stops and a full voice session starts
4. When the session ends (e.g., user says "go to sleep"), the wake word detector restarts

It never takes the microphone away from a call, Listen mode or push-to-talk. A tap on its button during a call or in Listen mode switches it on for afterwards, and the transcript says so (`ModeManager.wakeBlocked()`). `ClawdBotMode._wakeAgain()` starts it once nobody else needs the microphone. It counts as switched on from the tap, also while the browser still asks for the microphone, so a call that begins in that time switches it off.

**Chrome constraint:** Only one `SpeechRecognition` instance can be actively `.start()`ed at a time. The wake word detector and conversation STT use separate instances but never run simultaneously.

**The abort/restart loop in WakeWordDetector is normal.** Chrome periodically drops SpeechRecognition connections. The `onend` handler restarts after a 300ms delay. Speech is captured between cycles.

## Silence Detection

Silence detection is the mechanism that decides when the user has finished speaking in continuous mode. It works by accumulating text across multiple Chrome `SpeechRecognition` results and sending only after a period of silence.

### How it works

1. Every `onresult` event (interim or final) **resets** the silence timer
2. Final transcripts are **appended** to `accumulatedText` -- the user can speak across multiple Chrome final results without triggering a premature send
3. When no results arrive for `silenceDelayMs`, the timer fires and sends the accumulated text
4. Garbage filtering discards punctuation-only or single-character results

### Configuration

The silence timeout is configurable per-profile:

```json
{
  "stt": {
    "silence_timeout_ms": 3500
  }
}
```

| Value | Behavior |
|-------|----------|
| `null` | Platform default (3500ms) |
| `500` (minimum) | Very aggressive -- sends quickly, may cut off mid-thought |
| `3500` (default) | Balanced -- waits long enough for natural pauses |
| `10000` (maximum) | Very patient -- good for users who pause frequently |

The default of 3500ms was tuned up from 3000ms after reports of mid-sentence cutoffs.

## Echo Prevention (Mute/Unmute Cycle)

When TTS plays the AI's response through the speaker, the microphone picks up that audio. Without mitigation, STT would transcribe the AI's own speech as user input, creating a feedback loop.

OpenVoiceUI prevents this with a mute/unmute cycle:

### Mute phase (TTS starts)

When TTS begins playing (`tts.onSpeakingChange(true)`):

1. `stt.mute()` is called immediately
2. `isProcessing` is set to `true` (blocks `onresult` from processing)
3. `recognition.abort()` is called (discards in-flight results)
4. Silence timer is cleared
5. Accumulated text is discarded

`abort()` is used instead of `stop()` because `stop()` finalizes pending results (which would be TTS echo), while `abort()` discards them.

### Unmute phase (TTS ends)

When TTS stops playing (`tts.onSpeakingChange(false)`):

1. A **250ms settling delay** lets speaker audio decay before re-enabling the mic
2. `stt.resume()` is called -- clears the mute flag and explicitly calls `recognition.start()`
3. The recognition engine may have fully stopped during mute (since `onend` no longer auto-restarts while muted), so `resume()` must restart it

The 250ms delay was reduced from 600ms. Providers like DeepgramStreamingSTT that mute their audio pipeline during TTS need less settling time.

### Its own last words, or an answer?

In a call of the app (`ClawdBotMode` in `src/app.js`) the browser's own recogniser opens as soon as the answer is complete and the loudspeaker is silent (`AudioContext.outputLatency` says how far it lags behind). So a quick "yes please" is heard. The other providers open 1.1 seconds after the voice.

While the answer is not complete, the microphone stays shut between two pieces of the voice, but not for good: `_guardMic()` opens it 20 seconds after a piece began, or at the end of that piece when it is longer. The assistant may work on without a word for minutes, and a piece may never report that it is over.

When a phone call or another app interrupts the sound in the middle of a piece, the microphone waits, because the voice goes on from there. It waits 20 seconds at the most. If the sound is still interrupted then, the microphone opens and the rest of that voice is not spoken any more. The words stay on the screen.

The same holds when the sound system says that it runs and its clock stands still. And one limit asks no clock of the sound system at all: the microphone opens at the latest 20 seconds after the voice should have been over, counted from the last look at which both clocks went alike.

What the microphone still catches of the voice is told by the words (`src/core/ownVoice.js`), never by the time alone. The app keeps them with every piece of the voice, because the microphone can open before the answer is complete. It is the app's own voice, and dropped, when both are true:

- The words are what the voice has just said. Four words or more may come from anywhere in it, with one in four misheard. One to three words have to be exactly its last ones ("to day" is "today").
- They were there sooner than a person can say them: within a second, or half a second plus a fifth per word for longer ones.

In the first half second nobody can have begun to speak. There the end of the voice also counts when it was cut off or misheard ("day", "treat today"): the letters are compared, and one in four may be wrong.

`stt.tts_echo_cooldown_ms` in the profile changes the second. A longer time is for a loudspeaker that lags more than the browser says. The half second then lasts longer by the same amount, and in that time an answer that only repeats the last words of the voice has to be said twice.

A short refusal ("no", "stop", "wait", "cancel it") always counts, also when the voice ended with the same word. A "yes" that is also the last word of the voice counts once the second is over: nothing should happen because the app heard itself say yes. Words that are dropped are not shown as the person's, and the call listens on.

**Stop during a call** (at the answer, or "Stop speaking" at the side) ends the voice like any other end of it: the microphone opens, and the same rule decides what is the person. At the side the assistant works on. The rest of that reply is written and not spoken, because its next sentence would close the microphone while the person speaks. The voice is back with the next reply, or when the assistant takes the new words into the running one (`_hushed` in `src/app.js`).

## STT Providers

OpenVoiceUI supports multiple STT backends. The provider is selected per-profile.

| Provider | Type | API Key | Notes |
|----------|------|---------|-------|
| `webspeech` | Browser-native (Chrome Web Speech API) | None | Free, no setup. Default. Chrome/Edge only. |
| `deepgram` | Cloud API (batch) | `DEEPGRAM_API_KEY` | Accurate, handles accents well |
| `deepgram-streaming` | Cloud API (WebSocket) | `DEEPGRAM_API_KEY` | Real-time streaming, lowest latency |
| `deepgram-batch` | Cloud API (batch) | `DEEPGRAM_API_KEY` | Alias for `deepgram` |
| `groq` | Cloud API (Whisper) | `GROQ_API_KEY` | Fast cloud transcription via Groq |
| `whisper` | Local model | None | On-device, requires `whisper` Python package |
| `hume` | Cloud API | Via adapter | Part of Hume EVI adapter |
| `elevenlabs` | Cloud API | Via adapter | Part of ElevenLabs adapter |

### WebSpeech Provider Details

`WebSpeechSTT` (`src/providers/WebSpeechSTT.js`) wraps the browser's native `SpeechRecognition` API:

- **Free** -- no API key, no network requests for transcription
- Requires Chrome, Edge, or another Chromium-based browser
- The recognition instance is created lazily on first `start()` and persists for the lifetime of the page
- Uses `continuous: true` and `interimResults: true` for real-time feedback
- Manages its own mic stream (`getUserMedia`) and keeps it alive during active listening to avoid re-triggering permission prompts on iOS

## Profile STT Configuration

The full STT configuration block in a profile JSON:

```json
{
  "stt": {
    "provider": "webspeech",
    "language": "en-US",
    "silence_timeout_ms": 3500,
    "vad_threshold": null,
    "max_recording_s": null,
    "continuous": true,
    "wake_words": ["wake up"],
    "wake_word_required": false,
    "ptt_default": false
  }
}
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `provider` | string | `"webspeech"` | STT provider ID |
| `language` | string | `"en-US"` | BCP-47 language code |
| `silence_timeout_ms` | int or null | `null` (3500ms) | Silence delay before sending to AI |
| `vad_threshold` | int or null | `null` (35) | FFT amplitude threshold for voice detection (10-80, lower = more sensitive) |
| `max_recording_s` | int or null | `null` | Maximum recording duration in seconds (10-120) |
| `continuous` | bool or null | `null` | Enable continuous listening |
| `wake_words` | array or null | `["wake up"]` | Phrases that trigger wake word detection |
| `wake_word_required` | bool or null | `null` | Require wake word before starting session |
| `ptt_default` | bool or null | `null` | Start in push-to-talk mode |

## Architecture Notes

### Two SpeechRecognition Instances

The system creates up to two `SpeechRecognition` instances (for the WebSpeech provider):

1. **`WebSpeechSTT.recognition`** -- conversation STT, shared between VoiceSession and ClawdbotMode
2. **`WakeWordDetector.recognition`** -- passive wake word listener

Only one can be `.start()`ed at a time due to Chrome's constraint. Both can exist simultaneously.

### Why Instances Are Never Destroyed

Several parts of `app.js` apply monkey-patches to `stt.recognition` (for PTT integration, mode switching, etc.) within the first 200ms of creation. Destroying and recreating the instance would lose these patches. The instance is created once and persists for the page lifetime.

### Error Reporting

Real STT errors (not `no-speech` or `aborted`, which are normal Chrome behavior) are reported to `/api/stt-events` for server-side session monitoring. This enables tracking of microphone hardware failures and other issues across sessions.

What the person sees (`_onSpeechError` and `_keepTrying` in `src/app.js`, the words in `src/ui/OwnerNotice.js`):

- **A call or Listen mode that is on goes on.** The recogniser starts itself again after every stop, so a single error, or a break of a second or two while a headset connects, is not worth a word. After three errors within six seconds that last at least 2.5 seconds, a card says what is wrong and that the app keeps trying. The card goes away by itself: when the microphone has been open for two seconds without an error, when the person has been heard, or when the call ends. Only a permission has to come from the person. The recogniser goes on starting itself then, about three times a second, and hears him as soon as the browser allows it. The app's own request for the microphone is made again only when he taps "Try again".
- **A call or Listen mode that could not begin is taken back.** The card says why, and the button says Talk again.
- **A push-to-talk hold that does not work is said at once**, with "hold the button again". The call goes on.
