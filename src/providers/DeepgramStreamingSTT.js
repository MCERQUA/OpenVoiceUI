/**
 * DeepgramStreamingSTT — Real-time streaming speech recognition via Deepgram WebSocket.
 *
 * Instead of recording a blob, stopping, uploading, and waiting (like DeepgramSTT),
 * this streams raw audio directly to Deepgram's WebSocket API as the user speaks.
 * Transcripts come back in real-time — no batch upload delay.
 *
 * Falls back to WebSpeechSTT automatically if Deepgram is unavailable (bad key,
 * network issue, outage). The fallback is transparent — all callbacks and PTT
 * methods are proxied through, so callers don't need to know which engine is active.
 *
 * Drop-in replacement for DeepgramSTT / GroqSTT / WebSpeechSTT.
 *
 * Usage:
 *   import { DeepgramStreamingSTT } from './DeepgramStreamingSTT.js';
 *
 *   const stt = new DeepgramStreamingSTT();
 *   stt.onResult = (text) => console.log('Heard:', text);
 *   await stt.start();
 */

import { WebSpeechSTT } from './WebSpeechSTT.js';

class DeepgramStreamingSTT {
    constructor(config = {}) {
        this.serverUrl = (config.serverUrl || window.AGENT_CONFIG?.serverUrl || window.location.origin).replace(/\/$/, '');
        this.isListening = false;
        this.onResult = null;
        this.onError = null;
        this.onListenFinal = null;   // Listen panel hook — called with each final transcript
        this.onInterim = null;       // Called with interim text as user speaks
        this.isProcessing = false;
        this.accumulatedText = '';
        this.firstHeardAt = 0;       // when the first words of accumulatedText arrived
        this._interimText = '';      // heard, but not yet final

        // PTT support
        this._micMuted = false;
        this._pttHolding = false;
        this._muteActive = false;
        this._pttRestoreMuted = false; // mute state to return to when a press ends
        this._pttFlushing = false;     // released; waiting for Deepgram's last finals
        this._pttFlushTimer = null;
        this._flushWs = null;          // the socket that was sent CloseStream
        this._flushText = '';          // the released press's text, incl. finals from that socket
        this._openingStream = false;   // a no-call press is waiting on getUserMedia

        // Profile-overridable settings (same interface as DeepgramSTT)
        this._silenceDelayMs = 3500;     // how long the user must be quiet before the words are sent (see _quietMs)
        this.accumulationDelayMs = config.accumulationDelayMs ?? null; // optional: wait at least this long after Deepgram's own 500ms
        this.vadThreshold = 25;          // Not used (Deepgram server-side VAD), kept for profile compat
        this.minSpeechMs = 300;          // Not used (Deepgram server-side VAD), kept for profile compat
        this.maxRecordingMs = 45000;     // Not used (streaming is continuous), kept for profile compat

        // Deepgram WebSocket state
        this._ws = null;
        this._stream = null;
        this._audioCtx = null;
        this._processorNode = null;
        this._sourceNode = null;
        this._accumulationTimer = null;
        this._keepAliveInterval = null;
        this._reconnecting = false;
        this._intentionalClose = false;
        this._reconnectFailures = 0;
        this._connectPromise = null;   // in-flight _connectWebSocket()
        this._quietAt = 0;             // when the quiet timer is due
        this._lastWordsAt = 0;         // when words were last heard
        this._finalizing = false;      // asked Deepgram for the last words; sending when they come
        this._tailUntil = 0;           // after mute(): finals for audio from before it are kept until then
        this._mutedAudio = [];         // the newest audio of a mute: [{ from, pcm }]
        this._unsentAudio = [];        // audio recorded while the socket was not open
        this._sentMs = 0;              // audio sent on this socket: Deepgram's clock (`start` in its results)
        this._dropBefore = 0;          // results for audio from before this are not wanted (seconds on that clock)
        this._interimStart = null;     // where the piece of audio of _interimText begins
        this._interimUntil = 0;        // and where its last word ends
        this._replaced = null;         // the one of these that was replaced last
        this._provisional = null;      // interim words that were taken as they were: { text, start, until, before, at, sent, shown }

        // Deepgram model config
        this._model = config.model || 'nova-2';
        this._language = config.language || 'en';

        // Fallback: WebSpeechSTT when Deepgram is unavailable
        this._fallback = null;       // lazily created WebSpeechSTT
        this._usingFallback = false; // true when actively using fallback

        // Hallucination filtering (same set as server-side)
        this._hallucinations = new Set([
            'thank you', 'thanks for watching', 'thanks for listening',
            'subscribe', 'please subscribe', 'like and subscribe',
            'the end', 'subtitles by', 'translated by', 'closed captioning',
            'voice command for ai assistant', 'voice command for ai',
            'thanks', 'thank you so much',
        ]);
        this._hallucinationSubstrings = [
            'voice command for ai', 'thanks for watching', 'thanks for listening',
            'like and subscribe', 'please subscribe',
            'subtitles by', 'translated by', 'closed captioning',
        ];
    }

    // The profile and the Settings slider write this one; the fallback engine must follow it.
    get silenceDelayMs() { return this._silenceDelayMs; }
    set silenceDelayMs(ms) {
        this._silenceDelayMs = ms;
        if (this._fallback) this._fallback.silenceDelayMs = ms;
    }

    isSupported() {
        return !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
    }

    async start() {
        if (this.isListening) return true;
        // PTT mode (_micMuted) does not block start(). The mic stream, socket and
        // audio pipeline come up muted — onaudioprocess drops audio while
        // _micMuted — so a PTT hold streams at once. Refusing here left no mic
        // stream for the whole call when PTT mode was switched on before the call
        // started: every hold then opened a socket and sent zero audio.

        // If already in fallback mode, delegate
        if (this._usingFallback && this._fallback) {
            return this._fallback.start();
        }

        try {
            // Get mic stream
            if (!this._stream || !this._stream.active) {
                this._stream = await navigator.mediaDevices.getUserMedia({
                    audio: {
                        echoCancellation: true,
                        noiseSuppression: true,
                        sampleRate: 16000,
                    }
                });
            }

            // Connect to Deepgram WebSocket
            const connected = await this._connectWebSocket();
            if (!connected) {
                console.warn('Deepgram unavailable — falling back to WebSpeech');
                return this._activateFallback();
            }

            // Start streaming audio
            this._startAudioPipeline();

            this.isListening = true;
            this._reconnectFailures = 0;
            console.log('Deepgram Streaming STT started');
            return true;
        } catch (error) {
            console.error('Failed to start Deepgram Streaming STT:', error);
            // Mic errors should not trigger fallback — they'd fail on WebSpeech too
            if (error.name === 'NotFoundError' || error.name === 'DevicesNotFoundError') {
                if (this.onError) this.onError('no-device');
                return false;
            } else if (error.name === 'NotAllowedError') {
                if (this.onError) this.onError('not-allowed');
                return false;
            }
            // Network / Deepgram error — try fallback
            console.warn('Deepgram error — falling back to WebSpeech');
            return this._activateFallback();
        }
    }

    stop() {
        if (this._usingFallback && this._fallback) {
            this._fallback.stop();
            this.isListening = false;
            return;
        }

        this.isListening = false;
        this._micMuted = false;
        this._muteActive = false;
        this._intentionalClose = true;

        this._stopAudioPipeline();
        this._closeWebSocket();
        this._clearTimers();
        this._forgetWords();   // speech is never sent after hang-up

        // Release mic stream
        if (this._stream) {
            this._stream.getTracks().forEach(t => t.stop());
            this._stream = null;
        }

        console.log('Deepgram Streaming STT stopped');
    }

    resetProcessing() {
        if (this._usingFallback && this._fallback) {
            this._fallback.resetProcessing();
            return;
        }
        // Words heard since the last result stay: they are the start of the next one.
        this.isProcessing = false;
    }

    /** Throw away what was heard and not sent: it was not meant for the assistant (listen mode). */
    dropWords() {
        this._forgetWords();
        this._clearQuiet();
        this._tailUntil = 0;
        this._unsentAudio = [];
        this._mutedAudio = [];
        this._provisional = null;
        this._dropBefore = this._sentMs / 1000;   // and what Deepgram still owes of it
        this._sendFinalize();
        if (this._fallback) this._fallback.dropWords?.();
    }

    _forgetWords() {
        this.accumulatedText = '';
        this._interimText = '';
        this._finalizing = false;
        this.firstHeardAt = 0;
    }

    /** Alias for mute() — VoiceConversation calls pause() during greeting. */
    pause() {
        this.mute();
    }

    /**
     * Mute STT — called when TTS starts speaking.
     * Sends KeepAlive to Deepgram to pause without disconnecting. No audio is
     * sent from here on, but what was said before is kept: Deepgram is asked for
     * the words it still owes, and resume() goes on from there.
     */
    mute() {
        if (this._usingFallback && this._fallback) {
            this._fallback.mute();
            return;
        }
        if (!this._muteActive) {
            this._tailUntil = Date.now() + 2500;
            this._mutedAudio = [];
            this._sendFinalize();
        }
        this._muteActive = true;
        this.isProcessing = true;
        this._finalizing = false;
        this._clearQuiet();
        // Don't close the WebSocket — just stop sending audio.
        // Deepgram's KeepAlive keeps the connection alive without audio.
        this._sendKeepAlive();
    }

    /**
     * Resume STT after TTS finishes.
     * Audio pipeline is still running, just start paying attention again.
     * since: when the reply stopped sounding. What was recorded from then on is
     * sent too, so the first word after a reply is not lost.
     */
    resume({ since } = {}) {
        if (this._usingFallback && this._fallback) {
            this._fallback.resume();
            return;
        }
        const wasMuted = this._muteActive;
        this._muteActive = false;
        this.isProcessing = false;
        if (wasMuted) {
            if (since) {
                for (const { from, pcm } of this._mutedAudio) {
                    const cut = Math.max(0, Math.round((since - from) * 16)) * 2;   // 16 samples of 2 bytes per ms
                    if (cut < pcm.byteLength) this._sendAudio(pcm.slice(cut));
                }
            }
            this._mutedAudio = [];
            this._keepInterim({ tail: true });
            this.firstHeardAt = 0;         // what comes now is heard anew
        }
        // Said before the reply: goes out with what follows, or alone after the usual quiet.
        if (this.accumulatedText.trim() && !this._accumulationTimer && !this._pttHolding) this._waitForQuiet(this._quietMs());

        // If WebSocket died during mute, reconnect
        if (this.isListening && !this._micMuted && (!this._ws || this._ws.readyState !== WebSocket.OPEN)) {
            this._connectWebSocket().then(ok => {
                if (ok) {
                    this._startAudioPipeline();
                } else {
                    // Reconnect failed — fall back
                    console.warn('Deepgram reconnect failed on resume — falling back to WebSpeech');
                    this._activateFallback();
                }
            }).catch(err => {
                console.error('Deepgram Streaming STT: reconnect on resume failed:', err);
                this._activateFallback();
            });
        }
    }

    // --- PTT helpers (proxy to fallback when active) ---

    pttActivate() {
        if (this._usingFallback && this._fallback) { this._fallback.pttActivate(); return; }
        // Remember the mute state to return to on release — muted in PTT mode,
        // unmuted when a hotkey press interrupts hands-free listening. While a
        // previous release is still flushing, _micMuted has not been restored
        // yet, so keep the value recorded by that press. (That flush keeps
        // running on its own socket; closing it here lost its last finals.)
        if (!this._pttHolding && !this._pttFlushing) this._pttRestoreMuted = this._micMuted;

        this._pttHolding = true;
        this._micMuted = false;
        this._muteActive = false;
        this.isProcessing = false;
        this._forgetWords();
        this._clearQuiet();

        // No mic stream means no call is running (start() never ran, or stop()
        // released it). Open the mic for this press; the app releases it again
        // with stop() once the message is sent.
        if (!this._stream || !this._stream.active) {
            this._openStreamForPress();
            return;
        }

        // Ensure WebSocket and audio pipeline are active
        if (!this._ws || this._ws.readyState !== WebSocket.OPEN) {
            this._connectWebSocket().then(ok => {
                if (ok) this._startAudioPipeline();
            });
        }
    }

    /** PTT with no call running: get the mic, then the socket and audio pipeline, for this press. */
    async _openStreamForPress() {
        if (this._openingStream) return;   // a press moments ago is already opening it
        this._openingStream = true;
        try {
            this._stream = await navigator.mediaDevices.getUserMedia({
                audio: {
                    echoCancellation: true,
                    noiseSuppression: true,
                    sampleRate: 16000,
                }
            });
        } catch (error) {
            console.error('PTT: microphone unavailable:', error);
            if (this.onError) this.onError(error.name === 'NotAllowedError' ? 'not-allowed' : 'no-device');
            return;
        } finally {
            this._openingStream = false;
        }
        // Released before the mic came up: there is nothing to stream, so give it back.
        if (!this._pttHolding) {
            this._stream.getTracks().forEach(t => t.stop());
            this._stream = null;
            return;
        }
        const ok = await this._connectWebSocket();
        if (ok) this._startAudioPipeline();
    }

    pttRelease() {
        if (this._usingFallback && this._fallback) { this._fallback.pttRelease(); return; }
        if (!this._pttHolding) return;
        // A second release before the previous flush finished (a very fast double
        // press): fold that flush into this one rather than juggling two.
        if (this._pttFlushing) this._finishPttFlush();
        this._pttHolding = false;
        // _micMuted stays false until the transcript is delivered: ClawdbotMode's
        // stt.onResult checks `if (this.stt._micMuted) return;` and would drop it.
        this._pttFlushing = true;
        // This press's text, plus finals still to come on the socket being
        // flushed — kept apart from a new press that starts before the flush ends.
        const ws = this._ws;
        if (!ws || ws.readyState !== WebSocket.OPEN) this._keepInterim();   // no final will come for it
        this._flushText = this.accumulatedText;
        this._forgetWords();

        if (ws && ws.readyState === WebSocket.OPEN) {
            // CloseStream makes Deepgram send its remaining finals, then Metadata,
            // then close the socket — the close is the "everything delivered"
            // signal. A fixed 300ms wait raced it: on a short press the final only
            // exists after CloseStream, so a slow round trip lost the transcript.
            // Detach the socket so the next press opens a fresh one instead of
            // streaming into this closing one.
            this._flushWs = ws;
            this._ws = null;
            this._stopKeepAlive();
            ws.addEventListener('close', () => {
                if (this._flushWs === ws) this._finishPttFlush();
            }, { once: true });
            try { ws.send(JSON.stringify({ type: 'CloseStream' })); } catch (_) {}
            // Safety cap in case the close never arrives.
            this._pttFlushTimer = setTimeout(() => this._finishPttFlush(), 2000);
        } else {
            // No open socket (still connecting, or no call): nothing more will arrive.
            this._finishPttFlush();
        }
    }

    /** Deliver the flushed PTT transcript, restore the pre-press mute state, re-open the socket. */
    _finishPttFlush() {
        if (!this._pttFlushing) return;
        this._pttFlushing = false;
        if (this._pttFlushTimer) { clearTimeout(this._pttFlushTimer); this._pttFlushTimer = null; }
        const flushWs = this._flushWs;
        this._flushWs = null;
        if (flushWs && flushWs.readyState < WebSocket.CLOSING) {
            try { flushWs.close(); } catch (_) {}
        }

        const text = this._flushText.trim();
        this._flushText = '';
        if (this._pttHolding) {
            // Already holding again: send both utterances together on that
            // release instead of starting a request mid-press.
            if (text) this.accumulatedText = this.accumulatedText ? text + ' ' + this.accumulatedText : text;
            return;
        }
        if (text && this.onResult) {
            console.log('PTT release — sending:', text);
            this.isProcessing = true;
            this.onResult(text);   // call BEFORE restoring mute so the gate is open
        }
        // Back to the pre-press state: muted in PTT mode, listening after a hotkey
        // press during hands-free mode (always muting here left hands-free dead).
        this._micMuted = !!this._pttRestoreMuted;
        if (this._micMuted) this._unsentAudio = [];   // recorded after the button was let go

        // Re-open the socket now so the next press (or hands-free listening)
        // streams at once instead of losing its first words to the handshake.
        if (this.isListening && !this._ws) {
            this._connectWebSocket().then(ok => {
                if (ok) this._startAudioPipeline();
            });
        }
    }

    pttMute() {
        if (this._usingFallback && this._fallback) { this._fallback.pttMute(); return; }
        this._pttHolding = false;
        this._micMuted = true;
        this._pttRestoreMuted = true;
        this.isProcessing = true;
        this._forgetWords();
        this._unsentAudio = [];
        this._mutedAudio = [];
        this._clearQuiet();
    }

    pttUnmute() {
        if (this._usingFallback && this._fallback) { this._fallback.pttUnmute(); return; }
        this._micMuted = false;
        this._pttRestoreMuted = false;
        this._pttHolding = false;
        this.isProcessing = false;
        this._muteActive = false;  // clear stuck TTS mute from when TTS played during PTT mode
        this._forgetWords();

        if (this.isListening && (!this._ws || this._ws.readyState !== WebSocket.OPEN)) {
            this._connectWebSocket().then(ok => {
                if (ok) this._startAudioPipeline();
            });
        }
    }

    // ---- Fallback ----

    /**
     * Activate WebSpeech fallback. Tears down any Deepgram state, creates a
     * WebSpeechSTT instance, wires all callbacks through, and starts it.
     */
    _activateFallback() {
        // Clean up Deepgram state
        this._stopAudioPipeline();
        this._closeWebSocket();
        this._clearTimers();
        // Release mic stream — WebSpeech manages its own
        if (this._stream) {
            this._stream.getTracks().forEach(t => t.stop());
            this._stream = null;
        }

        this._usingFallback = true;

        if (!this._fallback) {
            this._fallback = new WebSpeechSTT();
        }
        this._fallback.silenceDelayMs = this._silenceDelayMs;

        // Wire callbacks through so callers see the same interface
        this._syncFallbackCallbacks();

        console.warn('[STT] Now using WebSpeech fallback');
        // Report so the UI can show a notice if desired
        try {
            fetch('/api/stt-events', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    error: 'deepgram-fallback',
                    message: 'Deepgram unavailable — using WebSpeech fallback',
                    provider: 'deepgram-streaming',
                    source: 'stt',
                }),
            }).catch(() => {});
        } catch (_) {}

        return this._fallback.start().then(ok => {
            this.isListening = ok;
            return ok;
        });
    }

    /**
     * Sync current callback references to the fallback instance.
     * Called when fallback activates and whenever callbacks might have changed.
     */
    _syncFallbackCallbacks() {
        if (!this._fallback) return;
        this._fallback.onResult = (...args) => { if (this.onResult) this.onResult(...args); };
        this._fallback.onError = (...args) => { if (this.onError) this.onError(...args); };
        this._fallback.onListenFinal = (...args) => this.onListenFinal?.(...args);   // its false counts there too
        // WebSpeechSTT has onInterim — proxy it
        this._fallback.onInterim = (...args) => { if (this.onInterim) this.onInterim(...args); };
    }

    // ---- WebSocket Connection ----

    _connectWebSocket() {
        // One attempt at a time: a PTT press during the token fetch would
        // otherwise open a second socket and orphan the first.
        if (!this._connectPromise) {
            this._connectPromise = this._openWebSocket().finally(() => { this._connectPromise = null; });
        }
        return this._connectPromise;
    }

    async _openWebSocket() {
        // Get a temporary API key from our server (don't expose the real key to the browser)
        let apiKey;
        try {
            const resp = await fetch(`${this.serverUrl}/api/stt/deepgram/token`);
            if (!resp.ok) {
                console.error('Deepgram token endpoint failed:', resp.status);
                return false;
            }
            const data = await resp.json();
            apiKey = data.token;
            if (!apiKey) {
                console.error('Deepgram token endpoint returned no token');
                return false;
            }
        } catch (err) {
            console.error('Failed to get Deepgram token:', err);
            return false;
        }

        return new Promise((resolve) => {
            const params = new URLSearchParams({
                model: this._model,
                mip_opt_out: 'true', // Deepgram keeps audio and text for training unless every request says no (no price change)
                language: this._language,
                smart_format: 'true',
                punctuate: 'true',
                interim_results: 'true',
                utterance_end_ms: '1000',
                vad_events: 'true',
                endpointing: '500',
                encoding: 'linear16',
                sample_rate: '16000',
                channels: '1',
            });

            const url = `wss://api.deepgram.com/v1/listen?${params}`;
            this._intentionalClose = false;

            let ws;
            try {
                ws = new WebSocket(url, ['token', apiKey]);
            } catch (err) {
                console.error('Deepgram WebSocket creation failed:', err);
                resolve(false);
                return;
            }
            this._ws = ws;

            const timeout = setTimeout(() => {
                if (ws.readyState === WebSocket.CONNECTING) {
                    console.error('Deepgram WebSocket connection timeout');
                    ws.close();
                    resolve(false);
                }
            }, 5000);

            ws.onopen = () => {
                clearTimeout(timeout);
                console.log('Deepgram WebSocket connected');
                this._reconnectFailures = 0;
                this._startKeepAlive();
                const waiting = this._unsentAudio;
                this._unsentAudio = [];
                if (ws === this._ws) {
                    this._sentMs = this._dropBefore = 0;   // a new socket begins at 0
                    this._provisional = null;
                    if (!this._micMuted) waiting.forEach((pcm) => this._sendAudio(pcm));
                }
                resolve(true);
            };

            ws.onmessage = (event) => {
                // A replaced socket is ignored; the one flushing a PTT release
                // still delivers its last finals.
                if (ws !== this._ws && ws !== this._flushWs) return;
                this._handleMessage(event, ws);
            };

            ws.onerror = (event) => {
                clearTimeout(timeout);
                console.error('Deepgram WebSocket error:', event);
            };

            ws.onclose = (event) => {
                clearTimeout(timeout);
                console.log(`Deepgram WebSocket closed (code: ${event.code})`);
                // A replaced or flushing socket closing must not stop the current
                // socket's KeepAlive or trigger a reconnect.
                if (ws !== this._ws) {
                    resolve(false);
                    return;
                }
                this._stopKeepAlive();

                // Auto-reconnect if not intentional and still supposed to be listening
                if (!this._intentionalClose && this.isListening && !this._micMuted && !this._reconnecting) {
                    this._reconnectFailures++;

                    // After 3 failed reconnects, give up and fall back to WebSpeech
                    if (this._reconnectFailures >= 3) {
                        console.warn(`Deepgram: ${this._reconnectFailures} reconnect failures — falling back to WebSpeech`);
                        this._activateFallback();
                        return;
                    }

                    this._reconnecting = true;
                    const delay = Math.min(1000 * Math.pow(2, this._reconnectFailures - 1), 5000);
                    console.log(`Deepgram: reconnecting in ${delay}ms (attempt ${this._reconnectFailures}/3)...`);
                    setTimeout(() => {
                        this._reconnecting = false;
                        if (this.isListening && !this._intentionalClose) {
                            this._connectWebSocket().then(ok => {
                                if (ok) {
                                    this._startAudioPipeline();
                                } else {
                                    // Connection failed — count as another failure and maybe fallback
                                    this._reconnectFailures++;
                                    if (this._reconnectFailures >= 3) {
                                        console.warn('Deepgram: reconnect failed — falling back to WebSpeech');
                                        this._activateFallback();
                                    }
                                }
                            });
                        }
                    }, delay);
                }

                resolve(false);
            };
        });
    }

    _closeWebSocket() {
        this._stopKeepAlive();
        // Abandon an in-progress PTT flush (call ended, or falling back).
        this._pttFlushing = false;
        if (this._pttFlushTimer) { clearTimeout(this._pttFlushTimer); this._pttFlushTimer = null; }
        if (this._flushWs) {
            try { this._flushWs.close(); } catch (_) {}
            this._flushWs = null;
        }
        this._flushText = '';
        if (this._ws) {
            this._intentionalClose = true;
            // Send CloseStream to get final transcript before closing
            if (this._ws.readyState === WebSocket.OPEN) {
                try {
                    this._ws.send(JSON.stringify({ type: 'CloseStream' }));
                } catch (_) {}
            }
            this._ws.close();
            this._ws = null;
        }
    }

    _sendKeepAlive() {
        if (this._ws && this._ws.readyState === WebSocket.OPEN) {
            try {
                this._ws.send(JSON.stringify({ type: 'KeepAlive' }));
            } catch (_) {}
        }
    }

    /** Ask Deepgram for the final text of everything it has been sent so far. */
    _sendFinalize() {
        if (!this._ws || this._ws.readyState !== WebSocket.OPEN) return false;
        try {
            this._ws.send(JSON.stringify({ type: 'Finalize' }));
            return true;
        } catch (_) { return false; }
    }

    _startKeepAlive() {
        this._stopKeepAlive();
        // Send KeepAlive every 8 seconds to prevent timeout
        this._keepAliveInterval = setInterval(() => {
            this._sendKeepAlive();
        }, 8000);
    }

    _stopKeepAlive() {
        if (this._keepAliveInterval) {
            clearInterval(this._keepAliveInterval);
            this._keepAliveInterval = null;
        }
    }

    // ---- Audio Pipeline ----

    _startAudioPipeline() {
        if (!this._stream || !this._stream.active) return;

        // Idempotent — reuse the existing audio context across WebSocket reconnects.
        //
        // CRITICAL: do NOT tear down and recreate the AudioContext on every reconnect.
        // Modern Chrome auto-suspends new AudioContexts unless they're created from a
        // user-gesture call stack. Subsequent reconnects (e.g. from pttActivate after
        // an idle WS close) call this method from a Promise.then() callback which has
        // lost the user-gesture context — so a freshly-created context starts in
        // 'suspended' state and the ScriptProcessor never fires audioprocess events,
        // meaning zero PCM bytes get sent to Deepgram. Symptom: PTT button activates,
        // WebSocket connects, but no transcripts ever come back.
        if (this._audioCtx && this._processorNode && this._sourceNode) {
            // Already running — just unsuspend if needed (free if already running)
            if (this._audioCtx.state === 'suspended') {
                this._audioCtx.resume().catch(() => {});
            }
            return;
        }

        // First-time setup (called from start() under user-gesture context)
        this._audioCtx = new AudioContext({ sampleRate: 16000 });
        // Resume in case the constructor returned a suspended context anyway
        // (e.g. browser autoplay policy variations)
        this._audioCtx.resume().catch(() => {});
        this._sourceNode = this._audioCtx.createMediaStreamSource(this._stream);

        // ScriptProcessorNode for raw PCM access (AudioWorklet would be better
        // but requires a separate file and HTTPS — this works everywhere)
        const bufferSize = 4096;
        this._processorNode = this._audioCtx.createScriptProcessor(bufferSize, 1, 1);

        this._processorNode.onaudioprocess = (event) => {
            if (this._micMuted) return;

            const inputData = event.inputBuffer.getChannelData(0);

            // Convert Float32 [-1, 1] to Int16 PCM
            const pcm16 = new Int16Array(inputData.length);
            for (let i = 0; i < inputData.length; i++) {
                const s = Math.max(-1, Math.min(1, inputData[i]));
                pcm16[i] = s < 0 ? s * 0x8000 : s * 0x7FFF;
            }

            if (this._muteActive) {
                // Not sent. The newest second is kept for resume({ since }).
                const ms = inputData.length / 16;
                this._mutedAudio.push({ from: Date.now() - ms, pcm: pcm16.buffer });
                if (this._mutedAudio.length > 4) this._mutedAudio.shift();
                return;
            }
            this._sendAudio(pcm16.buffer);
        };

        this._sourceNode.connect(this._processorNode);
        this._processorNode.connect(this._audioCtx.destination);
    }

    /** Raw PCM to Deepgram. While the socket is (re)connecting, the last 8 seconds wait for it. */
    _sendAudio(pcm) {
        if (this._ws && this._ws.readyState === WebSocket.OPEN) {
            this._ws.send(pcm);
            this._sentMs += pcm.byteLength / 32;
            return;
        }
        this._unsentAudio.push(pcm);
        if (this._unsentAudio.length > 32) this._unsentAudio.shift();
    }

    _stopAudioPipeline() {
        this._mutedAudio = [];
        this._unsentAudio = [];
        if (this._processorNode) {
            this._processorNode.disconnect();
            this._processorNode = null;
        }
        if (this._sourceNode) {
            this._sourceNode.disconnect();
            this._sourceNode = null;
        }
        if (this._audioCtx) {
            this._audioCtx.close().catch(() => {});
            this._audioCtx = null;
        }
    }

    // ---- Message Handling ----

    _handleMessage(event, ws) {
        let data;
        try {
            data = JSON.parse(event.data);
        } catch (_) {
            return;
        }
        // Sent by the socket flushing a released PTT press (after CloseStream)
        const fromFlush = !!ws && ws === this._flushWs;

        // Deepgram hears a voice again, a moment before its first words come.
        if (data.type === 'SpeechStarted') {
            const now = Date.now();
            // Noise can do this too, so it moves the end by a little, and not for ever.
            if (this._accumulationTimer && now < this._lastWordsAt + this._quietMs() + 3000) {
                this._finalizing = false;
                this._waitForQuiet(Math.max(this._quietAt - now, 1500));
            }
            return;
        }

        // UtteranceEnd: Deepgram has heard no word for a second.
        if (data.type === 'UtteranceEnd') {
            // PTT delivers on release, never on a pause mid-hold.
            if (this._pttHolding || fromFlush || this._muteActive || this._accumulationTimer) return;
            if (this.accumulatedText.trim() || this._interimText) this._waitForQuiet(this._quietMs() - 1000);
            return;
        }

        // Transcript results
        if (data.type === 'Results') {
            const channel = data.channel;
            if (!channel || !channel.alternatives || !channel.alternatives.length) return;

            let transcript = (channel.alternatives[0].transcript || '').trim();
            const isFinal = data.is_final;
            const words = channel.alternatives[0].words;
            const taken = this._provisional;
            const start = typeof data.start === 'number' ? data.start : null;

            // Held, or released and waiting for the last finals after CloseStream
            const ptt = this._pttHolding || fromFlush;
            if (fromFlush && !isFinal) return;
            if (!fromFlush && start !== null && start < this._dropBefore) return;

            // While a reply plays, only words from before it still count.
            const tail = this._muteActive && !ptt;
            // No audio is sent while muted: a result that says where it starts is about audio from before, however late it comes.
            const before = Date.now() <= this._tailUntil || (start !== null && start * 1000 < this._sentMs);
            if (tail ? !isFinal || !before : this.isProcessing && !ptt) return;

            if (transcript && !fromFlush) transcript = this._withoutProvisional(transcript, start, isFinal, words);
            if (isFinal && !fromFlush) {
                if (transcript) this._interimText = '';
                else this._keepInterim();   // an empty final: the words that were heard stay
            }
            if (!transcript) {
                // Nothing (more) was owed: what we have is all of it.
                if (isFinal && this._finalizing && !ptt) this._flushAccumulated();
                return;
            }

            if (isFinal) {
                console.log('Deepgram Streaming final:', transcript);
                const fresh = taken?.shown && !taken.sent && !this._provisional && this._replaced === taken
                    ? this._after(taken, transcript, words) : transcript;
                // false: not the person, the app heard itself.
                if (fresh && this.onListenFinal?.(fresh, { tail }) === false && !fromFlush) {
                    this.firstHeardAt = 0;
                    if (this._finalizing && !ptt) this._flushAccumulated();
                    return;
                }

                if (fromFlush) {
                    this._flushText = this._flushText
                        ? this._flushText + ' ' + transcript
                        : transcript;
                    return;
                }

                this._addWords(transcript);
                // PTT waits for pttRelease, words from before a reply for resume().
                if (ptt || tail) return;

                this._lastWordsAt = Date.now();
                if (this._finalizing) this._flushAccumulated();
                // speech_final comes after 500ms of quiet (endpointing).
                else this._waitForQuiet(this._quietMs() - (data.speech_final ? 500 : 0));
            } else {
                // Interim result: the user is speaking, the quiet starts over.
                if (!this.firstHeardAt || (!this.accumulatedText && !this._interimText)) this.firstHeardAt = Date.now();
                this._interimText = transcript;
                this._interimStart = start;
                this._interimUntil = words?.length ? words[words.length - 1].end : 0;
                this._lastWordsAt = Date.now();
                this._finalizing = false;
                if (!ptt) this._waitForQuiet(this._quietMs());
                // Show live feedback
                if (this.onInterim) {
                    const preview = this.accumulatedText
                        ? this.accumulatedText + ' ' + transcript
                        : transcript;
                    this.onInterim(preview);
                }
            }
        }
    }

    // ---- End of turn ----

    /** How long the user must be quiet: the silence setting, or the older accumulation setting if that is longer. */
    _quietMs() {
        const older = this.accumulationDelayMs == null ? 0 : 500 + this.accumulationDelayMs;
        return Math.max(this._silenceDelayMs || 0, older);
    }

    _waitForQuiet(ms) {
        this._clearQuiet();
        ms = Math.max(0, ms);
        this._quietAt = Date.now() + ms;
        this._accumulationTimer = setTimeout(() => {
            this._accumulationTimer = null;
            // Words were heard that Deepgram has not finished: ask for them, and send when they come.
            if (this._interimText && !this._finalizing && this._sendFinalize()) {
                this._finalizing = true;
                this._waitForQuiet(700);
                return;
            }
            this._keepInterim();
            this._flushAccumulated();
        }, ms);
    }

    _clearQuiet() {
        if (this._accumulationTimer) clearTimeout(this._accumulationTimer);
        this._accumulationTimer = null;
    }

    _addWords(text) {
        if (!this.firstHeardAt) this.firstHeardAt = Date.now();
        this.accumulatedText = this.accumulatedText ? this.accumulatedText + ' ' + text : text;
    }

    /** The final version never came: the interim words are better than none. */
    _keepInterim({ tail = false } = {}) {
        const text = this._interimText;
        this._interimText = '';
        if (!text) return;
        this._provisional = { text, start: this._interimStart, until: this._interimUntil,
            before: this.accumulatedText, at: Date.now(), sent: false, shown: tail };
        if (tail && this.onListenFinal?.(text, { tail }) === false) {          // from before the reply
            this._provisional = null;
            return;
        }
        this._addWords(text);
    }

    /**
     * A result for audio whose interim words were taken already. Not sent yet: it replaces them. Sent: only what was
     * said after them is new.
     */
    _withoutProvisional(transcript, start, isFinal, words) {
        const p = this._provisional;
        if (!p) return transcript;
        const same = start !== null && p.start !== null ? start <= p.start + 0.01 : Date.now() - p.at < 3000;
        if (!same || isFinal || !p.sent) this._provisional = null;
        if (!same) return transcript;
        if (p.sent) return this._after(p, transcript, words);
        this.accumulatedText = p.before;
        this._replaced = p;
        return transcript;
    }

    /** What of a transcript was said after the words of p: by Deepgram's clock, else by the words themselves. */
    _after(p, transcript, words) {
        if (p.until && words?.length) {
            return words.filter((w) => (w.start + w.end) / 2 > p.until).map((w) => w.punctuated_word || w.word).join(' ');
        }
        const plain = (t) => t.toLowerCase().replace(/[^\p{L}\p{N}\s]/gu, '').split(/\s+/).filter(Boolean);
        const old = plain(p.text), now = plain(transcript);
        if (old.every((w, i) => w === now[i])) return transcript.split(/\s+/).slice(p.text.split(/\s+/).length).join(' ');
        return now.length > old.length ? transcript : '';   // cannot tell: rather twice than lost
    }

    _flushAccumulated() {
        this._clearQuiet();
        this._finalizing = false;

        // Taken out first: onResult may already start the next sentence.
        const text = this.accumulatedText.trim();
        this.accumulatedText = '';
        const p = this._provisional;
        if (p && !p.sent) {
            if (!p.shown && this.onListenFinal) this.onListenFinal(p.text);
            p.sent = p.shown = true;
        }
        if (!text) return;

        // Filter garbage
        const meaningful = text.replace(/[^a-zA-Z0-9]/g, '');
        if (meaningful.length < 2) {
            console.log('Deepgram Streaming: filtered too short:', text);
            this.firstHeardAt = 0;
            return;
        }

        if (this._isHallucination(text)) {
            console.log('Deepgram Streaming: filtered hallucination:', text);
            this.firstHeardAt = 0;
            return;
        }

        console.log('Deepgram Streaming result:', text);
        this.isProcessing = true;
        if (this.onResult) this.onResult(text);
        this.firstHeardAt = 0;
    }

    _isHallucination(text) {
        const lower = text.toLowerCase().replace(/[.!?,;:]+$/, '');
        if (this._hallucinations.has(lower)) return true;

        for (const sub of this._hallucinationSubstrings) {
            if (lower.includes(sub)) return true;
        }

        // Repetitive pattern check
        const words = text.match(/[a-zA-Z]+/g);
        if (words && words.length >= 4) {
            const counts = {};
            for (const w of words) {
                const wl = w.toLowerCase();
                counts[wl] = (counts[wl] || 0) + 1;
            }
            const max = Math.max(...Object.values(counts));
            if (max / words.length >= 0.5) return true;
        }

        return false;
    }

    _clearTimers() {
        this._clearQuiet();
        this._stopKeepAlive();
    }
}


// ===== DEEPGRAM STREAMING WAKE WORD DETECTOR =====
class DeepgramStreamingWakeWordDetector {
    constructor() {
        this.isListening = false;
        this.onWakeWordDetected = null;
        this.wakeWords = ['wake up'];
        this._stt = null;
    }

    isSupported() {
        return !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
    }

    async start() {
        if (this.isListening) return true;

        this._stt = new DeepgramStreamingSTT();
        this._stt.silenceDelayMs = 1200;   // a wake word needs no thinking pause

        this._stt.onResult = (transcript) => {
            const lower = transcript.toLowerCase();
            console.log(`Wake word detector heard: "${transcript}"`);
            if (this.wakeWords.some(ww => lower.includes(ww))) {
                console.log('Wake word detected!');
                if (this.onWakeWordDetected) this.onWakeWordDetected();
            }
        };

        this._stt.onError = (error) => {
            console.warn('Wake word detector error:', error);
        };

        this.isListening = true;
        const ok = await this._stt.start();
        if (!ok) {
            this.isListening = false;
            return false;
        }

        console.log('Deepgram Streaming wake word detector started');
        return true;
    }

    stop() {
        this.isListening = false;
        if (this._stt) {
            this._stt.stop();
            this._stt = null;
        }
        console.log('Deepgram Streaming wake word detector stopped');
    }

    async toggle() {
        if (this.isListening) {
            this.stop();
            return false;
        } else {
            return await this.start();
        }
    }
}

export { DeepgramStreamingSTT, DeepgramStreamingWakeWordDetector };
