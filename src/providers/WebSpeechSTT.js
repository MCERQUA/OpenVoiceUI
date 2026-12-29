/**
 * WebSpeechSTT — Browser-native speech recognition provider (Web Speech API)
 * Free, no API keys needed.
 *
 * Usage:
 *   import { WebSpeechSTT, WakeWordDetector } from './WebSpeechSTT.js';
 *
 *   const stt = new WebSpeechSTT();
 *   stt.onResult = (text) => console.log('Heard:', text);
 *   await stt.start();
 */

// Detect iOS — affects mic stream lifetime and recognition restart timing
const _isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent) && !window.MSStream;

// Post real STT errors to the server so session monitoring can track them.
// no-speech and aborted are normal Chrome behaviour — don't report those.
function _reportSTTError(error, message, source = 'stt') {
    try {
        fetch('/api/stt-events', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ error, message, provider: 'webspeech', source }),
        }).catch(() => {}); // fire-and-forget, never block STT
    } catch (_) {}
}

// ===== WEB SPEECH STT =====
// Browser-native speech recognition (free, no API keys needed)
class WebSpeechSTT {
    constructor() {
        this.recognition = null;
        this.isListening = false;
        this.onResult = null;
        this.onError = null;
        this.onListenFinal = null;   // Listen panel hook — called with each final transcript
        this.onInterim = null;       // Listen panel hook — interim text

        // Silence detection for continuous listening
        this.silenceTimer = null;
        this.silenceDelayMs = 3500; // people pause while they think; the profile and Settings can change it
        this.accumulatedText = '';
        this.isProcessing = false;

        // When the last new word came in. The app compares it with the end of its own voice (src/core/ownVoice.js).
        this.heardAt = 0;
        this._wordCount = 0;
        this._kept = false;              // muted with words that were not sent yet: they go out after the reply

        // PTT support
        this._micMuted = false;
        this._pttHolding = false;
        this._pttFlushing = false;       // let go: the last words are still being written down
        this._pttFlushTimer = null;
        this.maxHoldMs = 300000;         // push-to-talk: longest hold (5 min)
        this._pttMaxTimer = null;
        this._pttRestoreMuted = false;   // what _micMuted goes back to after the hold
        this._interim = '';              // the words that are not final yet
        this._running = false;           // from start() to `end`
        this._refused = false;           // the browser did not allow it the last time

        // Keep mic stream alive during active listening (critical on iOS —
        // releasing and re-acquiring the stream can re-trigger permission prompts)
        this._micStream = null;

        // Store constructor ref — recognition instance is created on first start(),
        // NOT in constructor. Having two SpeechRecognition instances (even if only
        // one is started) causes Chrome to route audio incorrectly, breaking wake word.
        this._SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
        if (!this._SpeechRecognition) {
            console.warn('Web Speech API not supported in this browser');
        }
    }

    // Create the recognition instance on first use and wire up all handlers.
    // Called once from start(), then the instance persists forever.
    // Monkey-patches in app.js poll for stt.recognition and apply within 200ms.
    _ensureRecognition() {
        if (this.recognition) return true;
        if (!this._SpeechRecognition) return false;

        this.recognition = new this._SpeechRecognition();
        this.recognition.continuous = true;
        this.recognition.interimResults = true;
        this.recognition.lang = 'en-US';
        this.recognition.maxAlternatives = 1;

        this.recognition.onresult = (event) => {
            if (this.isProcessing) return;
            if (this._micMuted) return;  // PTT mode — mic should be silent
            if (!this.isListening && !this._pttHolding && !this._pttFlushing) return;   // written down after hang-up

            // ANY result (interim or final) means the user is still speaking.
            // Reset the silence timer on every event so we never cut off mid-speech.
            if (this.silenceTimer) {
                clearTimeout(this.silenceTimer);
                this.silenceTimer = null;
            }

            let finalTranscript = '', interim = '';
            for (let i = 0; i < event.results.length; i++) {
                const words = event.results[i][0].transcript;
                if (!event.results[i].isFinal) interim += words;
                else if (i >= event.resultIndex) finalTranscript += words;
            }

            const before = this.accumulatedText;
            if (finalTranscript.trim()) {
                // APPEND — user can speak across multiple Chrome final results
                this.accumulatedText = this.accumulatedText
                    ? this.accumulatedText + ' ' + finalTranscript.trim()
                    : finalTranscript.trim();
                console.log('STT Final:', finalTranscript, '| Accumulated:', this.accumulatedText);
            }

            this._interim = interim;

            // A final often brings the words of the interim before it once more, half a second later: only a new
            // word counts.
            const count = `${this.accumulatedText} ${interim}`.match(/\S+/g)?.length || 0;
            if (count > this._wordCount) {
                this._wordCount = count;
                this.heardAt = Date.now();
            }

            // Listen panel hook
            // false: not the person, the app heard itself.
            if (finalTranscript.trim() && this.onListenFinal?.(finalTranscript.trim()) === false) {
                this.accumulatedText = before;
                this._wordCount = before.match(/\S+/g)?.length || 0;
            }

            // During PTT hold, just accumulate — pttRelease() will flush
            if (this._pttHolding) return;

            // Start/restart silence timer — only fires when Chrome stops sending ANY results
            if (this.accumulatedText) this._waitForQuiet();
        };

        this.recognition.onerror = (event) => {
            if (event.error === 'no-speech' || event.error === 'aborted') {
                console.log('STT:', event.error, '(normal, will auto-restart)');
                return;
            }
            this._refused = event.error === 'not-allowed' || event.error === 'service-not-allowed';
            if (event.error === 'audio-capture') {
                console.error('STT: audio-capture — microphone hardware unavailable');
                _reportSTTError('audio-capture', 'Microphone hardware unavailable', 'stt');
                if (this.onError) this.onError('audio-capture');
                return;
            }
            console.error('STT Error:', event.error);
            _reportSTTError(event.error, `STT recognition error: ${event.error}`, 'stt');
            if (this.onError) this.onError(event.error);
        };

        this.recognition.onend = () => {
            this._running = false;
            if (this._pttHolding) this._keepRest();
            this._pttHandOver();   // let go before: now everything he said is there
            if (this.isListening && !this.isProcessing && !this._pttHolding && this._interim.trim()) {
                this._keepRest();   // it ended by itself in the middle of his words
                this._waitForQuiet();
            }
            // Listen on: always in a hands-free call, else while the button is held (a phone's recogniser stops
            // after every pause). A hold that is not allowed is not tried again: the browser could ask him each time.
            const wanted = () => (this._pttHolding && !this._refused)
                || (this.isListening && !this.isProcessing && !this._micMuted);
            if (wanted()) setTimeout(() => { if (wanted()) this._run(); }, _isIOS ? 500 : 300);
        };

        console.log('STT: SpeechRecognition instance created');
        return true;
    }

    _waitForQuiet() {
        clearTimeout(this.silenceTimer);
        this.silenceTimer = setTimeout(() => {
            const text = this.accumulatedText.trim();
            // Filter out garbage: punctuation-only, single words under 3 chars
            const meaningful = text.replace(/[^a-zA-Z0-9]/g, '');
            if (text && meaningful.length >= 2 && !this.isProcessing) {
                console.log('Sending to AI:', text);
                this.isProcessing = true;
                if (this.onResult) this.onResult(text);
                this._forget();
            } else if (text) {
                console.log('STT filtered garbage:', text);
                this._forget();
            }
        }, this.silenceDelayMs);
    }

    // start() throws while it runs, and while it is still stopping: fine, `end` starts it again.
    _run() {
        try {
            this.recognition.start();
            this._running = true;
            this._refused = false;
        } catch (e) {}
    }

    isSupported() {
        return !!this._SpeechRecognition;
    }

    async start() {
        if (this._micMuted) return false;
        if (!this._ensureRecognition()) {
            console.error('Speech recognition not supported');
            return false;
        }

        // Request mic permission and keep the stream alive.
        try {
            if (!this._micStream) {
                // echoCancellation lets the browser's AEC subtract speaker output
                // (TTS playback) from the mic signal — first-line defence against
                // the agent hearing its own voice (issue #78).
                const stream = await navigator.mediaDevices.getUserMedia({
                    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true }
                });
                // Asked for twice (Talk, End, Talk while the browser asks him): one is enough, the other would stay open.
                this._micStream?.getTracks().forEach(t => t.stop());
                this._micStream = stream;
            }
        } catch (e) {
            console.error('Mic access failed:', e.name, e.message);
            if (e.name === 'NotFoundError' || e.name === 'DevicesNotFoundError') {
                if (this.onError) this.onError('no-device');
            } else {
                if (this.onError) this.onError('not-allowed');
            }
            return false;
        }

        try {
            this.isListening = true;
            this.recognition.start();
            this._running = true;
            console.log('STT started');
            return true;
        } catch (e) {
            if (this._running) return true;   // it runs already, or is still stopping: then `end` starts it again
            console.error('Failed to start STT:', e);
            this.isListening = false;
            return false;
        }
    }

    stop() {
        this._forget();   // said just before the end: it must not go out with the next call
        if (this.recognition) {
            this.isListening = false;
            this.isProcessing = false;
            this._micMuted = false;
            this._endHold();
            this._pttRestoreMuted = false;
            this.recognition.stop();
            console.log('STT stopped');
        }
        // Release the mic stream when fully stopped
        if (this._micStream) {
            this._micStream.getTracks().forEach(t => t.stop());
            this._micStream = null;
        }
    }

    // What was heard so far is done with: sent, or not wanted.
    _forget() {
        if (this.silenceTimer) {
            clearTimeout(this.silenceTimer);
            this.silenceTimer = null;
        }
        this.accumulatedText = '';
        this._interim = '';
        this._wordCount = 0;
        this._kept = false;
    }

    /** Throw away what was heard and not sent: it was not meant for the assistant (listen mode). */
    dropWords() {
        this._forget();
    }

    // Listens on after a result. Words that came since then, or before a reply, stay.
    resetProcessing() {
        if (this.isProcessing && !this._kept) this._forget();
        this.isProcessing = false;
    }

    /** Alias for mute() — VoiceConversation calls pause() during greeting. */
    pause() {
        this.mute();
    }

    /**
     * Mute STT immediately — called when TTS starts speaking.
     * Aborts the recognition engine entirely so it stops capturing mic audio.
     * This prevents speaker echo from being transcribed during TTS playback.
     * onend fires after abort but won't restart (isProcessing=true blocks it).
     * resume() will call recognition.start() when TTS is done.
     *
     * NOTE: abort() vs stop() — abort() discards in-flight results,
     * stop() finalizes them. We use abort() to discard TTS echo.
     * isProcessing=true alone is not enough — recognition keeps running
     * and physically captures speaker audio via mic when only flagged.
     */
    mute() {
        if (!this.isProcessing) {
            // Said before the reply began to sound. abort() would throw away what is not final yet.
            this._keepRest({ tail: true });
            this._kept = !!this.accumulatedText;
            clearTimeout(this.silenceTimer);
            this.silenceTimer = null;
        }
        this.isProcessing = true;
        if (!this._kept) this._forget();
        if (this.recognition) {
            try { this.recognition.abort(); } catch (e) {}
        }
    }

    /**
     * Resume STT after TTS finishes — clears mute flag and explicitly
     * restarts the recognition engine (which may have stopped during mute).
     * Called by VoiceSession._resumeListening() after the settling delay.
     * Called while it listens already, it changes nothing: what the person is saying stays.
     */
    resume() {
        if (this.isProcessing && !this._kept) this._forget();
        this.isProcessing = false;
        if (this._kept) {
            this._kept = false;
            if (!this._pttHolding) this._waitForQuiet();   // goes out with what follows, or alone after the usual quiet
        }
        if (this.isListening && !this._micMuted) this._run();
    }

    // --- PTT helpers (called from PTT code in app.js) ---

    /**
     * PTT activate — start listening for push-to-talk.
     * Called when user presses the PTT button.
     */
    pttActivate() {
        // Muted in push-to-talk mode, listening when a key is held in a hands-free call. Not while the hold
        // before is still being written down: _micMuted has not been put back yet.
        if (!this._pttHolding && !this._pttFlushing) this._pttRestoreMuted = this._micMuted;
        // What he has said so far stays: hands-free before the press, or in the hold just before.
        if (this.isProcessing) this._forget();
        this._endHold();
        this._pttHolding = true;
        // Letting go ends the hold. This only ends one whose release never arrives.
        this._pttMaxTimer = setTimeout(() => { if (this._pttHolding) this.pttRelease(); }, this.maxHoldMs);
        this._micMuted = false;
        this.isProcessing = false;
        if (this.silenceTimer) { clearTimeout(this.silenceTimer); this.silenceTimer = null; }
        if (this._ensureRecognition()) this._run();
    }

    /**
     * PTT release — stop listening and hand over what was said.
     * Called when user releases the PTT button.
     *
     * The last words are written down only after stop(), and then comes `end`. So the hand-over waits for
     * that, four seconds at most, and the mic is muted after it: words from a muted mic are dropped here
     * (onresult) and in the app (onResult).
     */
    pttRelease() {
        this._pttHolding = false;
        this._pttFlushing = true;
        if (!this._running) { this._pttHandOver(); return; }
        this._pttFlushTimer = setTimeout(() => this._pttHandOver(), 4000);
        try { this.recognition.stop(); } catch (e) {}
    }

    // Let go in the middle of a word, or the recogniser stopped: words that did not become final count as they are.
    _keepRest(info) {
        const rest = this._interim.trim();
        this._interim = '';
        if (!rest) return;
        if (this.onListenFinal?.(rest, info) === false) {      // the app heard itself
            this._wordCount = this.accumulatedText.match(/\S+/g)?.length || 0;
            return;
        }
        this.accumulatedText = `${this.accumulatedText} ${rest}`.trim();
    }

    _pttHandOver() {
        if (!this._pttFlushing) return;
        this._keepRest();
        const text = this.accumulatedText.trim();
        if (text) {
            console.log('PTT release — sending:', text);
            this.isProcessing = true;
            if (this.onResult) this.onResult(text);
        }
        this._forget();
        this._endHold();
        this._micMuted = this._pttRestoreMuted;
    }

    _endHold() {
        this._pttHolding = this._pttFlushing = false;
        clearTimeout(this._pttFlushTimer);
        clearTimeout(this._pttMaxTimer);
    }

    /**
     * PTT mute — stop recognition and discard.
     * Called when PTT mode is toggled ON (mic off by default).
     */
    pttMute() {
        this._pttRestoreMuted = true;
        if (this._pttFlushing) return;   // what he has just said still goes out; the mic is muted after it
        this._pttHolding = false;
        this._micMuted = true;
        this.isProcessing = true;
        this._forget();

        if (this.recognition) {
            try { this.recognition.stop(); } catch (e) {}
        }
    }

    /**
     * PTT unmute — listening goes on, if it was on. Whether it has to begin is for the app to say.
     * Called when PTT mode is toggled OFF.
     */
    pttUnmute() {
        this._pttRestoreMuted = false;
        if (this._pttFlushing) return;   // the same: the mic opens after it
        this._pttHolding = false;
        this._micMuted = false;
        this.isProcessing = false;
        this._forget();
        if (this.isListening) this._run();   // a stop() just before may still be on its way: then onend starts it
    }
}

// ===== WAKE WORD DETECTOR =====
// Listens for wake words in passive mode.
// Uses getUserMedia() before recognition.start() — without an active mic stream,
// Chrome's SpeechRecognition immediately aborts every cycle and never captures speech.
class WakeWordDetector {
    constructor() {
        this.recognition = null;
        this.isListening = false;        // on, also while the browser still asks him for the microphone
        this._asking = false;
        this.onWakeWordDetected = null;
        this._micPermissionGranted = false;

        // Wake words to listen for (overridden per-profile via applyProfile)
        this.wakeWords = ['wake up'];

        // Check browser support
        const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
        if (!SpeechRecognition) {
            console.warn('Web Speech API not supported in this browser - wake word detection unavailable');
            return;
        }

        this.recognition = new SpeechRecognition();
        this.recognition.continuous = true;
        this.recognition.interimResults = true;   // Must be true — Chrome produces nothing without it
        this.recognition.lang = 'en-US';

        this.recognition.onresult = (event) => {
            // Check ALL results (interim + final) for wake words
            for (let i = event.resultIndex; i < event.results.length; i++) {
                const transcript = event.results[i][0].transcript.toLowerCase();
                console.log(`Wake word detector heard (${event.results[i].isFinal ? 'final' : 'interim'}):`, transcript);

                if (this.wakeWords.some(wakeWord => transcript.includes(wakeWord))) {
                    console.log('Wake word detected!');
                    if (this.onWakeWordDetected) {
                        this.onWakeWordDetected();
                    }
                    return; // Stop checking once detected
                }
            }
        };

        this.recognition.onerror = (event) => {
            if (event.error === 'no-speech' || event.error === 'aborted') {
                return; // Normal during passive listening
            }
            console.warn('Wake word detector error:', event.error);
            _reportSTTError(event.error, `Wake word error: ${event.error}`, 'wake_word');
        };

        this.recognition.onend = () => {
            // Auto-restart if we're supposed to be listening.
            // 300ms delay gives Chrome time to release the speech service connection.
            if (this.isListening) {
                setTimeout(() => {
                    if (this.isListening) {
                        try {
                            this.recognition.start();
                        } catch (e) {
                            // Already started
                        }
                    }
                }, 300);
            }
        };
    }

    isSupported() {
        return this.recognition !== null;
    }

    /**
     * True: it listens. False: it could not start. Null: stop() came while the browser was still asking him, because a
     * call needed the microphone or he switched it off.
     */
    async start() {
        if (!this.recognition) {
            console.error('Speech recognition not supported');
            return false;
        }
        this.isListening = true;

        // Ensure mic permission is granted before recognition.start().
        // Without this, Chrome aborts every cycle. We release the stream
        // immediately — we just need the permission grant, not the raw audio.
        // Holding the stream can starve SpeechRecognition of mic access.
        if (!this._micPermissionGranted) {
            this._asking = true;
            try {
                const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
                stream.getTracks().forEach(t => t.stop()); // Release immediately
                this._micPermissionGranted = true;
                console.log('Wake word: mic permission granted');
            } catch (e) {
                console.error('Wake word: mic access failed:', e.name, e.message);
                const wanted = this.isListening;
                this.isListening = false;
                return wanted ? false : null;
            } finally {
                this._asking = false;
            }
            if (!this.isListening) return null;
        }

        try {
            this.recognition.start();
            console.log('Wake word detector started');
            return true;
        } catch (e) {
            // It runs already (a second tap while the browser was still opening the microphone), or a stop() just before
            // is still on its way, and then `end` starts it again. Either way it is on, as he wants it.
            if (e.name === 'InvalidStateError') return true;
            console.error('Failed to start wake word detector:', e);
            this.isListening = false;
            return false;
        }
    }

    stop() {
        if (this.recognition) {
            this.isListening = false;
            this.recognition.stop();
            console.log('Wake word detector stopped');
        }
    }

    async toggle() {
        if (this.isListening && !this._asking) {      // a second tap while the browser asks: he still wants it on
            this.stop();
            return false;
        } else {
            return await this.start();
        }
    }
}

export { WebSpeechSTT, WakeWordDetector };
