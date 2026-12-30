/**
 * app.js — Main application entry point
 *
 * Extracted from index.html inline <script type="module"> (P3-T9: thin shell).
 * Imports AppShell to inject DOM structure, then initializes all modules.
 *
 * Loaded by thin-shell index.html via: <script type="module" src="src/app.js">
 */
import { inject } from './ui/AppShell.js';
import { enableMusicPanelDrag } from './ui/music-panel-drag.js';
import { createSongManager } from './ui/SongManager.js';
import { initUpdateChecker } from './ui/UpdateBanner.js';
import { connectAiradio } from './shell/airadio-bridge.js';
import { safeRedirectTarget } from './core/safeRedirect.js?v=2';
import { postToCanvasPage, isFromOwnPage, watchOutsidePages } from './core/canvasFrame.js';
import { PushChannel, PushWakeGuard, makeProactiveDeduper } from './core/pushChannel.js?v=2';
import { runAppControl } from './core/appControl.js';
import { character, runCharacterTags, CHARACTER_TAGS } from './core/characterMoves.js';
import { SongJobs } from './core/songJobs.js';
import { isOwnVoice } from './core/ownVoice.js';
import './core/uploadsMediaRecover.js';   // classic script: defines globalThis.ovuInstallUploadsMediaRecover

// A push frame can arrive on /ws/push AND /ws/clawdbot; play each one once.
const isNewProactivePush = makeProactiveDeduper();
const isNewMusicPush = makeProactiveDeduper();   // counted apart: only one copy of a push is marked

// Inject the application DOM structure before any module accesses the DOM
inject();

// Start update checker (non-blocking, runs after app loads)
initUpdateChecker();

// Wire the AI-Radio tag dispatcher — listens for cmd:airadio on eventBus
// and POSTs to /api/airadio/* endpoints. Idempotent; survives mode switches.
connectAiradio();

        import { WebSpeechSTT, WakeWordDetector } from '/src/providers/WebSpeechSTT.js?v=6';
        import { GroqSTT, GroqWakeWordDetector } from '/src/providers/GroqSTT.js?v=2';
        import { DeepgramSTT, DeepgramWakeWordDetector } from '/src/providers/DeepgramSTT.js?v=5';
        import { ExternalSTT, ExternalWakeWordDetector } from '/src/providers/ExternalSTT.js?v=2';
        import { DeepgramStreamingSTT, DeepgramStreamingWakeWordDetector } from '/src/providers/DeepgramStreamingSTT.js?v=4';

        // ===== CANVAS_ACTION MODULE (2026-07-02, tradeshow form-fill fix) =====
        // [CANVAS_ACTION:{"action":"<verb>","payload":{...}}] — agent-driven canvas
        // form fill/submit. The JSON payload nests {} and [] (checkbox-group values),
        // so extraction brace-walks instead of regexing. Defined ONCE at module top
        // level so the streaming path, non-streaming voice path, and fast-lane
        // interject handlers all share the same extract/strip/dispatch + ready-queue.
        // The receiving canvas page declares a `canvas-action` postMessage listener
        // (reference impl: canvas-pages/quote-spray-foam.html).
        window.__canvasAction = (() => {
            const extract = (text) => {
                const tags = [];
                if (!text) return tags;
                const re = /\[CANVAS_ACTION:/gi;
                let m;
                while ((m = re.exec(text)) !== null) {
                    const tagStart = m.index;
                    const jsonStart = m.index + m[0].length;
                    if (text[jsonStart] !== '{') continue;
                    let depth = 0, i = jsonStart, inStr = false, esc = false;
                    for (; i < text.length; i++) {
                        const c = text[i];
                        if (inStr) {
                            if (esc) { esc = false; continue; }
                            if (c === '\\') { esc = true; continue; }
                            if (c === '"') inStr = false;
                            continue;
                        }
                        if (c === '"') { inStr = true; continue; }
                        if (c === '{') depth++;
                        else if (c === '}') {
                            depth--;
                            if (depth === 0) { i++; break; }
                        }
                    }
                    if (depth !== 0 || text[i] !== ']') continue;
                    try {
                        const payload = JSON.parse(text.slice(jsonStart, i));
                        tags.push({ tagStart, tagEnd: i + 1, payload });
                    } catch (e) {
                        console.warn('[CANVAS_ACTION] JSON parse failed:', text.slice(jsonStart, i + 1), e);
                    }
                }
                return tags;
            };
            const strip = (text) => {
                if (!text) return text;
                // Also drop co-browsing tags here so every streaming display path
                // that calls strip() (not just the main regex chain) hides them (#154).
                text = text
                    .replace(/\[BROWSE_ACTION:\{[\s\S]*?\}\]/gi, '')
                    .replace(/\[BROWSE:[^\]]*\]/gi, '');
                const tags = extract(text);
                if (tags.length === 0) return text;
                let out = '', cursor = 0;
                for (const t of tags) { out += text.slice(cursor, t.tagStart); cursor = t.tagEnd; }
                return out + text.slice(cursor);
            };
            // Ready-queue: when [CANVAS:page] + [CANVAS_ACTION:...] arrive in one
            // response the iframe is still loading — a bare postMessage is dropped
            // (the page's listener isn't armed yet). Queue + flush on iframe `load`.
            const pending = [];
            let flushHooked = false;
            // To the open page, if it is one of ours. An outside website gets nothing, and the owner
            // reads that it was not done (or it looks as if a form had been filled in).
            const send = (action, payload) => {
                if (postToCanvasPage({ type: 'canvas-action', action, payload })) return;
                console.warn('[Canvas] CANVAS_ACTION not sent, an outside page is open:', action);
                window.ActionConsole?.addEntry?.('system', 'Not done: the page on screen is an outside website.');
            };
            const flush = () => {
                const iframe = document.getElementById('canvas-iframe');
                if (!iframe?.contentWindow) return;
                while (pending.length > 0) {
                    const a = pending.shift();
                    console.log('[Canvas] CANVAS_ACTION dispatch (flush):', a.action, a.payload);
                    send(a.action, a.payload);
                }
            };
            const dispatch = (action, payload) => {
                const iframe = document.getElementById('canvas-iframe');
                window.ActionConsole?.addEntry?.('system', `Canvas action: ${action}`);
                window.AgentActivityChip?.handleTag?.('canvas_action', action);
                // Shell-level verbs act on the SHELL, never the page. Posting these
                // into the iframe was a structural no-op: the page has no handler,
                // and the shell's own 'close' case only fires on messages FROM pages.
                // (2026-08-18: tenant-e — agent emitted close, canvas stayed open.)
                if (action === 'close') { CanvasControl.hide(); return; }
                if (action === 'menu') { CanvasControl.showMenu(); return; }
                if (action === 'navigate' && (payload?.page || payload?.pageId)) {
                    CanvasControl.showPageById(payload.page || payload.pageId); return;
                }
                if (iframe && !flushHooked) {
                    flushHooked = true;
                    // one tick past `load` so the page's inline listener-registration ran
                    iframe.addEventListener('load', () => setTimeout(flush, 50));
                }
                const doc = (() => { try { return iframe?.contentDocument; } catch { return null; } })();
                // Ready = an outside page (send() gives it nothing) OR same-origin doc
                // fully loaded AND not the initial about:blank — a just-created iframe's
                // blank document reports readyState 'complete', and posting into it loses
                // the message when the real page loads (caught by the race test 2026-07-02).
                const ready = iframe?.contentWindow && (
                    doc === null /* outside page: nothing to wait for */ ||
                    (doc?.readyState === 'complete' && doc?.location?.href !== 'about:blank')
                );
                if (ready) {
                    console.log('[Canvas] CANVAS_ACTION dispatch:', action, payload);
                    send(action, payload);
                } else {
                    console.log('[Canvas] CANVAS_ACTION queued (iframe not ready):', action);
                    pending.push({ action, payload });
                }
            };
            const dispatchFrom = (text) => {
                for (const t of extract(text)) {
                    if (t.payload?.action) dispatch(t.payload.action, t.payload?.payload || {});
                }
            };
            return { extract, strip, dispatch, dispatchFrom, flush };
        })();

        // Generic brace-walking extractor for [TAG:{...json...}] tags whose JSON
        // payload nests {}/[] (so a regex can't be trusted). Used by BROWSE_ACTION
        // (#154); mirrors the __canvasAction brace walk. Returns [payloadObj,...].
        function extractBracketJsonTags(text, tagName) {
            const out = [];
            if (!text) return out;
            const re = new RegExp('\\[' + tagName + ':', 'gi');
            let m;
            while ((m = re.exec(text)) !== null) {
                const jsonStart = m.index + m[0].length;
                if (text[jsonStart] !== '{') continue;
                let depth = 0, i = jsonStart, inStr = false, esc = false;
                for (; i < text.length; i++) {
                    const c = text[i];
                    if (inStr) {
                        if (esc) { esc = false; continue; }
                        if (c === '\\') { esc = true; continue; }
                        if (c === '"') inStr = false;
                        continue;
                    }
                    if (c === '"') { inStr = true; continue; }
                    if (c === '{') depth++;
                    else if (c === '}') { depth--; if (depth === 0) { i++; break; } }
                }
                if (depth !== 0 || text[i] !== ']') continue;
                try { out.push(JSON.parse(text.slice(jsonStart, i))); }
                catch (e) { console.warn('[' + tagName + '] JSON parse failed', e); }
            }
            return out;
        }
        window.extractBracketJsonTags = extractBracketJsonTags;

        // ===== CONFIGURATION =====
        const CONFIG = {
            // AGENT_CONFIG is injected by Flask from AGENT_SERVER_URL env var.
            // Set AGENT_SERVER_URL in .env to point at a remote backend.
            // Falls back to same origin (correct for standard self-hosted deploys).
            serverUrl: (window.AGENT_CONFIG?.serverUrl || window.location.origin).replace(/\/$/, ''),

            // TTS provider to use: 'supertonic', 'hume', 'elevenlabs', 'openai', etc.
            ttsProvider: 'groq',
            ttsVoice: 'autumn',

            // Hume EVI config (loaded from server)
            hume: {
                configId: null  // Will be fetched from /api/hume/token
            }
        };

        // ===== CANVAS URL RESOLVER =====
        // Rewrites external dev-domain URLs to same-domain /devsite-*/ proxies,
        // bypassing Cloudflare's cross-subdomain iframe blocking.
        // Map is injected by Flask from DEVSITE_MAP env var (set per user in compose/.env).
        // Example: {"dev-tenant-l.jam-bot.com": "https://tenant-l.jam-bot.com/devsite-example-web-2/"}
        function resolveCanvasUrl(url) {
            // Block private/internal IPs — browser can never reach Docker internals
            // Matches 10.x, 172.16-31.x, 192.168.x, localhost, 127.x
            const privateIpPattern = /^https?:\/\/(localhost|127\.\d+\.\d+\.\d+|10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+)(:\d+)?\//i;
            if (privateIpPattern.test(url)) {
                console.warn('[resolveCanvasUrl] Blocked private/internal URL:', url);
                return null;
            }
            const map = window.AGENT_CONFIG?.devsiteMap || {};
            for (const [from, to] of Object.entries(map)) {
                const fromUrl = from.includes('://') ? from : 'https://' + from;
                if (url.toLowerCase().startsWith(fromUrl.toLowerCase())) {
                    const remainder = url.slice(fromUrl.length).replace(/^\//, '');
                    return remainder ? to + remainder : to;
                }
            }
            return url;
        }

        // ===== [CANVAS_URL:...] TAG =====
        // Loads an external URL (e.g. a YouTube embed) in the canvas iframe. The ONE handler
        // for every path that carries agent text: the streamed reply, the non-streamed
        // voice/greeting reply (_processCommandTags) and the proactive push
        // (_handleProactiveMessage: an agent the owner texted while the app was open).
        // resolveCanvasUrl() keeps blocking private/internal URLs and rewriting dev domains
        // to the same-origin proxy. Returns true when the text held a complete tag (so a
        // streaming caller can mark it processed), false otherwise.
        function openCanvasUrlTag(text, { chip = false } = {}) {
            const canvasUrlMatch = String(text || '').match(/\[CANVAS_URL:([^\]]+)\]/i);
            if (!canvasUrlMatch) return false;
            const externalUrl = canvasUrlMatch[1].trim();
            const resolvedUrl = resolveCanvasUrl(externalUrl);
            if (resolvedUrl) {
                console.log('[Canvas] External URL trigger:', externalUrl, resolvedUrl !== externalUrl ? `→ ${resolvedUrl}` : '');
                ActionConsole.addEntry('system', `Canvas: loading ${resolvedUrl}`);
                if (chip) AgentActivityChip.handleTag('canvas_url', resolvedUrl);
                const iframe = document.getElementById('canvas-iframe');
                if (iframe) { iframe.src = resolvedUrl; CanvasControl.show(); }
            } else {
                console.warn('[Canvas] Blocked private/internal URL from agent:', externalUrl);
                ActionConsole.addEntry('system', `Canvas: blocked private URL — agent should use the public dev URL`);
            }
            return true;
        }

        // The tags that decide what is heard, run in the order they are written, so the later one
        // wins (a [MUSIC_STOP] or [SPOTIFY:] before a [MUSIC_PLAY] gives way to it). ONE handler for
        // the streamed reply, the voice reply and a pushed message. `processed` (the reply's set)
        // keeps a tag from running twice across streaming passes; `guard(label, fn)` wraps each
        // side effect; `announce` puts a line in the action console and the activity chip.
        function runMusicTags(text, { processed = new Set(), guard = (label, fn) => fn(), announce = false } = {}) {
            runCharacterTags(text, { processed, guard, log: announce ? (line) => ActionConsole.addEntry('system', line) : undefined });
            const TAG = /\[(MUSIC_PLAY|MUSIC_STOP|MUSIC_NEXT|SPOTIFY|SOUNDCLOUD|BANDCAMP)(?::([^\]]*))?\]/gi;
            const seen = new Map();
            let before = '';
            for (const [tag, rawName, rawValue = ''] of String(text || '').matchAll(TAG)) {
                const id = tag.toUpperCase();
                const repeated = id === before;    // written twice in a row: once
                before = id;
                if (repeated) continue;
                const nth = (seen.get(id) || 0) + 1;
                seen.set(id, nth);
                const key = `MUSIC:${id}#${nth}`;  // the same tag again later is a new command
                if (processed.has(key)) continue;
                processed.add(key);
                const name = rawName.toUpperCase();
                const value = rawValue.trim();
                const player = window.musicPlayer;
                let line, run, shown = value;
                if (name === 'MUSIC_PLAY') {
                    line = value ? `Music: playing "${value}"` : 'Music: playing';
                    run = () => {
                        // Always open the panel regardless of whether tracks exist
                        if (player?.panelState === 'closed') player.openPanel();
                        player?.play(value || undefined);
                    };
                } else if (name === 'MUSIC_STOP') {
                    line = 'Music: stopped';
                    run = () => player?.stop();
                } else if (name === 'MUSIC_NEXT') {
                    line = 'Music: next track';
                    run = () => player?.next();
                } else if (name === 'SPOTIFY') {
                    const [track, ...artist] = value.split('|').map((part) => part.trim());
                    if (!track) continue;
                    shown = track;
                    line = `Spotify: "${track}"${artist[0] ? ` by ${artist[0]}` : ''}`;
                    run = () => player?.playSpotify(track, artist.join('|'));
                } else {
                    if (!value) continue;
                    const soundcloud = name === 'SOUNDCLOUD';
                    line = `${soundcloud ? 'SoundCloud' : 'Bandcamp'}: ${value}`;
                    run = () => (soundcloud ? player?.playSoundCloud(value) : player?.playBandcamp(value));
                }
                if (announce) {
                    ActionConsole.addEntry('system', line);
                    AgentActivityChip.handleTag(name.toLowerCase(), shown || undefined);
                }
                guard(name.toLowerCase(), run);
            }
        }

        // [BROWSE:url] and [BROWSE_ACTION:{...}] — server-side co-browsing (#154). ONE handler
        // shared by the streamed reply and the proactive push (voice-say --push): before this,
        // only the reply path started the session, so a pushed [BROWSE:...] was stripped from the
        // text but never opened the viewer. `processed` (the reply's canvasCommandsProcessed set)
        // dedupes across streaming passes; a push passes none. `guard(label, fn)` wraps the
        // side-effect (the reply path's _tag). Returns true when the text held a BROWSE tag.
        function openBrowseTag(text, { serverUrl = '', processed = null, guard = (l, fn) => fn() } = {}) {
            const browseMatch = String(text || '').match(/\[BROWSE:([^\]]+)\]/i);
            if (!browseMatch) return false;
            if (processed) {
                if (processed.has('BROWSE')) return true;
                processed.add('BROWSE');
            }
            const browseUrl = browseMatch[1].trim();
            const resolvedBrowse = resolveCanvasUrl(browseUrl);
            if (resolvedBrowse) {
                console.log('[Browse] start:', resolvedBrowse);
                ActionConsole.addEntry('system', `Browse: opening ${resolvedBrowse}`);
                AgentActivityChip.handleTag('canvas_url', resolvedBrowse);
                guard('browse', async () => {
                    try {
                        await fetch(`${serverUrl}/api/browse/start`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ url: resolvedBrowse })
                        });
                    } catch (e) { console.warn('[Browse] start failed:', e); }
                    const iframe = document.getElementById('canvas-iframe');
                    if (iframe) { iframe.src = '/browse-viewer?t=' + Date.now(); CanvasControl.show(); }
                });
            } else {
                ActionConsole.addEntry('system', 'Browse: blocked private/internal URL');
            }
            return true;
        }

        function runBrowseActionTags(text, { serverUrl = '', processed = null, guard = (l, fn) => fn() } = {}) {
            const browseActionTags = extractBracketJsonTags(text, 'BROWSE_ACTION');
            for (const t of browseActionTags) {
                const action = t && t.action;
                if (!action) continue;
                if (processed) {
                    const dedupeKey = 'BROWSE_ACTION:' + action + ':' + JSON.stringify(t);
                    if (processed.has(dedupeKey)) continue;
                    processed.add(dedupeKey);
                }
                ActionConsole.addEntry('system', `Browse: ${action}`);
                guard('browse_action', () => fetch(`${serverUrl}/api/browse/action`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(t)
                }).catch(e => console.warn('[Browse] action failed:', e)));
            }
            return browseActionTags.length > 0;
        }

        // Route abort/interject calls to the active gateway's namespace.
        // When gateway_id=hermes, we MUST call /api/hermes/* because hermes
        // has its own mid-flight pipeline (separate active_runs dict,
        // stream_to_queue state, etc.). Calling /api/conversation/* goes
        // through gateway_manager which defaults to openclaw and returns
        // False — leaving the hermes run hanging and the actions feed
        // frozen. Openclaw mode continues to use /api/conversation/*.
        // Action is one of: 'abort' | 'steer' | 'interject'.
        window._gatewayState = window._gatewayState || { gateway_id: '', gateway_agent_id: '' };  // in-memory only, set from server profile
        function convPath(action) {
            const gid = (window._gatewayState.gateway_id || '') || 'openclaw';
            return gid === 'hermes'
                ? `/api/hermes/${action}`
                : `/api/conversation/${action}`;
        }

        // ===== PROVIDER MANAGER =====
        // Manages TTS provider selection (Supertonic, Hume, etc.)
        const ProviderManager = {
            selectedProvider: null,
            providers: [],
            currentVoice: 'autumn',
            _activeProfileId: 'default',

            async init() {
                // Load from server profile (shared across all devices for this deployment)
                try {
                    const resp = await fetch(CONFIG.serverUrl + '/api/profiles/active');
                    if (resp.ok) {
                        const profile = await resp.json();
                        this._activeProfileId = profile.id || 'default';
                        this.selectedProvider = profile.voice?.tts_provider || 'groq';
                        this.currentVoice = profile.voice?.voice_id || 'autumn';
                        // Expose profile globally so face/theme modules can read it
                        window._serverProfile = profile;
                    }
                } catch (e) {
                    console.warn('Failed to load server profile, using defaults:', e);
                    this.selectedProvider = 'groq';
                    this.currentVoice = 'autumn';
                }

                await this.loadProviders();
                this.initProviderUI();
            },

            async loadProviders() {
                try {
                    const response = await fetch(CONFIG.serverUrl + '/api/tts/providers');
                    const data = await response.json();
                    this.providers = data.providers || [];
                } catch (error) {
                    console.error('Failed to load providers:', error);
                    // Fallback to hardcoded config
                    this.providers = [
                        {
                            provider_id: 'supertonic',
                            name: 'Supertonic',
                            cost_per_minute: 0,
                            mode: 'tts-only',
                            voices: ['M1', 'M2', 'M3', 'M4', 'M5', 'F1', 'F2', 'F3', 'F4', 'F5'],
                            status: 'active'
                        },
                        {
                            provider_id: 'hume',
                            name: 'Hume EVI',
                            cost_per_minute: 0.032,
                            mode: 'tts-only',
                            status: 'active'
                        }
                    ];
                }
            },

            initProviderUI() {
                const select = document.getElementById('voice-provider-select');
                if (!select) return;

                // Populate select with available providers
                select.innerHTML = '';
                this.providers.forEach(p => {
                    const option = document.createElement('option');
                    option.value = p.provider_id;
                    if (p.status !== 'active') {
                        option.disabled = true;
                        option.textContent = `🗣️ ${p.name} [Unavailable]`;
                    } else {
                        const isFree = p.cost_per_minute === 0;
                        const costText = isFree ? 'Free' : `$${p.cost_per_minute}/min`;
                        option.textContent = `🗣️ ${p.name} (${costText})`;
                    }
                    select.appendChild(option);
                });

                // Set current selection
                select.value = this.selectedProvider;
                this.updateProviderStatus();
                this.updateVoiceUI();
            },

            updateProviderStatus() {
                const provider = this.providers.find(p => p.provider_id === this.selectedProvider);
                const statusEl = document.getElementById('provider-status');
                if (statusEl && provider) {
                    statusEl.textContent = provider.status === 'active' ? '✓ Active' : '✗ Inactive';
                    statusEl.style.color = provider.status === 'active' ? 'var(--green)' : 'var(--red)';
                }
            },

            updateVoiceUI() {
                const voiceSelect = document.getElementById('voice-select');
                const voiceGroup = document.getElementById('voice-select-group');
                if (!voiceSelect) return;

                // Find voices for current provider (builtin + cloned)
                const provider = this.providers.find(p => p.provider_id === this.selectedProvider);
                const voices = provider?.voices || [];
                const clonedVoices = provider?.cloned_voices || [];

                if (voices.length === 0 && clonedVoices.length === 0) {
                    // Hide voice selector if provider has no voice choices
                    if (voiceGroup) voiceGroup.style.display = 'none';
                    return;
                }

                if (voiceGroup) voiceGroup.style.display = '';
                voiceSelect.innerHTML = '';
                voices.forEach(v => {
                    const option = document.createElement('option');
                    option.value = v;
                    option.textContent = v;
                    voiceSelect.appendChild(option);
                });
                // Add cloned voices with visual grouping
                if (clonedVoices.length > 0) {
                    const optgroup = document.createElement('optgroup');
                    optgroup.label = 'Cloned Voices';
                    clonedVoices.forEach(cv => {
                        const option = document.createElement('option');
                        option.value = cv.voice_id;
                        option.textContent = cv.name;
                        optgroup.appendChild(option);
                    });
                    voiceSelect.appendChild(optgroup);
                }
                voiceSelect.value = this.currentVoice;
                // If the voice wasn't found in options (e.g. custom name), add it
                if (voiceSelect.value !== this.currentVoice && this.currentVoice) {
                    const opt = document.createElement('option');
                    opt.value = this.currentVoice;
                    opt.textContent = this.currentVoice + ' ★';
                    voiceSelect.insertBefore(opt, voiceSelect.firstChild);
                    voiceSelect.value = this.currentVoice;
                }
            },

            switchProvider(providerId) {
                if (providerId === this.selectedProvider) return;

                this.selectedProvider = providerId;
                // Pick a valid voice for the new provider if the current voice isn't in its list
                const provider = this.providers.find(p => p.provider_id === providerId);
                if (provider) {
                    const voices = provider.voices || [];
                    const clonedIds = (provider.cloned_voices || []).map(c => c.voice_id);
                    const allIds = [...voices, ...clonedIds];
                    if (allIds.length > 0 && !allIds.includes(this.currentVoice)) {
                        this.currentVoice = (provider.default_voice && allIds.includes(provider.default_voice))
                            ? provider.default_voice
                            : allIds[0];
                    }
                }
                this._saveVoiceToProfile();

                // Update VoiceConversation if it exists
                if (window.voiceAgent && window.voiceAgent.setTTSProvider) {
                    window.voiceAgent.setTTSProvider(providerId, this.currentVoice);
                }

                // Update UI
                this.updateProviderStatus();
                const provSel = document.getElementById('voice-provider-select');
                if (provSel) provSel.value = providerId;
                this.updateVoiceUI();
                const spProvSel = document.getElementById('sp-voice-provider-select');
                if (spProvSel) spProvSel.value = providerId;
            },

            setVoice(voice) {
                this.currentVoice = voice;
                this._saveVoiceToProfile();

                // Update voice agent if connected
                if (window.voiceAgent && window.voiceAgent.setTTSProvider) {
                    window.voiceAgent.setTTSProvider(this.selectedProvider, voice);
                }
            },

            _saveVoiceToProfile() {
                // Persist to server profile so all devices see the same settings
                const pid = window._activeProfileData?.id || this._activeProfileId;
                fetch(CONFIG.serverUrl + '/api/profiles/' + pid, {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ voice: { tts_provider: this.selectedProvider, voice_id: this.currentVoice } })
                }).catch(e => console.warn('Failed to save voice to profile:', e));
            }
        };

        // Expose to window
        window.providerManager = ProviderManager;

        // ===== QUICK SETTINGS — Agent selector in top drawer =====
        window.QuickSettings = {
            _profiles: [],  // cache of all profiles with their adapter_config
            _DEFAULT_PROFILE: 'default',

            async init() {
                try {
                    const res = await fetch('/api/profiles');
                    const data = await res.json();
                    const select = document.getElementById('voice-mode-select');
                    if (!select) return;

                    this._profiles = data.profiles || [];

                    // The server is the only source of truth for the active profile.
                    // NEVER restore a browser-cached choice and re-activate it on load:
                    // a stale value silently flipped tenants back to 'default' (FE-5).
                    const targetProfile = data.active || this._DEFAULT_PROFILE;

                    const activeId = this._profiles.find(p => p.id === targetProfile)
                        ? targetProfile
                        : (data.active || this._DEFAULT_PROFILE);

                    select.innerHTML = '';
                    this._profiles.forEach(p => {
                        const opt = document.createElement('option');
                        opt.value = p.id;
                        opt.textContent = p.name;
                        if (p.id === activeId) opt.selected = true;
                        select.appendChild(opt);
                    });

                    const statusEl = document.getElementById('agent-status');
                    if (statusEl) {
                        const active = this._profiles.find(p => p.id === activeId);
                        statusEl.textContent = active ? `✓ ${active.name}` : '✓ Active';
                    }

                    // Sync agentId for the active profile
                    const activeProfile = this._profiles.find(p => p.id === activeId);
                    const agentId = activeProfile?.adapter_config?.agentId || null;
                    window._gatewayState.gateway_agent_id = agentId || '';
                    // Store the gateway_id so the Action Console can show which
                    // backend gateway is handling conversations ("openclaw",
                    // "hermes", etc.). Defaults to "openclaw" to match the
                    // server-side conversation.py fallback.
                    const gatewayId = activeProfile?.adapter_config?.gateway_id || 'openclaw';
                    window._gatewayState.gateway_id = gatewayId;
                    if (activeProfile) TranscriptPanel.agentName = activeProfile.name;

                    // Fetch full active profile and apply runtime settings
                    fetch('/api/profiles/active')
                        .then(r => r.json())
                        .then(p => { if (p.id) window.applyProfile(p); })
                        .catch(() => {});

                    this._updateDeleteBtn();

                } catch (e) {
                    const select = document.getElementById('voice-mode-select');
                    if (select) {
                        select.innerHTML = '<option value="default">Assistant</option>';
                    }
                }
            },

            _updateDeleteBtn() {
                const select = document.getElementById('voice-mode-select');
                const btn = document.getElementById('agent-delete-btn');
                if (!select || !btn) return;
                btn.style.display = select.value && select.value !== 'default' ? '' : 'none';
            },

            async refresh() {
                // Re-fetch profiles from server and update dropdown
                // (picks up agents created in admin panel or via API)
                try {
                    const ask = async () => (await fetch('/api/profiles')).json();
                    // Without a fresh sign-in the answer is names only (no adapter_config): renew
                    // the cookie, ask once more, and never put such a list over the full one.
                    const namesOnly = (d) => (d.profiles || []).some(p => !('adapter_config' in p));
                    let data = await ask();
                    if (namesOnly(data) && typeof AuthModule !== 'undefined'
                            && await AuthModule.refreshSessionCookie()) data = await ask();
                    if (namesOnly(data) && this._profiles.some(p => 'adapter_config' in p)) return;
                    const newProfiles = data.profiles || [];
                    const newIds = new Set(newProfiles.map(p => p.id));
                    const oldIds = new Set(this._profiles.map(p => p.id));
                    // Only rebuild dropdown if profile list actually changed
                    if (newIds.size !== oldIds.size || [...newIds].some(id => !oldIds.has(id))) {
                        console.log('[QuickSettings] profile list changed, refreshing dropdown');
                        this._profiles = newProfiles;
                        const select = document.getElementById('voice-mode-select');
                        if (!select) return;
                        const currentVal = select.value;
                        const activeId = this._profiles.find(p => p.id === currentVal)
                            ? currentVal : (data.active || this._DEFAULT_PROFILE);
                        select.innerHTML = '';
                        this._profiles.forEach(p => {
                            const opt = document.createElement('option');
                            opt.value = p.id;
                            opt.textContent = p.name;
                            if (p.id === activeId) opt.selected = true;
                            select.appendChild(opt);
                        });
                    }
                } catch (e) { /* silent — non-critical refresh */ }
            },

            async switchAgent(profileId) {
                const statusEl = document.getElementById('agent-status');
                if (statusEl) statusEl.textContent = '⟳ Switching…';
                try {
                    let data;
                    const request = async () => {
                        const res = await fetch('/api/profiles/activate', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ profile_id: profileId })
                        });
                        data = await res.json();
                        return !!data.ok;
                    };
                    const cm = window.ModeManager?.clawdbotMode;
                    await (cm ? cm.changeTarget('the agent was changed', request, profileId) : request());
                    if (statusEl) statusEl.textContent = data.ok ? `✓ ${profileId}` : '✗ Failed';
                    if (!data.ok) return;   // refused: the old agent stays, so does its routing

                    // Store the agentId for this profile so conversation.py routes correctly
                    const profile = this._profiles.find(p => p.id === profileId);
                    const agentId = profile?.adapter_config?.agentId || null;
                    window._gatewayState.gateway_agent_id = agentId || '';
                    // Keep gateway_id in sync so the Action Console label reflects
                    // the backend gateway of the newly-activated profile (openclaw / hermes).
                    const gatewayId = profile?.adapter_config?.gateway_id || 'openclaw';
                    window._gatewayState.gateway_id = gatewayId;
                    if (profile) TranscriptPanel.agentName = profile.name;
                    console.log(`[QuickSettings] switched to ${profileId}, agentId=${agentId || 'main'}`);
                    // Apply full profile settings from activate response
                    if (data.profile) window.applyProfile(data.profile);
                    this._updateDeleteBtn();
                } catch (e) {
                    if (statusEl) statusEl.textContent = '✗ Error';
                }
            },

            async deleteAgent() {
                const select = document.getElementById('voice-mode-select');
                if (!select) return;
                const profileId = select.value;
                if (!profileId || profileId === 'default') return;
                const profile = this._profiles.find(p => p.id === profileId);
                const name = profile?.name || profileId;
                if (!confirm(`Delete "${name}"? This cannot be undone.`)) return;

                try {
                    const res = await fetch(`/api/profiles/${profileId}`, { method: 'DELETE' });
                    if (res.ok || res.status === 204) {
                        await this.switchAgent('default');
                        this._profiles = this._profiles.filter(p => p.id !== profileId);
                        const sel = document.getElementById('voice-mode-select');
                        if (sel) {
                            sel.innerHTML = '';
                            this._profiles.forEach(p => {
                                const opt = document.createElement('option');
                                opt.value = p.id;
                                opt.textContent = p.name;
                                if (p.id === 'default') opt.selected = true;
                                sel.appendChild(opt);
                            });
                        }
                        this._updateDeleteBtn();
                        const statusEl = document.getElementById('agent-status');
                        if (statusEl) statusEl.textContent = `✓ Deleted ${name}`;
                    }
                } catch (e) {
                    const statusEl = document.getElementById('agent-status');
                    if (statusEl) statusEl.textContent = '✗ Delete failed';
                }
            }
        };

        // Re-fetch agent dropdown when tab regains focus (picks up admin/builder changes)
        document.addEventListener('visibilitychange', () => {
            if (document.visibilityState === 'visible' && window.QuickSettings?._profiles?.length) {
                window.QuickSettings.refresh().then(() => window.QuickSettings._updateDeleteBtn());
            }
        });

        // Listen for postMessage from canvas iframes (e.g. BigHead builder creating a character)
        window.addEventListener('message', (e) => {
            if (!isFromOwnPage(e)) return;
            if (e.data?.type === 'profile-created' || e.data?.type === 'profile-updated') {
                console.log('[QuickSettings] canvas iframe created/updated profile:', e.data.profileId);
                window.QuickSettings?.refresh().then(() => {
                    if (e.data.profileId) {
                        window.QuickSettings?.switchAgent(e.data.profileId);
                    }
                    window.QuickSettings?._updateDeleteBtn();
                });
            }
        });

        // ===== DJ SOUNDBOARD MODULE =====
        const DJSoundboard = {
            sounds: {
                'air_horn': { file: 'air_horn.mp3', triggers: ['air horn', 'airhorn', 'horn', 'bwaaah', 'bwaaa', 'bwah'] },
                'scratch_long': { file: 'scratch_long.mp3', triggers: ['scratch', 'scratching', 'wicka', 'wikka'] },
                'rewind': { file: 'rewind.mp3', triggers: ['rewind', 'pull up', 'pull it back', 'hold up', 'bring it back'] },
                'record_stop': { file: 'record_stop.mp3', triggers: ['record stop', 'stop the record'] },
                'crowd_cheer': { file: 'crowd_cheer.mp3', triggers: ['crowd cheer', 'applause', 'crowd goes wild', 'give it up', 'make some noise'] },
                'crowd_hype': { file: 'crowd_hype.mp3', triggers: ['crowd hype', 'hype them up', 'get hype'] },
                'yeah': { file: 'yeah.mp3', triggers: ['yeah!', 'yeahhh', 'oh yeah', 'yeeah'] },
                'lets_go': { file: 'lets_go.mp3', triggers: ["let's go!", 'lets go!', "let's goooo", 'here we go'] },
                'gunshot': { file: 'gunshot.mp3', triggers: ['gunshot', 'gun shot', 'bang bang', 'shots fired', 'pow pow', 'blat blat'] },
                'bruh': { file: 'bruh.mp3', triggers: ['bruh', 'bruhhh'] },
                'sad_trombone': { file: 'sad_trombone.mp3', triggers: ['sad trombone', 'womp womp', 'fail', 'wah wah'] }
            },
            audioCache: {},
            lastPlayTime: {},

            init() {
                // Preload common sounds
                ['air_horn', 'scratch_long', 'crowd_cheer', 'rewind', 'yeah', 'lets_go'].forEach(name => {
                    this.preload(name);
                });
                console.log('Soundboard initialized with', Object.keys(this.sounds).length, 'sounds');
            },

            preload(soundName) {
                if (!this.sounds[soundName]) return;
                const audio = new Audio(`${CONFIG.serverUrl}/sounds/${this.sounds[soundName].file}`);
                audio.preload = 'auto';
                this.audioCache[soundName] = audio;
            },

            play(soundName) {
                if (!this.sounds[soundName]) {
                    console.warn('Unknown sound:', soundName);
                    return;
                }

                // Debounce - don't play same sound within 500ms
                const now = Date.now();
                if (this.lastPlayTime[soundName] && now - this.lastPlayTime[soundName] < 500) {
                    return;
                }
                this.lastPlayTime[soundName] = now;

                // Use cached audio or create new
                let audio = this.audioCache[soundName];
                if (!audio || !audio.paused) {
                    // Create new audio element if cached one is playing
                    audio = new Audio(`${CONFIG.serverUrl}/sounds/${this.sounds[soundName].file}`);
                }

                audio.currentTime = 0;
                audio.volume = 0.4;  // Lower volume so voice is still audible
                audio.play().catch(e => console.error('Sound play error:', e));
                console.log('🎧 DJ Sound:', soundName);
            },

            // Check text for trigger words and play matching sounds
            checkTriggers(text) {
                if (!text) return;
                const lowerText = text.toLowerCase();

                for (const [soundName, config] of Object.entries(this.sounds)) {
                    for (const trigger of config.triggers) {
                        if (lowerText.includes(trigger)) {
                            this.play(soundName);
                            return; // Only play one sound per message
                        }
                    }
                }
            },

            // Get list of available sounds for AI prompt
            getSoundList() {
                return Object.entries(this.sounds).map(([name, config]) => {
                    return `- Say "${config.triggers[0]}" to play ${name.replace(/_/g, ' ')}`;
                }).join('\n');
            }
        };

        // ===== FACE MODULE =====
        const FaceModule = {
            leftEye: document.getElementById('left-eye'),
            rightEye: document.getElementById('right-eye'),
            leftPupil: document.getElementById('left-pupil-container'),
            rightPupil: document.getElementById('right-pupil-container'),
            currentMood: 'neutral',

            setMood(mood) {
                const validMoods = ['neutral', 'happy', 'sad', 'angry', 'thinking', 'surprised', 'listening'];
                if (!validMoods.includes(mood)) mood = 'neutral';

                // Remove all mood classes
                validMoods.forEach(m => {
                    this.leftEye.classList.remove(m);
                    this.rightEye.classList.remove(m);
                });

                // Add new mood
                if (mood !== 'neutral') {
                    this.leftEye.classList.add(mood);
                    this.rightEye.classList.add(mood);
                }
                this.currentMood = mood;

                // Propagate mood to BigHeadFace + HaloSmokeFace if active.
                // HaloSmoke collapses non-'thinking' moods to its idle state,
                // which is how it clears the dots animation when a turn ends.
                window.BigHeadFace?.setMood(mood);
                window.HaloSmokeFace?.setMood(mood);
            },

            blink() {
                this.leftEye.classList.add('blinking');
                this.rightEye.classList.add('blinking');
                setTimeout(() => {
                    this.leftEye.classList.remove('blinking');
                    this.rightEye.classList.remove('blinking');
                }, 150);
            },

            updateEyePosition(x, y) {
                const centerX = window.innerWidth / 2;
                const centerY = window.innerHeight / 2;
                const maxOffset = 15;

                const offsetX = ((x - centerX) / centerX) * maxOffset;
                const offsetY = ((y - centerY) / centerY) * maxOffset;

                const transform = `translate(${offsetX}px, ${offsetY}px)`;
                this.leftPupil.style.transform = transform;
                this.rightPupil.style.transform = transform;
            },

            startRandomBehavior() {
                // Random blinking
                const scheduleBlink = () => {
                    setTimeout(() => {
                        this.blink();
                        scheduleBlink();
                    }, 2000 + Math.random() * 4000);
                };
                scheduleBlink();

                // Random looking
                let lastMouseMove = Date.now();
                document.addEventListener('mousemove', (e) => {
                    lastMouseMove = Date.now();
                    this.updateEyePosition(e.clientX, e.clientY);
                });

                const scheduleRandomLook = () => {
                    setTimeout(() => {
                        if (Date.now() - lastMouseMove > 2000) {
                            const x = window.innerWidth * (0.2 + Math.random() * 0.6);
                            const y = window.innerHeight * (0.15 + Math.random() * 0.5);
                            this.updateEyePosition(x, y);
                        }
                        scheduleRandomLook();
                    }, 1500 + Math.random() * 2500);
                };
                scheduleRandomLook();
            }
        };

        // ===== WAVEFORM MODULE =====
        const WaveformModule = {
            canvas: document.getElementById('waveform-canvas'),
            ctx: null,
            amplitude: 0,
            targetAmplitude: 0,
            animationId: null,
            noiseOffset: 0,
            isSpeaking: false,
            wavePhase: 0,
            _tdBuf: null,

            init() {
                this.ctx = this.canvas.getContext('2d');
                this.canvas.width = 200;
                this.canvas.height = 80;
                this.animate();
            },

            setAmplitude(value) {
                this.targetAmplitude = Math.min(1, Math.max(0, value));
                window.ttsAmplitude = this.targetAmplitude; // expose for audio-reactive faces
            },

            setSpeaking(speaking) {
                this.isSpeaking = speaking;
                if (!speaking) {
                    this.targetAmplitude = 0;
                }
            },

            animate() {
                const an = window.audioAnalyser;

                // Drive amplitude from real analyser data when available
                if (this.isSpeaking && an) {
                    // Compute RMS from time-domain for amplitude
                    if (!this._tdBuf || this._tdBuf.length !== an.fftSize) {
                        this._tdBuf = new Uint8Array(an.fftSize);
                    }
                    an.getByteTimeDomainData(this._tdBuf);
                    let sum = 0;
                    for (let i = 0; i < this._tdBuf.length; i++) {
                        const v = (this._tdBuf[i] - 128) / 128;
                        sum += v * v;
                    }
                    const rms = Math.sqrt(sum / this._tdBuf.length);
                    // Scale RMS up for visible mouth movement (speech RMS is typically 0.05-0.3)
                    this.targetAmplitude = Math.min(1, rms * 4.5);
                } else if (this.isSpeaking) {
                    // Fallback: no analyser — use random (legacy behavior)
                    this.wavePhase += 0.12 + this.amplitude * 0.1;
                    this.targetAmplitude = 0.3 + Math.random() * 0.7;
                } else {
                    // Sing-along mouth drive for 3D JamBot when music plays and AI is not speaking
                    const singAmp = (typeof window.__mascotSingAmp === 'number' && window.__mascotSingAmp > 0.02)
                        ? window.__mascotSingAmp : 0;
                    this.targetAmplitude = singAmp > 0 ? Math.min(0.95, singAmp) : 0;
                }

                this.amplitude += (this.targetAmplitude - this.amplitude) * 0.25;
                this.noiseOffset += 0.3;

                this.ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);

                const centerY = this.canvas.height / 2;
                const time = Date.now() * 0.001;

                // Draw real waveform from analyser when speaking with audio data
                if (this.isSpeaking && this.amplitude > 0.05 && an && this._tdBuf) {
                    const td = this._tdBuf;
                    const w = this.canvas.width;
                    const h = this.canvas.height;
                    const halfH = h * 0.45; // vertical range

                    // Main waveform — draw actual time-domain audio
                    this.ctx.strokeStyle = '#00ffff'; // matches --cyan token
                    this.ctx.lineWidth = 2.5;
                    this.ctx.lineCap = 'round';
                    this.ctx.lineJoin = 'round';
                    this.ctx.beginPath();

                    const step = Math.max(1, Math.floor(td.length / 100));
                    const points = Math.floor(td.length / step);
                    // A sample of normal speech reaches a fifth of the scale: about 7 of the 80 px, and on the
                    // character's small screen that reads as a flat smile. For him the shape is drawn at full
                    // size and the loudness says how far the mouth opens.
                    let reach = Math.min(1, this.amplitude * 2.5);
                    if (window.__mascotMouth) {
                        let peak = 0;
                        for (let i = 0; i < points; i++) peak = Math.max(peak, Math.abs(td[i * step] - 128) / 128);
                        reach = Math.pow(this.amplitude, 0.6) / Math.max(peak, 0.03);
                    }
                    for (let i = 0; i < points; i++) {
                        const x = (i / points) * w;
                        const normalizedX = i / points;
                        const edgeFade = Math.sin(normalizedX * Math.PI);
                        // Map sample: 128 = silence (center), 0/-128 = peaks
                        const sample = (td[i * step] - 128) / 128;
                        const y = centerY + sample * halfH * edgeFade * reach;

                        if (i === 0) this.ctx.moveTo(x, y);
                        else this.ctx.lineTo(x, y);
                    }
                    this.ctx.stroke();

                    // Glow layer
                    this.ctx.strokeStyle = `rgba(0, 255, 255, ${0.15 + this.amplitude * 0.2})`; // --cyan with dynamic alpha
                    this.ctx.lineWidth = 7;
                    this.ctx.stroke();

                } else if (this.amplitude > 0.1) {
                    // Fallback chaotic waveform (no analyser)
                    this.wavePhase += 0.12 + this.amplitude * 0.1;
                    this.ctx.strokeStyle = '#00ffff'; // matches --cyan token
                    this.ctx.lineWidth = 3;
                    this.ctx.lineCap = 'round';
                    this.ctx.lineJoin = 'round';
                    this.ctx.beginPath();

                    const points = 50;
                    for (let i = 0; i <= points; i++) {
                        const x = (i / points) * this.canvas.width;
                        const normalizedX = i / points;
                        const edgeFade = Math.sin(normalizedX * Math.PI);
                        const wave1 = Math.sin((normalizedX * 4 + this.wavePhase) * Math.PI * 2) * 8;
                        const wave2 = Math.sin((normalizedX * 7 + this.wavePhase * 1.3) * Math.PI * 2) * 12;
                        const wave3 = Math.sin((normalizedX * 13 + this.wavePhase * 0.7) * Math.PI * 2) * 5;
                        const noise = (Math.random() - 0.5) * 8 * this.amplitude;
                        const combined = (wave1 + wave2 + wave3 + noise) * this.amplitude * edgeFade;
                        const y = centerY + combined;
                        if (i === 0) this.ctx.moveTo(x, y);
                        else this.ctx.lineTo(x, y);
                    }
                    this.ctx.stroke();
                    this.ctx.strokeStyle = 'rgba(0, 255, 255, 0.3)'; // --cyan with alpha
                    this.ctx.lineWidth = 8;
                    this.ctx.stroke();

                } else {
                    // Quiet/idle state - gentle flat line with subtle pulse
                    this.ctx.strokeStyle = 'rgba(0, 255, 255, 0.4)'; // --cyan with alpha
                    this.ctx.lineWidth = 2;
                    this.ctx.lineCap = 'round';
                    this.ctx.beginPath();
                    const gentleWave = Math.sin(time * 2) * 2;
                    this.ctx.moveTo(0, centerY + gentleWave);
                    this.ctx.lineTo(this.canvas.width, centerY + gentleWave);
                    this.ctx.stroke();
                }

                this.animationId = requestAnimationFrame(() => this.animate());
            }
        };

        // ===== STATUS MODULE =====
        const StatusModule = {
            dot: document.getElementById('status-dot'),
            text: document.getElementById('status-text'),

            update(status, label) {
                this.dot.className = 'status-dot ' + status;
                this.text.textContent = label || status.toUpperCase();
            }
        };

        // ===== CAMERA MODULE =====
        const CameraModule = {
            video: document.getElementById('camera-video'),
            button: document.getElementById('camera-button'),
            canvas: document.getElementById('capture-canvas'),
            stream: null,
            frameInterval: null,
            faceInterval: null,
            currentIdentity: null,

            async toggle() {
                if (this.stream) {
                    this.stop();
                } else {
                    await this.start();
                }
            },

            async start() {
                // Re-entrancy guard: toggle() checks this.stream, but it's only set
                // after the getUserMedia await — a fast double-click would start two
                // capture loops and leak a MediaStream + orphaned intervals.
                if (this._starting) return;
                this._starting = true;
                try {
                    this.stream = await navigator.mediaDevices.getUserMedia({
                        video: { facingMode: 'user', width: 640, height: 480 }
                    });
                    this.video.srcObject = this.stream;
                    this.button.classList.add('active');
                    console.log('Camera enabled');

                    // Start sending frames to server
                    this.startFrameCapture();

                    // Identify face after a moment (only when not in a live call)
                    setTimeout(() => {
                        if (!window.voiceAgent?.isConnected) this.identifyFace();
                    }, 1000);

                    // Re-identify every 8 seconds while camera is on but call is not active
                    if (this.faceInterval) clearInterval(this.faceInterval);
                    this.faceInterval = setInterval(() => {
                        if (!window.voiceAgent?.isConnected) this.identifyFace();
                    }, 8000);
                } catch (error) {
                    console.error('Camera error:', error);
                    UIModule.showError('Camera access denied');
                } finally {
                    this._starting = false;
                }
            },

            stop() {
                if (this.stream) {
                    this.stream.getTracks().forEach(track => track.stop());
                    this.stream = null;
                }
                this.video.srcObject = null;
                this.button.classList.remove('active');
                this.currentIdentity = null;
                if (this.frameInterval) {
                    clearInterval(this.frameInterval);
                    this.frameInterval = null;
                }
                if (this.faceInterval) {
                    clearInterval(this.faceInterval);
                    this.faceInterval = null;
                }
                console.log('Camera disabled');
            },

            startFrameCapture() {
                if (this.frameInterval) clearInterval(this.frameInterval);
                this.frameInterval = setInterval(() => {
                    if (!this.stream) return;

                    const ctx = this.canvas.getContext('2d');
                    this.canvas.width = 640;
                    this.canvas.height = 480;
                    ctx.drawImage(this.video, 0, 0, 640, 480);

                    const imageData = this.canvas.toDataURL('image/jpeg', 0.7);

                    fetch(`${CONFIG.serverUrl}/api/frame`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ image: imageData })
                    }).catch(e => console.error('Frame upload error:', e));
                }, 2000);
            },

            async identifyFace() {
                if (!this.stream) return;

                const ctx = this.canvas.getContext('2d');
                this.canvas.width = 640;
                this.canvas.height = 480;
                ctx.drawImage(this.video, 0, 0, 640, 480);

                const imageData = this.canvas.toDataURL('image/jpeg', 0.8);

                try {
                    const response = await fetch(`${CONFIG.serverUrl}/api/identify`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ image: imageData })
                    });
                    const data = await response.json();

                    if (data.name && data.name !== 'unknown') {
                        this.currentIdentity = data;
                        UIModule.showFaceNotification(`Recognized: ${data.name} (${data.confidence}%)`);
                        const statusEl = document.getElementById('face-id-status');
                        if (statusEl) {
                            statusEl.textContent = data.name + ' (' + data.confidence + '%)';
                            statusEl.className = 'face-id-status identified';
                        }
                        // Show in main status bar so it's visible without opening the face panel
                        if (!window.voiceAgent?.isConnected) {
                            StatusModule.update('idle', `👤 ${data.name} (${data.confidence}%)`);
                            setTimeout(() => {
                                if (!window.voiceAgent?.isConnected) StatusModule.update('idle', 'READY');
                            }, 4000);
                        }
                    } else {
                        this.currentIdentity = null;
                        const statusEl = document.getElementById('face-id-status');
                        if (statusEl) {
                            statusEl.textContent = data.message || 'Not recognized';
                            statusEl.className = 'face-id-status';
                        }
                    }
                } catch (error) {
                    console.error('Face identification error:', error);
                }
            }
        };

        // ===== MUSIC MODULE =====
        const MusicModule = {
            // Dual audio elements for crossfade
            audio1: document.getElementById('music-player'),
            audio2: document.getElementById('music-player-2'),
            activeAudio: 1,  // Which audio element is currently playing (1 or 2)
            audio: null,     // Will point to active audio element
            button: document.getElementById('music-button'),
            panel: document.getElementById('music-panel'),
            trackName: document.getElementById('track-name'),
            volumeSlider: document.getElementById('volume-slider'),
            panelState: 'closed',
            lastOpenState: 'full',
            _timelineRAF: null,
            isPlaying: false,
            currentTrack: null,
            currentMetadata: null,
            volume: /iPhone|iPad|iPod|Android/i.test(navigator.userAgent) ? 1.0 : 0.85,
            metadata: null,  // Will be loaded from server
            crossfadeInProgress: false,
            crossfadeDuration: 1500,  // 1.5 second crossfade
            trackHistory: [],  // Previously played tracks for back button

            // Text triggers for AI control
            playTriggers: ['spinning up', 'playing now', 'here comes', 'drop the beat', 'hit it', 'music time', 'lets play', "let's play", 'start the music', 'cue the music'],
            stopTriggers: ['stop the music', 'cut the music', 'kill the music', 'silence', 'music off', 'enough music'],
            skipTriggers: ['next track', 'skip this', 'next song', 'switch it up', 'something else', 'different song'],
            volumeUpTriggers: ['turn it up', 'louder', 'crank it', 'pump it up'],
            volumeDownTriggers: ['turn it down', 'quieter', 'lower the volume', 'too loud'],

            // Track name triggers - AI can request specific tracks by name
            // Populated dynamically from server metadata; add custom mappings here
            trackTriggers: {},

            async init() {
                console.log('MusicModule initializing...');

                // Set initial active audio element
                this.audio = this.audio1;

                // Load metadata from server (non-blocking)
                this.loadMetadata();

                // When track ends, just stop - DJ decides when to play next
                this.audio1.addEventListener('ended', () => {
                    if (this.activeAudio === 1) {
                        console.log('Track ended on audio1 - waiting for DJ to pick next song');
                        this.isPlaying = false;
                        this.panel.classList.remove('playing');
                        this._syncPlayButtons(false);
                    }
                });
                this.audio2.addEventListener('ended', () => {
                    if (this.activeAudio === 2) {
                        console.log('Track ended on audio2 - waiting for DJ to pick next song');
                        this.isPlaying = false;
                        this.panel.classList.remove('playing');
                        this._syncPlayButtons(false);
                    }
                });

                // A pause from the lock screen or a headset goes through no button: tell the server.
                for (const a of [this.audio1, this.audio2]) {
                    for (const change of ['play', 'pause']) {
                        a.addEventListener(change, () => {
                            if (typeof window !== 'undefined') window._pushChannel?.reportVisibility();
                        });
                    }
                }

                // A file that goes missing or a line that drops while the song is on: say it.
                for (const a of [this.audio1, this.audio2]) {
                    a.addEventListener('error', () => {
                        if (a !== this.audio || !this.isPlaying || !a.getAttribute('src')) return;
                        if (this.currentPlaylist === 'spotify' || this.currentPlaylist === 'external') return;
                        const dropped = a.error?.code === 2;   // MEDIA_ERR_NETWORK
                        this._notStarted(this.currentMetadata || { title: this.trackName.textContent },
                            { name: dropped ? 'NetworkError' : 'NotSupportedError' });
                    });
                }

                // Initialize timeline seek bar
                this._initTimeline();

                this._initSongManager();

                console.log('MusicModule ready with crossfade support');
            },

            // Get the inactive audio element for loading next track
            getInactiveAudio() {
                return this.activeAudio === 1 ? this.audio2 : this.audio1;
            },

            // Crossfade from current to next audio element
            async crossfade(newTrackUrl, newMetadata) {
                if (this.crossfadeInProgress) {
                    console.log('Crossfade already in progress, skipping');
                    return;
                }

                // Crossfading into a local track — dismiss any SC/BC embed first
                this._clearExternalEmbed();
                if (this.currentPlaylist === 'external') this.currentPlaylist = 'library';

                this.crossfadeInProgress = true;
                const outgoing = this.activeAudio === 1 ? this.audio1 : this.audio2;
                const incoming = this.activeAudio === 1 ? this.audio2 : this.audio1;

                console.log('Starting crossfade:', outgoing === this.audio1 ? 'audio1->audio2' : 'audio2->audio1');

                // Set up incoming audio
                incoming.src = newTrackUrl;
                incoming.volume = 0;

                try {
                    // Wait for incoming to be ready to play
                    await new Promise((resolve, reject) => {
                        const onCanPlay = () => {
                            incoming.removeEventListener('canplay', onCanPlay);
                            incoming.removeEventListener('error', onError);
                            resolve();
                        };
                        const onError = (e) => {
                            incoming.removeEventListener('canplay', onCanPlay);
                            incoming.removeEventListener('error', onError);
                            reject(e);
                        };
                        incoming.addEventListener('canplay', onCanPlay);
                        incoming.addEventListener('error', onError);
                        incoming.load();
                    });

                    // Start playing incoming (at volume 0)
                    await incoming.play();

                    // Perform the crossfade
                    const steps = 30;
                    const stepDuration = this.crossfadeDuration / steps;
                    const outgoingStartVolume = outgoing.volume;

                    for (let i = 1; i <= steps; i++) {
                        const progress = i / steps;
                        outgoing.volume = outgoingStartVolume * (1 - progress);
                        incoming.volume = this.volume * progress;
                        await new Promise(r => setTimeout(r, stepDuration));
                    }

                    // Finish up
                    outgoing.pause();
                    outgoing.currentTime = 0;
                    outgoing.volume = this.volume;  // Reset for next use
                    incoming.volume = this.volume;

                    // Switch active audio
                    this.activeAudio = this.activeAudio === 1 ? 2 : 1;
                    this.audio = incoming;

                    // Update state
                    this.currentMetadata = newMetadata;
                    this.currentTrack = newMetadata.filename;
                    this.trackName.textContent = newMetadata.title || newMetadata.filename;
                    this.isPlaying = true;
                    this.button.classList.add('active');
                    this.panel.classList.add('playing');
                    this._syncPlayButtons(true);
                    if (this.panelState === 'closed') this.openPanel();

                    console.log('Crossfade complete, now playing:', newMetadata.title);

                } catch (error) {
                    console.error('Crossfade error:', error);
                    // Fallback: just play the new track directly
                    incoming.volume = this.volume;
                    this.audio = incoming;
                    this.activeAudio = this.activeAudio === 1 ? 2 : 1;
                } finally {
                    this.crossfadeInProgress = false;
                }
            },

            async loadMetadata() {
                try {
                    const response = await fetch(`${CONFIG.serverUrl}/api/music?action=list`);
                    const data = await response.json();
                    this.metadata = data.tracks || [];
                    console.log('Music metadata loaded:', this.metadata.length, 'tracks');
                } catch (error) {
                    console.warn('Failed to load music metadata:', error);
                    this.metadata = [];
                }
            },

            // --- Song manager popup ---
            _songs: null,

            _initSongManager() {
                this._songs = createSongManager({
                    base: CONFIG.serverUrl,
                    audios: [this.audio1, this.audio2],
                    // after Spotify / SoundCloud / Bandcamp the own song left in the player is not "current"
                    currentSrc: () => (['spotify', 'external'].includes(this.currentPlaylist) || !this.audio.getAttribute('src')
                        ? '' : this.audio.src),
                    isPlaying: () => !this.audio.paused,
                    playSong: (song) => this.playSong(song),
                    pauseSong: () => { if (!this.audio.paused) this.togglePlay(); },
                    resumeSong: () => { if (this.audio.paused) this.togglePlay(); },
                    onRemoved: (songs) => this._onSongsDeleted(songs),
                    onPlaylists: (playlists) => this._fillPlaylistSelect(playlists),
                });
            },

            openSongs() {
                this._songs?.open();
            },

            // The player's own list stays as it is; playlists made in the popup are added below it.
            _fillPlaylistSelect(playlists) {
                const select = document.getElementById('playlist-select');
                if (!select) return;
                [...select.options].filter(o => o.value.startsWith('pl_')).forEach(o => o.remove());
                playlists.filter(p => String(p.id).startsWith('pl_')).forEach(p => select.add(new Option(p.name, p.id)));
                const has = (id) => [...select.options].some(o => o.value === id);
                if (String(this.currentPlaylist).startsWith('pl_') && !has(this.currentPlaylist)) {
                    this.currentPlaylist = 'generated';   // the chosen playlist was deleted
                }
                const want = this.currentPlaylist === 'library' ? 'music' : this.currentPlaylist;   // the same list under two names
                select.value = has(want) ? want : 'generated';
            },

            // Play exactly this song (from the Songs popup). Called inside the tap, so
            // phones allow the sound to start.
            async playSong(song) {
                this._clearExternalEmbed();
                this._backToOwnList();
                const playId = ++this._playId;
                this._remember();
                this.isPlaying = false;
                this.audio.pause();
                const songUrl = new URL(song.url, new URL(CONFIG.serverUrl || '/', location.href)).href;
                this.audio.src = songUrl;
                this.audio.volume = this.volume;
                this.currentTrack = song.filename;
                this.currentMetadata = { ...song, playlist: song.source };
                this.trackName.textContent = song.title || song.filename;
                try {
                    await this.audio.play();
                } catch (e) {
                    if (e.name === 'AbortError' || playId !== this._playId) return;
                    this._notStarted(this.currentMetadata, e);
                    throw e;
                }
                if (playId !== this._playId) {
                    if (this.audio.getAttribute('src') === songUrl) {
                        this.audio.pause();
                        this._showStopped();
                    }
                    return;
                }
                this.isPlaying = true;
                this.button.classList.add('active');
                this.panel.classList.add('playing');
                this._syncPlayButtons(true);
                if (this.panelState === 'closed') this.openPanel();
                if (VisualizerModule.enabled) {
                    await VisualizerModule.setupAnalyser();
                    VisualizerModule.startAnimation();
                }
                // Tell the server what is on, so the assistant knows.
                const url = new URL(`${CONFIG.serverUrl}/api/music`, location.href);
                url.searchParams.set('action', 'play');
                url.searchParams.set('playlist', song.place === 'other' ? 'other' : song.source);
                url.searchParams.set('track', song.filename);
                url.searchParams.set('preview', '1');   // listening is not switching lists
                fetch(url).catch(() => {});
            },

            // A deleted song must not keep playing: go on if autoplay is on, else stop.
            _onSongsDeleted(songs) {
                if (!this.audio.getAttribute('src')) return;
                const path = (u) => {
                    try { return decodeURIComponent(new URL(u, location.href).pathname); } catch (_) { return ''; }
                };
                const now = path(this.audio.src);
                this.trackHistory = this.trackHistory.filter(f => !songs.some(s => s.filename === f));
                const name = now.split('/').pop();
                if (!songs.some(s => path(s.url) === now || (s.onlyCopy && s.filename === name))) return;
                const wasPlaying = !this.audio.paused;
                ++this._playId;
                this.audio.pause();
                this.audio.removeAttribute('src');
                this.audio.load();
                this.isPlaying = false;
                this.currentTrack = null;
                this.currentMetadata = null;
                this.trackName.textContent = '-';
                this.panel.classList.remove('playing');
                this._syncPlayButtons(false);
                VisualizerModule.stopAnimation();
                if (wasPlaying && VisualizerModule.autoplayEnabled) this.play();
            },

            // --- Panel state management ---
            togglePanel() {
                if (this.panelState === 'closed') {
                    this.openPanel();
                    // If no music playing, start some
                    if (!this.isPlaying) this.play();
                } else {
                    // Stop music and close
                    this.stop();
                }
            },

            // Shift transcript + action console panels up/down when music panel opens/closes
            _adjustOverlayPanels() {
                const mpHeight = (this.panelState !== 'closed' && this.panel)
                    ? this.panel.offsetHeight : 0;
                const offset = mpHeight > 0 ? `${mpHeight + 4}px` : '60px';
                const tp = document.getElementById('transcript-panel');
                const ac = document.getElementById('action-console');
                if (tp && !(typeof TranscriptPanel !== 'undefined' && TranscriptPanel.detached)) {
                    tp.style.bottom = offset; tp.style.transition = 'bottom 0.3s ease';
                    // grow up to the top of the screen, whatever the bottom offset is (music panel open or not);
                    // a height the user dragged to stays, it is only kept on screen
                    if (typeof TranscriptPanel !== 'undefined' && TranscriptPanel.userHeight) {
                        tp.style.height = `min(${TranscriptPanel.userHeight}, calc(100dvh - ${offset} - 10px))`;
                    } else {
                        tp.style.maxHeight = `calc(100dvh - ${offset} - 10px)`;
                    }
                }
                if (ac) { ac.style.bottom = offset; ac.style.transition = 'bottom 0.3s ease'; }
            },

            openPanel() {
                this.panel.classList.add('open');
                this.button.classList.add('active');
                if (this.lastOpenState === 'mini') {
                    document.getElementById('mp-full').style.display = 'none';
                    document.getElementById('mp-mini').style.display = 'flex';
                    this.panel.classList.add('state-mini');
                    this.panelState = 'mini';
                } else {
                    document.getElementById('mp-full').style.display = 'flex';
                    document.getElementById('mp-mini').style.display = 'none';
                    this.panel.classList.remove('state-mini');
                    this.panelState = 'full';
                }
                this._startTimeline();
                this._songs?.refreshPlaylists();
                // Wait for CSS transition to settle before measuring height
                requestAnimationFrame(() => this._adjustOverlayPanels());
            },

            closePanel() {
                this.panel.classList.remove('open');
                this.panel.classList.remove('state-mini');
                if (!this.isPlaying) this.button.classList.remove('active');
                this.panelState = 'closed';
                this._stopTimeline();
                this._adjustOverlayPanels();
            },

            collapsePanel() {
                document.getElementById('mp-full').style.display = 'none';
                document.getElementById('mp-mini').style.display = 'flex';
                this.panel.classList.add('state-mini');
                this.panelState = 'mini';
                this.lastOpenState = 'mini';
                this._syncMiniControls();
                requestAnimationFrame(() => this._adjustOverlayPanels());
            },

            expandPanel() {
                document.getElementById('mp-mini').style.display = 'none';
                document.getElementById('mp-full').style.display = 'flex';
                this.panel.classList.remove('state-mini');
                this.panelState = 'full';
                this.lastOpenState = 'full';
                requestAnimationFrame(() => this._adjustOverlayPanels());
            },

            toggle() {
                this.togglePanel();
            },

            _playId: 0,

            // Spotify, SoundCloud and Bandcamp are not lists of songs: keep which list was open, and
            // go back to it for the next own song.
            _leaveOwnList(mode) {
                if (this.currentPlaylist !== 'spotify' && this.currentPlaylist !== 'external') this._ownPlaylist = this.currentPlaylist;
                this.currentPlaylist = mode;
            },

            _backToOwnList() {
                if (this.currentPlaylist === 'spotify' || this.currentPlaylist === 'external') {
                    this.currentPlaylist = this._ownPlaylist || 'generated';
                }
                this.panel.classList.remove('spotify-mode');
            },

            // What "previous" goes back to: own songs only.
            _remember() {
                if (!this.currentTrack || this.currentMetadata?.unreadable || ['spotify', 'soundcloud', 'bandcamp'].includes(this.currentMetadata?.source)) return;
                this.trackHistory.push(this.currentTrack);
                if (this.trackHistory.length > 20) this.trackHistory.shift();
            },

            // Why nothing, or another song, is heard: put on screen, not only returned to the caller.
            _tell(line, failed = true) {
                if (failed && typeof UIModule !== 'undefined') UIModule.showError(line);
                if (typeof TranscriptPanel !== 'undefined') TranscriptPanel.addMessage('system', line);
                if (typeof ActionConsole !== 'undefined') ActionConsole.addEntry(failed ? 'error' : 'system', line);
            },

            // Nothing is heard: the player must not show that something plays.
            _showStopped() {
                this.isPlaying = false;
                this.panel.classList.remove('playing');
                this._syncPlayButtons(false);
            },

            // The song is in the player but no sound comes: a play button, and why.
            _notStarted(song, error) {
                const title = song.title || song.filename;
                this.audio.pause();   // a failed element may still say it plays: one tap must retry
                this._showStopped();
                // "previous" must not go back to a file that cannot be read
                if (error?.name === 'NotSupportedError' && this.currentMetadata) {
                    this.currentMetadata = { ...this.currentMetadata, unreadable: true };
                }
                if (this.panelState === 'closed') this.openPanel();
                if (typeof VisualizerModule !== 'undefined') VisualizerModule.stopAnimation?.();
                if (error?.name === 'NotAllowedError') this._tell(`Tap play to hear "${title}". The browser only starts sound after a tap.`);
                else if (error?.name === 'NotSupportedError') this._tell(`"${title}" could not be played: the file is missing or cannot be read.`);
                else if (error?.name === 'NetworkError') this._tell(`"${title}" stopped: the connection dropped. Tap play to start it again.`);
                else this._tell(`"${title}" did not start.`);
            },

            // The title of a song that is still being made and goes by this name, else ''.
            _stillMaking(name) {
                const plain = (t) => String(t || '').toLowerCase().replace(/\.(mp3|wav|ogg|m4a|webm)$/, '').replace(/[^\p{L}\p{N}]+/gu, '');
                const wanted = plain(name);
                if (!wanted || typeof SunoModule === 'undefined') return '';
                const jobs = [...(SunoModule.jobs?.jobs.values() || [])];
                return jobs.map((j) => j.title).find((t) => plain(t) === wanted) || '';
            },

            // A play request needs a sign-in, and the session cookie lives about a minute: after a
            // 401 the cookie is renewed once and the request sent once more, if it is still wanted.
            async _askSignedIn(url, wanted = () => true) {
                const response = await fetch(url);
                if (response.status !== 401 || typeof AuthModule === 'undefined') return response;
                const token = await AuthModule.refreshSessionCookie().catch(() => null);
                return token && wanted() ? fetch(url) : response;
            },

            // -> {ok, title} once it plays, else {ok: false, why}. A failure is also shown on screen.
            async play(trackName) {
                // Switching to library/generated — tear down any SC/BC external embed
                // that may still be on-screen from a prior [SOUNDCLOUD:...] / [BANDCAMP:...]
                this._clearExternalEmbed();
                this._backToOwnList();

                const playId = ++this._playId;
                const superseded = { ok: false, why: 'another song was started meanwhile' };
                const skipHistory = this._skipHistoryPush;
                this._skipHistoryPush = false;
                let loaded = null;   // the song handed to the audio element, not heard yet
                try {
                    const url = new URL(`${CONFIG.serverUrl}/api/music`);
                    url.searchParams.set('action', 'play');
                    url.searchParams.set('playlist', this.currentPlaylist || 'generated');
                    if (trackName) url.searchParams.set('track', trackName);

                    const response = await this._askSignedIn(url, () => playId === this._playId);
                    if (playId !== this._playId) return superseded;
                    const data = await response.json();
                    if (playId !== this._playId) return superseded;
                    const making = trackName ? this._stillMaking(trackName) : '';

                    if (data.track) {
                        // Save current track to history before switching
                        if (!skipHistory) this._remember();
                        const filename = data.track.filename || data.track;
                        const title = data.track.title || filename;
                        const trackUrl = data.url || `${CONFIG.serverUrl}/music/${filename}`;
                        this.isPlaying = false;   // a load error from here on is told once, below
                        this.audio.pause();
                        this.audio.src = trackUrl;
                        this.audio.volume = this.volume;
                        // named at once: what the player shows is what its play button will start
                        this.currentTrack = filename;
                        this.currentMetadata = data.track;
                        this.trackName.textContent = data.choices > 1 ? `${title} (newest of ${data.choices})` : title;
                        loaded = { ...data.track, filename };
                        try {
                            await this.audio.play();
                        } catch (e) {
                            if (e.name === 'AbortError') return superseded;
                            throw e;
                        }
                        if (playId !== this._playId) {
                            // overtaken while it was starting, and the newer one has no song yet
                            if (this.audio.getAttribute('src') === trackUrl) {
                                this.audio.pause();
                                this._showStopped();
                            }
                            return superseded;
                        }
                        loaded = null;
                        this.isPlaying = true;
                        this.button.classList.add('active');
                        this.panel.classList.add('playing');
                        this._syncPlayButtons(true);
                        console.log('Now playing:', data.track.title, 'from playlist:', data.playlist);
                        if (data.note) this._tell(data.note, false);
                        else if (making) this._tell(`The new "${making}" is still being made. This is an earlier song with that name.`, false);

                        // Open panel if closed
                        if (this.panelState === 'closed') this.openPanel();

                        // Start visualizer
                        if (VisualizerModule.enabled) {
                            await VisualizerModule.setupAnalyser();
                            VisualizerModule.startAnimation();
                        }
                        return { ok: true, title };
                    }
                    const why = response.status === 401 ? 'the sign-in has run out. Load the page again to sign in'
                        : making ? `"${making}" is still being made`
                        : data.error ? data.error
                        : trackName ? `there is no song "${trackName}" here`
                        : 'there is no song to play in this list';
                    if (this.audio.paused) this._showStopped();   // e.g. the Spotify view just closed
                    this._tell(`Music: ${why}`);
                    return { ok: false, why };
                } catch (error) {
                    if (playId !== this._playId) return superseded;
                    console.error('Music play error:', error);
                    if (loaded) this._notStarted(loaded, error);
                    else {
                        if (this.audio.paused) this._showStopped();
                        this._tell('Music: the song did not start');
                    }
                    return {
                        ok: false,
                        why: error?.name === 'NotAllowedError'
                            ? 'the browser does not let sound start before someone has tapped in the app once'
                            : 'the song did not start',
                    };
                }
            },

            pause() {
                ++this._playId;   // a song still on its way must not start after this
                this.audio.pause();
                this.isPlaying = false;
                this.panel.classList.remove('playing');
                this._syncPlayButtons(false);
                // Stop visualizer
                VisualizerModule.stopAnimation();
                this.closePanel();
            },

            stop() {
                ++this._playId;   // a song still on its way must not start after this
                this.audio.pause();
                this.audio.currentTime = 0;
                this.isPlaying = false;
                this.currentTrack = null;
                this.currentMetadata = null;
                this.button.classList.remove('active');
                this.panel.classList.remove('playing');
                this.panel.classList.remove('spotify-mode');
                this._clearExternalEmbed();
                this._syncPlayButtons(false);
                VisualizerModule.stopAnimation();
                this.closePanel();
            },

            // ── External embeds (SoundCloud + Bandcamp) ──────────────────

            async playSoundCloud(trackUrl) {
                console.log('[MusicModule] playSoundCloud:', trackUrl);
                try { this.audio?.pause?.(); } catch {}
                this._leaveOwnList('external');
                const playId = ++this._playId;
                this.panel?.classList.remove('spotify-mode');
                this.isPlaying = true;
                this.currentMetadata = { source: 'soundcloud', url: trackUrl, playlist: 'external' };

                let title = trackUrl;
                let artist = 'SoundCloud';
                // Fetch oEmbed for metadata only (title/artist/artwork).
                // ALWAYS use our own iframe URL below so auto_play=true is set —
                // oEmbed's default html omits auto_play, which looks like "nothing happened".
                try {
                    const resp = await fetch(`https://soundcloud.com/oembed?format=json&url=${encodeURIComponent(trackUrl)}`);
                    if (resp.ok) {
                        const m = await resp.json();
                        title = m.title || title;
                        artist = m.author_name || artist;
                        this.currentMetadata = { ...this.currentMetadata, title, artist, artwork: m.thumbnail_url };
                    }
                } catch (e) { console.warn('[MusicModule] SC oembed metadata failed:', e); }
                if (playId !== this._playId) return;

                this.currentTrack = title;
                if (this.trackName) this.trackName.textContent = title;

                const embedIframe = `<iframe width="100%" height="166" scrolling="no" frameborder="no" allow="autoplay" src="https://w.soundcloud.com/player/?url=${encodeURIComponent(trackUrl)}&auto_play=true&visual=true&show_artwork=true&show_comments=false"></iframe>`;
                this._renderEmbed('soundcloud', embedIframe);

                if (this.button) this.button.classList.add('active');
                if (this.panel) {
                    this.panel.classList.add('playing', 'external-mode');
                    this.panel.dataset.provider = 'soundcloud';
                }
                this._syncPlayButtons(true);
                if (this.panelState === 'closed') this.openPanel();
                this._postExternalState('soundcloud', trackUrl, title, artist);
            },

            async playBandcamp(trackOrAlbumUrl) {
                console.log('[MusicModule] playBandcamp:', trackOrAlbumUrl);
                try { this.audio?.pause?.(); } catch {}
                this._leaveOwnList('external');
                const playId = ++this._playId;
                this.panel?.classList.remove('spotify-mode');
                this.isPlaying = true;
                this.currentMetadata = { source: 'bandcamp', url: trackOrAlbumUrl, playlist: 'external' };

                let title = trackOrAlbumUrl;
                let artist = 'Bandcamp';
                let embedHtml = null;
                try {
                    const r = await fetch(`${CONFIG.serverUrl}/api/music/bandcamp/resolve?url=${encodeURIComponent(trackOrAlbumUrl)}`).then(r => r.json());
                    if (r && r.ok) {
                        title = r.title || title;
                        artist = r.artist || artist;
                        embedHtml = r.embed_html || null;
                        this.currentMetadata = { ...this.currentMetadata, title, artist, kind: r.kind, artwork: r.artwork, embedUrl: r.embed_url, embedHtml };
                    }
                } catch (e) { console.warn('[MusicModule] BC resolve failed:', e); }
                if (playId !== this._playId) return;

                this.currentTrack = title;
                if (this.trackName) this.trackName.textContent = title;

                if (!embedHtml) {
                    embedHtml = `<div style="padding:12px;text-align:center;"><a href="${trackOrAlbumUrl}" target="_blank" rel="noopener" style="color:#3b82f6">Open on Bandcamp</a></div>`;
                }
                this._renderEmbed('bandcamp', embedHtml);

                if (this.button) this.button.classList.add('active');
                if (this.panel) {
                    this.panel.classList.add('playing', 'external-mode');
                    this.panel.dataset.provider = 'bandcamp';
                }
                this._syncPlayButtons(true);
                if (this.panelState === 'closed') this.openPanel();
                this._postExternalState('bandcamp', trackOrAlbumUrl, title, artist);
            },

            // Spotify is a display/state mode: we receive only a track name + artist
            // from the [SPOTIFY:] tag, not a Spotify URI, so a real playable embed
            // can't be built headlessly. Mirror the reference MusicPlayer.playSpotify:
            // switch the panel to spotify-mode, show the track, and notify the backend
            // so status/context reflect it. Degrades gracefully — never throws.
            async playSpotify(trackName, artist) {
                console.log('[MusicModule] playSpotify:', trackName, artist);
                try {
                    try { this.audio?.pause?.(); } catch {}
                    this._leaveOwnList('spotify');
                    ++this._playId;
                    this.isPlaying = true;
                    this.currentTrack = trackName;
                    this.currentMetadata = { title: trackName, artist, source: 'spotify', playlist: 'spotify' };

                    const displayName = artist ? `${trackName} — ${artist}` : trackName;
                    if (this.trackName) this.trackName.textContent = displayName;

                    this._clearExternalEmbed();
                    if (this.button) this.button.classList.add('active');
                    if (this.panel) {
                        this.panel.classList.add('playing', 'spotify-mode');
                    }
                    this._syncPlayButtons(true);
                    if (this.panelState === 'closed') this.openPanel();

                    // Notify backend so status/context reflect Spotify
                    try {
                        const u = new URL(`${CONFIG.serverUrl}/api/music`);
                        u.searchParams.set('action', 'spotify');
                        u.searchParams.set('track', trackName);
                        if (artist) u.searchParams.set('artist', artist);
                        await fetch(u);
                    } catch (e) { console.warn('[MusicModule] Spotify state sync failed:', e); }
                } catch (e) {
                    console.warn('[MusicModule] playSpotify failed (non-fatal):', e);
                }
            },

            _renderEmbed(provider, iframeHtml) {
                // Render the embed as a SEPARATE floating element attached to <body>, not inside
                // the music panel. Music panel is bottom-anchored, so content appended inside it
                // grows it upward and pushes everything above (chat, controls) up the screen.
                // Instead, place the embed as its own fixed overlay sitting just above the
                // music panel, centered, with z-index below the chat panel (9999) so chat
                // still overlays it, but above the music panel (200) so it looks like it's
                // popping out of the player.
                let wrap = document.getElementById('music-external-embed');
                if (!wrap) {
                    wrap = document.createElement('div');
                    wrap.id = 'music-external-embed';
                    wrap.style.cssText = [
                        'position:fixed',
                        'left:50%',
                        'transform:translateX(-50%)',
                        'bottom:86px',
                        'width:calc(100% - 128px)',
                        'max-width:520px',
                        'background:rgba(5, 10, 20, 0.97)',
                        'border:1px solid rgba(0, 229, 255, 0.25)',
                        'border-radius:12px 12px 0 0',
                        'box-shadow:0 -4px 25px rgba(0,229,255,0.25)',
                        'padding:8px 8px 8px 8px',
                        'z-index:201',
                        'display:none',
                    ].join(';');

                    // Close button (top-right) — user can dismiss without stopping playback
                    const closeBtn = document.createElement('button');
                    closeBtn.type = 'button';
                    closeBtn.setAttribute('aria-label', 'Close embed');
                    closeBtn.textContent = '×';
                    closeBtn.style.cssText = [
                        'position:absolute',
                        'top:4px',
                        'right:6px',
                        'width:24px',
                        'height:24px',
                        'border:none',
                        'background:rgba(0,0,0,.4)',
                        'color:#e2e8f0',
                        'font-size:18px',
                        'line-height:1',
                        'border-radius:50%',
                        'cursor:pointer',
                        'z-index:1',
                    ].join(';');
                    closeBtn.addEventListener('click', () => this._closeEmbed());
                    wrap.appendChild(closeBtn);

                    // Inner content slot (iframe lives here)
                    const slot = document.createElement('div');
                    slot.className = 'embed-content';
                    wrap.appendChild(slot);

                    document.body.appendChild(wrap);
                }
                wrap.dataset.provider = provider;
                const slot = wrap.querySelector('.embed-content');
                if (slot) slot.innerHTML = iframeHtml || '';
                wrap.style.display = iframeHtml ? 'block' : 'none';
            },

            // The x on the SoundCloud / Bandcamp box: its sound goes with it.
            _closeEmbed() {
                this._clearExternalEmbed();
                if (this.currentPlaylist === 'external') this._showStopped();
            },

            // Is something on in this window? The server sends "next" to the window that says so. An
            // own song paused from outside leaves isPlaying set, so the audio element is asked too.
            isAudible() {
                if (!this.isPlaying) return false;
                if (this.currentPlaylist === 'spotify' || this.currentPlaylist === 'external') return true;
                return !this.audio.paused;
            },

            _clearExternalEmbed() {
                const wrap = document.getElementById('music-external-embed');
                if (wrap) {
                    const slot = wrap.querySelector('.embed-content');
                    if (slot) slot.innerHTML = '';  // Stops iframe audio
                    wrap.style.display = 'none';
                }
                if (this.panel) {
                    this.panel.classList.remove('external-mode');
                    delete this.panel.dataset.provider;
                }
            },

            async _postExternalState(provider, url, title, artist) {
                try {
                    const u = new URL(`${CONFIG.serverUrl}/api/music`);
                    u.searchParams.set('action', 'external');
                    u.searchParams.set('provider', provider);
                    u.searchParams.set('url', url);
                    if (title) u.searchParams.set('title', title);
                    if (artist) u.searchParams.set('artist', artist);
                    await fetch(u);
                } catch (e) { console.warn('[MusicModule] external state sync failed:', e); }
            },

            togglePlay() {
                // Spotify / SoundCloud / Bandcamp: the song left in the audio element is not the one
                // named on screen, so the button never resumes it.
                if (this.currentPlaylist === 'spotify' || this.currentPlaylist === 'external') {
                    if (!this.isPlaying) { this.play(); return; }
                    ++this._playId;
                    this._clearExternalEmbed();
                    this.isPlaying = false;
                    this.panel.classList.remove('playing');
                    this._syncPlayButtons(false);
                    return;
                }
                if (this.audio.paused) {
                    if (!this.audio.getAttribute('src')) { this.play(); return; }
                    if (this.audio.error) this.audio.load();   // after a failure only a reload can start it again
                    const playId = this._playId;
                    this.audio.play()?.catch((e) => {
                        if (e.name === 'AbortError' || playId !== this._playId || !this.isPlaying) return;
                        this._notStarted(this.currentMetadata || { title: this.trackName.textContent }, e);
                    });
                    this.isPlaying = true;
                    this.button.classList.add('active');
                    this.panel.classList.add('playing');
                    this._syncPlayButtons(true);
                    if (this.panelState === 'closed') this.openPanel();
                    // Start visualizer
                    if (VisualizerModule.enabled) {
                        VisualizerModule.setupAnalyser();
                        VisualizerModule.startAnimation();
                    }
                } else {
                    ++this._playId;   // pause also cancels a song still on its way
                    this.audio.pause();
                    this.isPlaying = false;
                    this.panel.classList.remove('playing');
                    this._syncPlayButtons(false);
                    VisualizerModule.stopAnimation();
                }
            },

            _syncPlayButtons(playing) {
                const icon = playing ? '\u23F8' : '\u25B6';
                const btn = document.getElementById('play-pause-btn');
                const btnMini = document.getElementById('play-pause-btn-mini');
                if (btn) btn.textContent = icon;
                if (btnMini) btnMini.textContent = icon;
                // the server must know at once which window plays
                if (typeof window !== 'undefined') window._pushChannel?.reportVisibility();
            },

            _syncMiniControls() {
                const miniVol = document.querySelector('.mp-mini-vol');
                if (miniVol) miniVol.value = this.volume * 100;
            },

            // --- Timeline ---
            _formatTime(s) {
                if (!s || !isFinite(s)) return '0:00';
                const m = Math.floor(s / 60);
                const sec = Math.floor(s % 60);
                return m + ':' + (sec < 10 ? '0' : '') + sec;
            },

            _startTimeline() {
                if (this._timelineRAF) return;
                const update = () => {
                    const cur = this.audio.currentTime || 0;
                    const dur = this.audio.duration || 0;
                    const pct = dur > 0 ? (cur / dur) * 100 : 0;
                    const curEl = document.getElementById('mp-time-cur');
                    const durEl = document.getElementById('mp-time-dur');
                    const timeline = document.getElementById('mp-timeline');
                    const fill = document.getElementById('mp-timeline-fill');
                    if (curEl) curEl.textContent = this._formatTime(cur);
                    if (durEl) durEl.textContent = this._formatTime(dur);
                    if (timeline && !timeline._dragging) timeline.value = pct;
                    if (fill) fill.style.width = pct + '%';
                    this._timelineRAF = requestAnimationFrame(update);
                };
                this._timelineRAF = requestAnimationFrame(update);
            },

            _stopTimeline() {
                if (this._timelineRAF) {
                    cancelAnimationFrame(this._timelineRAF);
                    this._timelineRAF = null;
                }
            },

            _initTimeline() {
                const timeline = document.getElementById('mp-timeline');
                if (!timeline) return;
                timeline.addEventListener('mousedown', () => { timeline._dragging = true; });
                timeline.addEventListener('touchstart', () => { timeline._dragging = true; }, {passive: true});
                timeline.addEventListener('input', (e) => {
                    const pct = e.target.value / 100;
                    if (this.audio.duration) {
                        this.audio.currentTime = pct * this.audio.duration;
                    }
                    const fill = document.getElementById('mp-timeline-fill');
                    if (fill) fill.style.width = e.target.value + '%';
                });
                timeline.addEventListener('mouseup', () => { timeline._dragging = false; });
                timeline.addEventListener('touchend', () => { timeline._dragging = false; });
            },

            next() {
                return this.play(); // Server returns random track
            },

            prev() {
                if (this.trackHistory.length > 0) {
                    const prevTrack = this.trackHistory.pop();
                    this._skipHistoryPush = true;
                    this.play(prevTrack);
                }
            },

            setVolume(value) {
                this.volume = value / 100;
                this.audio.volume = this.volume;
                // Sync all volume sliders
                document.querySelectorAll('.mp-vol').forEach(s => { s.value = value; });
            },

            volumeUp() {
                this.volume = Math.min(1, this.volume + 0.15);
                this.audio.volume = this.volume;
                document.querySelectorAll('.mp-vol').forEach(s => { s.value = this.volume * 100; });
            },

            volumeDown() {
                this.volume = Math.max(0, this.volume - 0.15);
                this.audio.volume = this.volume;
                document.querySelectorAll('.mp-vol').forEach(s => { s.value = this.volume * 100; });
            },

            duck(shouldDuck) {
                // Duck to 40% when DJ talks - apply to currently active audio
                const activeAudioEl = this.activeAudio === 1 ? this.audio1 : this.audio2;
                activeAudioEl.volume = shouldDuck ? this.volume * 0.4 : this.volume;
            },

            // Check AI text for music control triggers
            checkTriggers(text) {
                if (!text) return null;
                const lowerText = text.toLowerCase();
                let action = null;

                // Check for specific track requests first
                for (const [trigger, trackFile] of Object.entries(this.trackTriggers)) {
                    if (lowerText.includes(trigger)) {
                        console.log('Music trigger: specific track', trigger, '->', trackFile);
                        this.play(trackFile);
                        action = 'play_specific';
                        return action;
                    }
                }

                // Check for play triggers
                for (const trigger of this.playTriggers) {
                    if (lowerText.includes(trigger)) {
                        console.log('Music trigger: play');
                        if (!this.isPlaying) this.play();
                        action = 'play';
                        return action;
                    }
                }

                // Check for stop triggers
                for (const trigger of this.stopTriggers) {
                    if (lowerText.includes(trigger)) {
                        console.log('Music trigger: stop');
                        this.stop();
                        action = 'stop';
                        return action;
                    }
                }

                // Check for skip triggers
                for (const trigger of this.skipTriggers) {
                    if (lowerText.includes(trigger)) {
                        console.log('Music trigger: skip');
                        this.next();
                        action = 'skip';
                        return action;
                    }
                }

                // Check for volume up
                for (const trigger of this.volumeUpTriggers) {
                    if (lowerText.includes(trigger)) {
                        console.log('Music trigger: volume up');
                        this.volumeUp();
                        action = 'volume_up';
                        return action;
                    }
                }

                // Check for volume down
                for (const trigger of this.volumeDownTriggers) {
                    if (lowerText.includes(trigger)) {
                        console.log('Music trigger: volume down');
                        this.volumeDown();
                        action = 'volume_down';
                        return action;
                    }
                }

                return action;
            },

            // Get current track info for AI context
            getCurrentTrackInfo() {
                if (!this.currentMetadata) return null;
                return {
                    title: this.currentMetadata.title,
                    artist: this.currentMetadata.artist,
                    description: this.currentMetadata.description,
                    phone: this.currentMetadata.phone_number,
                    djHints: this.currentMetadata.dj_intro_hints
                };
            },

            // Get list of available tracks for AI prompt
            getTrackList() {
                if (!this.metadata) return 'No tracks loaded';
                return Object.entries(this.metadata).map(([file, info]) => {
                    return `- "${info.title}" (say "${Object.entries(this.trackTriggers).find(([k,v]) => v === file)?.[0] || file}")`;
                }).join('\n');
            },

            // Playlist support: 'generated', 'library', 'other', 'all', or an own playlist id
            currentPlaylist: 'generated',

            async switchPlaylist(playlist) {
                console.log('Switching playlist to:', playlist);
                this.currentPlaylist = playlist;
                // Reload metadata for new playlist
                try {
                    const response = await fetch(`${CONFIG.serverUrl}/api/music?action=list&playlist=${encodeURIComponent(playlist)}`);
                    const data = await response.json();
                    this.metadata = data.tracks || [];
                    console.log('Playlist switched, loaded', this.metadata.length, 'tracks');
                } catch (error) {
                    console.warn('Failed to load playlist metadata:', error);
                }
                // If playing, switch to a track from the new playlist
                if (this.isPlaying) {
                    this.play();
                }
            }
        };

        // ===== SUNO AI SONG GENERATION MODULE =====
        const SunoModule = {
            jobs: null,     // SongJobs: every song being made, whoever started it
            statusEl: null,
            // Dedup guard — any prompt fired in the last DEDUP_WINDOW_MS is ignored.
            // The agent's [SUNO_GENERATE:...] tag gets re-parsed on every streaming
            // chunk + final pass + secondary handler; without this guard a single
            // intent fires the paid API 30+ times in one second.
            _recentPrompts: new Map(),
            _DEDUP_WINDOW_MS: 60000,

            init() {
                // Create a status banner element for generation feedback
                const el = document.createElement('div');
                el.id = 'suno-status';
                el.setAttribute('role', 'status');
                el.style.cssText = [
                    // under the agent activity chip (top:34px): a song takes minutes, at the bottom the
                    // banner covered the message box all that time
                    'display:none', 'position:fixed', 'top:72px', 'left:50%', 'pointer-events:none',
                    'transform:translateX(-50%)', 'background:var(--bg-elevated)', 'color:#3b82f6',
                    'border:1px solid #3b82f6', 'border-radius:8px', 'padding:8px 16px',
                    'font-size:13px', 'z-index:9999', 'box-sizing:border-box',
                    // wraps inside a phone screen instead of running off it
                    'width:max-content', 'max-width:calc(100vw - 24px)', 'text-align:center',
                    'overflow-wrap:anywhere',
                    'box-shadow:0 4px 12px rgba(59,130,246,0.3)',
                ].join(';');
                document.body.appendChild(el);
                this.statusEl = el;

                const getJson = async (query) => {
                    const resp = await fetch(`${CONFIG.serverUrl}/api/suno?${query}`);
                    if (!resp.ok) throw new Error(`suno ${resp.status}`);
                    return resp.json();
                };
                this.jobs = new SongJobs({
                    getActive: async () => (await getJson('action=active')).jobs,
                    getStatus: (id) => getJson(`action=status&job_id=${encodeURIComponent(id)}`),
                    show: (text) => (text === null ? this._hideStatus() : this._showStatus(text)),
                    onDone: (job) => this._onComplete(job),
                    onFailed: (job) => this._onFailed(job),
                    onNoAudio: (job) => this._onNoAudio(job),
                    onStale: () => this._refreshLists(),
                    isVisible: () => document.visibilityState === 'visible',
                });
                document.addEventListener('visibilitychange', () => {
                    if (document.visibilityState === 'visible') this.jobs.shown();
                });
                this.jobs.sync();
            },

            _showStatus(msg) {
                if (!this.statusEl) return;
                this.statusEl.textContent = msg;
                this.statusEl.style.display = 'block';
            },

            _hideStatus() {
                if (this.statusEl) this.statusEl.style.display = 'none';
            },

            async generateJingle(brand, style, gender, instrumental, repeat) {
                // Dedup on the brand+style+gender+instrumental+repeat combo
                const now = Date.now();
                const dedupKey = `JINGLE|${brand}|${style}|${gender}|${instrumental}|${repeat || ''}`;
                for (const [k, t] of this._recentPrompts) {
                    if (now - t > this._DEDUP_WINDOW_MS) this._recentPrompts.delete(k);
                }
                if (this._recentPrompts.has(dedupKey)) {
                    console.warn('[Suno] dedup: dropping repeat jingle for', dedupKey);
                    return;
                }
                this._recentPrompts.set(dedupKey, now);

                console.log('[Suno] Generating jingle:', { brand, style, gender, instrumental });
                this._showStatus(`Sending the jingle request for '${brand}'...`);

                try {
                    const resp = await fetch(`${CONFIG.serverUrl}/api/suno`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            action: 'jingle',
                            brand: brand,
                            style: style || '',
                            vocal_gender: gender || 'm',
                            instrumental: !!instrumental,
                            // How many times the brand is sung (1-3). The tag's 5th field;
                            // omitted when absent so the server keeps its own default.
                            ...(repeat ? { repeat } : {}),
                        }),
                    });
                    const data = await resp.json();
                    if (data.action === 'generating' && data.job_id) {
                        this._startPolling(data.job_id, `${brand} Jingle`, 'jingle');
                    } else {
                        const err = data.response || 'unknown error';
                        ActionConsole?.addEntry('error', `Jingle failed to start: ${err}`);
                        this._notice(`Jingle: ${err}`, 12000);
                        this._announceFailure('jingle');
                    }
                } catch (err) {
                    console.error('[Suno] jingle error:', err);
                    ActionConsole?.addEntry('error', `Jingle: connection error: ${err.message || err}`);
                    this._notice('Jingle: connection error', 8000);
                    this._announceFailure('jingle');
                }
            },

            async generate(prompt) {
                // Dedup: drop repeat fires of the same prompt within the window
                const now = Date.now();
                for (const [k, t] of this._recentPrompts) {
                    if (now - t > this._DEDUP_WINDOW_MS) this._recentPrompts.delete(k);
                }
                if (this._recentPrompts.has(prompt)) {
                    console.warn('[Suno] dedup: dropping repeat generate for prompt:', prompt.substring(0, 80));
                    return;
                }
                this._recentPrompts.set(prompt, now);

                console.log('[Suno] Generating:', prompt);
                this._showStatus('Sending the song request...');

                // Parse optional fields from prompt: "prompt | style:hip hop | title:My Song | voice"
                // The bare "voice" flag = sing in this tenant's cloned voice (the server
                // attaches the active profile's voiceId). Rides the normal popup/player flow.
                let actualPrompt = prompt;
                let style = '';
                let title = '';
                let useVoice = false;
                const parts = prompt.split('|').map(s => s.trim());
                if (parts.length > 1) {
                    actualPrompt = parts[0];
                    for (const part of parts.slice(1)) {
                        if (part.toLowerCase().startsWith('style:')) style = part.slice(6).trim();
                        else if (part.toLowerCase().startsWith('title:')) title = part.slice(6).trim();
                        else if (part.toLowerCase() === 'voice' || part.toLowerCase() === 'myvoice') useVoice = true;
                    }
                }

                try {
                    const params = new URLSearchParams({ action: 'generate', prompt: actualPrompt });
                    if (style) params.set('style', style);
                    if (title) params.set('title', title);
                    if (useVoice) params.set('voice', '1');

                    const resp = await fetch(`${CONFIG.serverUrl}/api/suno?${params}`);
                    const data = await resp.json();

                    if (data.action === 'generating' && data.job_id) {
                        this._startPolling(data.job_id, title, 'song');
                    } else {
                        const err = data.response || 'Error starting generation';
                        ActionConsole?.addEntry('error', `Suno failed to start: ${err}`);
                        this._notice(`Suno: ${err}`, 12000);
                        this._announceFailure('song');
                    }
                } catch (err) {
                    console.error('[Suno] generate error:', err);
                    this._notice('Suno: connection error', 8000);
                    this._announceFailure('song');
                }
            },

            // A song this page asked for.
            _startPolling(jobId, title, kind) {
                this.jobs.follow(jobId, { title, kind });
            },

            _notice(msg, ms) {
                this.jobs.notice(msg, ms);
            },

            // Player list, Generated panel and the open song manager.
            _refreshLists() {
                window.musicPlayer?.loadMetadata();
                window.SettingsPanel?._playlistEditor?.refreshIfGenerated?.();
                window.musicPlayer?._songs?.refresh?.();
            },

            _onComplete(job) {
                const title = job.title || 'your track';
                console.log('[Suno] Complete:', title);
                this._notice(`'${title}' is ready in the Generated playlist`, 8000);
                this._refreshLists();
                // Only the page that asked for it speaks; the others just write it down.
                if (job.own) {
                    this._notifyAgent(title);
                } else {
                    TranscriptPanel?.addMessage('system', `Song ready: "${title}"`);
                    ActionConsole?.addEntry('system', `Song ready: "${title}"`);
                }
            },

            // Made at Suno, but no audio file here. Written, not spoken.
            _onNoAudio(job) {
                const name = job.title ? `'${job.title}'` : `The ${job.kind === 'jingle' ? 'jingle' : 'song'}`;
                let line = `${name} was made but could not be downloaded yet. It will show up if the server gets it.`;
                if (job.deleted) line = `${name} was deleted.`;
                else if (job.final) line = `${name} was made but could not be saved.`;
                this._notice(line, 12000);
                TranscriptPanel?.addMessage('system', line);
                ActionConsole?.addEntry(job.deleted ? 'system' : 'error', line);
            },

            _onFailed(job) {
                const what = job.kind === 'jingle' ? 'jingle' : 'song';
                const name = job.title ? ` '${job.title}'` : '';
                ActionConsole?.addEntry('error', `Suno generation failed: ${job.reason || 'unknown error'}`);
                this._notice(`The ${what}${name} did not go through`, 12000);
                if (job.own) this._announceFailure(what);
                else TranscriptPanel?.addMessage('system', `The ${what}${name} did not go through.`);
            },

            // Play an announcement audio blob through the SAME STT-mute / _ttsPlaying
            // discipline the main TTS path uses (FE-4). Without this the raw new Audio()
            // playback is transcribed by the open mic → a paid echo turn ("play it").
            _playMutedAnnouncement(url) {
                const cm = (typeof ModeManager !== 'undefined') ? ModeManager?.clawdbotMode : null;
                const stt = cm?.stt;
                const audio = new Audio(url);
                let _restored = false;
                const _restore = () => {
                    if (_restored) return;
                    _restored = true;
                    try { URL.revokeObjectURL(url); } catch {}
                    if (!cm) return;
                    try {
                        // Match the main path's echo cooldown so buffered STT results
                        // arriving after the announcement aren't re-submitted as speech.
                        cm._ttsEchoCooldownUntil = Date.now() + 2500;
                        setTimeout(() => {
                            cm._ttsPlaying = false;
                            if (cm._voiceActive && stt) {
                                if (stt._micMuted || stt._pttHolding) return;
                                if (stt.resume) stt.resume();
                                else if (!stt.isListening && stt.start) stt.start();
                                cm.callbacks?.onListening?.();
                            }
                        }, 300);
                    } catch (e) { console.warn('[Suno] announce restore failed:', e); }
                };
                try {
                    if (cm) {
                        if (stt) {
                            if (stt.mute) stt.mute();
                            else { if (stt.isListening && stt.stop) stt.stop(); if (stt.resetProcessing) stt.resetProcessing(); }
                        }
                        cm._ttsPlaying = true;
                    }
                } catch (e) { console.warn('[Suno] announce mute failed:', e); }
                audio.onended = _restore;
                audio.onerror = _restore;
                audio.play().catch(() => _restore());
            },

            // One sentence in the assistant's OWN manner, asked from the server. No fixed
            // sentence, no fallback line: null, !ok or a thrown fetch means NOTHING is
            // spoken (the line on the screen stays as it is today).
            async _sayOwn(fact, title) {
                try {
                    const body = { fact };
                    if (title) body.title = String(title).slice(0, 120);
                    const resp = await fetch(`${CONFIG.serverUrl}/api/own-words`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify(body),
                    });
                    const data = await resp.json();
                    if (!resp.ok || !data?.text) return;
                    const sentence = data.text;
                    // Wait out the assistant's own sentence first, so we never talk over it.
                    const cm = (typeof ModeManager !== 'undefined') ? ModeManager?.clawdbotMode : null;
                    const deadline = Date.now() + 45000;
                    while (cm?._ttsPlaying && Date.now() < deadline) {
                        await new Promise(r => setTimeout(r, 400));
                    }
                    const provider = window.voiceAgent?.selectedProvider || 'groq';
                    const voice = window.voiceAgent?.currentVoice || 'autumn';
                    const tts = await fetch(`${CONFIG.serverUrl}/api/tts/generate`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ text: sentence, provider, voice, purpose: 'reply' }),
                    });
                    if (!tts.ok) return;
                    const blob = await tts.blob();
                    this._playMutedAnnouncement(URL.createObjectURL(blob));
                } catch (e) {
                    console.warn('[Suno] own-words announce failed:', e);
                }
            },

            async _speakCompletion(title) {
                return this._sayOwn('track_ready', title);
            },

            // A generation that does not go through must be SAID, not only shown in a banner
            // the user may never look at (2026-09-28: a client was told "45 seconds" for his
            // son's song; Suno refused it for credits and nothing told him or the agent). The
            // server queues the failure for the agent's next turn (routes/suno.py
            // SUNO-REJECT-SURFACED); this says it now — after the agent's own sentence finishes,
            // so it never talks over it. Deliberately plain: no cause, no promise.
            async _announceFailure(kind) {
                const what = kind === 'jingle' ? 'jingle' : 'song';
                const line = `Heads up, that ${what} didn't go through.`;
                TranscriptPanel?.addMessage('system', line);
                await this._sayOwn('song_refused');
            },

            async _notifyAgent(title) {
                // One sentence in the assistant's own manner — no canned announcement.
                const line = `Your song "${title}" is ready. Just say play it to hear it.`;
                TranscriptPanel?.addMessage('system', line);
                ActionConsole?.addEntry('system', `Song ready: "${title}"`);
                await this._sayOwn('song_ready', title);
            },
        };

        // ===== VISUALIZER MODULE =====
        const VisualizerModule = {
            // Audio analysis
            audioContext: null,
            analyser: null,
            sourceNode1: null,
            sourceNode2: null,
            frequencyData: null,
            timeDomainData: null,
            animationId: null,

            // State — defaults, overridden from server profile in init()
            enabled: true,
            autoplayEnabled: false,
            currentPlaylist: 'generated',

            // Beat detection - EXACT from ai-eyes
            bassHistory: [],
            prevBassLevel: 0,
            lastBeatTime: 0,
            beatCooldown: 50,
            audioSensitivity: 1.5,

            // Frequency band ranges - EXACT from ai-eyes (for 2048 FFT at 44100Hz)
            BANDS: {
                subBass: { start: 0, end: 4 },      // 0-86Hz
                bass: { start: 4, end: 12 },        // 86-258Hz
                lowMid: { start: 12, end: 24 },     // 258-516Hz
                mid: { start: 24, end: 92 },        // 516-1978Hz
                highMid: { start: 92, end: 186 },   // 1978-4000Hz
                treble: { start: 186, end: 1024 }   // 4000Hz+
            },

            // Party effects
            discoDots: [],
            partyParticles: [],

            // Constants
            NUM_BARS: 25,
            RIPPLE_POOL_SIZE: 6,

            // --- Perf caches (populated in init) — the animate loop never queries the DOM ---
            _dom: null,
            _vizBars: null,        // [{el, mult}]
            _sideBars: null,       // [{el, mult}]
            _vizContainers: null,
            _containersActive: false,
            _oscW: 0,
            _oscH: 0,
            _ripplePool: null,
            _rippleIndex: 0,
            _glowBeatUntil: 0,
            // Adaptive quality — lite tier: 1x canvas, half dots/particles, 30Hz DOM fx.
            // Starts lite on small/touch screens; the frame governor can drop others into it.
            _lite: false,
            _frame: 0,
            _lastFrameTs: 0,
            _slowFrames: 0,
            _tickCount: 0,

            async init() {
                console.log('VisualizerModule initializing...');
                // Load from server profile (set by ProviderManager.init), localStorage fallback
                this.enabled = window._serverProfile?.ui?.visualizer_enabled ?? (localStorage.getItem('visualizerEnabled') !== 'false');
                this.autoplayEnabled = window._serverProfile?.ui?.music_autoplay ?? (localStorage.getItem('musicAutoplay') === 'true');

                this._dom = {
                    partyContainer: document.getElementById('party-effects-container'),
                    centerGlow: document.getElementById('center-glow'),
                    beatFlash: document.getElementById('beat-flash'),
                    faceBox: document.getElementById('face-box'),
                    rippleContainer: document.getElementById('ripple-container'),
                    oscContainer: document.getElementById('oscilloscope-container'),
                    oscCanvas: document.getElementById('oscilloscope-canvas'),
                    oscCtx: null,
                };
                this._vizContainers = document.querySelectorAll('.visualizer-container, .side-visualizer');

                this._lite = window.matchMedia('(max-width: 768px), (pointer: coarse)').matches;

                if (this._dom.oscCanvas) {
                    this._dom.oscCtx = this._dom.oscCanvas.getContext('2d');
                    this._updateCanvasSize();
                    window.addEventListener('resize', () => this._updateCanvasSize());
                }

                this.createVisualizerBars();
                this.initPartyEffects();
                this._initRipplePool();
                if (this._lite) this._applyLiteTier();
                this.updateToggleUI();

                // Add ended listener for autoplay
                const audio1 = document.getElementById('music-player');
                const audio2 = document.getElementById('music-player-2');
                audio1.addEventListener('ended', () => this.onTrackEnded());
                audio2.addEventListener('ended', () => this.onTrackEnded());

                console.log('VisualizerModule ready, enabled:', this.enabled);
            },

            onTrackEnded() {
                if (this.autoplayEnabled && window.musicPlayer) {
                    console.log('Autoplaying next track...');
                    window.musicPlayer.play();
                }
            },

            _updateCanvasSize() {
                const canvas = this._dom && this._dom.oscCanvas;
                if (!canvas) return;
                const scale = this._lite ? 1 : 2;
                this._oscW = canvas.offsetWidth * scale;
                this._oscH = canvas.offsetHeight * scale;
                canvas.width = this._oscW;
                canvas.height = this._oscH;
            },

            _initRipplePool() {
                const container = this._dom.rippleContainer;
                if (!container) return;
                this._ripplePool = [];
                for (let i = 0; i < this.RIPPLE_POOL_SIZE; i++) {
                    const ripple = document.createElement('div');
                    ripple.className = 'sound-ripple';
                    ripple.style.left = '50%';
                    ripple.style.top = '50%';
                    ripple.style.transform = 'translate(-50%, -50%)';
                    ripple.style.animation = 'none';
                    container.appendChild(ripple);
                    this._ripplePool.push(ripple);
                }
                this._rippleIndex = 0;
            },

            // Drop to the lite tier: 1x oscilloscope canvas, hide every other
            // dot/particle. One-way — never upgrades back mid-session.
            _applyLiteTier() {
                this._lite = true;
                this._updateCanvasSize();
                this.discoDots.forEach((d, i) => { if (i % 2) d.el.style.display = 'none'; });
                this.discoDots = this.discoDots.filter((_, i) => i % 2 === 0);
                this.partyParticles.forEach((p, i) => { if (i % 2) p.el.style.display = 'none'; });
                this.partyParticles = this.partyParticles.filter((_, i) => i % 2 === 0);
            },

            updateToggleUI() {
                const autoplayToggle = document.getElementById('autoplay-toggle');
                const visualizerToggle = document.getElementById('visualizer-toggle');
                const autoplayCheckbox = document.getElementById('autoplay-checkbox');
                const visualizerCheckbox = document.getElementById('visualizer-checkbox');

                if (autoplayCheckbox) autoplayCheckbox.checked = this.autoplayEnabled;
                if (visualizerCheckbox) visualizerCheckbox.checked = this.enabled;
                if (autoplayToggle) autoplayToggle.classList.toggle('enabled', this.autoplayEnabled);
                if (visualizerToggle) visualizerToggle.classList.toggle('enabled', this.enabled);
            },

            async setupAnalyser() {
                if (!this.enabled) return;

                try {
                    if (!this.audioContext) {
                        this.audioContext = new (window.AudioContext || window.webkitAudioContext)();
                    }
                    if (this.audioContext.state === 'suspended') {
                        await this.audioContext.resume();
                    }

                    if (!this.analyser) {
                        this.analyser = this.audioContext.createAnalyser();
                        this.analyser.fftSize = 2048;
                        this.analyser.smoothingTimeConstant = 0.8;
                        this.frequencyData = new Uint8Array(this.analyser.frequencyBinCount);
                        this.timeDomainData = new Uint8Array(this.analyser.fftSize);
                    }

                    const audio1 = document.getElementById('music-player');
                    const audio2 = document.getElementById('music-player-2');

                    if (!this.sourceNode1 && audio1) {
                        this.sourceNode1 = this.audioContext.createMediaElementSource(audio1);
                        this.sourceNode1.connect(this.analyser);
                    }
                    if (!this.sourceNode2 && audio2) {
                        this.sourceNode2 = this.audioContext.createMediaElementSource(audio2);
                        this.sourceNode2.connect(this.analyser);
                    }

                    this.analyser.connect(this.audioContext.destination);
                    console.log('Music analyser connected');
                } catch (e) {
                    console.error('Visualizer analyser error:', e.message);
                }
            },

            // Create visualizer bars - EXACT from ai-eyes
            createVisualizerBars() {
                const topViz = document.getElementById('top-viz');
                const bottomViz = document.getElementById('bottom-viz');
                const leftViz = document.getElementById('left-viz');
                const rightViz = document.getElementById('right-viz');

                if (!topViz || !bottomViz || !leftViz || !rightViz) return;

                topViz.innerHTML = '';
                bottomViz.innerHTML = '';
                leftViz.innerHTML = '';
                rightViz.innerHTML = '';

                this._vizBars = [];
                this._sideBars = [];

                for (let i = 0; i < this.NUM_BARS; i++) {
                    // Calculate center curve multiplier (1.0 at center, lower at edges)
                    const distFromCenter = Math.abs(i - (this.NUM_BARS - 1) / 2) / ((this.NUM_BARS - 1) / 2);
                    const centerMultiplier = 1 - (distFromCenter * 0.6); // 1.0 center, 0.4 at edges
                    // Frequency bins match the old querySelectorAll document order:
                    // first container's bars = i, second container's = NUM_BARS + i
                    const band1 = Math.floor(i / this.NUM_BARS * 256);
                    const band2 = Math.floor((this.NUM_BARS + i) / this.NUM_BARS * 256);

                    const topBar = document.createElement('div');
                    topBar.className = 'visualizer-bar';
                    topBar.style.height = '10px';
                    topViz.appendChild(topBar);
                    this._vizBars.push({ el: topBar, mult: centerMultiplier, band: band1 });

                    const bottomBar = document.createElement('div');
                    bottomBar.className = 'visualizer-bar';
                    bottomBar.style.height = '10px';
                    bottomViz.appendChild(bottomBar);
                    this._vizBars.push({ el: bottomBar, mult: centerMultiplier, band: band2 });

                    const leftBar = document.createElement('div');
                    leftBar.className = 'side-bar';
                    leftBar.style.width = '20px';
                    leftViz.appendChild(leftBar);
                    this._sideBars.push({ el: leftBar, mult: centerMultiplier, band: band1 });

                    const rightBar = document.createElement('div');
                    rightBar.className = 'side-bar';
                    rightBar.style.width = '20px';
                    rightViz.appendChild(rightBar);
                    this._sideBars.push({ el: rightBar, mult: centerMultiplier, band: band2 });
                }
            },

            // Init party effects - EXACT from ai-eyes
            initPartyEffects() {
                // Create particles with left/top positioning
                const particleContainer = document.getElementById('party-particle-container');
                if (particleContainer) {
                    particleContainer.innerHTML = '';
                    this.partyParticles = [];
                    this._dom.particleContainer = particleContainer;
                    for (let i = 0; i < 30; i++) {
                        const particle = document.createElement('div');
                        particle.className = 'party-particle';
                        // Positioned purely via transform (compositor-only) — left/top stay 0.
                        // Element opacity 1; the audio-reactive fade lives on the container.
                        particle.style.left = '0';
                        particle.style.top = '0';
                        particle.style.opacity = '1';
                        particleContainer.appendChild(particle);
                        this.partyParticles.push({
                            el: particle,
                            angle: (i / 30) * Math.PI * 2,
                            baseRadius: 100 + i * 10
                        });
                    }
                }

                // Create disco dots with baseX/baseY positioning
                const discoContainer = document.getElementById('disco-container');
                if (discoContainer) {
                    discoContainer.innerHTML = '';
                    this.discoDots = [];
                    this._dom.discoContainer = discoContainer;
                    for (let i = 0; i < 40; i++) {
                        const dot = document.createElement('div');
                        dot.className = 'disco-dot';
                        const baseX = Math.random() * 100;
                        const baseY = Math.random() * 100;
                        // Positioned purely via transform; per-dot hue baked once, the
                        // shared color cycle runs as hue-rotate on the container
                        dot.style.left = '0';
                        dot.style.top = '0';
                        dot.style.opacity = '1';
                        const baseHue = Math.round(Math.random() * 360);
                        dot.style.background = `hsl(${baseHue}, 100%, 70%)`;
                        dot.style.boxShadow = `0 0 16px hsl(${baseHue}, 100%, 50%)`;
                        discoContainer.appendChild(dot);
                        this.discoDots.push({
                            el: dot,
                            baseX: baseX,
                            baseY: baseY,
                            angle: Math.random() * Math.PI * 2,
                            speed: 0.5 + Math.random() * 1.5,
                            orbitRadius: 5 + Math.random() * 15
                        });
                    }
                }
            },

            // Get frequency band level - EXACT from ai-eyes
            getBandLevel(band) {
                if (!this.frequencyData) return 0;
                let sum = 0;
                const count = band.end - band.start;
                for (let i = band.start; i < band.end; i++) {
                    sum += this.frequencyData[i];
                }
                return (sum / count / 255) * this.audioSensitivity;
            },

            // Beat detection - EXACT from ai-eyes
            detectBeat(bassLevel) {
                const now = Date.now();
                this.bassHistory.push(bassLevel);
                if (this.bassHistory.length > 8) this.bassHistory.shift();

                const bassAvg = this.bassHistory.reduce((a, b) => a + b, 0) / this.bassHistory.length;
                const peakRatio = bassAvg > 0.05 ? (bassLevel / bassAvg) : 1;
                const isAboveAvg = peakRatio > 1.15;
                const isStrongEnough = bassLevel > 0.12;
                const cooldownPassed = (now - this.lastBeatTime) > this.beatCooldown;
                const spike = bassLevel - this.prevBassLevel;
                const isSharpSpike = spike > 0.05 && bassLevel > 0.1;

                this.prevBassLevel = bassLevel;

                const isBeat = cooldownPassed && ((isAboveAvg && isStrongEnough) || isSharpSpike);
                if (isBeat) this.lastBeatTime = now;
                return isBeat;
            },

            startAnimation() {
                if (this.animationId) return;
                this._containersActive = false;
                this._lastFrameTs = 0;
                this._slowFrames = 0;
                this._tickCount = 0;
                this.animate();
            },

            stopAnimation() {
                if (this.animationId) {
                    cancelAnimationFrame(this.animationId);
                    this.animationId = null;
                }
                this._containersActive = false;
                if (window.__musicTelemetry) {
                    window.__musicTelemetry.active = false;
                    window.__musicTelemetry.isBeat = false;
                    window.__musicTelemetry.energy = 0;
                }
                const dom = this._dom;
                if (dom && dom.partyContainer) dom.partyContainer.classList.remove('active');
                if (dom && dom.oscContainer) dom.oscContainer.classList.remove('active');
                (this._vizContainers || document.querySelectorAll('.visualizer-container, .side-visualizer')).forEach(el => {
                    el.classList.remove('active');
                });
            },

            animate() {
                if (!this.enabled) {
                    this.stopAnimation();
                    return;
                }

                const musicPlayer = window.musicPlayer;
                if (!musicPlayer || !musicPlayer.isPlaying) {
                    this.stopAnimation();
                    return;
                }

                // Show effects containers (class toggles once, not every frame)
                if (!this._containersActive) {
                    if (this._dom.partyContainer) this._dom.partyContainer.classList.add('active');
                    if (this._dom.oscContainer) this._dom.oscContainer.classList.add('active');
                    this._vizContainers.forEach(el => el.classList.add('active'));
                    this._updateCanvasSize(); // re-measure once per start in case layout changed while stopped
                    this._containersActive = true;
                }

                // Frame governor: if >half the last 120 frames ran slow, drop to lite tier
                const nowTs = performance.now();
                if (this._lastFrameTs) {
                    if (nowTs - this._lastFrameTs > 26) this._slowFrames++;
                    if (++this._tickCount >= 120) {
                        if (!this._lite && this._slowFrames > 60) {
                            console.log('Visualizer: sustained slow frames — dropping to lite tier');
                            this._applyLiteTier();
                        }
                        this._tickCount = 0;
                        this._slowFrames = 0;
                    }
                }
                this._lastFrameTs = nowTs;
                this._frame++;
                // Lite tier updates the DOM-heavy effects at 30Hz (CSS transitions smooth it)
                const skipHeavy = this._lite && (this._frame & 1);

                // Setup analyser if needed
                if (!this.sourceNode1 && this.enabled) {
                    this.setupAnalyser();
                }

                // Get frequency data
                if (this.analyser && this.frequencyData) {
                    this.analyser.getByteFrequencyData(this.frequencyData);
                    if (this.timeDomainData) {
                        this.analyser.getByteTimeDomainData(this.timeDomainData);
                    }
                }

                // Extract frequency bands - EXACT from ai-eyes
                const bass = this.getBandLevel(this.BANDS.bass);
                const subBass = this.getBandLevel(this.BANDS.subBass);
                const lowMid = this.getBandLevel(this.BANDS.lowMid);
                const mid = this.getBandLevel(this.BANDS.mid);
                const highMid = this.getBandLevel(this.BANDS.highMid);
                const treble = this.getBandLevel(this.BANDS.treble);
                const fullBass = (bass + subBass) / 2;
                const energy = (bass * 2 + lowMid + mid + highMid + treble) / 6;

                const time = Date.now() / 1000;
                const isBeat = this.detectBeat(fullBass);

                // Track rolling beat-interval BPM & publish lightweight music telemetry for reactive faces (3D JamBot)
                const curTrack = musicPlayer.currentTrack || '';
                if (curTrack !== this._bpmTrack) {
                    this._bpmTrack = curTrack;
                    this._beatTimes = [];
                    this._beatCount = 0;
                    this._estimatedBpm = 104;
                }
                if (isBeat) {
                    this._beatCount = (this._beatCount || 0) + 1;
                    this._lastBeatTs = nowTs;
                    const bt = this._beatTimes || (this._beatTimes = []);
                    if (!bt.length || (nowTs - bt[bt.length - 1]) >= 280) {
                        bt.push(nowTs);
                        if (bt.length > 10) bt.shift();
                        if (bt.length >= 4) {
                            const diffs = [];
                            for (let i = 1; i < bt.length; i++) {
                                const d = bt[i] - bt[i - 1];
                                if (d >= 300 && d <= 1200) diffs.push(d);
                            }
                            if (diffs.length >= 2) {
                                diffs.sort((a, b) => a - b);
                                const med = diffs[diffs.length >> 1];
                                const rawBpm = 60000 / med;
                                this._estimatedBpm = Math.max(65, Math.min(175, rawBpm));
                            }
                        }
                    }
                }
                const mt = window.__musicTelemetry || (window.__musicTelemetry = {});
                mt.active = true;
                mt.bass = bass;
                mt.subBass = subBass;
                mt.lowMid = lowMid;
                mt.mid = mid;
                mt.highMid = highMid;
                mt.treble = treble;
                mt.fullBass = fullBass;
                mt.energy = energy;
                mt.isBeat = isBeat;
                mt.beatCount = this._beatCount || 0;
                mt.lastBeatTs = this._lastBeatTs || 0;
                mt.bpm = this._estimatedBpm || 104;
                mt.currentTime = musicPlayer.audio ? (musicPlayer.audio.currentTime || 0) : 0;
                mt.duration = (musicPlayer.audio && isFinite(musicPlayer.audio.duration))
                    ? musicPlayer.audio.duration
                    : ((musicPlayer.currentMetadata && musicPlayer.currentMetadata.duration_seconds) || 0);
                mt.track = curTrack;
                mt.meta = musicPlayer.currentMetadata || null;
                mt.ts = nowTs;

                // Use the real values
                const useBass = fullBass;
                const useMid = mid;
                const useEnergy = energy;
                const useHighMid = highMid;

                // Update center glow - EXACT from ai-eyes
                this.updateCenterGlow(useBass, useEnergy, useMid, isBeat);

                // Trigger effects on beat
                if (isBeat) {
                    this.triggerBeatFlash(useBass);
                    this.triggerShake(useBass);
                    this.triggerSoundRipple(useBass);
                }

                // Update oscilloscope (every frame — it's the smooth background wave)
                this.updateOscilloscope();

                // DOM-heavy effects: 30Hz on the lite tier (beats carry over skipped frames)
                if (skipHeavy) {
                    if (isBeat) this._pendingBeat = true;
                } else {
                    this.updateParticles(useBass, useEnergy, time);
                    this.updateDiscoDots(useEnergy, useHighMid, useBass, useMid, time, isBeat || this._pendingBeat);
                    this.updateVisualizerBars();
                    this._pendingBeat = false;
                }

                this.animationId = requestAnimationFrame(() => this.animate());
            },

            // Update center glow — compositor-only: the gradient + softness are baked
            // into the CSS (fixed 600px element); per-frame we only touch transform,
            // opacity, and filter (hue-rotate/brightness), never layout or paint.
            updateCenterGlow(useBass, useEnergy, useMid, isBeat) {
                const glow = this._dom.centerGlow;
                if (!glow) return;

                // Size pulses with bass (600px base, up to 1400px on heavy bass)
                const scale = 1 + (useBass * 800) / 600;

                // Color shift relative to the baked hue-180 gradient
                const hueDelta = useEnergy * 60 + useMid * 40;

                // Opacity based on energy
                const opacity = 0.3 + useEnergy * 0.7;

                // Extra punch on beat (~100ms brightness pop, no setTimeout churn)
                if (isBeat) this._glowBeatUntil = Date.now() + 100;
                const punch = Date.now() < this._glowBeatUntil ? ' brightness(1.3)' : '';

                glow.style.transform = `translate(-50%, -50%) scale(${scale.toFixed(3)})`;
                glow.style.opacity = opacity;
                glow.style.filter = `hue-rotate(${hueDelta.toFixed(1)}deg)${punch}`;
            },

            triggerBeatFlash(useBass) {
                const flash = this._dom.beatFlash;
                if (!flash) return;
                flash.style.opacity = Math.min(useBass * 0.6, 0.4);
                setTimeout(() => flash.style.opacity = 0, 80);
            },

            triggerShake(useBass) {
                const faceBox = this._dom.faceBox;
                if (!faceBox) return;
                faceBox.classList.add('shake');
                faceBox.style.setProperty('--shake-amount', (useBass * 8) + 'px');
                setTimeout(() => faceBox.classList.remove('shake'), 100);
            },

            triggerSoundRipple(useBass) {
                if (useBass < 0.15) return;
                if (!this._ripplePool || !this._ripplePool.length) return;

                // Reuse a pooled element — restart its CSS animation instead of
                // creating/destroying DOM nodes on every beat
                const ripple = this._ripplePool[this._rippleIndex];
                this._rippleIndex = (this._rippleIndex + 1) % this._ripplePool.length;
                ripple.style.animation = 'none';
                ripple.offsetHeight; // reflow on one tiny element restarts the animation
                ripple.style.animation = '';
            },

            // Oscilloscope - FULL SCREEN background effect.
            // Canvas is sized once (init/resize/tier change), never per frame.
            // The old CSS double drop-shadow (a fullscreen GPU blur per frame) is
            // replaced by layered strokes of one shared Path2D — same halo look.
            updateOscilloscope() {
                const ctx = this._dom.oscCtx;
                if (!ctx) return;

                const w = this._oscW;
                const h = this._oscH;
                if (!w || !h) return;

                ctx.clearRect(0, 0, w, h);

                // timeDomainData already read in animate() — no duplicate read
                if (!this.analyser || !this.timeDomainData) return;

                // Sample fewer points for smoother wave (every 16th point)
                const sampleStep = 16;
                const numSamples = Math.floor(this.timeDomainData.length / sampleStep);
                const sliceWidth = w / numSamples;
                const halfH = h / 2;
                const ampScale = h * 0.35;

                // Build the waveform path once, stroke it in layers
                const path = new Path2D();
                let x = 0;
                for (let i = 0; i < numSamples; i++) {
                    const v = this.timeDomainData[i * sampleStep] / 128.0;
                    const y = halfH + (v - 1) * ampScale;
                    if (i === 0) path.moveTo(x, y);
                    else path.lineTo(x, y);
                    x += sliceWidth;
                }

                ctx.lineCap = 'round';
                ctx.lineJoin = 'round';

                // Widths are authored for the 2x canvas; halve on the 1x lite tier
                // so on-screen thickness stays identical
                const k = this._lite ? 0.5 : 1;

                // Outer halo (replaces drop-shadow(0 0 60px --blue))
                ctx.strokeStyle = 'rgba(0, 136, 255, 0.10)';
                ctx.lineWidth = 60 * k;
                ctx.stroke(path);

                // Inner halo (replaces drop-shadow(0 0 30px --cyan))
                ctx.strokeStyle = 'rgba(0, 255, 255, 0.12)';
                ctx.lineWidth = 32 * k;
                ctx.stroke(path);

                // Glow layer (thicker, more transparent)
                ctx.strokeStyle = 'rgba(0, 255, 255, 0.25)'; // --cyan with alpha
                ctx.lineWidth = 20 * k;
                ctx.stroke(path);

                // Main bright line on top
                ctx.strokeStyle = '#00ffff'; // matches --cyan token
                ctx.lineWidth = 6 * k;
                ctx.stroke(path);
            },

            // Update particles — one transform write per particle (compositor-only,
            // vw/vh units replace the old left/top % layout writes); shared opacity
            // rides on the container as a single write.
            updateParticles(useBass, useEnergy, time) {
                const size = 4 + useEnergy * 8;
                const scale = (size / 6).toFixed(3); // base CSS size is 6px
                const opacity = 0.3 + useEnergy * 0.7;

                if (this._dom.particleContainer) {
                    this._dom.particleContainer.style.opacity = opacity;
                }

                this.partyParticles.forEach((p, i) => {
                    const radius = p.baseRadius + useBass * 200;
                    const orbitSpeed = 0.3 + (i % 5) * 0.1;
                    const x = 50 + Math.cos(time * orbitSpeed + p.angle) * (radius / 10);
                    const y = 50 + Math.sin(time * orbitSpeed * 0.7 + p.angle) * (radius / 15);
                    p.el.style.transform = `translate(${x.toFixed(2)}vw, ${y.toFixed(2)}vh) scale(${scale})`;
                });
            },

            // Update disco dots — one transform write per dot. The shared color cycle
            // is a single hue-rotate on the container (per-dot base hue baked at init);
            // the bass glow pulse rides the scale, which scales the baked box-shadow.
            updateDiscoDots(useEnergy, useHighMid, useBass, useMid, time, isBeat) {
                const centerX = 50, centerY = 50;
                const hueShift = (time * 30 + useMid * 60) % 360;

                if (this._dom.discoContainer) {
                    this._dom.discoContainer.style.opacity = 0.3 + useEnergy * 0.7;
                    this._dom.discoContainer.style.filter = `hue-rotate(${hueShift.toFixed(1)}deg)`;
                }

                this.discoDots.forEach((dot) => {
                    const dynamicRadius = dot.orbitRadius * (0.5 + useEnergy * 2);
                    const orbitX = Math.cos(time * dot.speed + dot.angle) * dynamicRadius;
                    const orbitY = Math.sin(time * dot.speed * 0.8 + dot.angle) * dynamicRadius;

                    const pullStrength = 1 - useEnergy;
                    const targetX = dot.baseX + orbitX;
                    const targetY = dot.baseY + orbitY;
                    const x = targetX + (centerX - targetX) * pullStrength * 0.7;
                    const y = targetY + (centerY - targetY) * pullStrength * 0.7;

                    let size = 0.4 + useHighMid * 0.6 + useBass * 0.4;
                    if (isBeat) size += 0.5;

                    dot.el.style.transform = `translate(${x.toFixed(2)}vw, ${y.toFixed(2)}vh) scale(${size.toFixed(3)})`;
                });
            },

            // Update visualizer bars — cached element arrays with precomputed
            // multipliers and frequency bins; no per-frame DOM queries or parseFloat
            updateVisualizerBars() {
                if (!this.frequencyData) return;

                const freqData = this.frequencyData;
                const sensitivity = this.audioSensitivity;

                // Top and bottom bars - height based on frequency data
                const vizBars = this._vizBars;
                if (vizBars) {
                    for (let i = 0; i < vizBars.length; i++) {
                        const bar = vizBars[i];
                        const level = freqData[bar.band] / 255 * sensitivity;
                        bar.el.style.height = ((8 + level * 50) * bar.mult) + 'px';
                    }
                }

                // Side bars - width based on frequency data
                const sideBars = this._sideBars;
                if (sideBars) {
                    for (let i = 0; i < sideBars.length; i++) {
                        const bar = sideBars[i];
                        const level = freqData[bar.band] / 255 * sensitivity;
                        bar.el.style.width = ((15 + level * 70) * bar.mult) + 'px';
                    }
                }
            },

            setEnabled(enabled) {
                this.enabled = enabled;
                localStorage.setItem('visualizerEnabled', enabled);
                // Persist to server profile
                const pid = window._activeProfileData?.id || window.providerManager?._activeProfileId || 'default';
                fetch('/api/profiles/' + pid, {
                    method: 'PUT', headers: {'Content-Type':'application/json'},
                    body: JSON.stringify({ ui: { visualizer_enabled: enabled } })
                }).catch(() => {});
                this.updateToggleUI();
                if (!enabled) this.stopAnimation();
            },

            setAutoplay(enabled) {
                this.autoplayEnabled = enabled;
                localStorage.setItem('musicAutoplay', enabled);
                // Persist to server profile
                const pid = window._activeProfileData?.id || window.providerManager?._activeProfileId || 'default';
                fetch('/api/profiles/' + pid, {
                    method: 'PUT', headers: {'Content-Type':'application/json'},
                    body: JSON.stringify({ ui: { music_autoplay: enabled } })
                }).catch(() => {});
                this.updateToggleUI();
            }
        };

        // Global toggle functions for HTML onclick handlers
        window.toggleAutoplay = (enabled) => VisualizerModule.setAutoplay(enabled);
        window.toggleVisualizer = (enabled) => VisualizerModule.setEnabled(enabled);
        window.switchPlaylist = (playlist) => {
            VisualizerModule.currentPlaylist = playlist;
            if (window.musicPlayer && window.musicPlayer.switchPlaylist) {
                window.musicPlayer.switchPlaylist(playlist);
            }
        };

        // ===== UI MODULE =====
        const UIModule = {
            errorMessage: document.getElementById('error-message'),
            faceNotification: document.getElementById('face-notification'),
            callButton: document.getElementById('call-button'),
            callIcon: document.getElementById('call-icon'),

            showError(message) {
                this.errorMessage.textContent = message;
                this.errorMessage.classList.add('visible');
                setTimeout(() => {
                    this.errorMessage.classList.remove('visible');
                }, 5000);
            },

            showFaceNotification(text) {
                this.faceNotification.textContent = text;
                this.faceNotification.classList.add('visible');
                setTimeout(() => {
                    this.faceNotification.classList.remove('visible');
                }, 3000);
            },

            setCallButtonState(state) {
                this.callButton.classList.remove('active', 'connecting');
                if (state === 'connected') {
                    this.callButton.classList.add('active');
                    this.callIcon.textContent = '📵';
                } else if (state === 'connecting') {
                    this.callButton.classList.add('connecting');
                    this.callIcon.textContent = '⏳';
                } else {
                    this.callIcon.textContent = '📞';
                }
            }
        };

        // ===== AGENT ACTIVITY CHIP =====
        // Cycling activity ticker — queues tool events and cycles through them
        // so the user can read what the agent is actually doing.
        window.AgentActivityChip = {
            _el: null,
            _iconEl: null,
            _textEl: null,
            _hideTimer: null,
            _queue: [],          // [[tag, text], ...] pending items to cycle through
            _cycleTimer: null,
            _cycling: false,
            _endPending: false,  // hide after queue drains
            _CYCLE_MS: 1800,     // ms each item is shown before cycling to next

            init() {
                this._el = document.getElementById('agent-activity-chip');
                this._iconEl = document.getElementById('chip-icon');
                this._textEl = document.getElementById('chip-text');
            },

            // Immediate override — used for speaking state, clears queue
            show(tag, text) {
                if (!this._el) return;
                clearTimeout(this._hideTimer); this._hideTimer = null;
                clearTimeout(this._cycleTimer); this._cycleTimer = null;
                this._queue = [];
                this._cycling = false;
                this._endPending = false;
                this._setContent(tag, text);
            },

            hide(delay = 0) {
                if (!this._el) return;
                if (this._hideTimer) clearTimeout(this._hideTimer);
                this._hideTimer = setTimeout(() => {
                    this._el?.classList.remove('visible');
                    setTimeout(() => {
                        if (this._el && !this._el.classList.contains('visible')) {
                            this._el.style.display = 'none';
                        }
                    }, 250);
                    this._hideTimer = null;
                }, delay);
            },

            _setContent(tag, text) {
                if (!this._el) return;
                this._el.style.display = 'flex';
                if (this._el.classList.contains('visible')) {
                    this._el.classList.remove('updating');
                    void this._el.offsetWidth;
                    this._el.classList.add('updating');
                    setTimeout(() => this._el?.classList.remove('updating'), 220);
                }
                this._iconEl.textContent = tag;
                this._textEl.textContent = text;
                requestAnimationFrame(() => this._el?.classList.add('visible'));
            },

            // Add item to cycle queue, start cycling if idle
            _push(tag, text) {
                if (!this._el) return;
                clearTimeout(this._hideTimer); this._hideTimer = null;
                this._endPending = false;
                this._queue.push([tag, text]);
                if (!this._cycling) {
                    this._cycling = true;
                    this._next();
                }
            },

            _next() {
                clearTimeout(this._cycleTimer);
                if (this._queue.length === 0) {
                    this._cycling = false;
                    if (this._endPending) {
                        this._endPending = false;
                        this.hide(1200);
                    }
                    return;
                }
                const [tag, text] = this._queue.shift();
                this._setContent(tag, text);
                this._cycleTimer = setTimeout(() => this._next(), this._CYCLE_MS);
            },

            // Signal agent work done — let queue drain then hide
            _signalEnd() {
                if (this._cycling) {
                    this._endPending = true; // hide after queue drains
                } else {
                    this.hide(1200);
                }
            },

            // Map OpenClaw stream action → cycling queue entry
            handleAction(action) {
                const { type, phase, name } = action || {};
                const inp = action?.args || action?.input || {};
                const sp = p => { if (!p) return '?'; const s = String(p).split('/'); return s[s.length - 1] || String(p); };
                const su = u => { try { return new URL(u).hostname; } catch { return String(u).substring(0, 28); } };
                const c  = s => s ? String(s).substring(0, 38) : '';

                if (type === 'lifecycle') {
                    if (phase === 'start') this._push('···', 'thinking');
                    else if (phase === 'end' || phase === 'error') this._signalEnd();
                    return;
                }

                if (type === 'subagent') {
                    if (phase === 'spawning') this._push('AGT', 'spawning sub-agent');
                    else if (phase === 'start') this._push('AGT', 'sub-agent active');
                    // subagent end — don't hide; main lifecycle still controls
                    return;
                }

                if (type === 'tool' && phase === 'start') {
                    const n = (name || '').toLowerCase().replace(/[_-]/g, '');
                    const toolMap = {
                        read:            ['RD',   () => sp(inp.file_path || inp.path)],
                        write:           ['WR',   () => sp(inp.file_path || inp.path)],
                        edit:            ['ED',   () => sp(inp.file_path || inp.path)],
                        glob:            ['GLOB', () => c(inp.pattern)],
                        grep:            ['SRC',  () => c(inp.pattern)],
                        bash:            ['RUN',  () => c(inp.command)],
                        exec:            ['RUN',  () => c(inp.command)],
                        webfetch:        ['GET',  () => su(inp.url)],
                        websearch:       ['WEB',  () => c(inp.query)],
                        agent:           ['AGT',  () => 'spawning agent'],
                        task:            ['TSK',  () => c(inp.description)],
                        todowrite:       ['TODO', () => 'updating list'],
                        notebookedit:    ['NB',   () => sp(inp.notebook_path)],
                        askuserquestion: ['ASK',  () => 'waiting for input'],
                    };
                    const lookup = Object.keys(toolMap).find(k => n.includes(k));
                    const [tag, getText] = toolMap[lookup] || ['TOOL', () => name || '?'];
                    const detail = getText();
                    this._push(tag, detail || name || '?');
                }
            },

            // Map response tags → immediate chip update (not queued)
            handleTag(tag, detail) {
                const d = detail ? String(detail) : '';
                const su = u => { try { return new URL(u).hostname; } catch { return String(u).substring(0, 28); } };
                const tagMap = {
                    suno:          ['SND',  d ? `generating: ${d.substring(0, 35)}` : 'generating music'],
                    canvas:        ['CVS',  d ? `opening ${d}` : 'opening canvas'],
                    canvas_url:    ['CVS',  d ? `loading ${su(d)}` : 'loading canvas'],
                    canvas_menu:   ['CVS',  'opening canvas menu'],
                    music_play:    ['▶',    d ? `"${d}"` : 'playing music'],
                    music_stop:    ['■',    'music stopped'],
                    music_next:    ['▶▶',   'next track'],
                    spotify:       ['SPT',  d ? `"${d}"` : 'playing spotify'],
                    soundcloud:    ['SC',   d ? `soundcloud: ${su(d)}` : 'playing soundcloud'],
                    soundcloud_page: ['SC', d ? `sc page: ${su(d)}` : 'soundcloud page'],
                    bandcamp:      ['BC',   d ? `bandcamp: ${su(d)}` : 'playing bandcamp'],
                    bandcamp_page: ['BC',   d ? `bc page: ${su(d)}` : 'bandcamp page'],
                    sound:         ['SFX',  d || 'playing sound'],
                    register_face: ['FACE', d ? `registering ${d}` : 'registering face'],
                    sleep:         ['ZZZ',  'going to sleep'],
                    session_reset: ['RST',  'resetting session'],
                    html_canvas:   ['CVS',  'building canvas page'],
                };
                const entry = tagMap[tag];
                if (entry) this.show(entry[0], entry[1]);
            },

            // Speaking state — immediate override, clears cycling
            setSpeaking(speaking) {
                if (speaking) this.show('▶', 'speaking');
                else this.hide(0);
            },
        };
        AgentActivityChip.init();

        // ===== ISSUE REPORTER =====
        window.IssueReporter = {
            _modal: null,
            _typeEl: null,
            _descEl: null,
            _statusEl: null,
            _submitBtn: null,
            _contextPreview: null,

            open() {
                if (!this._modal) {
                    this._modal      = document.getElementById('issue-report-modal');
                    this._typeEl     = document.getElementById('irm-type');
                    this._descEl     = document.getElementById('irm-description');
                    this._statusEl   = document.getElementById('irm-status');
                    this._submitBtn  = document.getElementById('irm-submit-btn');
                    this._contextPreview = document.getElementById('irm-context-preview');
                }
                if (!this._modal) return;

                // Reset state
                if (this._descEl) this._descEl.value = '';
                if (this._statusEl) { this._statusEl.textContent = ''; this._statusEl.className = 'irm-status'; }
                if (this._submitBtn) this._submitBtn.disabled = false;

                // Auto-populate context preview
                const ctx = this._gatherContext();
                if (this._contextPreview) {
                    const parts = [];
                    if (ctx.canvas_page) parts.push(`canvas:${ctx.canvas_page}`);
                    if (ctx.session_id)  parts.push(`session:${ctx.session_id.slice(-8)}`);
                    parts.push(ctx.platform || navigator.platform);
                    this._contextPreview.textContent = parts.join(' · ');
                }

                this._modal.style.display = 'flex';
                setTimeout(() => this._descEl?.focus(), 50);
            },

            close() {
                if (this._modal) this._modal.style.display = 'none';
            },

            _gatherContext() {
                return {
                    canvas_page: window._currentCanvasPage || null,
                    session_id: window._activeSessionId || null,
                    platform: navigator.platform,
                    ua: navigator.userAgent.slice(0, 120),
                    voice_mode: localStorage.getItem('voice_mode') || 'supertonic',
                    tts_provider: localStorage.getItem('voice_provider') || null,
                    url: location.pathname,
                };
            },

            async submit() {
                const description = this._descEl?.value.trim();
                if (!description) {
                    if (this._statusEl) { this._statusEl.textContent = 'Please describe the issue.'; this._statusEl.className = 'irm-status error'; }
                    return;
                }

                if (this._submitBtn) this._submitBtn.disabled = true;
                if (this._statusEl) { this._statusEl.textContent = 'Submitting…'; this._statusEl.className = 'irm-status'; }

                try {
                    const res = await fetch('/api/report-issue', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            type: this._typeEl?.value || 'bug',
                            description,
                            context: this._gatherContext(),
                        }),
                    });
                    // Guard: a non-JSON body (e.g. an HTML error/login page) would
                    // make res.json() throw the cryptic "Unexpected token '<'" error.
                    // Surface a clean message based on status instead.
                    let data;
                    try {
                        data = await res.json();
                    } catch (_) {
                        throw new Error(
                            res.status === 401 || res.status === 403
                                ? 'Not signed in — please sign in and try again.'
                                : `Server returned ${res.status}. Please try again.`
                        );
                    }
                    if (data.ok) {
                        if (this._statusEl) { this._statusEl.textContent = '✓ Report submitted. Thank you!'; this._statusEl.className = 'irm-status success'; }
                        setTimeout(() => this.close(), 1800);
                    } else {
                        throw new Error(data.error || 'Server error');
                    }
                } catch (err) {
                    if (this._statusEl) { this._statusEl.textContent = `Error: ${err.message}`; this._statusEl.className = 'irm-status error'; }
                    if (this._submitBtn) this._submitBtn.disabled = false;
                }
            },
        };

        // ===== AUTH MODULE =====
        // After an update an open page still runs the old program. It loads itself again, but never while somebody
        // is talking, typing or using it: only after two quiet minutes, or when the person comes back to the tab.
        const FreshPage = window.FreshPage = {
            QUIET_MS: 120000,
            CHECK_MS: 300000,
            _key: (v) => `${v.commit}|${v.date || ''}`,

            start(v) {
                if (this._running || !v?.commit || v.commit === 'unknown') return;
                this._running = this._key(v);
                this._used = Date.now();
                const used = () => { this._used = Date.now(); };
                for (const kind of ['pointerdown', 'keydown', 'wheel', 'touchstart']) {
                    document.addEventListener(kind, used, { capture: true, passive: true });
                }
                // a click inside an open page (its own frame) reaches this window only as a lost focus
                window.addEventListener('blur', used);
                document.addEventListener('visibilitychange', () => { if (!document.hidden) this.check(true); });
                setInterval(() => this.check(false), this.CHECK_MS);
            },

            // An open canvas page counts as in use: what is typed there cannot be seen from here.
            busy() {
                const cm = window.ModeManager?.clawdbotMode;
                if (window.ModeManager?.inCall?.() || cm?.stt?.isListening || cm?._voiceActive || cm?._startingSession || cm?.isPlaying
                    || cm?._fetchAbortController || window._voiceConversation?.isConnected
                    || window.ModeManager?.humeAdapter?.isConnected) return true;
                if ([...document.querySelectorAll('audio, video')].some((m) => !m.paused && !m.muted)) return true;
                if ([...document.querySelectorAll('textarea, input[type="text"], input:not([type])')].some((i) => i.value.trim())) return true;
                const frame = document.getElementById('canvas-iframe');
                return !!(frame && frame.offsetParent && !/desktop(\.html)?([?#]|$)/.test(frame.src || ''));
            },

            async check(cameBack) {
                if (this.busy() || (!cameBack && Date.now() - this._used < this.QUIET_MS)) return;
                const asked = this._used;
                const v = await fetch('/api/version', { cache: 'no-store' }).then((r) => (r.ok ? r.json() : null)).catch(() => null);
                if (!v?.commit || v.commit === 'unknown' || this._key(v) === this._running) return;
                if (this.busy() || this._used !== asked) return;      // something began while we asked
                window.location.reload();
            },
        };

        window.AuthModule = {
            user: null,
            dropdownOpen: false,

            async init() {
                // If no Clerk key configured, show local-mode menu instead of Clerk auth
                if (!window.AGENT_CONFIG?.clerkPublishableKey) {
                    console.log('Auth disabled — no Clerk key configured (local mode)');
                    this._renderLocalMenu();
                    return;
                }

                // Wait for Clerk SDK to load (retry up to 10s)
                for (let i = 0; i < 20; i++) {
                    if (typeof Clerk !== 'undefined') break;
                    await new Promise(resolve => setTimeout(resolve, 500));
                }
                if (typeof Clerk === 'undefined') {
                    // The app goes on (the server still checks every request), and sign-in follows when the script arrives.
                    console.warn('Clerk SDK not loaded after 10 s — still trying');
                    this._renderLocalMenu('Sign-in is still loading', 'Reload the page if this stays');
                    this._signInWhenLoaded();
                    return;
                }

                try {
                    await Clerk.load();

                    const _grantAccess = () => {
                        this._hideAuthGate();
                        this.renderUserMenu();
                        document.getElementById('sign-in-button').style.display = 'none';
                        // Sync Clerk token to __session cookie so iframe navigations
                        // and direct page URLs are authenticated (browser only sends
                        // cookies with navigation requests, not Authorization headers).
                        this._syncSessionCookie();
                        // If redirected here from a canvas page (or other protected route), go back there.
                        // Same-origin targets only: see src/core/safeRedirect.js.
                        const redirectTo = safeRedirectTarget(
                            new URLSearchParams(window.location.search).get('redirect'),
                            window.location.origin);
                        if (redirectTo) {
                            // the browser carried the #... part of the address asked for over to this one
                            window.location.href = redirectTo.includes('#') ? redirectTo : redirectTo + window.location.hash;
                        }
                    };

                    if (Clerk.user) {
                        this.user = Clerk.user;
                        TranscriptPanel.userName = Clerk.user.firstName || Clerk.user.username || 'User';
                        this._hideAuthGate();  // hide Clerk spinner immediately
                        const allowed = await this._checkAllowlist();
                        if (!allowed) { this._showWaitlistGate(Clerk.user); return; }
                        _grantAccess();
                    } else {
                        // Show blocking gate — app does NOT continue until signed in
                        this._showAuthGate();
                        await new Promise(resolve => {
                            const unsubscribe = Clerk.addListener(async ({ user }) => {
                                if (user) {
                                    this.user = user;
                                    TranscriptPanel.userName = user.firstName || user.username || 'User';
                                    this._hideAuthGate();  // hide Clerk spinner immediately
                                    const allowed = await this._checkAllowlist();
                                    if (!allowed) {
                                        this._showWaitlistGate(user);
                                        unsubscribe?.();
                                        resolve();
                                        return;
                                    }
                                    _grantAccess();
                                    unsubscribe?.();
                                    resolve();
                                }
                            });
                        });
                    }

                    // Close dropdown when clicking outside
                    document.addEventListener('click', (e) => {
                        const container = document.querySelector('.user-menu-container');
                        if (container && !container.contains(e.target) && this.dropdownOpen) {
                            this.closeDropdown();
                        }
                    });
                } catch (error) {
                    console.error('Auth init error:', error);
                    // If Clerk fails (wrong domain, bad key, network), fall back to local mode
                    // instead of blocking the app forever
                    console.warn('Showing the menu without an account due to auth error');
                    this._renderLocalMenu('Sign-in did not start', 'Reload the page to try again');
                }
            },

            // A slow or failed download of the sign-in script: wait up to 5 minutes, and fetch it again after a failure.
            async _signInWhenLoaded(tries = 150, pause = 2000) {
                for (let i = 0; i < tries; i++) {
                    if (typeof Clerk !== 'undefined') return this.init();
                    if (window._clerkScriptFailed && window._loadClerkScript) {
                        window._clerkScriptFailed = false;
                        window._loadClerkScript();
                    }
                    await new Promise(resolve => setTimeout(resolve, pause));
                }
                this._renderLocalMenu('Sign-in did not load', 'Reload the page to try again');
            },

            _showAuthGate() {
                let gate = document.getElementById('auth-gate');
                if (!gate) {
                    gate = document.createElement('div');
                    gate.id = 'auth-gate';
                    gate.style.cssText = [
                        'position:fixed;inset:0;z-index:99999',
                        'display:flex;align-items:center;justify-content:center',
                        'background:var(--bg-deep);flex-direction:column;gap:24px',
                    ].join(';');
                    gate.innerHTML = [
                        '<div style="text-align:center;margin-bottom:8px">',
                        '  <div style="font-size:28px;font-weight:700;color:var(--blue-bright);letter-spacing:-0.5px">OpenVoiceUI</div>',
                        '  <div style="color:var(--text-muted);font-size:14px;margin-top:6px">Sign in to continue</div>',
                        '</div>',
                        '<div id="auth-gate-signin"></div>',
                    ].join('');
                    document.body.appendChild(gate);
                }
                gate.style.display = 'flex';
                Clerk.mountSignIn(document.getElementById('auth-gate-signin'));
            },

            _hideAuthGate() {
                const gate = document.getElementById('auth-gate');
                if (gate) gate.style.display = 'none';
            },

            async _checkAllowlist() {
                try {
                    const token = await Clerk.session?.getToken();
                    if (!token) return false;
                    const resp = await fetch(`${CONFIG.serverUrl}/api/auth/check`, {
                        headers: { 'Authorization': `Bearer ${token}` }
                    });
                    return resp.ok;
                } catch (e) {
                    console.warn('Allowlist check failed:', e);
                    return false;
                }
            },

            _showAuthErrorGate(message) {
                let gate = document.getElementById('auth-error-gate');
                if (!gate) {
                    gate = document.createElement('div');
                    gate.id = 'auth-error-gate';
                    gate.style.cssText = [
                        'position:fixed;inset:0;z-index:99999',
                        'display:flex;align-items:center;justify-content:center',
                        'background:var(--bg-deep);flex-direction:column;gap:24px;padding:32px',
                    ].join(';');
                    document.body.appendChild(gate);
                }
                gate.style.display = 'flex';
                gate.innerHTML = `
                    <div style="text-align:center;max-width:440px">
                        <div style="font-size:28px;font-weight:700;color:var(--blue-bright);letter-spacing:-0.5px;margin-bottom:20px">OpenVoiceUI</div>
                        <div style="font-size:15px;font-weight:600;color:var(--red);margin-bottom:12px">Authentication Error</div>
                        <div style="color:var(--text-muted);font-size:14px;line-height:1.7;margin-bottom:24px;white-space:pre-line">${message}</div>
                        <button onclick="location.reload()" style="
                            background:var(--green);color:var(--neutral-900);border:1px solid var(--green);
                            padding:10px 24px;border-radius:6px;cursor:pointer;font-size:14px;font-weight:600;
                        ">Refresh Page</button>
                    </div>
                `;
            },

            _showWaitlistGate(user) {
                const email = user?.primaryEmailAddress?.emailAddress || '';

                let gate = document.getElementById('waitlist-gate');
                if (!gate) {
                    gate = document.createElement('div');
                    gate.id = 'waitlist-gate';
                    gate.style.cssText = [
                        'position:fixed;inset:0;z-index:99999',
                        'display:flex;align-items:center;justify-content:center',
                        'background:var(--bg-deep);flex-direction:column;gap:20px;padding:32px',
                    ].join(';');
                    document.body.appendChild(gate);
                }
                gate.style.display = 'flex';
                gate.innerHTML = `
                    <div style="text-align:center;max-width:440px">
                        <div style="font-size:26px;font-weight:700;color:var(--blue-bright);letter-spacing:-0.5px;margin-bottom:20px">OpenVoiceUI</div>
                        <div style="font-size:15px;font-weight:600;color:var(--text-primary);margin-bottom:12px">We're still in development</div>
                        <div style="color:var(--text-muted);font-size:14px;line-height:1.7;margin-bottom:24px">
                            ${email ? `<strong style="color:var(--text-secondary)">${email}</strong> has been added to the waitlist.<br>` : ''}
                            We'll reach out with updates as we get closer to launch.
                        </div>
                        <button onclick="Clerk.signOut().then(()=>location.reload())" style="
                            background:var(--bg-elevated);color:var(--text-muted);border:1px solid var(--neutral-700);
                            padding:8px 20px;border-radius:6px;cursor:pointer;font-size:13px;
                        ">Sign out</button>
                    </div>
                `;
            },

            async getToken() {
                return Clerk.session?.getToken() ?? null;
            },

            async _pushAuthTokenToCanvas(asker) {
                // Push current Clerk JWT to the active canvas iframe via postMessage.
                // A page that asks gets the answer itself, also one shown inside another of our pages,
                // and learns when nobody is signed in.
                // The injected canvas-auth-bridge script stores it as _canvasAuthToken.
                // Only one of our own pages gets it, never an outside page (canvasFrame.js).
                try {
                    const token = await Clerk.session?.getToken();
                    const send = (message) => asker
                        ? asker.postMessage(message, window.location.origin) : postToCanvasPage(message);
                    if (token) send({type: 'auth-token', token});
                    else if (asker && Clerk.loaded && !Clerk.session) send({type: 'auth-signed-out'});
                } catch (e) { /* session may be gone */ }
            },

            async refreshSessionCookie() {
                // Write a fresh Clerk token to the __session cookie and return it.
                // The push socket calls this before each (re)connect: a browser
                // WebSocket sends cookies but cannot send a Bearer header.
                if (typeof Clerk === 'undefined') return null;
                const token = await Clerk.session?.getToken();
                if (token) {
                    document.cookie = `__session=${token}; path=/; Max-Age=2592000; SameSite=Lax; Secure`;
                    this._refreshUploadGrant(token);
                }
                return token || null;
            },

            _uploadGrantAt: 0,
            _refreshUploadGrant(token) {
                // Media elements (<img>, <video>, <audio>) send cookies, never a Bearer header, and the
                // 60 s token above goes stale in a suspended tab. The server answers with an HttpOnly
                // /uploads/-scoped grant cookie (12 h) so the shell's own media keeps loading (#620).
                // Re-minted at most every 30 min; the timestamp lives in memory only.
                const now = Date.now();
                if (now - this._uploadGrantAt < 30 * 60 * 1000) return;
                this._uploadGrantAt = now;
                fetch('/api/uploads/grant', {
                    method: 'POST', credentials: 'same-origin',
                    headers: { 'Authorization': `Bearer ${token}` },
                }).then(r => { if (!r.ok) this._uploadGrantAt = 0; })
                  .catch(() => { this._uploadGrantAt = 0; });
            },

            async _syncSessionCookie() {
                // Clerk tokens expire every ~60s. Sync to __session cookie so
                // iframe navigations and direct /pages/ URLs carry auth.
                const _sync = async () => {
                    try {
                        const token = await this.refreshSessionCookie();
                        if (token) {
                            // Also push fresh token to canvas iframe so long-running
                            // uploads/API calls never hit an expired cookie
                            postToCanvasPage({type: 'auth-token', token});
                        }
                    } catch (e) { /* session may be gone */ }
                };
                await _sync();
                // Refresh cookie every 50s (Clerk tokens last ~60s)
                this._sessionCookieInterval = setInterval(_sync, 50000);
                // The shell's own /uploads/ media: a picture or video refused with a 401 (grant lapsed or no longer
                // verifying, e.g. after the server was recreated, inside the 30 min re-mint window) asks the server
                // for a fresh grant with a fresh Clerk token and loads again, once (SEC-062). The shell owns sign-in,
                // so no bounce here. Canvas pages get the same script inlined by the server.
                try {
                    globalThis.ovuInstallUploadsMediaRecover?.(window, {
                        getToken: async () => {
                            const token = await this.refreshSessionCookie();
                            this._uploadGrantAt = Date.now();   // this recovery mints the grant itself
                            return token;
                        },
                        noBounce: true,
                    });
                } catch (e) { /* recovery is best-effort, never block sign-in */ }
            },

            renderUserMenu() {
                const container = document.getElementById('user-button');
                if (!this.user) return;

                const name = this.user.firstName || this.user.username || 'User';
                const email = this.user.primaryEmailAddress?.emailAddress || '';
                const avatarUrl = this.user.imageUrl;
                const initials = name.slice(0, 2).toUpperCase();

                container.innerHTML = `
                    <div class="user-menu-container">
                        <button class="user-avatar-btn" onclick="AuthModule.toggleDropdown()" title="${name}">
                            <img src="${avatarUrl}" alt="${initials}" onerror="this.style.display='none';this.parentElement.querySelector('.avatar-fallback').style.display='flex'" />
                            <span class="avatar-fallback" style="display:none">${initials}</span>
                        </button>
                        <div class="user-dropdown" id="user-dropdown">
                            <div class="user-dropdown-header">
                                <div class="udh-avatar">
                                    <img src="${avatarUrl}" alt="${initials}" onerror="this.style.display='none';this.parentElement.querySelector('.avatar-fallback').style.display='flex'" />
                                    <span class="avatar-fallback" style="display:none">${initials}</span>
                                </div>
                                <div class="user-dropdown-info">
                                    <div class="user-dropdown-name">${name}</div>
                                    <div class="user-dropdown-email">${email}</div>
                                </div>
                            </div>

                            <div class="udm-section-label">Platform</div>
                            <div class="user-dropdown-item" onclick="AuthModule.openBusinessHub()">
                                <span class="udi-icon" aria-hidden="true"><svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px"><rect x="2" y="2" width="5" height="5" rx="1"/><rect x="9" y="2" width="5" height="5" rx="1"/><rect x="2" y="9" width="5" height="5" rx="1"/><rect x="9" y="9" width="5" height="5" rx="1"/></svg></span> Business Hub ↗
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openAdmin()">
                                <span class="udi-icon">⚡</span> Admin Dashboard
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openAdmin('agents')">
                                <span class="udi-icon">🤖</span> Agent Profiles
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openAdmin('frameworks')">
                                <span class="udi-icon">🔌</span> Frameworks
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openAdmin('install')">
                                <span class="udi-icon">📦</span> Install Framework
                            </div>

                            <div class="user-dropdown-divider"></div>
                            <div class="udm-section-label">Appearance</div>
                            <div class="user-dropdown-item" onclick="AuthModule.openSettings('themes')">
                                <span class="udi-icon">🎨</span> Themes & Colors
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openCanvas('canvas-styles.html')">
                                <span class="udi-icon">🖌️</span> Canvas Styles
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openSettings('face')">
                                <span class="udi-icon">👁️</span> Face Display
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openSettings('voice')">
                                <span class="udi-icon">🎙️</span> Voice Preview
                            </div>

                            <div class="user-dropdown-divider"></div>
                            <div class="udm-section-label">System</div>
                            <div class="user-dropdown-item" onclick="AuthModule.openAdmin('djtools')">
                                <span class="udi-icon">✏️</span> DJ Prompt Editor
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openAdmin('tests')">
                                <span class="udi-icon">🧪</span> Connector Tests
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openAdmin('system')">
                                <span class="udi-icon">⚙️</span> System & Health
                            </div>
                            <div class="user-dropdown-divider"></div>
                            <div class="user-dropdown-item danger" onclick="AuthModule.signOut()">
                                <span class="udi-icon">🚪</span> Sign Out
                            </div>
                        </div>
                    </div>
                `;
            },

            _renderLocalMenu(title = 'Local Mode', note = 'No authentication configured') {
                const container = document.getElementById('user-button');
                container.innerHTML = `
                    <div class="user-menu-container">
                        <button class="user-avatar-btn" onclick="AuthModule.toggleDropdown()" title="Menu">
                            <span class="avatar-fallback" style="display:flex">⚙️</span>
                        </button>
                        <div class="user-dropdown" id="user-dropdown">
                            <div class="user-dropdown-header">
                                <div class="user-dropdown-info" style="padding:4px 0">
                                    <div class="user-dropdown-name">${title}</div>
                                    <div class="user-dropdown-email">${note}</div>
                                </div>
                            </div>

                            <div class="udm-section-label">Platform</div>
                            <div class="user-dropdown-item" onclick="AuthModule.openBusinessHub()">
                                <span class="udi-icon" aria-hidden="true"><svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px"><rect x="2" y="2" width="5" height="5" rx="1"/><rect x="9" y="2" width="5" height="5" rx="1"/><rect x="2" y="9" width="5" height="5" rx="1"/><rect x="9" y="9" width="5" height="5" rx="1"/></svg></span> Business Hub ↗
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openAdmin()">
                                <span class="udi-icon">⚡</span> Admin Dashboard
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openAdmin('agents')">
                                <span class="udi-icon">🤖</span> Agent Profiles
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openAdmin('frameworks')">
                                <span class="udi-icon">🔌</span> Frameworks
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openAdmin('install')">
                                <span class="udi-icon">📦</span> Install Framework
                            </div>

                            <div class="user-dropdown-divider"></div>
                            <div class="udm-section-label">Appearance</div>
                            <div class="user-dropdown-item" onclick="AuthModule.openSettings('themes')">
                                <span class="udi-icon">🎨</span> Themes & Colors
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openCanvas('canvas-styles.html')">
                                <span class="udi-icon">🖌️</span> Canvas Styles
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openSettings('face')">
                                <span class="udi-icon">👁️</span> Face Display
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openSettings('voice')">
                                <span class="udi-icon">🎙️</span> Voice Preview
                            </div>

                            <div class="user-dropdown-divider"></div>
                            <div class="udm-section-label">System</div>
                            <div class="user-dropdown-item" onclick="AuthModule.openAdmin('djtools')">
                                <span class="udi-icon">✏️</span> DJ Prompt Editor
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openAdmin('tests')">
                                <span class="udi-icon">🧪</span> Connector Tests
                            </div>
                            <div class="user-dropdown-item" onclick="AuthModule.openAdmin('system')">
                                <span class="udi-icon">⚙️</span> System & Health
                            </div>
                        </div>
                    </div>
                `;
                // Close dropdown when clicking outside
                document.addEventListener('click', (e) => {
                    const c = document.querySelector('.user-menu-container');
                    if (c && !c.contains(e.target) && this.dropdownOpen) {
                        this.closeDropdown();
                    }
                });
            },

            toggleDropdown() {
                const dropdown = document.getElementById('user-dropdown');
                if (!dropdown) return;
                this.dropdownOpen = !this.dropdownOpen;
                dropdown.classList.toggle('open', this.dropdownOpen);
            },

            closeDropdown() {
                const dropdown = document.getElementById('user-dropdown');
                if (dropdown) {
                    this.dropdownOpen = false;
                    dropdown.classList.remove('open');
                }
            },

            toggleQuickSettings() {
                this.closeDropdown();
                // Toggle the existing settings drawer
                const drawer = document.getElementById('settings-drawer');
                if (drawer) {
                    drawer.classList.toggle('open');
                }
            },

            openSettings(panel) {
                this.closeDropdown();
                window.SettingsPanel?.open(panel);
            },

            openAdmin(panel) {
                this.closeDropdown();
                const url = '/admin' + (panel ? '#' + panel : '');
                window.open(url, '_blank');
            },

            openBusinessHub() {
                this.closeDropdown();
                window.open('/hub/', '_blank', 'noopener');
            },

            openCanvas(page) {
                this.closeDropdown();
                window.CanvasControl?.openPage(page);
            },

            signOut() {
                this.closeDropdown();
                const keys = window.AGENT_CONFIG?.keyOrigin;   // the page for keys has a sign-in of its own
                if (keys) fetch(keys + '/keys/signout', { method: 'POST', mode: 'no-cors', credentials: 'include', keepalive: true }).catch(() => {});
                Clerk.signOut();
            },

            isLoggedIn() {
                return !!this.user;
            },

            getUser() {
                return this.user;
            }
        };

        // ===== WEB SPEECH API STT =====
        // Browser-native speech recognition (free, no API keys needed)
        class GroqWhisperSTT {
            constructor(config = {}) {
                this.serverUrl = (config.serverUrl || window.AGENT_CONFIG?.serverUrl || window.location.origin).replace(/\/$/, '');
                this.isListening = false;
                this.onResult = null;
                this.onError = null;
                this.mediaRecorder = null;
                this.audioChunks = [];
                this.stream = null;
                this.isProcessing = false;

                // VAD (Voice Activity Detection) settings
                this.silenceTimer = null;
                this.silenceDelayMs = 3500; // 3.5s silence = end of speech (profile can override)
                this.vadThreshold = 50;     // FFT average amplitude threshold (profile can override)
                this.minSpeechMs = 300;     // Must sustain above threshold for this long before counting as speech
                this.maxRecordingMs = 45000; // 45s max recording before auto-chunk (profile can override)
                this.maxRecordingTimer = null;
                this.isSpeaking = false;
                this.stoppingRecorder = false;  // Flag to prevent duplicate stop attempts
                this.hadSpeechInChunk = false;  // Track if real speech happened in this chunk
                this._speechStartTime = 0; // When sustained speech started
                this._resumedSpeechStart = 0; // When resumed speech started (for clearing silence timer)
            }

            isSupported() {
                return !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
            }

            async start() {
                if (this.isListening) return;

                try {
                    // Get microphone access
                    this.stream = await navigator.mediaDevices.getUserMedia({ audio: true });

                    // Create MediaRecorder with opus codec for best quality/size
                    const options = { mimeType: 'audio/webm;codecs=opus' };
                    this.mediaRecorder = new MediaRecorder(this.stream, options);

                    this.audioChunks = [];

                    this.mediaRecorder.ondataavailable = (event) => {
                        if (event.data.size > 0) {
                            this.audioChunks.push(event.data);
                        }
                    };

                    this.mediaRecorder.onstop = async () => {
                        if (this.audioChunks.length === 0 || this.isProcessing) return;

                        this.isProcessing = true;

                        // Clear any pending timers to prevent duplicate processing
                        if (this.silenceTimer) {
                            clearTimeout(this.silenceTimer);
                            this.silenceTimer = null;
                        }
                        if (this.maxRecordingTimer) {
                            clearTimeout(this.maxRecordingTimer);
                            this.maxRecordingTimer = null;
                        }

                        // Create audio blob
                        const audioBlob = new Blob(this.audioChunks, { type: 'audio/webm' });
                        this.audioChunks = [];

                        // Skip if no real speech was detected in this chunk or audio too small
                        if (!this.hadSpeechInChunk || audioBlob.size < 10000) {
                            console.log('Skipping Whisper - no speech or audio too small (' + audioBlob.size + ' bytes)');
                            this.isProcessing = false;
                            this.stoppingRecorder = false;
                            this.hadSpeechInChunk = false;
                            if (this.isListening) {
                                this.audioChunks = [];
                                this.mediaRecorder.start();
                            }
                            return;
                        }
                        this.hadSpeechInChunk = false;

                        // Send to local Whisper
                        try {
                            console.log('Sending audio to local Whisper... (' + audioBlob.size + ' bytes)');
                            const formData = new FormData();
                            formData.append('audio', audioBlob, 'audio.webm');

                            const response = await fetch(`${this.serverUrl}/api/stt/local`, {
                                method: 'POST',
                                body: formData
                            });

                            const data = await response.json();

                            if (data.transcript && data.transcript.trim()) {
                                console.log('Whisper transcript:', data.transcript);
                                if (this.onResult) this.onResult(data.transcript);
                            }

                        } catch (error) {
                            console.error('Whisper STT error:', error);
                            if (this.onError) this.onError(error);
                        } finally {
                            this.isProcessing = false;
                            this.stoppingRecorder = false;  // Reset flag after processing

                            // Restart recording if still listening
                            if (this.isListening) {
                                this.audioChunks = [];
                                this.mediaRecorder.start();
                            }
                        }
                    };

                    // Set up audio level monitoring for VAD
                    const audioContext = new AudioContext();
                    const source = audioContext.createMediaStreamSource(this.stream);
                    const analyser = audioContext.createAnalyser();
                    analyser.fftSize = 512;
                    source.connect(analyser);

                    const bufferLength = analyser.frequencyBinCount;
                    const dataArray = new Uint8Array(bufferLength);

                    const checkAudioLevel = () => {
                        if (!this.isListening) return;

                        analyser.getByteFrequencyData(dataArray);
                        const average = dataArray.reduce((a, b) => a + b) / bufferLength;

                        // Voice detection threshold (configurable via profile stt.vad_threshold)
                        const isSpeakingNow = average > this.vadThreshold;

                        if (isSpeakingNow && !this.isSpeaking) {
                            // Potential speech — check minimum duration before confirming
                            const now = Date.now();
                            if (!this._speechStartTime) {
                                this._speechStartTime = now;
                            }
                            if (now - this._speechStartTime < this.minSpeechMs) {
                                // Still below minimum — keep checking
                                requestAnimationFrame(checkAudioLevel);
                                return;
                            }

                            // Speech confirmed (sustained above threshold for minSpeechMs)
                            this.isSpeaking = true;
                            this.hadSpeechInChunk = true;
                            this._speechStartTime = 0;
                            console.log('🎤 Speech detected');

                            // Clear silence timer
                            if (this.silenceTimer) {
                                clearTimeout(this.silenceTimer);
                                this.silenceTimer = null;
                            }

                            // Start max recording safety timer (prevents unbounded audio)
                            if (!this.maxRecordingTimer && !this.isProcessing && !this.stoppingRecorder) {
                                this.maxRecordingTimer = setTimeout(() => {
                                    console.log('⏱️ Max recording duration reached, auto-chunking');
                                    this.maxRecordingTimer = null;
                                    this.isSpeaking = false;
                                    this.stoppingRecorder = true;
                                    if (this.silenceTimer) { clearTimeout(this.silenceTimer); this.silenceTimer = null; }
                                    if (this.mediaRecorder && this.mediaRecorder.state === 'recording') {
                                        this.mediaRecorder.stop();
                                    }
                                }, this.maxRecordingMs);
                            }
                        } else if (isSpeakingNow && this.isSpeaking) {
                            // Continued speech — user still talking after brief dip.
                            // Only clear silence timer after sustained speech (minSpeechMs) to
                            // prevent ambient noise blips from keeping recording open forever.
                            const now2 = Date.now();
                            if (!this._resumedSpeechStart) {
                                this._resumedSpeechStart = now2;
                            }
                            if (now2 - this._resumedSpeechStart >= this.minSpeechMs && this.silenceTimer) {
                                clearTimeout(this.silenceTimer);
                                this.silenceTimer = null;
                                this._resumedSpeechStart = 0;
                            }
                        } else if (!isSpeakingNow && !this.isSpeaking) {
                            // Below threshold and not yet confirmed — reset speech start timer
                            this._speechStartTime = 0;
                            this._resumedSpeechStart = 0;
                        } else if (!isSpeakingNow && this.isSpeaking && !this.isProcessing && !this.stoppingRecorder) {
                            // Stopped speaking - start silence timer (ONLY if not already processing or stopping)
                            this._resumedSpeechStart = 0;
                            if (!this.silenceTimer) {
                                this.silenceTimer = setTimeout(() => {
                                    console.log('🔇 Silence detected, processing audio');
                                    this.isSpeaking = false;
                                    this.stoppingRecorder = true;  // Set flag immediately to block new timers

                                    // Stop recording to trigger transcription
                                    if (this.mediaRecorder && this.mediaRecorder.state === 'recording') {
                                        this.mediaRecorder.stop();
                                    }
                                }, this.silenceDelayMs);
                            }
                        }

                        requestAnimationFrame(checkAudioLevel);
                    };

                    this.mediaRecorder.start();
                    this.isListening = true;
                    checkAudioLevel();

                    console.log('Local Whisper STT started');

                } catch (error) {
                    console.error('Failed to start local Whisper STT:', error);
                    if (this.onError) this.onError(error);
                }
            }

            stop() {
                this.isListening = false;
                this.stoppingRecorder = false;  // Reset flag when stopping

                if (this.silenceTimer) {
                    clearTimeout(this.silenceTimer);
                    this.silenceTimer = null;
                }
                if (this.maxRecordingTimer) {
                    clearTimeout(this.maxRecordingTimer);
                    this.maxRecordingTimer = null;
                }

                if (this.mediaRecorder && this.mediaRecorder.state !== 'inactive') {
                    this.mediaRecorder.stop();
                }

                if (this.stream) {
                    this.stream.getTracks().forEach(track => track.stop());
                    this.stream = null;
                }

                console.log('Local Whisper STT stopped');
            }

            resetProcessing() {
                this.isProcessing = false;
            }

            mute() {
                this.isProcessing = true;
                this.hadSpeechInChunk = false;
                if (this.silenceTimer) {
                    clearTimeout(this.silenceTimer);
                    this.silenceTimer = null;
                }
            }

            resume() {
                this.isProcessing = false;
                this.stoppingRecorder = false;
                this.hadSpeechInChunk = false;
                this.audioChunks = [];  // Discard audio captured during mute
            }
        }

        // WebSpeechSTT and WakeWordDetector imported from /src/providers/WebSpeechSTT.js

        // ===== CLAWDBOT MODE =====
        // WebSocket client for Clawdbot integration with chat + TTS
        class ClawdBotMode {
            stripReasoningTokens(text) {
                // NOTE: Only strip NO_REPLY markers. The old GPT-OSS-120B reasoning
                // patterns ("I should", "The user", "They say") were matching normal
                // Z.AI/claude response text and nuking it from the transcript panel.
                if (!text) return text;
                return text.replace(/NO_REPLY/g, '').trim();
            }

            constructor(config, sharedSTT = null) {
                this.config = config;
                this.ws = null;
                this.sessionKey = 'main';
                this.audioQueue = [];       // stores {base64, format, sampleRate?} objects
                this.currentAudio = null;   // HTMLAudioElement (fallback path only)
                this.currentSource = null;  // AudioBufferSourceNode (AudioContext path)
                this._audioCtx = null;      // AudioContext — unlocked in startVoiceInput()
                this._pcmScheduledSources = []; // Active scheduled AudioBufferSourceNodes for raw PCM stream
                this._pcmNextTime = 0;      // Sample-accurate WebAudio schedule cursor for PCM streaming
                this._pcmActiveCount = 0;   // In-flight scheduled PCM buffers
                this._greetingInFlight = false; // True while __session_start__ greeting fetch is pending
                this.isPlaying = false;
                this.isConnected = false;
                this.isConnecting = false;
                this._fetchAbortController = null;
                // Flag set when the current stream has already emitted its text_done
                // frame. A new message arriving after text_done should NOT route to
                // /api/conversation/interject — the run is effectively finished and
                // a steer on a closed turn poisons the session. Reset on every new
                // fetch. Checked in sendMessage() to fall through to the normal
                // fresh-request path instead of interject.
                this._textDoneReceived = false;
                // Drain-timer extension: when the server response stream is still
                // open, more TTS chunks may arrive with LONG gaps (Groq Orpheus
                // takes 20-25s per chunk under load). The default short drain
                // briefly empties the audio queue between chunks → STT resumes →
                // mic captures the next chunk as user speech. While this flag is
                // true, playNextAudio() uses a 30s drain instead. The stream's
                // finally{} clears the flag, after which the normal short drain
                // releases the mic promptly. Origin: 2026-05-19 echo capture bug.
                this._streamingResponseActive = false;

                // The app's own voice: the words it said last, when it was over (null while it speaks), and how long the
                // piece that sounds now still lasts (ms, below 0: it should be over).
                this._said = '';
                this._voiceOverAt = 0;
                this._voiceLeft = () => 0;
                this._voiceLook = { at: 0, left: 0 };   // the last look at that (_clockGoes)
                this._voiceBy = 0;                      // the microphone opens then at the latest, by the wall clock
                // What he is saying: the words so far, and whether they are on the screen.
                this._heard = { text: '', shown: false };

                // The reply he tapped "Stop speaking" at: the rest of it is written, not spoken.
                this._hushed = null;

                // The microphone: its last error, and while a call or listen mode goes on without it, what is wrong.
                this._micErrorAt = 0;
                this._micTrouble = this._micWatch = null;
                this._openingMic = false;

                // Use shared STT instance instead of creating a new one
                // This prevents conflicts with VoiceConversation's STT
                this.stt = sharedSTT || new WebSpeechSTT();
                this._sttEarly = !sharedSTT;      // nobody uses it yet: ModeManager.attachSTT() brings the right one in a moment

                // Speech heard while a reply is in flight (profile opt-in
                // conversation.hold_speech_while_thinking). Sent by _flushHeldSpeech.
                this._heldSpeech = [];

                // Wake detector state
                this.restartWakeAfter = false;

                // Session tracking for conversation logging
                this.sessionId = null;

                this.callbacks = {
                    onConnect: () => {},
                    onDisconnect: () => {},
                    onSpeaking: () => {},
                    onListening: () => {},
                    onMessage: (role, text) => {},
                    onError: (error) => {},
                    onMicProblem: (kind, running) => {}   // he cannot be heard
                };
            }

            getUIContext() {
                /** Gather current UI state for context injection */
                const context = {
                    canvasDisplayed: null,
                    canvasVisible: false,
                    canvasMenuOpen: false,
                    componentsOpen: []
                };

                // Check if canvas container is visible
                if (typeof CanvasControl !== 'undefined' && CanvasControl.isVisible) {
                    context.canvasVisible = true;
                }

                // Check what canvas page is displayed
                // Priority: canvasContext (set on navigation) → iframe src → localStorage
                if (window.canvasContext?.current_page) {
                    context.canvasDisplayed = window.canvasContext.current_page;
                } else if (typeof CanvasControl !== 'undefined' && CanvasControl.iframe?.src) {
                    const _iframeSrc = CanvasControl.iframe.src;
                    const _pageMatch = _iframeSrc.match(/\/pages\/([^?#]+)/);
                    if (_pageMatch) context.canvasDisplayed = `/pages/${_pageMatch[1]}`;
                } else {
                    const _lastPage = localStorage.getItem('canvas_last_page');
                    if (_lastPage) context.canvasDisplayed = `/pages/${_lastPage}`;
                }

                // Check if canvas menu is open
                if (typeof CanvasMenu !== 'undefined' && CanvasMenu.isVisible) {
                    context.canvasMenuOpen = true;
                }

                // Music player state
                if (window.musicPlayer) {
                    context.musicPlaying = window.musicPlayer.isPlaying || false;
                    if (window.musicPlayer.currentMetadata) {
                        context.musicTrack = window.musicPlayer.currentMetadata.title || window.musicPlayer.currentTrack || null;
                    }
                    context.musicPanelOpen = window.musicPlayer.panelState !== 'closed';
                }

                // Check for other open panels/modals
                const thoughtBubbles = document.getElementById('thought-bubbles');
                if (thoughtBubbles?.classList.contains('active')) {
                    context.componentsOpen.push('thought-bubbles');
                }

                // Recent canvas JS errors (last 5, auto-cleared after send)
                const _now = Date.now();
                const _recentErrors = (window._canvasErrorBuffer || [])
                    .filter(e => _now - e.ts < 30000)
                    .map(e => `${e.error} (line ${e.line})`);
                if (_recentErrors.length > 0) context.canvasErrors = _recentErrors;
                return context;
            }

            setCallbacks(callbacks) {
                this.callbacks = { ...this.callbacks, ...callbacks };
            }

            // A typed reply has no call to go back to: outside a call nothing runs
            // onListening, and in text mode the voice is skipped altogether. The first
            // words of the answer set the status to 'speaking', and it stayed there until
            // the next reload, so the faces kept waiting for a voice (the 3D character does
            // not dance or sing while he speaks). Called when a reply or its sound is over.
            _settleAfterReply() {
                if (this._voiceActive || this.isPlaying || this._drainTimer || this._fetchAbortController) return false;
                if (!StatusModule.dot?.classList.contains('speaking')) return false;
                StatusModule.update('idle', 'READY');
                FaceModule.setMood('neutral');
                return true;
            }

            // conversation.hold_speech_while_thinking: what happens to words said while a reply is on its way.
            //   not set  they are heard, and go into the running reply (/interject) or, if it cannot take them, after it
            //   true     they are heard, and wait until the reply is over
            //   false    the microphone is deaf until the reply was spoken
            _holdSpeechEnabled() {
                return window._activeProfileData?.conversation?.hold_speech_while_thinking === true;
            }

            _hearsWhileThinking() {
                return window._activeProfileData?.conversation?.hold_speech_while_thinking !== false;
            }

            // The voice of a written reply did not come, and its stream does not end: the words go all the same.
            // Counted from the first of them: more words do not make it wait longer.
            _heldAtMost(ms, again = false) {
                const run = this._fetchAbortController;
                if (!again && this._heldRun === run) return;
                this._heldRun = run;
                clearTimeout(this._heldTimer);
                this._heldTimer = setTimeout(() => {
                    if (!this._voiceActive || !this._heldSpeech.length || this._fetchAbortController !== run) return;
                    if (this._ttsPlaying || this.isPlaying) return this._heldAtMost(2000, true);
                    this._heldRun = null;
                    this.sendMessage(this._heldSpeech.splice(0).join(' '), { skipDisplay: true, spoken: true });
                }, ms);
            }

            // Send what was held while the agent was thinking, once its reply is
            // completely over: stream closed AND nothing playing. Called from the
            // onListening path; if the reply is not over yet the speech stays held
            // and the next onListening (reply TTS end, or the stream-end safety
            // net) sends it. Never sends after hang-up.
            _flushHeldSpeech() {
                if (!this._heldSpeech || this._heldSpeech.length === 0) return false;
                if (!this._voiceActive) { this._heldSpeech = []; return false; }
                if (this._fetchAbortController || this._ttsPlaying || this.isPlaying
                    || (this.audioQueue && this.audioQueue.length > 0)) return false;
                const text = this._heldSpeech.join(' ').trim();
                this._heldSpeech = [];
                if (!text) return false;
                console.log(`🕒 Sending speech held during the last reply: "${text.substring(0, 60)}"`);
                this.sendMessage(text, { skipDisplay: true, spoken: true });  // already on screen (onListenFinal)
                if (this.stt?.resetProcessing) this.stt.resetProcessing();  // keep listening
                return true;
            }

            connect() {
                if (this.isConnecting || this.isConnected) return;
                this.isConnecting = true;
                this._manualDisconnect = false;

                // Determine WebSocket URL based on hostname
                // Connect to voice agent (main agent, voice-optimized)
                const wsProto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
                const wsUrl = `${wsProto}//${window.location.host}/ws/clawdbot?agent=main`;

                console.log('Clawdbot connecting to:', wsUrl);

                try {
                    this.ws = new WebSocket(wsUrl);

                    this.ws.onopen = () => {
                        console.log('Clawdbot connected');
                        this.isConnected = true;
                        this.isConnecting = false;
                        this._reconnectDelay = 3000;  // reset backoff on success
                        this.updateConnectionStatus('connected');
                        this.addSystemMessage('Connected to Clawdbot');
                        this.enableInput(true);
                        this.callbacks.onConnect();
                    };

                    this.ws.onmessage = (event) => {
                        try {
                            const data = JSON.parse(event.data);
                            this.handleMessage(data);
                        } catch (error) {
                            console.error('Failed to parse Clawdbot message:', error);
                        }
                    };

                    this.ws.onerror = (error) => {
                        console.error('Clawdbot WebSocket error:', error);
                        this.callbacks.onError('Connection error');
                        this.updateConnectionStatus('error');
                        this.addSystemMessage('Connection error');
                    };

                    this.ws.onclose = () => {
                        console.log('Clawdbot disconnected');
                        this.isConnected = false;
                        this.isConnecting = false;
                        this.updateConnectionStatus('disconnected');
                        this.addSystemMessage('Disconnected from Clawdbot');
                        this.enableInput(false);
                        this.callbacks.onDisconnect();
                        // Auto-reconnect (capped backoff) — this socket doubles
                        // as the proactive-push channel, so it must come back
                        // after server restarts / network blips without a page
                        // reload. Manual disconnect() suppresses it.
                        if (!this._manualDisconnect) {
                            const delay = Math.min(this._reconnectDelay || 3000, 60000);
                            this._reconnectDelay = delay * 2;
                            console.log(`Clawdbot: reconnecting in ${delay / 1000}s`);
                            setTimeout(() => {
                                if (!this.isConnected && !this._manualDisconnect) this.connect();
                            }, delay);
                        }
                    };
                } catch (error) {
                    this.isConnecting = false;
                    this.callbacks.onError(`Failed to connect: ${error.message}`);
                    this.updateConnectionStatus('error');
                }
            }

            disconnect() {
                this._manualDisconnect = true;
                if (this.ws) {
                    this.ws.close();
                    this.ws = null;
                }
                this.stopAudio();
                this.stopVoiceInput();
                this.isConnected = false;
                this.isConnecting = false;
                this._sessionGreeted = false;
                this._pendingGreeting = null;
            }

            async startVoiceInput() {
                // Debounce: prevent rapid start/stop/start cycles that poison the session
                if (this._startingSession) return;
                if (Date.now() - (this._lastCallToggle || 0) < 2000) {
                    console.warn('[Session] Debounce: ignoring rapid call toggle');
                    return;
                }
                this._startingSession = true;
                this._lastCallToggle = Date.now();

                this._voiceActive = true;  // Mark call as active
                // In a call his words go to the assistant: listen mode is over, and its microphone just stays open.
                if (window.ModeSelector?.currentMode === 'listen') window.ModeSelector.select('normal');
                // A hold from before whose release never arrived would keep his words to itself.
                if (this._ear()?._pttHolding) window.PTTButton?._releaseMic();
                this._sessionGreeted = false;  // Reset so every new call gets a greeting
                // Generate new session ID for this call
                this.sessionId = `session_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
                window._activeSessionId = this.sessionId;
                console.log('New conversation session:', this.sessionId);

                const _parallelCallStart = window._activeProfileData?.conversation?.parallel_call_start !== false;

                // Show connecting/thinking state immediately so user sees feedback before any async work
                FaceModule.setMood('thinking');
                StatusModule.update('thinking', 'CONNECTING...');
                document.getElementById('thought-bubbles')?.classList.add('active');
                window.HaloSmokeFace?.setThinking(true);
                window.BigHeadFace?.setThinking(true);

                // In parallel-start mode (default), do NOT lock _ttsPlaying=true during
                // the 5-10s pre-audio greeting LLM+TTS wait: echo suppression activates
                // via onSpeaking() the instant audio actually starts playing, while users
                // can speak immediately on Call click. Legacy serial mode keeps the old
                // upfront guard for rollback safety (conversation.parallel_call_start=false).
                this._ttsPlaying = !_parallelCallStart;

                // Hard safety timeout: if _ttsPlaying stays true for 20s, force-clear it.
                // Prevents permanent muting if greeting hangs or errors silently.
                if (this._ttsGuardTimer) clearTimeout(this._ttsGuardTimer);
                if (this._ttsPlaying) {
                    this._ttsGuardTimer = setTimeout(() => {
                        if (this._ttsPlaying && this._voiceActive) {
                            console.warn('[STT] Hard timeout: _ttsPlaying stuck for 20s — force-clearing');
                            this._ttsPlaying = false;
                            if (this.stt?.resume) this.stt.resume();
                            this.callbacks.onListening();
                        }
                    }, 20000);
                }

                // Unlock AudioContext for iOS — MUST happen synchronously within the user
                // gesture call stack, before any await. iOS suspends AudioContext by default
                // and blocks async audio.play() calls that arrive via network responses.
                // AudioContext.resume() here "unlocks" it for all subsequent programmatic
                // audio playback in this session.
                try {
                    if (!this._audioCtx) {
                        this._audioCtx = new (window.AudioContext || window.webkitAudioContext)();
                        // Create analyser for audio-reactive faces (HaloSmokeFace etc.)
                        this._analyser = this._audioCtx.createAnalyser();
                        this._analyser.fftSize = 2048;
                        this._analyser.smoothingTimeConstant = 0.55;
                        this._analyser.minDecibels = -95;
                        this._analyser.maxDecibels = -12;
                        this._analyser.connect(this._audioCtx.destination);
                        window.audioAnalyser = this._analyser;
                    }
                    if (this._audioCtx.state === 'suspended') {
                        await this._audioCtx.resume();
                    }
                } catch (e) {
                    console.warn('[ClawdBot] AudioContext unlock failed:', e);
                    this._audioCtx = null;
                }

                // Stop wake word detector before starting STT (both use Web Speech API)
                if (window.wakeDetector && window.wakeDetector.isListening) {
                    window.wakeDetector.stop();
                    this.restartWakeAfter = true;
                } else if (this._pushWake?.takeOver()) {
                    // Push audio had paused it: this call now owns the restart.
                    this.restartWakeAfter = true;
                }

                // Set up STT callbacks BEFORE greeting so they're ready when STT starts
                // onListenFinal fires IMMEDIATELY when Groq returns a transcript chunk
                // — show user text right away so they know the system heard them.
                this.stt.onListenFinal = (text, { tail = false } = {}) => {
                    // tail: said before the reply began to sound, only written down now.
                    if ((this._ttsPlaying && !tail) || !text || !text.trim()) return;
                    if (this.stt._micMuted) return;  // PTT mode — ignore leaked transcripts
                    const heard = this._heard;
                    if (tail) {
                        if (!heard.kept && this._isOwnVoice(text)) return false;
                        heard.kept = `${heard.kept || ''} ${text.trim()}`.trim();
                        this._showHeard(text.trim());
                        return;
                    }
                    const ear = this._ear();
                    // Its own last words: out of it, and what follows is heard without them. A recogniser that does
                    // not say when it heard a word gets its answer when the sentence is complete.
                    if (!heard.shown && (this._quickEar() || ear.firstHeardAt) && this._isOwnVoice(text)) return false;
                    heard.text = `${heard.text} ${text.trim()}`.trim();
                    if (!heard.shown && this._isOwnVoice(heard.text)) return;
                    this._showHeard(heard.shown ? text.trim() : heard.text);
                    heard.shown = true;
                };

                this.stt.onResult = (transcript) => {
                    const { kept, shown: since } = this._heard;
                    const shown = since || !!kept;
                    this._heard = { text: '', shown: false };
                    if (kept && !since) {
                        // Words from before the reply, and behind them perhaps the reply's own last words.
                        const all = transcript.trim().split(/\s+/), n = kept.split(/\s+/).length;
                        const rest = all.slice(n).join(' ');
                        if (rest && this._isOwnVoice(rest)) transcript = all.slice(0, n).join(' ');
                        else if (rest) this._showHeard(rest);
                    }
                    // Ignore any results that arrive while TTS is playing (leftover audio)
                    if (this._ttsPlaying) {
                        if (this._holding() && !this._isOwnVoice(transcript)) this._queueAfterRun(transcript.trim(), { spoken: true, skipDisplay: shown });
                        else console.log('Ignoring transcript during TTS:', transcript);
                        return;
                    }
                    if (this.stt._micMuted) return;  // PTT mode — ignore leaked transcripts
                    if (transcript && transcript.trim()) {
                        if (!shown && this._isOwnVoice(transcript)) {
                            console.log('Own voice, not sent:', transcript);
                            if (this.stt.resume) this.stt.resume();
                            else this.stt.resetProcessing?.();
                            return;
                        }
                        if (!shown) this._showHeard(transcript.trim());
                        // Profile opt-in conversation.hold_speech_while_thinking: words
                        // spoken while a reply is still in flight are HELD and sent the
                        // moment that reply is finished (_flushHeldSpeech), instead of
                        // being dropped by the STT's isProcessing gate. Measured
                        // 2026-11-14: a 15-30 s "thinking" turn swallowed everything the
                        // owner said during it. The words are already on screen
                        // (onListenFinal); nothing is sent mid-turn, so a running turn
                        // is never steered or aborted by it. The same for everybody when the
                        // reply is written: its voice may still be on the way, and it is spoken first.
                        const voiceComes = this._textDoneReceived && this._hushed !== this._fetchAbortController && this._hearsWhileThinking();
                        if ((this._holdSpeechEnabled() || voiceComes) && this._fetchAbortController && !this._greetingInFlight) {
                            this._heldSpeech.push(transcript.trim());
                            if (!this._holdSpeechEnabled()) this._heldAtMost(45000);   // a slow voice takes 25 s for a piece
                            console.log(`🕒 Held while the agent is thinking: "${transcript.trim().substring(0, 60)}"`);
                            ActionConsole.addEntry('stt', 'Heard you — sending as soon as this reply finishes');
                            if (this.stt.resetProcessing) this.stt.resetProcessing();  // keep listening
                            return;
                        }
                        console.log('Voice input:', transcript);
                        this.sendMessage(transcript.trim(), { skipDisplay: true, spoken: true });
                        // Keep the mic open while the agent thinks (without this the
                        // STT is deaf until the reply's TTS ends). TTS still mutes it
                        // through onSpeaking → stt.mute(), exactly as before.
                        if (this._hearsWhileThinking() && this.stt.resetProcessing) this.stt.resetProcessing();
                    }
                };

                this._speechKind = null;
                this._speechErrors = [];
                this._speechNoted = false;
                this.stt.onError = (error) => this._onSpeechError(error);

                // Start mic/STT IMMEDIATELY in parallel with the greeting trigger instead
                // of blocking getUserMedia + Deepgram WS behind 12-17s of greeting LLM+TTS.
                // Echo suppression still engages via onSpeaking() -> stt.mute() the instant
                // greeting audio actually starts playing; before audio starts, the user can
                // speak right away (barge-in aborts the pending greeting cleanly).
                if (_parallelCallStart) {
                    const sttPromise = this.stt.start();
                    if (!this._sessionGreeted) {
                        this._sessionGreeted = true;
                        this._greetingInFlight = true;
                        this._sendGreetingTrigger()
                            .catch((err) => console.warn('[Session] Greeting trigger failed:', err))
                            .finally(() => { this._greetingInFlight = false; });
                    }
                    const sttStarted = await sttPromise;
                    if (!this._voiceActive) {
                        // User hung up while mic permission / WS handshake was pending. Listen mode may want it by now.
                        if (sttStarted && !this._wantsMic()) this._shutMic();
                        this._startingSession = false;
                        return;
                    }
                    if (sttStarted) {
                        console.log('Voice input started (parallel call start)');
                        ActionConsole.addEntry('stt', 'Microphone active — listening');
                        if (this._ttsPlaying || this.isPlaying || this.audioQueue.length > 0) {
                            // Greeting audio already started playing while STT was initializing:
                            // enforce echo mute until playback finishes.
                            if (this.stt.mute) this.stt.mute();
                            if (this.isPlaying && !this._ttsPlaying) {      // it began before the call
                                this._ttsPlaying = true;
                                this._guardMic();
                            }
                        } else if (!this.stt._micMuted) {
                            // Ready for immediate user speech (no TTS has played yet, so do NOT
                            // arm _ttsEchoCooldownUntil here).
                            this._ttsPlaying = false;
                            if (this._ttsGuardTimer) { clearTimeout(this._ttsGuardTimer); this._ttsGuardTimer = null; }
                            StatusModule.update('listening', 'LISTENING');
                            FaceModule.setMood('listening');
                            document.getElementById('thought-bubbles')?.classList.remove('active');
                            window.HaloSmokeFace?.setThinking(false);
                            window.BigHeadFace?.setThinking(false);
                        }
                    } else {
                        this._callWithoutMic();
                    }
                } else {
                    // Legacy serial rollback path (profile conversation.parallel_call_start=false)
                    if (!this._sessionGreeted) {
                        this._sessionGreeted = true;
                        await this._sendGreetingTrigger();
                    }

                    if (await this.stt.start()) {
                        console.log('Voice input started');
                        ActionConsole.addEntry('stt', 'Microphone active — listening');
                        if (!this.isPlaying && this.audioQueue.length === 0 && !this._fetchAbortController) {
                            this._ttsPlaying = false;
                            if (this._ttsGuardTimer) { clearTimeout(this._ttsGuardTimer); this._ttsGuardTimer = null; }
                            if (this.stt.resume) this.stt.resume();
                            this.callbacks.onListening();
                        }
                    } else {
                        console.log('Voice input not started (likely muted by user — text input still works)');
                        ActionConsole.addEntry('system', 'Mic is muted — text input active');
                    }
                }
                this._startingSession = false;
            }

            _callWithoutMic() {
                const stt = this.stt;
                if (window.PTTButton?.pttMode || stt?._micMuted || stt?._fallback?._micMuted) {
                    console.log('Voice input not started (muted by push-to-talk, text input still works)');
                    ActionConsole.addEntry('system', 'Mic is muted — text input active');
                    if (!this._fetchAbortController && !this.isPlaying) {
                        StatusModule.update('idle', 'READY');
                        FaceModule.setMood('neutral');
                        document.getElementById('thought-bubbles')?.classList.remove('active');
                        window.HaloSmokeFace?.setThinking(false);
                        window.BigHeadFace?.setThinking(false);
                    }
                    return;
                }
                if (window.wakeDetector?._micPermissionGranted === false) this.restartWakeAfter = false;
                this.callbacks.onMicProblem?.(this._speechKind || 'unknown');
            }

            // The speech provider reports trouble. The recognizer is never destroyed or made anew here.
            _onSpeechError(error) {
                console.error('STT error:', error);
                const stt = this.stt;
                const kind = this._micKind(error);
                // One piece of speech could not be written down (listening goes on), or start() is about to answer false for it.
                if (!kind && error !== 'network') return;
                this._speechKind = kind || this._speechKind;
                const now = this._micErrorAt = Date.now(), holding = this._holding();
                if (stt?.isListening && !holding) {
                    this._speechErrors = (this._speechErrors || []).filter((t) => now - t < 6000).concat(now);
                    if (this._speechErrors.length < 3 || now - this._speechErrors[0] < 2500) return;
                    this._speechErrors = [];
                }
                if (kind && !holding && (stt?.isListening || this._voiceActive)) {
                    this._keepTrying(kind);
                } else if (kind) {
                    this.callbacks.onMicProblem?.(kind);
                } else if (!this._speechNoted) {
                    this._speechNoted = true;   // once per call; it keeps trying by itself
                    this._sayMicTrouble('network');
                }
            }

            _micKind(error) {
                const name = typeof error === 'string' ? error : (error && error.name) || '';
                return { 'not-allowed': 'refused', NotAllowedError: 'refused', PermissionDeniedError: 'refused', SecurityError: 'refused',
                    'no-device': 'missing', 'audio-capture': 'missing', NotFoundError: 'missing', DevicesNotFoundError: 'missing', OverconstrainedError: 'missing',
                    NotReadableError: 'taken', TrackStartError: 'taken', AbortError: 'taken',
                    'service-not-allowed': 'service', 'language-not-supported': 'service' }[name] || null;
            }

            // He cannot be heard: the same words as ever, for each kind.
            _sayMicTrouble(kind) {
                if (kind === 'refused') {
                    this.callbacks.onError('Microphone access denied');
                    this.addSystemMessage('Microphone access denied — check browser permissions');
                } else if (kind === 'missing') {
                    this.callbacks.onError('No microphone found');
                    this.addSystemMessage('No microphone detected — plug in a mic and try again');
                } else if (['network', 'service', 'unsupported'].includes(kind)) {
                    this.callbacks.onError('Speech recognition unavailable');
                    this.addSystemMessage('Speech recognition unavailable — check internet connection');
                } else {
                    console.warn('The microphone did not open:', kind);      // nothing new on the screen
                }
            }

            // The microphone is gone while a call or listen mode is on. Both go on, and so do the tries: the recogniser's own,
            // or _openMic. He is told once what is wrong.
            _keepTrying(kind) {
                if (this._micTrouble?.kind === kind) return;
                const trouble = this._micTrouble = { kind, reason: kind };
                if (!this._micWatch) this._micWatch = setInterval(() => this._lookAtMic(), 1000);
                if (this._micTrouble === trouble) this.callbacks.onMicProblem?.(trouble.reason, true);
            }

            _lookAtMic() {
                const ear = this._ear();
                const open = (ear?._running ?? ear?.isListening) && Date.now() - this._micErrorAt > 2000;
                if (this._wantsMic() && !open) {
                    if (!this.stt.isListening && this._micTrouble?.reason !== 'refused') this._openMic();
                    return;
                }
                clearInterval(this._micWatch);
                this._micWatch = this._micTrouble = null;
            }

            _wantsMic() {
                return !!(this._voiceActive || window.ModeSelector?.currentMode === 'listen') && !window.PTTButton?.pttMode;
            }

            async _openMic(first = false) {
                const stt = this.stt;
                let ok;
                if (!this._sttEarly && this._wantsMic() && !stt.isListening && !this._openingMic) {
                    this._openingMic = true;
                    ok = await stt.start().catch(() => false);
                    this._openingMic = false;
                    if (ok && !this._wantsMic()) return this._shutMic();
                    if (!ok && !first && this._wantsMic() && !this._micTrouble) this._keepTrying('unknown');
                }
                if (this._ttsPlaying) {
                    if (this._voiceActive || this._soundsFor()) {
                        stt.mute?.();
                        if (!this._ttsGuardTimer) this._guardMic();
                    } else this._guardMic(0);
                }
                return ok;
            }

            _shutMic() {
                this.stt.stop();
                if (window.PTTButton?.pttMode) this.stt.pttMute?.();
            }

            _wakeAgain() {
                if (!this.restartWakeAfter || !window.wakeDetector?.isSupported()) return;
                if (this._voiceActive || window.ModeSelector?.currentMode === 'listen') return;
                if (window.PTTButton?.pttMode) window.PTTButton._wakeWasRunning = true;
                else if (!window.wakeDetector.isListening) window.wakeDetector.start();
                this.restartWakeAfter = false;
            }

            watchSpeech() {
                if (this.stt) this.stt.onError = (error) => this._onSpeechError(error);
            }

            _showHeard(text) {
                this.displayMessage('user', text);
                this.callbacks.onMessage('user', text);
                TranscriptPanel.addMessage('user', text.trim());
                FaceModule.setMood('thinking');
                StatusModule.update('thinking', 'THINKING');
                TranscriptPanel.showThinking();
                document.getElementById('thought-bubbles')?.classList.add('active');
                window.HaloSmokeFace?.setThinking(true);
                window.BigHeadFace?.setThinking(true);
            }

            /**
             * Post-TTS echo cooldown window (ms).
             * DeepgramStreamingSTT mutes its PCM audio pipeline during TTS playback and
             * uses server-side VAD/browser AEC (no Chrome SpeechRecognition buffered-result
             * lag), so 600ms suffices vs 2500ms required for Chrome WebSpeech (issue #78).
             * Profile override: stt.tts_echo_cooldown_ms.
             */
            _ear() {
                return this.stt?._usingFallback && this.stt._fallback ? this.stt._fallback : this.stt;
            }

            _quickEar() {
                return typeof this._ear()?.heardAt === 'number';
            }

            _isOwnVoice(text) {
                const over = this._voiceOverAt !== null && this._voiceOverAt <= (this._heldAt || 0);
                if (this._holding() && (over || !this._ttsPlaying)) return false;
                const ear = this._ear();
                const after = this._voiceOverAt === null ? 0 : (ear.heardAt || ear.firstHeardAt || Date.now()) - this._voiceOverAt;
                const echo = this._getTtsEchoCooldownMs();
                const more = this._quickEar() ? Math.max(0, echo - 1000) : 0;
                return isOwnVoice(text, this._said, after - more, echo - more);
            }

            _holding() {
                const ear = this._ear();
                return !!(ear?._pttHolding || ear?._pttFlushing);
            }

            _soundHeld() {
                return !!((this.currentSource || this._pcmActiveCount) && this._audioCtx && this._audioCtx.state !== 'running');
            }

            _soundsFor() {
                if (!this.isPlaying || this._voiceOverAt !== null) return 0;
                if (this._soundHeld()) return Infinity;
                if (this._audioCtx && this._audioCtx.state !== 'running') return 0;
                return Math.max(0, this._voiceLeft() + this._speakerLag());
            }

            _voiceLasts(ms, clock = () => Date.now()) {
                const was = this._voiceLeft(), at = Date.now(), end = clock() + ms;
                this._voiceLeft = () => end - clock();
                if (was > 0 && was < Infinity) {
                    this._voiceLook.left += ms - was;
                    this._voiceBy += ms - was;
                } else {
                    this._voiceLook = { at, left: ms };
                    this._voiceBy = at + ms + 20000;
                }
            }

            _clockGoes() {
                const at = Date.now(), left = this._voiceLeft(), { at: before, left: was } = this._voiceLook;
                if (at - before >= 1000) {
                    this._voiceLook = { at, left };
                    if (was - left < 1) return false;
                    if (was - left > (at - before) * 0.9) this._voiceBy = at + left + 20000;
                }
                return at < this._voiceBy;
            }

            _guardMic(ms = 20000) {
                clearTimeout(this._ttsGuardTimer);
                this._ttsGuardTimer = setTimeout(() => {
                    this._ttsGuardTimer = null;
                    if (!this._ttsPlaying) return;
                    const left = this._soundsFor(), sounds = left > 0 && left < Infinity;
                    if (sounds && this._clockGoes()) return this._guardMic(Math.max(50, Math.min(left, 20000)));
                    if (!this._voiceActive && window.ModeSelector?.currentMode !== 'listen') return;
                    if (sounds || this._soundHeld()) this.stopAudio();
                    console.warn('[STT] Nothing sounds, and the microphone is still shut: opening it');
                    this._ttsPlaying = false;
                    this.stt?.resume?.();
                    this.callbacks.onListening();
                }, Math.max(0, Math.min(ms, this._voiceBy - Date.now())));
            }

            _speakerLag() {
                return Math.min(1000, Math.round((this._audioCtx?.outputLatency || 0) * 1000));
            }

            _voiceEnds(at = Date.now() + Math.min(0, this._voiceLeft())) {
                if (this._voiceOverAt === null) this._voiceOverAt = at + this._speakerLag();
            }

            _getTtsEchoCooldownMs() {
                const override = window._activeProfileData?.stt?.tts_echo_cooldown_ms;
                if (typeof override === 'number' && Number.isFinite(override) && override >= 0) {
                    return override;
                }
                const stt = this.stt;
                const isDeepgramStreaming = !!(
                    stt
                    && !stt._usingFallback
                    && (typeof DeepgramStreamingSTT !== 'undefined'
                        ? stt instanceof DeepgramStreamingSTT
                        : stt.constructor?.name === 'DeepgramStreamingSTT')
                );
                return isDeepgramStreaming ? 600 : this._quickEar() ? 1000 : 2500;
            }

            stopVoiceInput() {
                const wasInCall = this._voiceActive;
                this._startingSession = false;
                this._voiceActive = false;  // Mark call as ended — prevents safety-net restart
                this._greetingInFlight = false;
                window._sleepAfterResponse = false;   // no conversation left to put to sleep
                if (wasInCall) this.dropWaiting('the call had ended', true);  // speech is never sent after hang-up
                this._heldSpeech = [];
                this._ttsPlaying = false;
                if (this._ttsGuardTimer) { clearTimeout(this._ttsGuardTimer); this._ttsGuardTimer = null; }
                // Abort any in-flight fetch so streaming stops immediately
                if (this._fetchAbortController) {
                    this._abortReason = 'stop';
                    this._fetchAbortController.abort();
                    this._fetchAbortController = null;
                    // Tell server to abort the openclaw run (fire-and-forget)
                    console.warn('⛔ ABORT source: stopVoiceInput');
                    fetch(`${this.config.serverUrl}${convPath('abort')}`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ source: 'stopVoiceInput' }),
                    }).catch(() => {});
                }
                this.stopAudio();
                if (this.stt) {
                    this.stt.stop();
                    console.log('Voice input stopped');
                }

                if (this._micWatch) this._lookAtMic();
                this._openMic();
                this._wakeAgain();
            }

            handleMessage(data) {
                switch (data.type) {
                    case 'connected':
                        this.addSystemMessage(`Clawdbot session started: ${data.sessionId || 'main'}`);
                        break;

                    case 'assistant_message':
                        // Ignore - responses handled via HTTP in sendMessage()
                        // WebSocket receives duplicate from Gateway session broadcast
                        console.log('Clawdbot WS: ignoring duplicate assistant_message');
                        break;

                    case 'proactive_message':
                        // Agent-initiated push — a background sub-agent finished
                        // AFTER the original turn ended. Server pre-generated TTS.
                        if (isNewProactivePush(data.id)) {
                            // A sender that asked is told whether its words were heard.
                            if (data.ack) data.heard = (ok, why) => window._pushChannel?.ack(data.id, ok ? { ok } : { ok, why });
                            this._handleProactiveMessage(data);
                        }
                        // Music tags ("play it", sent later). The server marks each window: "music"
                        // runs the tags here, "quiet" stops (a "stop", or another window has taken over).
                        // A frame that waited out a voice turn is up to two minutes old; one older
                        // than that reached a laptop that had been asleep.
                        if ((data.music || data.quiet) && isNewMusicPush(data.id)
                            && !window._pushChannel?.isLate(data.ts, 180)) {
                            runMusicTags(data.music ? data.text : '[MUSIC_STOP]', { announce: true });
                        }
                        break;

                    case 'app_control':
                        // An agent acts in this window from outside (a voice room): the
                        // server picked this one window and waits for what really happened.
                        if (isNewProactivePush(data.id) && !window._pushChannel?.isLate(data.ts)) this._handleAppControl(data);
                        break;

                    case 'song_job':
                        window.sunoModule?.jobs?.onFrame(data);
                        break;

                    case 'keepalive':
                        // Server idle ping keeping the push channel open through
                        // proxy timeouts. Nothing to do.
                        break;

                    case 'text_delta':
                        // Streaming text update (optional)
                        if (data.delta) {
                            this.appendTextDelta(data.delta);
                        }
                        break;

                    case 'error':
                        // CLIENT-FACING RULE (Mike 2026-06-28): never dump a raw gateway
                        // message (e.g. "weekly limit"/"overloaded") into the visible chat.
                        // Show at most a neutral reconnecting line; raw detail to devtools only.
                        console.warn('Clawdbot WS error:', data.message || 'Unknown error');
                        this.addSystemMessage('One moment — reconnecting…');
                        this.callbacks.onError(data.message || 'Unknown error');
                        break;

                    default:
                        console.log('Clawdbot: Unknown message type:', data.type);
                }
            }

            async _handleAppControl(data) {
                let reload = false;
                const result = await runAppControl(data.text, {
                    reload: () => { reload = true; },
                    inCall: () => { const mm = window.ModeManager, cm = mm?.clawdbotMode, ptt = window.PTTButton; return !!(mm?.inCall() || cm?.stt?.isListening || cm?._startingSession || ptt?._holding || ptt?._standalone); },
                    canvas: window.CanvasControl,
                    canvasSrc: () => document.getElementById('canvas-iframe')?.src || '',
                    openUrl: (url) => openCanvasUrlTag(`[CANVAS_URL:${url}]`),
                    touched: () => navigator.userActivation?.hasBeenActive === true,
                    menu: window.CanvasMenu,
                    music: window.musicPlayer,
                    character,
                    voice: outsideVoice(),
                    syncPages: () => fetch(`${this.config.serverUrl}/api/canvas/manifest/sync`, { method: 'POST' }),
                });
                ActionConsole.addEntry('system', [result.note, result.why].filter(Boolean).join('; '));
                window._pushChannel?.ack(data.id, result);
                if (reload) setTimeout(() => window.location.reload(), 600);      // the answer leaves first
            }

            // data.heard(ok, why), when asked for: once the voice has started, or once it is clear it will not now.
            async _handleProactiveMessage(data) {
                const rawText = data.text || '';
                if (!rawText.trim()) {
                    data.heard?.(false, 'the message has no words');
                    return;
                }
                console.log('📣 Proactive message from agent:', rawText.substring(0, 120));
                ActionConsole.addEntry('system', '✅ Background task complete — agent update');

                // Dispatch [CANVAS:page] / [CANVAS_MENU] tags (mirrors the HTTP
                // stream handler — proactive pushes must open pages the same way)
                const canvasMatch = rawText.match(/\[CANVAS:([^\]]+)\]/i);
                if (canvasMatch) {
                    const pageName = canvasMatch[1].trim();
                    ActionConsole.addEntry('system', `Canvas: opening ${pageName}`);
                    AgentActivityChip.handleTag('canvas', pageName);
                    try {
                        await fetch(`${this.config.serverUrl}/api/canvas/manifest/sync`, { method: 'POST' });
                        await window.CanvasMenu?.loadManifest();
                    } catch (e) { console.warn('[Canvas] manifest sync failed:', e); }
                    CanvasControl.showPage?.(pageName);
                } else if (/\[CANVAS_CLOSE\]/i.test(rawText)) {
                    AgentActivityChip.handleTag('canvas_close');
                    CanvasControl.hide?.();
                } else if (/\[CANVAS_MENU\]/i.test(rawText)) {
                    AgentActivityChip.handleTag('canvas_menu');
                    CanvasControl.showMenu?.() || document.getElementById('canvas-menu-button')?.click();
                }
                // [CANVAS_URL:...] (e.g. a YouTube embed after the owner texted the agent):
                // the same handler as the reply path. Opens whether or not the push carries
                // audio (a profile with speak_unprompted=false gets text only).
                openCanvasUrlTag(rawText, { chip: true });
                window.ConnectorsMenu?.showConnectorTag?.(rawText);   // [CONNECTOR:id]: a connector draft is ready
                // [BROWSE:url] / [BROWSE_ACTION:{...}] — same handlers as the reply path.
                openBrowseTag(rawText, { serverUrl: this.config.serverUrl });
                runBrowseActionTags(rawText, { serverUrl: this.config.serverUrl });

                // Dispatch canvas-action tags, then strip ALL tags for display
                window.__canvasAction?.dispatchFrom(rawText);
                let clean = (window.__canvasAction?.strip(rawText) ?? rawText);
                clean = clean.replace(/\[[A-Z_]+(?::[^\]]*)?\]/g, '').trim();
                if (clean) {
                    this.displayMessage('assistant', clean);
                    this.callbacks.onMessage('assistant', clean);
                    window.TranscriptPanel?.addMessage('assistant', clean);
                }

                // Play the server-generated TTS through the normal audio queue
                // (respects text mode, mic muting, ducking via onSpeaking).
                // Outside a call the wake-word detector is the only listener, so it
                // is stopped for the playback and started again when the queue
                // drains (playNextAudio) or is stopped (stopAudio).
                if (data.audio) {
                    this._said = clean;
                    const wakePaused = this._pushWakeGuard().pause();
                    let queued = false;
                    try {
                        this.playAudio(data.audio, data.audio_format || 'wav', undefined, data.heard, data);
                        queued = this.isPlaying || this.audioQueue.length > 0;
                    } finally {
                        // Nothing will play (text mode, a throw): restore it now.
                        if (wakePaused && !queued) this._pushWake.resume();
                    }
                } else if (data.text_only && clean) {
                    data.heard?.(true, 'shown as text');
                } else {
                    data.heard?.(false, 'no voice came with the words: they are on the screen only');
                }
            }

            _pushWakeGuard() {
                if (!this._pushWake) {
                    this._pushWake = new PushWakeGuard({
                        getDetector: () => window.wakeDetector,
                        // Any open call owns the detector: this mode's, a Hume EVI
                        // call, or a VoiceConversation call.
                        inCall: () => !!(this._voiceActive || this._startingSession
                            || window.ModeManager?.humeAdapter?.isConnected
                            || window.ModeManager?.humeAdapter?.isConnecting
                            || window._voiceConversation?.isConnected),
                        pttActive: () => !!window.PTTButton?.pttMode,
                        // PTT keeps wake word off; let PTT-off restore it.
                        onPttTakeover: () => { if (window.PTTButton) window.PTTButton._wakeWasRunning = true; },
                        log: (msg) => console.log(`[push] ${msg}`),
                    });
                }
                return this._pushWake;
            }

            // Messages that must wait for the reply in flight (an attached image, or an
            // interjection the server could not deliver). Sent one per finished turn, in
            // order, once the stream is closed and the reply has stopped playing (sending
            // earlier would cut the reply's audio). Shown on screen when queued.
            _queueAfterRun(text, opts = {}) {
                if (!opts.skipDisplay) {
                    this.displayMessage('user', text);
                    this.callbacks.onMessage('user', text);
                    TranscriptPanel.addMessage('user', text, { imageUrl: opts.imageUrl || null });
                }
                (this._afterRun = this._afterRun || []).push({ text, opts: { ...opts, skipDisplay: true }, at: Date.now() });
                ActionConsole.addEntry('system', `Sends when this reply finishes: "${text.substring(0, 60)}"`);
                console.log(`🕒 Queued for after the current reply: "${text.substring(0, 60)}"`);
                this._flushAfterRun();
            }

            // A busy turn keeps the words: they wait, then queue and go again shortly.
            // Up to three waits (5s, 15s, 30s); a hang-up while waiting drops what was spoken.
            _retryBusy(text, opts) {
                const n = opts._busyCount || 0;
                if (n >= 3 || text.startsWith('__')) return false;
                const ms = n === 0 ? 5000 : n === 1 ? 15000 : 30000;
                const droppedSince = this._waitTicket(opts.spoken);
                setTimeout(() => {
                    const gone = droppedSince();
                    if (gone) return TranscriptPanel.markNotSent(text, `not sent, ${gone}`);
                    this._queueAfterRun(text, { ...opts, _busyCount: n + 1, skipDisplay: true });
                }, ms);
                return true;
            }

            // A ticket for a message that is on its way (at /interject, or waiting for a retry).
            // Ask it later: the reason it must not be sent any more, or null.
            _waitTicket(spoken) {
                const changes = this._changes || 0, hangups = this._hangups || 0;
                return () => {
                    if (changes !== (this._changes || 0)) return this._changedWhy;
                    return spoken && hangups !== (this._hangups || 0) ? 'the call had ended' : null;
                };
            }

            // Drop what waits to be sent, answers still on their way included, and say so at each
            // message. A hang-up drops only what was spoken; a change of agent or session, all of it.
            dropWaiting(why, onlySpoken = false) {
                if (onlySpoken) this._hangups = (this._hangups || 0) + 1;
                else { this._changes = (this._changes || 0) + 1; this._changedWhy = why; }
                const dropped = [];
                this._afterRun = (this._afterRun || []).filter((w) => {
                    if (onlySpoken && !w.opts.spoken) return true;
                    dropped.push(w.text);
                    return false;
                });
                // Speech held while the agent was thinking has not left either.
                dropped.push(...(this._heldSpeech || []));
                this._heldSpeech = [];
                if (!this._afterRun.length && this._afterRunTimer) {
                    clearTimeout(this._afterRunTimer);
                    this._afterRunTimer = null;
                }
                dropped.forEach((text) => TranscriptPanel.markNotSent(text, `not sent, ${why}`));
                if (dropped.length) ActionConsole.addEntry('system', `Not sent, ${why}: ${dropped.length} waiting message(s)`);
            }

            // The one way the agent or the session is changed. `request` does it and answers whether
            // it worked. Nothing that waits is sent while it runs; only a change that worked drops it.
            async changeTarget(why, request, agentId = null) {
                if (agentId && agentId === (this._agentNow || window._activeProfileData?.id)) return request();
                this._changing = (this._changing || 0) + 1;
                let ok = false;
                try {
                    ok = await request();
                    return ok;
                } finally {
                    this._changing--;
                    // Not worked: the queue's own timer sends what waited.
                    if (ok) {
                        if (agentId) this._agentNow = agentId;
                        this.dropWaiting(why);
                    }
                }
            }

            _flushAfterRun() {
                if (this._afterRunTimer) { clearTimeout(this._afterRunTimer); this._afterRunTimer = null; }
                if (!this._afterRun || this._afterRun.length === 0) return;
                const busy = this._fetchAbortController || this._sending;
                // Reply audio still playing: wait for it, but never more than 60 s.
                const speaking = (this._ttsPlaying || this.isPlaying || (this.audioQueue && this.audioQueue.length > 0))
                    && (Date.now() - this._afterRun[0].at < 60000);
                if (this._changing || busy || speaking) {
                    this._afterRunTimer = setTimeout(() => this._flushAfterRun(), 300);
                    return;
                }
                const next = this._afterRun.shift();
                this.sendMessage(next.text, next.opts);
                if (this._afterRun.length) this._afterRunTimer = setTimeout(() => this._flushAfterRun(), 300);
            }

            async sendMessage(text, opts = {}) {
                if (!text || !text.trim()) return;
                if (opts.spoken && this._speechNoted) this._speechNoted = false;
                // Unlock Web Audio on the user's send gesture so typed-chat TTS plays
                // through the normal speaker path even when a voice call isn't active.
                this._unlockAudio();

                // The agent or session is being changed: who would get this is not settled yet.
                if (this._changing && !text.startsWith('__session_start__')) {
                    this._queueAfterRun(text, opts);
                    return;
                }

                // ── Interrupt vs Steer ─────────────────────────────────────
                // When a new message arrives while a request is in-flight:
                //   • TTS playing → ABORT  (stop spoken output, kill run, fresh start)
                //   • Agent working silently (tools/subagents) → STEER
                //     Send the message fire-and-forget; openclaw injects it at the
                //     next tool boundary (messages.queue.mode=steer).  The existing
                //     streaming fetch continues receiving the steered output.
                if (this._fetchAbortController) {
                    if (this._textDoneReceived) {
                        // Race-window guard: the server has already emitted text_done,
                        // meaning the agent's turn is effectively over — the fetch is
                        // just flushing tail events (metrics, TTS). Interjecting here
                        // would steer into a closed openclaw turn (active_run still
                        // set) and poison the session. Treat this as a fresh message
                        // instead: abort the tail, then fall through to the normal
                        // sendMessage path.
                        console.warn(`↩ POST-TEXT_DONE message — treating as fresh request: "${text.substring(0,30)}"`);
                        this._abortReason = 'user';
                        this._fetchAbortController.abort();
                        this._fetchAbortController = null;
                        fetch(`${this.config.serverUrl}${convPath('abort')}`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ source: 'post-text_done-refresh', text: text.substring(0, 50) }),
                        }).catch(() => {});
                        this.stopAudio();
                    } else if (this._greetingInFlight && !text.startsWith('__session_start__')) {
                        // User spoke right after clicking Call while the greeting was still
                        // generating: abort the greeting cleanly and handle the user's real
                        // utterance immediately instead of interjecting into __session_start__.
                        console.log(`⚡ Barge-in during greeting — sending user message: "${text.substring(0, 40)}"`);
                        this._greetingInFlight = false;
                        this._abortReason = 'greeting-barge-in';
                        this._fetchAbortController.abort();
                        this._fetchAbortController = null;
                        fetch(`${this.config.serverUrl}${convPath('abort')}`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ source: 'greeting-barge-in', text: text.substring(0, 50) }),
                        }).catch(() => {});
                        this.stopAudio();
                    } else if (this._ttsPlaying) {
                        // Agent already responded, TTS playing → ABORT
                        this._abortReason = 'user';
                        this._fetchAbortController.abort();
                        this._fetchAbortController = null;
                        console.warn(`⛔ ABORT source: ClawdbotMode.sendMessage (TTS playing, new msg: "${text.substring(0,30)}")`);
                        fetch(`${this.config.serverUrl}${convPath('abort')}`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ source: 'clawdbot-sendMessage', text: text.substring(0, 50) }),
                        }).catch(() => {});
                        this.stopAudio();
                    } else if (opts.image_path) {
                        // A message carrying an attached image never goes through /interject:
                        // that endpoint takes text only (no image_path, so no vision read), and
                        // a gateway that cannot steer (comms-brain, every tenant since 2026-12-04)
                        // dropped it outright. It waits for the reply in flight, then goes as
                        // its own turn with the image.
                        this._queueAfterRun(text, opts);
                        return;
                    } else {
                        // Agent working silently → INTERJECT (smart routing)
                        // Server classifies as context/steer/fast_lane and routes accordingly
                        console.log(`🔀 INTERJECT: "${text.substring(0,50)}" into active run`);
                        const droppedSince = this._waitTicket(opts.spoken);
                        fetch(`${this.config.serverUrl}${convPath('interject')}`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ message: text, source: 'clawdbot-sendMessage' }),
                        }).then(async r => {
                            if (r.ok !== false) return r.json();
                            // Refused (4xx): it did not reach the turn. Any other failure: nobody can tell.
                            if (r.status >= 400 && r.status < 500) return { delivered: false };
                            throw new Error(`interject ${r.status}`);
                        }).then(data => {
                            // Hung up (spoken words) or agent/session changed since: not sent, and shown so.
                            const gone = data && data.delivered === false && droppedSince();
                            if (gone) return TranscriptPanel.markNotSent(text, `not sent, ${gone}`);
                            // delivered:false = the server could not hand it to the running
                            // turn (the gateway has no steer). It used to answer "queued" and
                            // the words were lost (test-dev 2026-12-05 16:36Z). Send it as the
                            // next turn instead; it is already on screen.
                            if (data && data.delivered === false) {
                                this._queueAfterRun(text, { ...opts, skipDisplay: true });
                                return;
                            }
                            this._hushed = null;   // the answer to it comes in the reply that is running: he hears it
                            const lane = data.lane || 'context';
                            const labels = { context: 'Note', steer: 'Steering', fast_lane: 'Quick' };
                            ActionConsole.addEntry('system', `${labels[lane]}: "${text.substring(0, 60)}"`);
                            console.log(`🔀 INTERJECT result: lane=${lane} action=${data.action}`);
                            // Fast lane responses come with text — display + TTS them.
                            // Strip + dispatch action tags (parseActionTags never existed —
                            // orphan call threw a swallowed TypeError and rendered raw tags. 2026-07-02)
                            if (lane === 'fast_lane' && data.response) {
                                const clean = (window.__canvasAction?.strip(data.response) ?? data.response).trim();
                                this.displayMessage('assistant', clean);
                                this.callbacks.onMessage('assistant', clean);
                                TranscriptPanel.addMessage('assistant', clean);
                                window.__canvasAction?.dispatchFrom(data.response);
                            }
                        }).catch(() => {
                            // Not sent once more by itself: it may have arrived.
                            ActionConsole.addEntry('system', `May not have arrived: "${text.substring(0, 60)}"`);
                            TranscriptPanel.markNotSent(text, 'may not have arrived, please say it again');
                        });
                        // Show the user's message in transcript
                        if (!opts.skipDisplay) {
                            this.displayMessage('user', text);
                            this.callbacks.onMessage('user', text);
                            TranscriptPanel.addMessage('user', text, { imageUrl: opts.imageUrl || null });
                        }
                        // Return early — the existing streaming response will receive
                        // the steered/queued output.  Do NOT abort fetch or start a new one.
                        return;
                    }
                } else if (text !== '__session_start__' || !this._wordsHeld) {
                    // The touch that lets blocked words play may start a call: its greeting queues behind them.
                    this.stopAudio();
                }

                // Wait for previous send to finish unwinding after abort
                if (this._sending) {
                    await new Promise(r => setTimeout(r, 150));
                }
                if (this._sending) {
                    console.warn('sendMessage: previous send still unwinding, forcing reset');
                    this._sending = false;
                }
                this._sending = true;

                // System trigger messages are invisible to the user
                const isSystemTrigger = text.startsWith('__session_start__');
                if (!isSystemTrigger && !opts.skipDisplay) {
                    this.displayMessage('user', text);
                    this.callbacks.onMessage('user', text);
                    TranscriptPanel.addMessage('user', text, { imageUrl: opts.imageUrl || null });
                }

                // Show thinking state while waiting for response
                FaceModule.setMood('thinking');
                StatusModule.update('thinking', 'THINKING');
                TranscriptPanel.showThinking();
                document.getElementById('thought-bubbles')?.classList.add('active');
                window.HaloSmokeFace?.setThinking(true);
                window.BigHeadFace?.setThinking(true);

                ActionConsole.addEntry('chat', `Sent: "${text.substring(0, 80)}${text.length > 80 ? '...' : ''}"`);
                window._canvasErrorBuffer = []; // clear after send

                let messageToSend = text.trim();

                // Send via HTTP POST - server connects to Gateway, generates TTS, returns response
                let _inactivityTimer = null;  // declared here so finally block can clear it
                let _localAbortController = null;  // declared here so the finally block can compare it (FE-6)
                // accepted: the server has begun to answer. over: it said how the turn ended (an answer, an
                // error, nothing to say, an answer that comes later). A stream that stops before that broke off.
                const turn = { accepted: false, over: false };
                try {
                    const provider = window.providerManager?.selectedProvider || 'groq';
                    const voice = window.providerManager?.currentVoice || 'autumn';
                    const uiContext = this.getUIContext();

                    const gatewayAgentId = (window._gatewayState.gateway_agent_id || '') || null;
                    // Capture this stream's own controller in the closure so the finally
                    // block only clears the shared slot if it STILL belongs to this stream
                    // (FE-6). Otherwise a slow finally can null a newer send's controller,
                    // and the next interrupt starts a second concurrent stream.
                    _localAbortController = new AbortController();
                    this._fetchAbortController = _localAbortController;
                    // FE-9: a new user turn starts here — reset duplicate-response
                    // suppression so an identical short reply ("Done.", "Yes.") in a
                    // LATER turn is not silently swallowed. Suppression stays effective
                    // within this same turn (text_done sets _lastResponse below).
                    this._lastResponse = null;
                    this._textDoneReceived = false;  // new stream — reset the race-window guard
                    this._streamingResponseActive = true;  // stream open — TTS chunks may arrive with long gaps; see constructor note
                    const response = await fetch(`${this.config.serverUrl}/api/conversation?stream=1`, {
                        method: 'POST',
                        signal: this._fetchAbortController.signal,
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            message: messageToSend,
                            // Input source is independent of whether the reply plays audio.
                            lane: opts.spoken ? 'voice' : (opts.inputLane ?? null),
                            tts_provider: provider,
                            voice: voice,
                            session_id: this.sessionId,
                            ui_context: uiContext,
                            identified_person: window.cameraModule?.currentIdentity || null,
                            ...(gatewayAgentId ? { agent_id: gatewayAgentId } : {}),
                            ...(window._maxResponseChars ? { max_response_chars: window._maxResponseChars } : {}),
                            ...(opts.image_path ? { image_path: opts.image_path } : {}),
                            // Not asked for by the user (untagged canvas auto-speak): the server
                            // shows it as text only when the profile sets speak_unprompted=false.
                            ...(opts.unprompted ? { unprompted: true } : {}),
                            // Sent again after "busy": these words are already in the server's log.
                            ...(opts._busyCount ? { busy_resend: true } : {}),
                            ...(window.TranscriptPanel?.textMode ? { skip_tts: true } : {}),
                            // Advertise raw PCM WebAudio chunk streaming support (rollback: voice.pcm_stream=false)
                            ...(window._activeProfileData?.voice?.pcm_stream !== false ? { pcm_stream: true } : {})
                        })
                    });

                    if (!response.ok) {
                        const apiErr = new Error(`API error: ${response.status}`);
                        apiErr.status = response.status;
                        throw apiErr;
                    }
                    turn.accepted = true;
                    {
                        const _gwId = (window._gatewayState.gateway_id || '') || 'openclaw';
                        const _gwLabel = _gwId === 'hermes' ? 'Hermes' :
                                         _gwId === 'openclaw' ? 'OpenClaw' :
                                         _gwId;
                        ActionConsole.addEntry('system', `Connected to ${_gwLabel} gateway — waiting for agent...`);
                    }

                    // Stream mode: read NDJSON lines with real-time deltas
                    const reader = response.body.getReader();
                    const decoder = new TextDecoder();
                    let buffer = '';

                    // Inactivity timeout: abort if no data received for this long.
                    // MUST be >= the server-side run budget (openclaw gateway
                    // timeout = 300s) so the client never gives up before the
                    // server does — otherwise long silent work (subagent spawns,
                    // batch ops) gets cut at the client and shows a false
                    // "stream timed out". Heartbeats normally arrive every 5-10s
                    // and reset this; 300s is the hard backstop matching the server.
                    // _inactivityTimer declared in outer scope so finally{} can clear it
                    const INACTIVITY_TIMEOUT_MS = 300000;
                    const _resetInactivity = () => {
                        if (_inactivityTimer) clearTimeout(_inactivityTimer);
                        _inactivityTimer = setTimeout(() => {
                            console.warn(`[Stream] No data for ${INACTIVITY_TIMEOUT_MS / 1000}s — aborting`);
                            this._abortReason = 'inactivity';
                            this._fetchAbortController?.abort();
                        }, INACTIVITY_TIMEOUT_MS);
                    };
                    _resetInactivity();
                    let streamingText = '';  // Accumulate delta text
                    let firstDeltaReceived = false;
                    let streamingMsgEl = null;  // Reference to the streaming message element
                    let canvasCommandsProcessed = new Set();  // Track processed canvas commands

                    // Helper: escape HTML to prevent XSS (must run before innerHTML)
                    const escapeHtml = (str) => str.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

                    // Helper: strip canvas and music tags from display text
                    // Normalize sloppy `[ TAG:val ]` → `[TAG:val]` before any tag regex runs.
                    // GLM sometimes emits stray whitespace that defeats every downstream
                    // match (display strip + MUSIC_PLAY extract + canvas open).
                    const normalizeActionTags = (text) => {
                        if (!text) return text;
                        return text
                            .replace(/\[\s+/g, '[')
                            .replace(/\[([A-Z][A-Z0-9_]*)\s*:\s*([^\]]*?)\s*\]/g, '[$1:$2]')
                            .replace(/\[([A-Z][A-Z0-9_]*)\s*\]/g, '[$1]');
                    };
                    // CANVAS_ACTION extract/strip/dispatch live in the top-level
                    // window.__canvasAction module (defined at app startup) so the
                    // streaming, voice, and fast-lane paths share one implementation.
                    const extractCanvasActionTags = window.__canvasAction.extract;
                    const dispatchCanvasAction = window.__canvasAction.dispatch;
                    const stripCanvasTags = (text) => {
                        text = normalizeActionTags(text)
                            .replace(/```html[\s\S]*?```/gi, '')  // complete html fences
                            .replace(/```[\s\S]*?```/g, '')        // complete generic fences
                            .replace(/```html[\s\S]*/gi, '')       // unclosed html fence (streaming)
                            .replace(/```[\s\S]*/g, '')            // unclosed generic fence (streaming)
                            .replace(/\[CANVAS_MENU\]/gi, '').replace(/\[CANVAS_CLOSE\]/gi, '')
                            .replace(/\[CANVAS:[^\]]*\]/gi, '')
                            .replace(/\[CANVAS_URL:[^\]]*\]/gi, '')
                            .replace(/\[CONNECTOR:[^\]]*\]/gi, '')
                            .replace(/\[BROWSE_ACTION:\{[\s\S]*?\}\]/gi, '')
                            .replace(/\[BROWSE:[^\]]*\]/gi, '')
                            .replace(/\[MUSIC_PLAY(?::[^\]]*)?\]/gi, '')
                            .replace(/\[MUSIC_STOP\]/gi, '')
                            .replace(CHARACTER_TAGS, '')
                            .replace(/\[MUSIC_(?:NEXT|MINIMIZE|EXPAND)\]/gi, '')
                            .replace(/\[MUSIC_(?:MINIMIZE|EXPAND)\]/gi, '')
                            .replace(/\[SESSION_RESET\]/gi, '')
                            .replace(/\[SUNO_GENERATE:[^\]]*\]/gi, '')
                            .replace(/\[JINGLE_GENERATE:[^\]]*\]/gi, '')
                            .replace(/\[SPOTIFY:[^\]]*\]/gi, '')
                            .replace(/\[SOUNDCLOUD:[^\]]*\]/gi, '')
                            .replace(/\[SOUNDCLOUD_PAGE:[^\]]*\]/gi, '')
                            .replace(/\[BANDCAMP:[^\]]*\]/gi, '')
                            .replace(/\[BANDCAMP_PAGE:[^\]]*\]/gi, '')
                            .replace(/\[SLEEP\]/gi, '')
                            .replace(/\[MOOD:[^\]]*\]/gi, '')
                            .replace(/\[REGISTER_FACE:[^\]]*\]/gi, '')
                            .replace(/\[SOUND:[^\]]*\]/gi, '')
                            .replace(/\[AIRADIO_[A-Z_]+(?::[^\]]*)?\]/gi, '')
                            .replace(/\[\s*\/?\s*voice\s*(?::[^\]\[]*)?\]/gi, '');  // voice-tool markup (services/voice_markup.py)
                        // Strip [CANVAS_ACTION:{...}] tags via brace walker (nested {} and []
                        // in the JSON payload defeat the regex chain above). NOTE: the original
                        // 2026-05-08 stash had `return` on the chain above, making this block
                        // dead code — the bug that kept the tradeshow failure alive. Fixed 2026-07-02.
                        const actionTags = extractCanvasActionTags(text);
                        if (actionTags.length > 0) {
                            let out = '', cursor = 0;
                            for (const t of actionTags) { out += text.slice(cursor, t.tagStart); cursor = t.tagEnd; }
                            out += text.slice(cursor);
                            text = out;
                        }
                        return text.trim();
                    };

                    // Helper: check for canvas/music commands in accumulated text
                    const checkCanvasInStream = async (text) => {
                        // Taken before any await: a pass still waiting when part two of the answer
                        // begins keeps part one's music marks, and does not run its tags again.
                        const musicDone = canvasCommandsProcessed;
                        // Per-tag isolation (FE-3): run each side-effecting tag handler
                        // through _tag() so a throw in one (e.g. a missing player method)
                        // is logged and contained — later tag handlers in the SAME pass
                        // still run instead of being skipped.
                        const _tag = (label, fn) => {
                            try { return fn(); }
                            catch (e) { console.error(`[tag:${label}] handler failed:`, e); }
                        };
                        text = normalizeActionTags(text);
                        // Check for [CANVAS_CLOSE] — first-class agent close verb (2026-08-18)
                        if (/\[CANVAS_CLOSE\]/i.test(text) && !canvasCommandsProcessed.has('CANVAS_CLOSE')) {
                            canvasCommandsProcessed.add('CANVAS_CLOSE');
                            console.log('[Canvas] CANVAS_CLOSE trigger detected');
                            ActionConsole.addEntry('system', 'Canvas: closing');
                            AgentActivityChip.handleTag('canvas_close');
                            _tag('canvas_close', () => CanvasControl.hide?.());
                        }
                        // Check for [CANVAS_MENU]
                        if (/\[CANVAS_MENU\]/i.test(text) && !canvasCommandsProcessed.has('CANVAS_MENU')) {
                            canvasCommandsProcessed.add('CANVAS_MENU');
                            console.log('[Canvas] CANVAS_MENU trigger detected');
                            ActionConsole.addEntry('system', 'Canvas: opening menu');
                            AgentActivityChip.handleTag('canvas_menu');
                            _tag('canvas_menu', () => CanvasControl.showMenu?.() || document.getElementById('canvas-menu-button')?.click());
                        }
                        // Check for [CANVAS:pagename]
                        const canvasMatch = text.match(/\[CANVAS:([^\]]+)\]/i);
                        if (canvasMatch && !canvasCommandsProcessed.has('CANVAS_PAGE')) {
                            canvasCommandsProcessed.add('CANVAS_PAGE');
                            const pageName = canvasMatch[1].trim();
                            console.log('[Canvas] CANVAS page trigger:', pageName);
                            ActionConsole.addEntry('system', `Canvas: opening ${pageName}`);
                            AgentActivityChip.handleTag('canvas', pageName);
                            // Sync manifest first so newly created pages are found
                            try {
                                await fetch(`${CONFIG.serverUrl}/api/canvas/manifest/sync`, { method: 'POST' });
                                await window.CanvasMenu?.loadManifest();
                            } catch (e) { console.warn('[Canvas] manifest sync failed:', e); }
                            _tag('canvas_page', () => CanvasControl.showPage?.(pageName));
                        }
                        // [MUSIC_PLAY] [MUSIC_STOP] [MUSIC_NEXT] [SPOTIFY:] [SOUNDCLOUD:] [BANDCAMP:]
                        runMusicTags(text, { processed: musicDone, guard: _tag, announce: true });
                        // [MUSIC_MINIMIZE] / [MUSIC_EXPAND]: shrink the player out of the way / bring it back
                        if (/\[MUSIC_MINIMIZE\]/i.test(text) && !canvasCommandsProcessed.has('MUSIC_MINIMIZE')) {
                            canvasCommandsProcessed.add('MUSIC_MINIMIZE');
                            ActionConsole.addEntry('system', 'Music: minimised');
                            _tag('music_minimize', () => window.musicPlayer?.collapsePanel());
                        }
                        if (/\[MUSIC_EXPAND\]/i.test(text) && !canvasCommandsProcessed.has('MUSIC_EXPAND')) {
                            canvasCommandsProcessed.add('MUSIC_EXPAND');
                            ActionConsole.addEntry('system', 'Music: expanded');
                            _tag('music_expand', () => window.musicPlayer?.expandPanel());
                        }
                        [...text.matchAll(/\[SUNO_GENERATE:([^\]]+)\]/gi)].forEach(m => {
                            const sunoPrompt = m[1].trim();
                            const key = `SUNO:${sunoPrompt}`;
                            if (canvasCommandsProcessed.has(key)) return;
                            canvasCommandsProcessed.add(key);
                            ActionConsole?.addEntry('system', `🎵 Suno: generating "${sunoPrompt.substring(0, 60)}${sunoPrompt.length > 60 ? '...' : ''}"`);
                            AgentActivityChip?.handleTag('suno', sunoPrompt);
                            _tag('suno', () => window.sunoModule?.generate(sunoPrompt));
                        });
                        // [JINGLE_GENERATE:brand|style|gender|instrumental|repeat] — short logo jingle (10-15s)
                        // Parts: brand (required), style (preset key or freetext), gender (m|f),
                        //        instrumental (true|false), repeat (1|2|3 — how many times brand is sung)
                        [...text.matchAll(/\[JINGLE_GENERATE:([^\]]+)\]/gi)].forEach(m => {
                            const raw = m[1].trim();
                            const key = `JINGLE:${raw}`;
                            if (canvasCommandsProcessed.has(key)) return;
                            canvasCommandsProcessed.add(key);
                            const parts = raw.split('|').map(s => s.trim());
                            const brand = parts[0] || '';
                            const style = parts[1] || '';
                            const gender = (parts[2] || 'm').toLowerCase();
                            const instrumental = (parts[3] || '').toLowerCase() === 'true';
                            const repeat = Math.min(3, Math.max(1, parseInt(parts[4], 10) || 2));
                            if (!brand) {
                                ActionConsole?.addEntry('error', `🎵 Jingle: missing brand name`);
                                return;
                            }
                            ActionConsole?.addEntry('system', `🎵 Jingle: "${brand}" (${style || 'random style'}${instrumental ? ', instrumental' : ', ' + (gender === 'f' ? 'female' : 'male')}${repeat !== 2 ? `, ${repeat}×` : ''})`);
                            AgentActivityChip?.handleTag('suno', `${brand} jingle`);
                            _tag('jingle', () => window.sunoModule?.generateJingle(brand, style, gender, instrumental, repeat));
                        });
                        // [AIRADIO_*] — dispatch each unique tag once; bridge maps verb→endpoint
                        const _airadioRe = /\[AIRADIO_([A-Z_]+)(?::([^\]]*))?\]/gi;
                        let _airadioMatch;
                        while ((_airadioMatch = _airadioRe.exec(text)) !== null) {
                            const verb = _airadioMatch[1].toUpperCase();
                            const data = (_airadioMatch[2] || '').trim();
                            const key = `AIRADIO:${verb}:${data}`;
                            if (canvasCommandsProcessed.has(key)) continue;
                            canvasCommandsProcessed.add(key);
                            ActionConsole.addEntry('system', `AI-Radio: ${verb}${data ? ` (${data})` : ''}`);
                            AgentActivityChip.handleTag('airadio', `${verb}${data ? `: ${data}` : ''}`);
                            _tag('airadio', () => window.airadioDispatch?.(verb, data));
                        }
                        // [SOUNDCLOUD_PAGE:url] — open full-screen canvas page with the embed
                        const soundcloudPageMatch = text.match(/\[SOUNDCLOUD_PAGE:([^\]]+)\]/i);
                        if (soundcloudPageMatch && !canvasCommandsProcessed.has('SOUNDCLOUD_PAGE')) {
                            canvasCommandsProcessed.add('SOUNDCLOUD_PAGE');
                            const scUrl = soundcloudPageMatch[1].trim();
                            ActionConsole.addEntry('system', `SoundCloud page: ${scUrl}`);
                            AgentActivityChip.handleTag('soundcloud_page', scUrl);
                            _tag('soundcloud_page', () => window.openEmbedCanvasPage?.('soundcloud', scUrl));
                        }
                        // [BANDCAMP_PAGE:url] — full-screen canvas page
                        const bandcampPageMatch = text.match(/\[BANDCAMP_PAGE:([^\]]+)\]/i);
                        if (bandcampPageMatch && !canvasCommandsProcessed.has('BANDCAMP_PAGE')) {
                            canvasCommandsProcessed.add('BANDCAMP_PAGE');
                            const bcUrl = bandcampPageMatch[1].trim();
                            ActionConsole.addEntry('system', `Bandcamp page: ${bcUrl}`);
                            AgentActivityChip.handleTag('bandcamp_page', bcUrl);
                            _tag('bandcamp_page', () => window.openEmbedCanvasPage?.('bandcamp', bcUrl));
                        }
                        // Check for [REGISTER_FACE:name] — agent registers current camera frame
                        const registerFaceMatch = text.match(/\[REGISTER_FACE:([^\]]+)\]/i);
                        if (registerFaceMatch && !canvasCommandsProcessed.has('REGISTER_FACE')) {
                            canvasCommandsProcessed.add('REGISTER_FACE');
                            const personName = registerFaceMatch[1].trim();
                            ActionConsole.addEntry('system', `Face: registering "${personName}"`);
                            AgentActivityChip.handleTag('register_face', personName);
                            const cam = window.cameraModule;
                            if (cam && cam.stream) {
                                const ctx = cam.canvas.getContext('2d');
                                cam.canvas.width = 640; cam.canvas.height = 480;
                                ctx.drawImage(cam.video, 0, 0, 640, 480);
                                const imageData = cam.canvas.toDataURL('image/jpeg', 0.8);
                                fetch(`${CONFIG.serverUrl}/api/faces/${encodeURIComponent(personName)}`, {
                                    method: 'POST',
                                    headers: { 'Content-Type': 'application/json' },
                                    body: JSON.stringify({ image: imageData })
                                }).then(() => {
                                    console.log(`[FaceReg] Registered face: ${personName}`);
                                    window.FacePanel?.loadFaces();
                                    window.FaceID?.loadKnownFaces();
                                }).catch(e => console.error('[FaceReg] Error:', e));
                            } else {
                                console.warn('[FaceReg] Camera not active — cannot register face');
                            }
                        }
                        // Check for [SOUND:name] — DJ soundboard effect
                        const soundMatch = text.match(/\[SOUND:([^\]]+)\]/i);
                        if (soundMatch && !canvasCommandsProcessed.has('SOUND')) {
                            canvasCommandsProcessed.add('SOUND');
                            const soundName = soundMatch[1].trim();
                            console.log('[Sound] DJ sound trigger:', soundName);
                            ActionConsole.addEntry('system', `Sound: ${soundName}`);
                            AgentActivityChip.handleTag('sound', soundName);
                            _tag('sound', () => DJSoundboard.play(soundName));
                        }
                        // Check for [CANVAS_URL:https://example.com] — load external URL in iframe
                        // (only once the tag is complete in the streamed text)
                        if (!canvasCommandsProcessed.has('CANVAS_URL') && openCanvasUrlTag(text, { chip: true })) {
                            canvasCommandsProcessed.add('CANVAS_URL');
                        }
                        // [CONNECTOR:cx_id] — the agent saved a connector draft: show its card
                        if (!canvasCommandsProcessed.has('CONNECTOR') && window.ConnectorsMenu?.showConnectorTag?.(text)) {
                            canvasCommandsProcessed.add('CONNECTOR');
                        }
                        // Check for [BROWSE:url] — start a server-side co-browsing
                        // session (agent browses on the VPS, user watches live) and
                        // open the viewer in the canvas. (#154 Phase 2)
                        openBrowseTag(text, { serverUrl: CONFIG.serverUrl, processed: canvasCommandsProcessed, guard: _tag });
                        // Check for [BROWSE_ACTION:{...JSON...}] — agent drives the
                        // server-side browser (click/type/scroll/goto/back/forward/
                        // reload/wait); the user sees it in the live viewer. (#154)
                        runBrowseActionTags(text, { serverUrl: CONFIG.serverUrl, processed: canvasCommandsProcessed, guard: _tag });
                        // Check for [CANVAS_ACTION:{...JSON...}] — voice/agent-driven canvas
                        // form fill / submit. The canvas page must declare a `canvas-action`
                        // postMessage listener (see `quote-spray-foam.html` for reference).
                        // Multiple action tags in one stream are allowed (e.g. fill + checkbox
                        // groups + consent + submit).
                        const canvasActionTags = extractCanvasActionTags(text);
                        if (canvasActionTags.length > 0) {
                            for (const t of canvasActionTags) {
                                const action = t.payload?.action;
                                if (!action) continue;
                                const dedupeKey = 'CANVAS_ACTION:' + action + ':' + JSON.stringify(t.payload?.payload ?? '');
                                if (canvasCommandsProcessed.has(dedupeKey)) continue;
                                canvasCommandsProcessed.add(dedupeKey);
                                _tag('canvas_action', () => dispatchCanvasAction(action, t.payload?.payload || {}));
                            }
                        }
                        // Check for [MOOD:xxx] — agent-driven facial expression change.
                        // Dedupe so the mood fires ONCE per response, not on every delta pass
                        // (FE-11) — the tag is present in the accumulated text on every subsequent
                        // delta, which otherwise re-set the mood repeatedly.
                        const moodTagMatch = text.match(/\[MOOD:(neutral|happy|sad|angry|thinking|surprised|listening)\]/i);
                        if (moodTagMatch && !canvasCommandsProcessed.has('MOOD')) {
                            canvasCommandsProcessed.add('MOOD');
                            const newMood = moodTagMatch[1].toLowerCase();
                            console.log('[Mood] Agent set mood:', newMood);
                            _tag('mood', () => FaceModule.setMood(newMood));
                            ActionConsole.addEntry('system', `Mood: ${newMood}`);
                        }
                        // Check for [SLEEP] — agent-initiated return to wake-word mode
                        if (/\[SLEEP\]/i.test(text) && !canvasCommandsProcessed.has('SLEEP')) {
                            canvasCommandsProcessed.add('SLEEP');
                            console.log('[Sleep] Agent requested sleep — will disconnect after audio');
                            ActionConsole.addEntry('system', 'Sleep: going to standby');
                            AgentActivityChip.handleTag('sleep');
                            window._sleepAfterResponse = true;
                        }
                        // Early HTML canvas: as soon as </html> lands in the stream, save and show
                        // Don't wait for text_done — avoids incomplete-response failures
                        if (!canvasCommandsProcessed.has('HTML_CANVAS')) {
                            const htmlEarlyMatch =
                                text.match(/```html\s*(<!DOCTYPE\s+html[\s\S]*?<\/html>)/i) ||
                                text.match(/```html\s*(<html[\s\S]*?<\/html>)/i);
                            if (htmlEarlyMatch) {
                                canvasCommandsProcessed.add('HTML_CANVAS');
                                console.log('[Canvas] Complete HTML detected in stream, saving early...');
                                ActionConsole.addEntry('system', 'Canvas: building page from HTML');
                                AgentActivityChip.handleTag('html_canvas');
                                _tag('html_canvas', () => this._saveAndShowHtml(htmlEarlyMatch[1].trim()));
                            }
                        }
                    };

                    while (true) {
                        const { done, value } = await reader.read();
                        if (done) break;
                        _resetInactivity();
                        buffer += decoder.decode(value, { stream: true });

                        // Process complete NDJSON lines
                        let newlineIdx;
                        while ((newlineIdx = buffer.indexOf('\n')) !== -1) {
                            const line = buffer.slice(0, newlineIdx).trim();
                            buffer = buffer.slice(newlineIdx + 1);
                            if (!line) continue;

                            // Parse in its own narrow try/catch — a genuine parse
                            // failure skips only this line, it never masks a handler
                            // exception below (FE-2).
                            let data;
                            try {
                                data = JSON.parse(line);
                            } catch (parseErr) {
                                console.warn('Failed to parse stream line:', parseErr, line.slice(0, 200));
                                continue;
                            }

                            // Dispatch OUTSIDE the parse try/catch, wrapped in its own
                            // handler try/catch so an exception in one event handler
                            // (e.g. a text_done DOM/tag throw) is logged with its real
                            // event type and does NOT kill the read loop.
                            try {
                                // Filtered: server rejected garbage STT — silently resume
                                if (data.type === 'filtered') {
                                    console.log('[stream] Garbage STT filtered by server:', data.reason);
                                    this._lastStreamFiltered = true;
                                    continue;
                                }

                                // Delta: new text chunk from agent (arrives in real-time)
                                if (data.type === 'delta') {
                                    streamingText += data.text;

                                    // Auto-detect mood from streaming text
                                    window.BigHeadFace?.detectMood(streamingText);

                                    if (!firstDeltaReceived) {
                                        firstDeltaReceived = true;
                                        FaceModule.setMood('neutral');
                                        StatusModule.update('speaking', 'SPEAKING');
                                        TranscriptPanel.removeThinking();
                                        TranscriptPanel.startStreaming();
                                        document.getElementById('thought-bubbles')?.classList.remove('active');
                                        window.HaloSmokeFace?.setThinking(false);
                window.BigHeadFace?.setThinking(false);
                                        // Create streaming message element
                                        streamingMsgEl = this.displayMessage('assistant', stripCanvasTags(streamingText), true);
                                    } else if (streamingMsgEl) {
                                        // Update existing message in-place
                                        const displayText = escapeHtml(stripCanvasTags(streamingText)).replace(/\n/g, '<br>');
                                        const textEl = streamingMsgEl.querySelector('.message-text') || streamingMsgEl;
                                        textEl.innerHTML = displayText;
                                        // Auto-scroll
                                        const historyDiv = document.getElementById('chat-history');
                                        if (historyDiv) historyDiv.scrollTop = historyDiv.scrollHeight;
                                        // Update TranscriptPanel in real-time too
                                        TranscriptPanel.updateStreaming(stripCanvasTags(streamingText));
                                    }

                                    // Check for canvas commands as they stream in.
                                    // checkCanvasInStream is async — catch its rejection so a
                                    // failing tag handler never becomes an unhandled promise
                                    // rejection (FE-3). Fire-and-forget by design (streaming).
                                    checkCanvasInStream(streamingText).catch(e =>
                                        console.error('[stream] checkCanvasInStream failed:', e));
                                }

                                // Heartbeat: server is alive, agent is working
                                if (data.type === 'heartbeat') {
                                    const secs = data.elapsed || 0;
                                    this._wasAgentic = true;
                                    StatusModule.update('thinking', `WORKING... ${secs}s`);
                                    AgentActivityChip.show('⏳', `Working... ${secs}s`);
                                    // Refresh the transcript thinking indicator so the
                                    // elapsed-time subtitle ticks even between tool_start
                                    // events (one tool can run 5-20s and we were static).
                                    TranscriptPanel.updateThinkingElapsed?.('still working');
                                }

                                // Queued: openclaw is busy, message will be processed after current run
                                if (data.type === 'queued') {
                                    StatusModule.update('thinking', 'QUEUED — agent busy');
                                    ActionConsole.addEntry('system', 'Agent is busy — message queued for next turn');
                                }

                                // Action: tool use or lifecycle event
                                if (data.type === 'action') {
                                    ActionConsole.processActions([data.action]);
                                    AgentActivityChip.handleAction(data.action);
                                    // Show tool use in status bar and transcript
                                    if (data.action.type === 'tool' && data.action.phase === 'start') {
                                        const toolLabel = data.action.name || 'tool';
                                        StatusModule.update('thinking', `TOOL: ${toolLabel}`);
                                        TranscriptPanel.showToolStatus(toolLabel);
                                    }
                                }

                                // Server retrying empty response — visual indicator only,
                                // no audio filler (browser SpeechSynthesis sounds robotic
                                // and violates the "no canned responses" rule).
                                if (data.type === 'retrying') {
                                    console.log('[Conversation] Server retrying empty response — waiting for result...');
                                    StatusModule.update('thinking', 'RETRYING...');
                                    continue;
                                }

                                // Text interim: agent responded but sub-agents still running.
                                // Finalize current text, play TTS, but keep stream alive.
                                if (data.type === 'text_interim') {
                                    const interimText = data.response || streamingText;
                                    const cleanedInterim = this.stripReasoningTokens(interimText);
                                    const displayInterim = stripCanvasTags(cleanedInterim);

                                    // Finalize current streaming text display
                                    if (streamingMsgEl) {
                                        streamingMsgEl.classList.remove('streaming');
                                        const textEl = streamingMsgEl.querySelector?.('.message-text') || streamingMsgEl;
                                        textEl.innerHTML = escapeHtml(displayInterim).replace(/\n/g, '<br>');
                                    } else if (displayInterim) {
                                        this.displayMessage('assistant', displayInterim);
                                    }
                                    this._said = displayInterim;

                                    // Process canvas commands from interim response
                                    this.handleCanvasCommands(cleanedInterim, canvasCommandsProcessed);

                                    // NOTE: data.actions intentionally NOT re-processed here —
                                    // every action already rendered via live type:'action'
                                    // stream events. Re-processing would duplicate every
                                    // tool call in the action panel. Also important during
                                    // cascade refires (empty-final retry, steer-recovery):
                                    // the captured_actions server-side may be cleared/refilled
                                    // which would cause the final text_done summary to show
                                    // partial state.
                                    ActionConsole.addEntry('system', 'Background tasks running — waiting for results...');

                                    // Reset streaming state for sub-agent result phase
                                    streamingText = '';
                                    streamingMsgEl = null;
                                    firstDeltaReceived = false;
                                    // part two is new text: a music tag in it is a new command
                                    canvasCommandsProcessed = new Set(
                                        [...canvasCommandsProcessed].filter((key) => !key.startsWith('MUSIC:')));
                                    continue;
                                }

                                // Sub-agents actively working — show status
                                if (data.type === 'subagents_working') {
                                    StatusModule.update('thinking', 'BACKGROUND TASKS RUNNING...');
                                    AgentActivityChip.show('\u23F3', 'Tasks running...');
                                    continue;
                                }

                                // Text done: full response finalized
                                if (data.type === 'text_done') {
                                    // Mark the run as finished-from-server so a
                                    // follow-up sendMessage won't mistakenly route
                                    // through /interject (which would steer into a
                                    // closed turn and poison the session).
                                    this._textDoneReceived = true;
                                    turn.over = true;
                                    // Deferred turn: the gateway ended the turn on purpose
                                    // with nothing to say yet — the agent will answer later
                                    // via the proactive push channel. Not an error and not
                                    // empty-cascade: close the streaming bubble quietly and
                                    // keep reading so the following no_audio re-enables the mic.
                                    if (data.deferred && !(data.response || '').trim()) {
                                        console.log('[text_done] Deferred turn — answer will arrive via push');
                                        TranscriptPanel.removeThinking();
                                        TranscriptPanel.finalizeStreaming(null);
                                        document.getElementById('thought-bubbles')?.classList.remove('active');
                                        window.HaloSmokeFace?.setThinking(false);
                                        window.BigHeadFace?.setThinking(false);
                                        ActionConsole.addEntry('system', 'Agent is still working — the answer will arrive when ready');
                                        continue;
                                    }
                                    const fullResponse = data.response || streamingText;
                                    const cleanedResponse = this.stripReasoningTokens(fullResponse);
                                    const displayText = stripCanvasTags(cleanedResponse);

                                    // Empty response fallback — show message and re-enable mic
                                    if (!displayText || !displayText.trim()) {
                                        // If server filtered garbage STT, silently resume mic
                                        if (this._lastStreamFiltered) {
                                            console.log('[text_done] Filtered garbage STT — silent resume');
                                            this._lastStreamFiltered = false;
                                            TranscriptPanel.finalizeStreaming(null);
                                            reader.cancel();
                                            return;
                                        }
                                        // Session start empty response — agent just wasn't ready yet.
                                        // Don't show "Sorry" — user hasn't said anything. Just resume silently.
                                        if (isSystemTrigger) {
                                            console.warn('[text_done] Empty response on session_start — silent resume');
                                            TranscriptPanel.finalizeStreaming(null);
                                            ActionConsole.addEntry('error', 'Empty response from agent');
                                            reader.cancel();
                                            return;
                                        }
                                        // Cascade exhausted — every recovery layer failed.
                                        // Do NOT inject "Sorry, I couldn't process that" into
                                        // the transcript: it pollutes conversation history and
                                        // most users just need to retry naturally. Log in the
                                        // action console (for debugging / transparency) and
                                        // silently re-enable the mic so the user can re-speak.
                                        console.warn('[text_done] Empty response after full cascade — silent resume');
                                        TranscriptPanel.finalizeStreaming(null);
                                        ActionConsole.addEntry('error', 'No response from agent after recovery — mic re-enabled, please retry');
                                        reader.cancel();
                                        return;
                                    }

                                    if (displayText === this._lastResponse) {
                                        console.log('Skipping duplicate response');
                                        TranscriptPanel.finalizeStreaming(null);
                                        reader.cancel();
                                        return;
                                    }
                                    this._lastResponse = displayText;

                                    // Safety net: if user said goodbye but agent forgot [SLEEP], trigger it
                                    const _goodbyeRe = /^(bye|goodbye|good night|goodnight|see you later|see ya|go to sleep|stop listening|later|peace out|night night|i'm out|gotta go|talk to you later|ttyl)\b/i;
                                    if (_goodbyeRe.test(text.trim()) && !/\[SLEEP\]/i.test(fullResponse)) {
                                        console.log('[Sleep] Safety net: user said goodbye but agent forgot [SLEEP] — injecting sleep');
                                        window._sleepAfterResponse = true;
                                    }

                                    // Final update of streaming message or create new if no deltas came
                                    if (streamingMsgEl) {
                                        streamingMsgEl.classList.remove('streaming');
                                        const textEl = streamingMsgEl.querySelector?.('.message-text') || streamingMsgEl;
                                        textEl.innerHTML = escapeHtml(displayText).replace(/\n/g, '<br>');
                                    } else {
                                        this.displayMessage('assistant', displayText);
                                    }

                                    // Process any remaining canvas commands (pass processed set to avoid double-save)
                                    this.handleCanvasCommands(cleanedResponse, canvasCommandsProcessed);

                                    this.callbacks.onMessage('assistant', displayText);
                                    this._said = displayText;
                                    // replace:true — this is the COMPLETE response, not an
                                    // abort marker. The default (append) exists so an aborted
                                    // stream keeps what it already said; a normal completion
                                    // must overwrite the partial or the reply renders twice.
                                    TranscriptPanel.finalizeStreaming(displayText, { replace: true });

                                    this._wasAgentic = false;
                                    // data.actions not re-processed here — see text_interim for rationale
                                    ActionConsole.addEntry('system', `Response complete (${fullResponse?.length || 0} chars, LLM: ${data.timing?.llm_ms}ms)`);
                                    AgentActivityChip.show('✅', 'Done');
                                    AgentActivityChip.hide(1500);
                                    console.log(`Text finalized (LLM: ${data.timing?.llm_ms}ms) — waiting for TTS...`);
                                }

                                // Audio: TTS ready to play
                                if (data.type === 'audio' && this._hushed !== _localAbortController) {
                                    if (data.audio) {
                                        console.log(`TTS ready (${data.timing?.tts_ms}ms, total: ${data.timing?.total_ms}ms, fmt=${data.audio_format || 'wav'})`);
                                        ActionConsole.addEntry('tts', `Playing TTS (TTS: ${data.timing?.tts_ms}ms)`);
                                        AgentActivityChip.show('🔊', 'Speaking...');
                                        this._clearTTSErrorBanner();
                                        // The text is not complete yet, but the microphone can open before it is.
                                        if (!turn.over && streamingText.trim()) this._said = stripCanvasTags(this.stripReasoningTokens(streamingText));
                                        this.playAudio(data.audio, data.audio_format || 'wav', data.sample_rate || 24000);
                                    } else {
                                        console.warn('No audio in TTS response');
                                        ActionConsole.addEntry('error', 'No audio generated');
                                        this._showTTSErrorBanner('Voice audio was not generated for this reply.');
                                    }
                                }

                                // Session auto-reset (3 consecutive empty responses)
                                if (data.type === 'session_reset') {
                                    console.warn('Session auto-reset:', data.old, '→', data.new);
                                    ActionConsole.addEntry('system', `Session reset: ${data.old} → ${data.new} (${data.reason})`);
                                    this.addSystemMessage('Session reset — next response may be slow.');
                                }

                                // AI provider rate limited. CLIENT-FACING RULE (Mike 2026-06-28):
                                // never name a provider or say "throttled"/"fallback" to the
                                // client — the reply itself is already graceful. Surface NOTHING
                                // in the visible chat. Raw detail to console.warn only (devtools).
                                if (data.type === 'rate_limit') {
                                    console.warn('[Conversation] Rate limited:', data.provider, data.message);
                                }

                                // A reply with NO answer at all (no_answer): say it plainly,
                                // offer "Try again" that re-sends this SAME text, and free the
                                // mic. Nothing is spoken here — and no new SpeechRecognition
                                // object: only resume/start on the one the call already has.
                                if (data.type === 'error' && data.code === 'no_answer') {
                                    turn.over = true;
                                    console.error('Stream error: no_answer');
                                    this.addSystemMessage('No answer came');
                                    this._showTTSErrorBanner('No answer came', 'Try again', () => this.sendMessage(text, opts));
                                    TranscriptPanel.removeThinking();
                                    FaceModule.setMood('neutral');
                                    StatusModule.update('idle', 'READY');
                                    if (this._voiceActive && this.stt && !this._soundsFor()) {
                                        if (this.stt.resume) {
                                            this.stt.resume();
                                        } else {
                                            if (this.stt.resetProcessing) this.stt.resetProcessing();
                                            if (!this.stt.isListening) this.stt.start();
                                        }
                                        this.callbacks.onListening?.();
                                    }
                                    continue;
                                }

                                // Generic server error. CLIENT-FACING RULE (Mike 2026-06-28):
                                // the server now sends a neutral `code` (no raw text). Show a
                                // single neutral reconnecting line; raw detail (if any) to
                                // devtools only. Never echo a raw gateway/exception string.
                                if (data.type === 'error') {
                                    console.error('Stream error:', data.code || data.error);
                                    turn.over = true;      // the server ends the turn right after this event, whatever the code
                                    const _isOpenRouter = window._gatewayState?.gateway_id === 'openrouter';
                                    if (data.code === 'busy' || data.code === 'budget' || _isOpenRouter) {
                                        // Definitive failure (or stateless openrouter, which has no
                                        // persistent WS to reconnect): say so at once, free the mic.
                                        let _msg = null;
                                        if (data.code === 'busy') {
                                            // The words go again by themselves only when the
                                            // server says nothing of the turn was started.
                                            if (data.resend === true && this._retryBusy(text, opts)) {
                                                const _queued = 'That model is busy right now — the words are queued and go again shortly.';
                                                ActionConsole.addEntry('system', _queued);
                                                this.addSystemMessage(_queued);
                                            } else {
                                                _msg = data.started
                                                    ? 'That model got busy part-way — check what was already done before you send it again.'
                                                    : 'That model is busy right now — please try again.';
                                            }
                                        } else {
                                            _msg = data.code === 'budget'
                                                ? 'That answer ran out of room — please try again.'
                                                : 'That model hit a temporary error — please try again.';
                                        }
                                        if (_msg) {
                                            ActionConsole.addEntry('system', _msg);
                                            this.addSystemMessage(_msg);
                                        }
                                        TranscriptPanel.removeThinking();
                                        FaceModule.setMood('neutral');
                                        StatusModule.update('idle', 'READY');
                                    } else {
                                        ActionConsole.addEntry('system', 'Reconnecting…');
                                        this.addSystemMessage('One moment — reconnecting…');
                                        StatusModule.update('thinking', 'RECONNECTING...');
                                    }
                                    if (this._voiceActive && this.stt && !this._soundsFor()) {   // while a piece still sounds, its end opens the mic
                                        if (this.stt.resume) {
                                            this.stt.resume();
                                        } else {
                                            if (this.stt.resetProcessing) this.stt.resetProcessing();
                                            if (!this.stt.isListening) this.stt.start();
                                        }
                                        this.callbacks.onListening?.();
                                    }
                                }

                                // TTS-specific failure — response came through but audio failed.
                                // CLIENT-FACING RULE (Mike 2026-06-28): never surface a
                                // provider/billing/error string in the visible chat. The text
                                // reply is already on screen and the spoken path already failed
                                // silently server-side — so we add NO chat line here. Raw detail
                                // (provider, billing reason) goes to console.error only (browser
                                // devtools, not a client-visible UI surface). The ActionConsole
                                // is a user-openable panel, so it gets a neutral line too.
                                if (data.type === 'tts_error') {
                                    console.error('TTS failed:', data);
                                    ActionConsole.addEntry('system', 'Audio unavailable for this reply — text shown above');
                                    // Fail-visible: never let TTS fail silently into text-only without telling the user.
                                    // Keep message client-safe (no raw provider/billing strings).
                                    this._showTTSErrorBanner('Voice audio unavailable for this reply — text shown above.');
                                    AgentActivityChip.show('⚠️', 'Audio unavailable');
                                    AgentActivityChip.hide(6000);
                                    // Restart STT so the mic comes back (only if call still active)
                                    if (this._voiceActive && this.stt && !this._soundsFor()) {
                                        if (this.stt.resume) {
                                            this.stt.resume();
                                        } else {
                                            if (this.stt.resetProcessing) this.stt.resetProcessing();
                                            if (!this.stt.isListening) this.stt.start();
                                        }
                                        this.callbacks.onListening?.();
                                    }
                                }

                                // No audio: response had no speakable text (e.g. only a [CANVAS:] tag).
                                // Server signals this explicitly so we can unblock isProcessing immediately.
                                if (data.type === 'no_audio') {
                                    turn.over = true;
                                    console.log('No audio for this response — resetting STT');
                                    ActionConsole.addEntry('system', data.deferred
                                        ? 'Waiting on the agent — mic re-enabled'
                                        : 'Silent response — canvas/action only, mic re-enabled');
                                    FaceModule.setMood('neutral');
                                    if (this._voiceActive && this.stt && !this._soundsFor()) {
                                        if (this.stt.resume) {
                                            this.stt.resume();
                                        } else {
                                            if (this.stt.resetProcessing) this.stt.resetProcessing();
                                            if (!this.stt.isListening) this.stt.start();
                                        }
                                        this.callbacks.onListening?.();
                                    }
                                }

                            } catch (dispatchErr) {
                                // Real handler error — log with the event type so it is
                                // debuggable, and keep reading the stream (don't rethrow).
                                console.error(`[stream] handler error for event '${data?.type}':`, dispatchErr);
                            }
                        }
                    }
                } catch (error) {
                    if (error.name === 'AbortError') {
                        console.log('Previous request aborted (interrupt)');
                        // Clear thinking state so UI doesn't stay stuck if no
                        // new sendMessage follows (e.g. echo-triggered abort
                        // where the new message was too short/empty).
                        FaceModule.setMood('neutral');
                        StatusModule.update('idle', 'READY');
                        TranscriptPanel.removeThinking();
                        // Label the abort by its ACTUAL cause — only an explicit
                        // user interrupt is "redirected by user". An inactivity
                        // timeout (agent went silent during long work) or a call
                        // stop is NOT a user redirect, and mislabeling it confused
                        // users ("why does it say redirected when I didn't?").
                        const _reason = this._abortReason;
                        this._abortReason = null;
                        const _wasAgentic = this._wasAgentic;
                        this._wasAgentic = false;
                        if (_reason === 'user') {
                            TranscriptPanel.finalizeStreaming('🔀 Redirected.');
                            ActionConsole.addEntry('system', 'Task redirected by user');
                        } else if (_reason === 'inactivity') {
                            TranscriptPanel.finalizeStreaming('⏳ Agent went quiet — stream timed out.');
                            ActionConsole.addEntry('system', 'Stream timed out (agent silent 300s) — not a user action');
                        } else if (_wasAgentic && !_reason) {
                            // Unknown-source abort during agentic work — don't blame
                            // the user; just close the stream quietly.
                            TranscriptPanel.finalizeStreaming(null);
                        } else {
                            TranscriptPanel.finalizeStreaming(null);
                        }
                        document.getElementById('thought-bubbles')?.classList.remove('active');
                        window.HaloSmokeFace?.setThinking(false);
                window.BigHeadFace?.setThinking(false);
                    } else {
                        console.error('Conversation error:', error);
                        // Auth failure (stale/expired Clerk session): the agent never saw the
                        // request, so do NOT blame it and do NOT retry. Same wording family as
                        // the existing 401/403 handler ('Not signed in — please sign in...').
                        if (error.status === 401 || error.status === 403) {
                            this._wasAgentic = false;
                            this.addSystemMessage('Your sign-in has expired — reload the page and sign in again.');
                            ActionConsole.addEntry('error', `Error: ${error.message}`);
                            FaceModule.setMood('sad');
                            TranscriptPanel.removeThinking();
                            TranscriptPanel.finalizeStreaming('⚠️ Sign-in expired — reload and sign in again.');
                            document.getElementById('thought-bubbles')?.classList.remove('active');
                            window.HaloSmokeFace?.setThinking(false);
                            window.BigHeadFace?.setThinking(false);
                            setTimeout(() => FaceModule.setMood('neutral'), 2000);
                            return;
                        }
                        // Connection failure auto-retry: if the agent crashed/restarted,
                        // retry the message up to 2 times with backoff instead of dying silently
                        const isNetworkError = (
                            error.message?.includes('fetch') ||
                            error.message?.includes('network') ||
                            error.message?.includes('Failed') ||
                            error.message?.includes('API error: 5') ||  // 5xx server errors
                            error instanceof TypeError  // fetch network failures
                        );
                        const retryCount = opts._retryCount || 0;
                        if (isNetworkError && retryCount < 2 && this._voiceActive) {
                            const delay = retryCount === 0 ? 5000 : 15000;
                            console.warn(`[Conversation] Connection error, retrying in ${delay/1000}s (attempt ${retryCount + 1}/2)...`);
                            this.addSystemMessage('Connection interrupted — reconnecting...');
                            ActionConsole.addEntry('system', `Connection lost — retrying in ${delay/1000}s...`);
                            StatusModule.update('thinking', 'RECONNECTING...');
                            FaceModule.setMood('sad');
                            TranscriptPanel.removeThinking();
                            TranscriptPanel.finalizeStreaming(null);
                            document.getElementById('thought-bubbles')?.classList.remove('active');
                            window.HaloSmokeFace?.setThinking(false);
                window.BigHeadFace?.setThinking(false);
                            // Clear _sending so the retry can proceed
                            this._sending = false;
                            if (_inactivityTimer) clearTimeout(_inactivityTimer);
                            const retryDropped = this._waitTicket(opts.spoken);
                            setTimeout(() => {
                                const gone = retryDropped();
                                if (gone) return TranscriptPanel.markNotSent(text, `not sent, ${gone}`);
                                if (!this._voiceActive) return; // call ended during wait
                                FaceModule.setMood('thinking');
                                StatusModule.update('thinking', 'RECONNECTING...');
                                this.sendMessage(text, { ...opts, _retryCount: retryCount + 1, skipDisplay: true });
                            }, delay);
                            return; // skip finally block's safety net — retry will handle it
                        }
                        const lostMsg = this._wasAgentic
                            ? 'Agent restarted mid-task — your task was interrupted. Try again.'
                            : 'Connection lost. The agent may have restarted. Try talking again in a moment.';
                        this._wasAgentic = false;
                        this.addSystemMessage(lostMsg);
                        ActionConsole.addEntry('error', `Error: ${error.message}`);
                        // Clear thinking state on error
                        FaceModule.setMood('sad');
                        TranscriptPanel.removeThinking();
                        TranscriptPanel.finalizeStreaming('⚠️ Task interrupted — agent restarted.');
                        document.getElementById('thought-bubbles')?.classList.remove('active');
                        window.HaloSmokeFace?.setThinking(false);
                window.BigHeadFace?.setThinking(false);
                        setTimeout(() => FaceModule.setMood('neutral'), 2000);
                    }
                } finally {
                    if (_inactivityTimer) clearTimeout(_inactivityTimer);
                    this._sending = false;
                    // Only clear the shared controller slot if it is STILL this stream's
                    // own controller — a newer send may have already replaced it (FE-6).
                    if (this._fetchAbortController === _localAbortController) {
                        this._fetchAbortController = null;
                        if (isSystemTrigger) this._greetingInFlight = false;
                    }
                    // Stream is done. Future drain timer fires should use the short
                    // wait again. If an extended-wait drain timer is currently
                    // pending and the queue is empty, collapse it to the short window
                    // so the mic returns promptly after the response ends.
                    // See constructor note on _streamingResponseActive.
                    this._streamingResponseActive = false;
                    if (this._drainTimer && this.audioQueue.length === 0 && !this._pcmActiveCount) {
                        clearTimeout(this._drainTimer);
                        this._drainTimer = null;
                        this.playNextAudio();  // re-run drain logic with short wait now
                    }
                    this._settleAfterReply();
                    // Safety net: if no audio was queued/played, STT never gets restarted
                    // via onListening callback. Ensure mic comes back after a short delay.
                    // Only fires if call is still active (_voiceActive) and no newer turn
                    // is in flight — prevents restart after hang-up or greeting barge-in.
                    setTimeout(() => {
                        if (this._voiceActive && this.stt && !this._soundsFor() && !this._drainTimer && !this._fetchAbortController) {
                            // Asked to sleep after this answer, and it had no voice whose end would do it.
                            if (window._sleepAfterResponse && !this._sending && !this._afterRun?.length && !this._heldSpeech?.length) {
                                goToSleep();
                                return;
                            }
                            console.log('🎤 Safety net: restarting STT (no audio played)');
                            this._ttsPlaying = false;
                            if (this._ttsGuardTimer) { clearTimeout(this._ttsGuardTimer); this._ttsGuardTimer = null; }
                            if (this.stt.resume) {
                                this.stt.resume();
                            } else {
                                if (this.stt.resetProcessing) this.stt.resetProcessing();
                                if (!this.stt.isListening) this.stt.start();
                            }
                            this.callbacks.onListening();
                        }
                    }, 2000);
                }
            }

            async _sendGreetingTrigger() {
                // Global cooldown: prevent any __session_start__ from firing within 60s of
                // the last one — across ALL modes (ClawdbotMode + VoiceConversation).
                // Without this, a reconnect can cause two simultaneous starts which triggers
                // Z.AI empty_response → double_empty → session crash cascade.
                const now = Date.now();
                if (now - (window._lastSessionStartSentMs || 0) < 60000) {
                    console.warn('[Session] Skipping greeting — global 60s cooldown active');
                    this._greetingSkipped = true;
                    return;
                }
                window._lastSessionStartSentMs = now;
                this._greetingSkipped = false;
                // Send a session start signal to the agent — generates its own greeting
                // based on face recognition, memory (MEMORY.md / clawd/memory/), and GREETINGS.md
                // Face recognition context is automatically included via sendMessage() → identified_person
                // AWAIT so _fetchAbortController is guaranteed set before stt.start() —
                // prevents the safety-net at stt.start() from prematurely unmuting STT.
                await this.sendMessage('__session_start__');
            }

            displayMessage(role, text, streaming = false) {
                const historyDiv = document.getElementById('chat-history');
                if (!historyDiv) return null;

                const messageDiv = document.createElement('div');
                messageDiv.className = `message message-${role}`;
                if (streaming) messageDiv.classList.add('streaming');

                // Create a text span for easy updates during streaming
                const textSpan = document.createElement('span');
                textSpan.className = 'message-text';

                // Escape HTML to prevent XSS, then apply safe markdown formatting
                function escapeHtml(str) {
                    return str.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
                }

                // HTML-escape first, then apply code block and newline formatting
                text = escapeHtml(text);
                if (text.includes('```')) {
                    text = text.replace(/```(\w+)?\n([\s\S]*?)```/g, '<pre style="background:var(--bg-deep);padding:8px;border-radius:4px;overflow-x:auto;"><code>$2</code></pre>');
                }

                // Handle line breaks
                text = text.replace(/\n/g, '<br>');

                textSpan.innerHTML = text;
                messageDiv.appendChild(textSpan);
                historyDiv.appendChild(messageDiv);
                historyDiv.scrollTop = historyDiv.scrollHeight;
                return messageDiv;
            }

            appendTextDelta(delta) {
                const historyDiv = document.getElementById('chat-history');
                if (!historyDiv) return;

                let lastMessage = historyDiv.lastElementChild;

                // If last message isn't an assistant message, create one
                if (!lastMessage || !lastMessage.classList.contains('message-assistant')) {
                    lastMessage = document.createElement('div');
                    lastMessage.className = 'message message-assistant';
                    lastMessage.dataset.streaming = 'true';
                    historyDiv.appendChild(lastMessage);
                }

                // Append the delta text safely (no innerHTML to prevent XSS)
                const lines = delta.split('\n');
                lines.forEach((line, i) => {
                    if (i > 0) lastMessage.appendChild(document.createElement('br'));
                    lastMessage.appendChild(document.createTextNode(line));
                });
                historyDiv.scrollTop = historyDiv.scrollHeight;
            }

            _saveAndShowHtml(html) {
                const titleMatch = html.match(/<title>([^<]*)<\/title>/i) ||
                                   html.match(/<h1[^>]*>([^<]*)<\/h1>/i);
                const title = titleMatch ? titleMatch[1].trim() : 'Canvas Page';
                console.log('Canvas HTML detected, saving to server...');
                fetch(`${CONFIG.serverUrl}/api/canvas/pages`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ html, title }),
                })
                .then(r => r.json())
                .then(result => {
                    if (result.url) {
                        console.log('Canvas page saved:', result.url);
                        const iframe = document.getElementById('canvas-iframe');
                        if (iframe) {
                            iframe.src = result.url;
                            CanvasControl.show();
                            localStorage.setItem('canvas_last_page', result.filename);
                            this.notifyCanvasContext(result.url, title, html.substring(0, 200));
                        }
                        // Reload manifest so new page appears in canvas menu
                        window.CanvasMenu?.loadManifest?.();
                    }
                })
                .catch(err => {
                    console.warn('Failed to save canvas page, using blob fallback:', err);
                    const blob = new Blob([html], { type: 'text/html' });
                    const url = URL.createObjectURL(blob);
                    const iframe = document.getElementById('canvas-iframe');
                    if (iframe) {
                        iframe.src = url;
                        CanvasControl.show();
                        this.notifyCanvasContext('inline-html', title, html.substring(0, 200));
                    }
                });
            }

            handleCanvasCommands(text, processedSet = null) {
                // NOTE: [CANVAS:page-id] and [CANVAS_MENU] tags are already handled
                // by checkCanvasInStream() during streaming. This function only handles
                // legacy JSON/HTML block patterns that aren't checked during streaming.

                // Look for JSON code blocks with canvas actions (present, update, etc.)
                const jsonBlockRegex = /```(?:json)?\s*(\{[\s\S]*?\})\s*```/g;
                let match;
                while ((match = jsonBlockRegex.exec(text)) !== null) {
                    try {
                        const cmd = JSON.parse(match[1]);
                        if (cmd.action === 'present' && cmd.url) {
                            console.log('Canvas command detected: present', cmd.url.substring(0, 80));
                            const iframe = document.getElementById('canvas-iframe');
                            if (iframe) {
                                iframe.src = cmd.url;
                                CanvasControl.show();

                                // Notify server of canvas context so agent knows what's displayed
                                this.notifyCanvasContext(cmd.url, cmd.title);
                            }
                        }
                    } catch (e) {
                        // Not valid JSON or not a canvas command, ignore
                    }
                }

                // Skip HTML canvas if already handled during streaming
                if (processedSet?.has('HTML_CANVAS')) return;

                // Also check for canvas.update API calls in the response
                const htmlRegex = /```html\s*([\s\S]*?)```/g;
                let htmlMatch;
                while ((htmlMatch = htmlRegex.exec(text)) !== null) {
                    const html = htmlMatch[1].trim();
                    if (html.startsWith('<!DOCTYPE') || html.startsWith('<html') || html.startsWith('<h1')) {
                        this._saveAndShowHtml(html);
                        return; // handled
                    }
                }

                // Fallback: catch raw HTML pasted without code fences
                // (agent sometimes outputs HTML directly without ```html``` wrapping)
                const rawHtmlMatch = text.match(/(<!DOCTYPE\s+html[\s\S]*?<\/html>)/i) ||
                                     text.match(/(<html[\s\S]*?<\/html>)/i);
                if (rawHtmlMatch) {
                    this._saveAndShowHtml(rawHtmlMatch[1].trim());
                }
            }

            notifyCanvasContext(page, title, contentSummary = null) {
                // Update global canvas context for voice commands
                window.canvasContext = {
                    current_page: page,
                    current_title: title,
                    page_content: contentSummary,
                    updated_at: new Date().toISOString()
                };

                // Tell server what canvas page is displayed so agent knows context
                fetch(`${CONFIG.serverUrl}/api/canvas/context`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        page: page,
                        title: title || '',
                        content_summary: contentSummary
                    })
                }).catch(e => console.warn('Canvas context notification failed:', e));
            }

            addSystemMessage(text) {
                const historyDiv = document.getElementById('chat-history');
                if (!historyDiv) return;

                const systemDiv = document.createElement('div');
                systemDiv.className = 'message message-system';
                systemDiv.textContent = `[${text}]`;
                historyDiv.appendChild(systemDiv);
                historyDiv.scrollTop = historyDiv.scrollHeight;
            }

            updateConnectionStatus(status) {
                const dot = document.getElementById('clawdbot-status-dot');
                const text = document.getElementById('clawdbot-status-text');

                if (!dot || !text) return;

                dot.className = 'clawdbot-status-dot';

                switch (status) {
                    case 'connected':
                        dot.classList.add('connected');
                        text.textContent = 'Connected';
                        break;
                    case 'connecting':
                        dot.classList.add('connecting');
                        text.textContent = 'Connecting...';
                        break;
                    case 'error':
                    case 'disconnected':
                        text.textContent = status === 'error' ? 'Connection Error' : 'Disconnected';
                        break;
                }
            }

            enableInput(enabled) {
                const input = document.getElementById('clawdbot-text-input');
                const button = document.getElementById('clawdbot-send-btn');

                if (input) input.disabled = !enabled;
                if (button) button.disabled = !enabled;

                if (enabled) {
                    setTimeout(() => input?.focus(), 100);
                }
            }

            _unlockAudio() {
                try {
                    if (!this._audioCtx) {
                        const AC = window.AudioContext || window.webkitAudioContext;
                        if (AC) {
                            this._audioCtx = new AC();
                            this._analyser = this._audioCtx.createAnalyser();
                            this._analyser.fftSize = 2048;
                            this._analyser.smoothingTimeConstant = 0.55;
                            this._analyser.minDecibels = -95;
                            this._analyser.maxDecibels = -12;
                            this._analyser.connect(this._audioCtx.destination);
                            window.audioAnalyser = this._analyser;
                        }
                    }
                    if (this._audioCtx && this._audioCtx.state === 'suspended') {
                        this._audioCtx.resume().catch(() => {});
                    }
                } catch (e) {
                    console.warn('[ClawdBot] _unlockAudio failed:', e);
                }
            }

            _clearTTSErrorBanner() {
                const existing = document.getElementById('tts-error-banner');
                if (existing) existing.remove();
            }

            _showTTSErrorBanner(message, actionLabel = null, onAction = null) {
                try {
                    this._clearTTSErrorBanner();
                    const banner = document.createElement('div');
                    banner.id = 'tts-error-banner';
                    banner.setAttribute('role', 'alert');
                    banner.style.cssText = [
                        'position:fixed', 'top:54px', 'left:50%', 'transform:translateX(-50%)',
                        'z-index:10050', 'display:flex', 'align-items:center', 'gap:10px',
                        'background:rgba(127,29,29,0.95)', 'color:#fef2f2',
                        'border:1px solid rgba(248,113,113,0.65)', 'border-radius:10px',
                        'padding:9px 14px', 'font-size:13px', 'font-weight:500',
                        'box-shadow:0 8px 24px rgba(0,0,0,0.45)', 'max-width:92vw',
                    ].join(';');
                    const textSpan = document.createElement('span');
                    textSpan.textContent = `⚠️ ${message}`;
                    banner.appendChild(textSpan);
                    if (actionLabel && typeof onAction === 'function') {
                        const actBtn = document.createElement('button');
                        actBtn.type = 'button';
                        actBtn.textContent = actionLabel;
                        actBtn.style.cssText = 'background:#f59e0b;color:#111827;border:none;border-radius:6px;padding:4px 10px;font-weight:600;cursor:pointer;white-space:nowrap;';
                        actBtn.onclick = () => {
                            this._clearTTSErrorBanner();
                            onAction();
                        };
                        banner.appendChild(actBtn);
                    }
                    const closeBtn = document.createElement('button');
                    closeBtn.type = 'button';
                    closeBtn.textContent = '✕';
                    closeBtn.setAttribute('aria-label', 'Dismiss');
                    closeBtn.style.cssText = 'background:transparent;color:#fecaca;border:none;cursor:pointer;font-size:14px;padding:0 4px;';
                    closeBtn.onclick = () => banner.remove();
                    banner.appendChild(closeBtn);
                    document.body.appendChild(banner);
                } catch (e) {
                    console.warn('[ClawdBot] Failed to render TTS error banner:', e);
                }
            }

            _showAudioBlockedBanner(base64, format, piece = { at: Date.now() }) {
                // Keep the blocked chunk at the front of the queue so clicking Play
                // unlocks AudioContext and plays the full reply in order.
                this.audioQueue.unshift({ ...piece, base64, format, heard: null });
                this.isPlaying = false;
                this._audioBlocked = true;   // nothing tries it again before the person touches the page
                this._wordsHeld = true;      // unheard words: until they are over or stopped
                for (const p of this.audioQueue) { p.heard?.(false, this._blockedWhy()); p.heard = null; p.waited = true; }
                this._trimPushes();
                this._showTTSErrorBanner(
                    'Browser blocked audio autoplay — click to hear the reply.',
                    '🔊 Play Audio',
                    () => this._playBlockedAudio()
                );
                if (!this._onBlockedTouch) {
                    this._onBlockedTouch = (e) => {
                        // The banner's own buttons decide for themselves. Escape and the like are no touch.
                        if (e.target?.closest?.('#tts-error-banner') || navigator.userActivation?.isActive === false) return;
                        this._unlockAudio();   // now, while the browser counts the touch
                        setTimeout(() => this._playBlockedAudio(), 0);   // after what was touched: a hang-up drops the words
                    };
                }
                document.addEventListener('click', this._onBlockedTouch, true);
                document.addEventListener('keydown', this._onBlockedTouch, true);
                AgentActivityChip.show('🔇', 'Click Play Audio');
                this._settleAfterReply();   // nothing is playing: do not stay on SPEAKING
            }

            _playBlockedAudio() {
                if (!this._audioBlocked) return;
                this._forgetBlockedAudio();
                this._clearTTSErrorBanner();
                this._dropPieces(this.audioQueue.filter((p) => this._tooOld(p)), 'old');
                if (!this.audioQueue.length) this._wordsHeld = false;
                this._unlockAudio();
                this.playNextAudio();
            }

            _forgetBlockedAudio() {
                this._audioBlocked = false;
                document.removeEventListener('click', this._onBlockedTouch, true);
                document.removeEventListener('keydown', this._onBlockedTouch, true);
            }

            // Words that have waited for a touch for 10 minutes are old news: they stay on the screen.
            _tooOld(piece) {
                return Date.now() - piece.at > 10 * 60 * 1000;
            }

            // Of the pushed messages that wait, the newest three stay. A reply to the person's own
            // question has no push and is never cut by this.
            _trimPushes() {
                const older = [...new Set(this.audioQueue.map((p) => p.push).filter(Boolean))].slice(0, -3);
                this._dropPieces(this.audioQueue.filter((p) => older.includes(p.push)), 'newer');
            }

            // Waiting words that will not be spoken after all: off the queue, and said so, here and,
            // for a push, to the server, whose sender was told that they wait. One line per message.
            _dropPieces(gone, reason) {
                if (!gone.length) return;
                this.audioQueue = this.audioQueue.filter((p) => !gone.includes(p));
                const why = { old: 'they waited more than 10 minutes', newer: 'newer words were waiting',
                    stopped: 'stopped before they were played' }[reason];
                for (const push of new Set(gone.map((p) => p.push))) {
                    ActionConsole.addEntry('system', `Not spoken, ${why}: the words stay on the screen`);
                    if (push) window._pushChannel?.dropped(push.id, reason);
                }
            }

            _pcmBase64ToBytes(base64Pcm) {
                const binary = atob(base64Pcm);
                const bytes = new Uint8Array(binary.length);
                for (let i = 0; i < binary.length; i++) {
                    bytes[i] = binary.charCodeAt(i);
                }
                return bytes;
            }

            _pcmBase64ToWavBase64(base64Pcm, sampleRate = 24000) {
                const pcmBytes = this._pcmBase64ToBytes(base64Pcm);
                const dataSize = pcmBytes.byteLength & ~1;
                const wav = new Uint8Array(44 + dataSize);
                const view = new DataView(wav.buffer);
                const writeStr = (off, s) => { for (let i = 0; i < s.length; i++) wav[off + i] = s.charCodeAt(i); };
                writeStr(0, 'RIFF');
                view.setUint32(4, 36 + dataSize, true);
                writeStr(8, 'WAVE');
                writeStr(12, 'fmt ');
                view.setUint32(16, 16, true);
                view.setUint16(20, 1, true); // PCM
                view.setUint16(22, 1, true); // mono
                view.setUint32(24, sampleRate, true);
                view.setUint32(28, sampleRate * 2, true);
                view.setUint16(32, 2, true);
                view.setUint16(34, 16, true);
                writeStr(36, 'data');
                view.setUint32(40, dataSize, true);
                wav.set(pcmBytes.subarray(0, dataSize), 44);
                let bin = '';
                for (let i = 0; i < wav.length; i++) bin += String.fromCharCode(wav[i]);
                return btoa(bin);
            }

            // piece: when the chunk came, whose push it is and who wants to know whether it was heard.
            async _schedulePcmChunk(base64Pcm, sampleRate = 24000, piece = { at: Date.now() }) {
                // Sample-accurate WebAudio scheduling for raw s16le PCM streaming chunks.
                // Falls back cleanly to buffered WAV playback if AudioContext is unavailable
                // or errors so audio is never silently dropped.
                if (!this._audioCtx) {
                    const wavB64 = this._pcmBase64ToWavBase64(base64Pcm, sampleRate);
                    this.playAudio(wavB64, 'wav', undefined, piece.heard, piece.push);
                    return;
                }
                try {
                    if (this._audioCtx.state === 'suspended') {
                        try { await this._audioCtx.resume(); } catch (_) {}   // can stay unanswered until a touch
                        if (this._audioCtx.state === 'running' && this._tooOld(piece)) {
                            this._dropPieces([piece], 'old');
                            return;
                        }
                    }
                    if (this._audioCtx.state !== 'running') {
                        const wavB64 = this._pcmBase64ToWavBase64(base64Pcm, sampleRate);
                        piece.heard?.(false, this._blockedWhy());
                        this._showAudioBlockedBanner(wavB64, 'wav', piece);
                        return;
                    }
                    const bytes = this._pcmBase64ToBytes(base64Pcm);
                    const numSamples = Math.floor(bytes.byteLength / 2);
                    if (numSamples === 0) {
                        piece.heard?.(false, 'the voice is empty');
                        return;
                    }

                    const view = new DataView(bytes.buffer, bytes.byteOffset, numSamples * 2);
                    const audioBuffer = this._audioCtx.createBuffer(1, numSamples, sampleRate);
                    const channel = audioBuffer.getChannelData(0);
                    for (let i = 0; i < numSamples; i++) {
                        channel[i] = view.getInt16(i * 2, true) / 32768.0;
                    }

                    if (!this._pcmScheduledSources) this._pcmScheduledSources = [];
                    const wasPlaying = this.isPlaying;
                    this.isPlaying = true;
                    if (!wasPlaying || !this._ttsPlaying) {
                        this.callbacks.onSpeaking();
                    } else if (this._voiceOverAt !== null) {
                        this.stt?.mute?.();       // it goes on after a pause: a hold in that may have opened the microphone
                    }
                    this._clearTTSErrorBanner();

                    const source = this._audioCtx.createBufferSource();
                    source.buffer = audioBuffer;
                    source.connect(this._analyser || this._audioCtx.destination);
                    const now = this._audioCtx.currentTime;
                    const startAt = Math.max(now + 0.015, this._pcmNextTime || 0);
                    this._pcmNextTime = startAt + audioBuffer.duration;
                    this._voiceOverAt = null;       // also after a pause: that goes on without onSpeaking()
                    this._voiceLasts((this._pcmNextTime - now) * 1000, () => this._audioCtx.currentTime * 1000);
                    this._pcmActiveCount = (this._pcmActiveCount || 0) + 1;
                    this._pcmScheduledSources.push(source);

                    source.onended = () => {
                        const idx = this._pcmScheduledSources.indexOf(source);
                        if (idx >= 0) this._pcmScheduledSources.splice(idx, 1);
                        this._pcmActiveCount = Math.max(0, (this._pcmActiveCount || 1) - 1);
                        if (this._pcmActiveCount === 0 && this.isPlaying) {
                            this._pcmNextTime = 0;
                            this.playNextAudio();
                        }
                    };
                    source.start(startAt);
                    piece.heard?.(true);
                } catch (err) {
                    console.warn('[ClawdBot] PCM chunk scheduling failed, falling back to WAV:', err);
                    try {
                        const wavB64 = this._pcmBase64ToWavBase64(base64Pcm, sampleRate);
                        this.playAudio(wavB64, 'wav', undefined, piece.heard, piece.push);
                    } catch (fbErr) {
                        piece.heard?.(false, 'the voice could not be played');
                        console.error('[ClawdBot] PCM->WAV fallback failed:', fbErr);
                    }
                }
            }

            _blockedWhy() {
                return 'the browser blocks sound until somebody touches the screen: the words wait there '
                    + 'and play after the touch (within 10 minutes), do not send them again';
            }

            // heard(ok, why): for a caller that wants to know whether this piece was played.
            // push: the pushed message this piece belongs to (none for the person's own replies).
            playAudio(base64Audio, format = 'wav', sampleRate = 24000, heard, push) {
                try {
                    // Skip audio if user switched to text mode mid-stream
                    if (window.TranscriptPanel?.textMode) {
                        console.log('[ClawdbotMode] Skipping audio chunk — text mode active');
                        heard?.(false, 'the app is in text mode: the words are on the screen only');
                        return;
                    }
                    if (format === 'pcm_s16le') {
                        // If a buffered WAV/MP3 element is currently playing (e.g. fallback),
                        // queue PCM behind it so voices never overlap. Otherwise schedule
                        // immediately onto the continuous WebAudio PCM timeline.
                        const bufferedActive = !!(this.currentSource || this.currentAudio || this.audioQueue.length > 0);
                        if (!bufferedActive && this._audioCtx && !this._holding()) {
                            if (this._drainTimer) {
                                clearTimeout(this._drainTimer);
                                this._drainTimer = null;
                            }
                            this._schedulePcmChunk(base64Audio, sampleRate, { at: Date.now(), heard, push });
                            return;
                        }
                        if (!this._audioCtx) {
                            // No AudioContext: wrap PCM in WAV header for HTMLAudioElement path
                            base64Audio = this._pcmBase64ToWavBase64(base64Audio, sampleRate);
                            format = 'wav';
                        }
                    }
                    // Queue audio - if already playing, it will play after current finishes
                    if (this._audioBlocked) heard?.(false, this._blockedWhy());   // behind words that wait
                    const waited = !!this._audioBlocked;
                    this.audioQueue.push({ base64: base64Audio, format, sampleRate, push,
                        at: Date.now(), waited, heard: waited ? null : heard });
                    if (waited) this._trimPushes();
                    // If a drain timer is pending (gap between chunks), cancel it and
                    // trigger playback immediately — the new chunk arrived, no need to wait.
                    // Without this, multi-sentence TTS has a 30s silence gap between
                    // sentences because playNextAudio set a drain timer but nothing wakes it.
                    if (this._drainTimer) {
                        clearTimeout(this._drainTimer);
                        this._drainTimer = null;
                        this.playNextAudio();
                    } else if (!this.isPlaying) {
                        // Nothing playing at all — start playback
                        this.playNextAudio();
                    }
                } catch (error) {
                    console.error('Failed to queue audio:', error);
                    heard?.(false, 'the voice could not be played');
                }
            }

            async playNextAudio() {
                if (this._audioBlocked) return;   // the queue waits for a touch
                if (this.audioQueue.length === 0) {
                    // Don't immediately transition to listening — more TTS chunks
                    // may be in-flight from streamed sentences. Wait briefly and
                    // check again so the stop button doesn't flash between sentences.
                    //
                    // 2026-05-19: extend the drain window while the server response
                    // stream is still open. Groq Orpheus has been observed taking
                    // 22-25 SECONDS to generate a single TTS chunk under load; the
                    // old 800ms wait empties the queue between chunks, STT resumes,
                    // and the mic captures the late chunk as user speech (echo).
                    // While _streamingResponseActive is true, wait up to 30s. The
                    // stream's finally{} clears the flag and re-arms the short
                    // timer so the mic releases promptly after the stream ends.
                    // Once it is closed nothing more can come: whoever answers at once must be
                    // heard, so the browser's own recogniser opens without a pause.
                    const pause = this._quickEar() ? 0 : 800;
                    const drainMs = this._streamingResponseActive ? 30000 : pause;
                    if (!this._drainTimer) {
                        this._voiceEnds(Date.now() + pause);
                        // Listen mode is no conversation: it writes on in the pause before the next piece.
                        if (!this._voiceActive && window.ModeSelector?.currentMode === 'listen') this._guardMic(1000);
                        this._drainTimer = setTimeout(() => {
                            this._drainTimer = null;
                            if (this.audioQueue.length > 0) {
                                // New chunk arrived during wait — keep playing
                                this.playNextAudio();
                            } else {
                                // Truly done — transition to listening
                                this._wordsHeld = false;
                                this.currentAudio = null;
                                this.isPlaying = false;
                                try {
                                    this.callbacks.onListening();
                                    WaveformModule.setAmplitude(0);
                                } finally {
                                    // Push audio outside a call paused wake word.
                                    this._pushWake?.resume();
                                }
                                if (window._sleepAfterResponse) {
                                    window._sleepAfterResponse = false;
                                    console.log('[Sleep] Farewell audio done — activating wake word mode');
                                    setTimeout(goToSleep, 600);
                                }
                            }
                        }, drainMs);
                    }
                    return;
                }
                // New chunk available — cancel any pending drain timer
                if (this._drainTimer) {
                    clearTimeout(this._drainTimer);
                    this._drainTimer = null;
                }
                // While he holds the button the voice waits: its start shuts the microphone and wipes his words.
                if (this._holding()) {
                    this._drainTimer = setTimeout(() => { this._drainTimer = null; this.playNextAudio(); }, 200);
                    return;
                }

                const piece = this.audioQueue.shift();
                const { base64, format, sampleRate, heard } = piece;
                if (format === 'pcm_s16le') {
                    // Drain any consecutive queued PCM chunks onto the WebAudio schedule
                    this._schedulePcmChunk(base64, sampleRate || 24000, piece);
                    while (this.audioQueue.length > 0 && this.audioQueue[0].format === 'pcm_s16le') {
                        const nextPcm = this.audioQueue.shift();
                        this._schedulePcmChunk(nextPcm.base64, nextPcm.sampleRate || 24000, nextPcm);
                    }
                    return;
                }
                this.isPlaying = true;
                this.callbacks.onSpeaking();

                if (this._audioCtx) {
                    // iOS-safe path: AudioContext was unlocked during user gesture,
                    // so decoding and playing here is allowed even after a long LLM turn.
                    try {
                        if (this._audioCtx.state === 'suspended') {
                            try { await this._audioCtx.resume(); } catch (_) {}
                            // resume() can stay unanswered until a touch, long after the words came.
                            if (this.isPlaying && this._audioCtx.state === 'running' && this._tooOld(piece)) {
                                this._dropPieces([piece], 'old');
                                this.playNextAudio();
                                return;
                            }
                        }
                        if (this._audioCtx.state !== 'running') {
                            console.warn('[ClawdBot] AudioContext still suspended (autoplay blocked)');
                            heard?.(false, this._blockedWhy());
                            this._showAudioBlockedBanner(base64, format, piece);
                            return;
                        }
                        const mimeType = format === 'mp3' ? 'audio/mpeg' : 'audio/wav';
                        const blob = this.base64ToBlob(base64, mimeType);
                        const arrayBuffer = await blob.arrayBuffer();
                        const audioBuffer = await new Promise((resolve, reject) => {
                            this._audioCtx.decodeAudioData(arrayBuffer, resolve, reject);
                        });

                        // Race condition fix: check if stopAudio was called during decode
                        if (!this.isPlaying) {
                            console.log('[ClawdBot] Audio cancelled during decode, skipping playback');
                            return;
                        }

                        this._clearTTSErrorBanner();
                        await new Promise((resolve) => {
                            const source = this._audioCtx.createBufferSource();
                            source.buffer = audioBuffer;
                            // Route through analyser for audio-reactive faces
                            source.connect(this._analyser || this._audioCtx.destination);
                            source.onended = resolve;
                            this.currentSource = source;
                            this._voiceLasts(audioBuffer.duration * 1000, () => this._audioCtx.currentTime * 1000);
                            source.start(0);
                            heard?.(true);
                        });

                        this.currentSource = null;
                    } catch (err) {
                        console.error('[ClawdBot] AudioContext playback failed:', err);
                        heard?.(false, 'the voice could not be played');
                        this.currentSource = null;
                        this._showTTSErrorBanner('Audio playback failed for this reply.');
                    }
                    this.playNextAudio();
                } else {
                    // Fallback: HTMLAudioElement path (AudioContext unavailable / never created)
                    // Race condition fix: check if stopAudio was called
                    if (!this.isPlaying) {
                        console.log('[ClawdBot] Audio cancelled, skipping playback');
                        return;
                    }
                    const mimeType = format === 'mp3' ? 'audio/mpeg' : 'audio/wav';
                    let audioUrl;
                    try {
                        audioUrl = URL.createObjectURL(this.base64ToBlob(base64, mimeType));
                    } catch (err) {              // damaged data: say so and go on with the next piece
                        console.error('Audio data is damaged:', err);
                        heard?.(false, 'the voice could not be played');
                        this._showTTSErrorBanner('Audio playback error for this reply.');
                        this.playNextAudio();
                        return;
                    }
                    const audio = new Audio(audioUrl);
                    audio.crossOrigin = 'anonymous';

                    // NEVER create a new suspended AudioContext and bind createMediaElementSource()
                    // here — binding a suspended AudioContext mutes <audio> completely with zero error.
                    // Only connect to analyser if an already-running AudioContext exists.
                    if (this._audioCtx && this._audioCtx.state === 'running' && this._analyser) {
                        try {
                            if (!this._fallbackSource) {
                                this._fallbackSource = this._audioCtx.createMediaElementSource(audio);
                                this._fallbackSource.connect(this._analyser);
                            }
                        } catch (e) {
                            console.warn('[ClawdBot] Fallback analyser setup failed:', e);
                        }
                    }

                    audio.onended = () => {
                        URL.revokeObjectURL(audioUrl);
                        this._fallbackSource = null;
                        this.playNextAudio();
                    };

                    audio.onerror = (e) => {
                        console.error('Audio playback error:', e);
                        heard?.(false, 'the voice could not be played');
                        URL.revokeObjectURL(audioUrl);
                        this._fallbackSource = null;
                        this._showTTSErrorBanner('Audio playback error for this reply.');
                        this.playNextAudio();
                    };

                    this.currentAudio = audio;
                    const playPromise = audio.play();
                    if (playPromise) {
                        playPromise.then(() => {
                            heard?.(true);
                            this._voiceLasts((audio.duration || Infinity) * 1000);
                            this._clearTTSErrorBanner();
                        }).catch(err => {
                            console.error('Audio play refused:', err.message);
                            // Only NotAllowedError is a block. A broken chunk is onerror's to skip.
                            if (err.name !== 'NotAllowedError') return;
                            heard?.(false, this._blockedWhy());
                            // Revoking the URL of an element still loading fires its error event.
                            audio.onerror = null;
                            URL.revokeObjectURL(audioUrl);
                            this._fallbackSource = null;
                            this.currentAudio = null;
                            this._showAudioBlockedBanner(base64, format, piece);
                        });
                    }
                }
            }

            stopAudio() {
                // Stop any scheduled streaming PCM buffers
                if (this._pcmScheduledSources && this._pcmScheduledSources.length > 0) {
                    for (const src of this._pcmScheduledSources) {
                        try { src.onended = null; src.stop(); } catch (_) {}
                    }
                    this._pcmScheduledSources = [];
                }
                this._pcmActiveCount = 0;
                this._pcmNextTime = 0;
                if (this._drainTimer) {
                    clearTimeout(this._drainTimer);
                    this._drainTimer = null;
                }
                // Stop AudioContext source if active
                if (this.currentSource) {
                    try { this.currentSource.stop(); } catch (_) {}
                    this.currentSource = null;
                }
                // Stop HTMLAudioElement if active (fallback path)
                if (this.currentAudio) {
                    this.currentAudio.pause();
                    this.currentAudio = null;
                }
                const waiting = this.audioQueue.filter((p) => p.waited);
                if (waiting.length) this._dropPieces(waiting, 'stopped');
                this.audioQueue = [];
                this.isPlaying = false;
                if (this._audioBlocked) this._clearTTSErrorBanner();   // its button has nothing left to play
                this._wordsHeld = false;
                this._forgetBlockedAudio();
                this._voiceEnds();
                // A stopped push never reaches the drain timer on the HTMLAudio path.
                this._pushWake?.resume();
            }

            base64ToBlob(base64, mimeType) {
                const byteCharacters = atob(base64);
                const byteNumbers = new Array(byteCharacters.length);
                for (let i = 0; i < byteCharacters.length; i++) {
                    byteNumbers[i] = byteCharacters.charCodeAt(i);
                }
                const byteArray = new Uint8Array(byteNumbers);
                return new Blob([byteArray], { type: mimeType });
            }
        }

        // ===== MODE SWITCHING =====
        // Manages switching between Hume EVI and Clawdbot modes
        window.ModeManager = {
            currentMode: 'supertonic',  // Default mode (Supertonic = STT + TTS, Clawdbot = LLM)
            clawdbotMode: null,
            humeAdapter: null,

            init(sharedSTT) {
                const selector = document.getElementById('voice-mode-select');
                if (selector) {
                    selector.addEventListener('change', (e) => {
                        const profileId = e.target.value;
                        // Map profile IDs to transport modes.
                        // 'hume' / 'hume-evi' → Hume EVI transport.
                        // Everything else (default, developer, etc.) → supertonic/Clawdbot transport.
                        const transportMode = (profileId === 'hume' || profileId === 'hume-evi') ? 'hume' : 'supertonic';
                        this.switchMode(transportMode);
                    });
                }

                // Initialize Clawdbot mode instance with shared STT (but don't connect yet)
                this.clawdbotMode = new ClawdBotMode(CONFIG, sharedSTT);

                // Set up Clawdbot callbacks
                this.clawdbotMode.setCallbacks({
                    onConnect: () => {
                        StatusModule.update('connected', 'CLAWDBOT');
                        FaceModule.setMood('happy');
                        FaceModule.blink();
                        setTimeout(() => FaceModule.setMood('neutral'), 1000);
                    },
                    onDisconnect: () => {
                        StatusModule.update('disconnected', 'OFFLINE');
                        FaceModule.setMood('neutral');
                        WaveformModule.setAmplitude(0);
                    },
                    onSpeaking: () => {
                        StatusModule.update('speaking', 'SPEAKING');
                        FaceModule.setMood('neutral');
                        WaveformModule.setSpeaking(true);  // Start mouth animation
                        MusicModule.duck(true);
                        document.getElementById('stop-button').style.display = '';
                        AgentActivityChip.setSpeaking(true);
                        // Mute mic while agent speaks to prevent echo feedback
                        if (this.clawdbotMode.stt) {
                            console.log('🔇 Muting mic during TTS');
                            if (this.clawdbotMode.stt.mute) {
                                this.clawdbotMode.stt.mute();
                            } else {
                                if (this.clawdbotMode.stt.isListening) this.clawdbotMode.stt.stop();
                                if (this.clawdbotMode.stt.resetProcessing) this.clawdbotMode.stt.resetProcessing();
                            }
                        }
                        this.clawdbotMode._ttsPlaying = true;
                        this.clawdbotMode._voiceOverAt = null;
                        this.clawdbotMode._voiceLeft = () => Infinity;     // until the piece begins
                        this.clawdbotMode._voiceBy = Date.now() + 20000;
                        // Words said before this reply are kept by the STT and sent after it: they stay on screen.
                        const heard = this.clawdbotMode._heard;
                        if (!this.clawdbotMode._ear()?.accumulatedText) this.clawdbotMode._heard = { text: '', shown: false };
                        else if (heard.shown) this.clawdbotMode._heard = { text: '', shown: false, kept: `${heard.kept || ''} ${heard.text}`.trim() };
                        clearTimeout(this.clawdbotMode._openTimer);   // it speaks again before the mic was open
                        // Reset guard timer — TTS is now actually playing, give it a fresh 20s window
                        this.clawdbotMode._guardMic(20000);
                    },
                    onListening: () => {
                        StatusModule.update('listening', 'LISTENING');
                        FaceModule.setMood('listening');
                        WaveformModule.setSpeaking(false);  // Stop mouth animation
                        WaveformModule.setAmplitude(0);
                        MusicModule.duck(false);
                        document.getElementById('stop-button').style.display = 'none';
                        AgentActivityChip.setSpeaking(false);
                        // Cancel guard timer — TTS finished normally
                        if (this.clawdbotMode._ttsGuardTimer) { clearTimeout(this.clawdbotMode._ttsGuardTimer); this.clawdbotMode._ttsGuardTimer = null; }
                        this.clawdbotMode._voiceEnds();
                        // _ttsPlaying stays true until the mic opens.
                        clearTimeout(this.clawdbotMode._openTimer);
                        this.clawdbotMode._openTimer = setTimeout(() => {
                            this.clawdbotMode._ttsPlaying = false;
                            if (this.clawdbotMode._wantsMic() && this.clawdbotMode.stt
                                // Skip resume if PTT mode is on (mic only opens on hold)
                                && !(this.clawdbotMode.stt._micMuted || this.clawdbotMode.stt._pttHolding)) {
                                console.log('🎤 Unmuting mic after TTS');
                                if (this.clawdbotMode.stt.resume) {
                                    this.clawdbotMode.stt.resume({ since: this.clawdbotMode._voiceOverAt });
                                } else {
                                    if (this.clawdbotMode.stt.resetProcessing) this.clawdbotMode.stt.resetProcessing();
                                    if (!this.clawdbotMode.stt.isListening) this.clawdbotMode.stt.start();
                                }
                            }
                            // Reply over → send anything the owner said while it was
                            // thinking (no-op when nothing was held).
                            this.clawdbotMode._flushHeldSpeech?.();
                        }, this.clawdbotMode._quickEar() ? this.clawdbotMode._speakerLag() : 300);
                    },
                    onMessage: (role, text) => {
                        console.log(`Clawdbot ${role}:`, text);
                    },
                    onError: (error) => {
                        // CLIENT-FACING RULE (Mike 2026-06-28): never put a raw agent/gateway
                        // error into a visible toast. Show a neutral line; raw to devtools only.
                        console.warn('Agent error:', error);
                        UIModule.showError('One moment…');
                        FaceModule.setMood('sad');
                        setTimeout(() => FaceModule.setMood('neutral'), 2000);
                    },
                    onMicProblem: (kind, running) => {
                        const cm = this.clawdbotMode;
                        this.micProblem(kind, running ? 'running' : window.PTTButton?._standalone || cm._holding() ? 'ptt'
                            : !cm._voiceActive && window.ModeSelector?.currentMode === 'listen' ? 'listen' : 'call');
                    }
                });
            },

            async switchMode(mode) {
                if (mode === this.currentMode) return;

                console.log(`Switching from ${this.currentMode} to ${mode}`);

                // Cleanup previous mode
                if (this.currentMode === 'hume') {
                    // Disconnect HumeAdapter if connected
                    if (this.humeAdapter && this.humeAdapter.isConnected) {
                        this.humeAdapter.disconnect();
                    }
                    // Restore original voice agent
                    window.voiceAgent = window.originalVoiceAgent;
                    // Switch provider back to supertonic
                    if (window.providerManager) {
                        window.providerManager.switchProvider('supertonic');
                    }
                    document.querySelectorAll('.controls-left, .controls-right').forEach(el => el.classList.add('hidden-in-clawdbot-mode'));
                } else if (this.currentMode === 'supertonic') {
                    // Disconnect Clawdbot if connected
                    if (this.clawdbotMode) {
                        this.clawdbotMode.disconnect();
                    }
                    // Hide Clawdbot UI
                    document.getElementById('clawdbot-container')?.classList.remove('active');
                }

                this.currentMode = mode;

                // Initialize new mode
                if (mode === 'hume') {
                    // Auto-select Hume TTS provider
                    if (window.providerManager) {
                        window.providerManager.switchProvider('hume');
                    }
                    // Create HumeAdapter if not exists
                    if (!this.humeAdapter) {
                        this.humeAdapter = new HumeAdapter(CONFIG);
                        this.humeAdapter.setCallbacks({
                            onConnect: () => {
                                StatusModule.update('connected', 'HUME EVI');
                                UIModule.setCallButtonState('connected');
                                FaceModule.setMood('happy');
                                FaceModule.blink();
                                setTimeout(() => FaceModule.setMood('neutral'), 1000);
                            },
                            onDisconnect: () => {
                                StatusModule.update('disconnected', 'OFFLINE');
                                UIModule.setCallButtonState('disconnected');
                                FaceModule.setMood('neutral');
                                WaveformModule.setAmplitude(0);
                            },
                            onSpeaking: () => {
                                StatusModule.update('speaking', 'SPEAKING');
                                FaceModule.setMood('neutral');
                                WaveformModule.setSpeaking(true);  // Start mouth animation
                                MusicModule.duck(true);
                            },
                            onListening: () => {
                                StatusModule.update('listening', 'LISTENING');
                                FaceModule.setMood('listening');
                                WaveformModule.setSpeaking(false);  // Stop mouth animation
                                WaveformModule.setAmplitude(0);
                                MusicModule.duck(false);
                            },
                            onTranscript: (text, isUser) => {
                                console.log(`${isUser ? 'User' : 'AI'}: ${text}`);
                                if (!isUser) {
                                    DJSoundboard.checkTriggers(text);
                                }
                            },
                            onError: (error) => {
                                // CLIENT-FACING RULE (Mike 2026-06-28): neutral toast only;
                                // raw error to devtools, never a visible toast.
                                console.warn('Voice adapter error:', error);
                                UIModule.showError('One moment…');
                                FaceModule.setMood('sad');
                                setTimeout(() => FaceModule.setMood('neutral'), 2000);
                            }
                        });
                    }
                    // Set HumeAdapter as the active voice agent
                    window.voiceAgent = this.humeAdapter;
                    // Show Hume UI
                    document.querySelectorAll('.controls-left, .controls-right').forEach(el => el.classList.remove('hidden-in-clawdbot-mode'));
                    StatusModule.update('disconnected', 'HUME EVI');
                } else if (mode === 'supertonic') {
                    // Supertonic mode: STT + Clawdbot LLM, TTS = whatever user chose
                    // Restore saved TTS provider (don't hardcode supertonic — user may have chosen Groq)
                    if (window.providerManager) {
                        const savedProvider = window.providerManager.selectedProvider || 'groq';
                        // Provider already set from server profile — just ensure UI is in sync
                        window.providerManager.switchProvider(savedProvider);
                    }
                    // Show Clawdbot UI and connect
                    document.getElementById('clawdbot-container')?.classList.add('active');
                    document.querySelectorAll('.controls-left, .controls-right').forEach(el => el.classList.add('hidden-in-clawdbot-mode'));
                    this.clawdbotMode.connect();
                }

                // Save to localStorage + server profile
                localStorage.setItem('voice_mode', mode);
                const pid = window._activeProfileData?.id || window.providerManager?._activeProfileId || 'default';
                fetch('/api/profiles/' + pid, {
                    method: 'PUT', headers: {'Content-Type':'application/json'},
                    body: JSON.stringify({ ui: { voice_mode: mode } })
                }).catch(() => {});
            },

            getCurrentMode() {
                return this.currentMode;
            },

            attachSTT(stt) {
                const cm = this.clawdbotMode;
                if (!cm || !stt) return;
                cm.stt = stt;
                cm._sttEarly = false;
                cm.watchSpeech();
                if (window.PTTButton?.pttMode) stt.pttMute();
                if (window.ModeSelector?.currentMode === 'listen') window.ModeSelector.select('listen');
            },

            inCall() {
                if (this.currentMode === 'hume') return !!this.humeAdapter?.isConnected;
                const cm = this.clawdbotMode;
                if (!cm) return false;
                if (cm.stt?.isListening && window.ModeSelector?.currentMode !== 'listen') return true;
                return !!cm._voiceActive && (!cm._startingSession || Date.now() - (cm._lastCallToggle || 0) > 2000);
            },

            // He cannot be heard. where: what he wanted to do ('call', 'ptt', 'listen') and could not even begin, so a call or
            // listen mode is taken back. 'running': it is on and goes on.
            micProblem(kind, where = 'call') {
                const cm = this.clawdbotMode;
                if (where === 'call') this.endCall();
                else if (where === 'listen') window.ModeSelector?.select('normal');
                cm?._sayMicTrouble(kind);
            },

            // This browser has no way to turn speech into words (also not the fallback in use).
            _noSpeechHere(stt) {
                const used = stt?._usingFallback && stt._fallback ? stt._fallback : stt;
                return used?.isSupported?.() === false;
            },

            async toggleVoice() {
                if (this.currentMode === 'hume') {
                    // Hume mode: use HumeAdapter
                    window.voiceAgent?.toggle();
                } else if (this.currentMode === 'supertonic') {
                    // Supertonic mode: toggle voice input
                    const cm = this.clawdbotMode;
                    if (!cm || !cm.stt) return;
                    if (this.inCall()) { this.endCall(); return; }
                    if (this._noSpeechHere(cm.stt)) { this.micProblem('unsupported'); return; }
                    UIModule.setCallButtonState('connected');
                    await cm.startVoiceInput();
                    if (!cm._voiceActive) this._showIdle();   // lit only for a call that is really on
                }
            },

            endCall() {
                const cm = this.clawdbotMode;
                if (cm) {
                    cm.stopVoiceInput();
                    if (window.PTTButton?.pttMode) cm.stt?.pttMute?.();   // stop() clears the provider's own mute
                }
                this._showIdle();
            },

            // Nothing runs any more: the button back to normal, the dot grey, the face at rest.
            _showIdle() {
                UIModule.setCallButtonState('disconnected');
                StatusModule.update('idle', 'READY');
                FaceModule.setMood('neutral');
                WaveformModule.setAmplitude(0);
                MusicModule.duck(false);
                document.getElementById('stop-button').style.display = 'none';
                document.getElementById('thought-bubbles')?.classList.remove('active');
                window.HaloSmokeFace?.setThinking(false);
                window.BigHeadFace?.setThinking(false);
            },

            stopAll() {
                // MUTE: Stop TTS audio playback only — do NOT abort the agent's
                // work, kill the call, or disconnect. The agent keeps working
                // silently. The user can still speak new requests.
                console.log('STOP AUDIO - muting TTS (agent keeps working)');
                // Stop TTS audio on both voice modes
                if (window._voiceConversation) {
                    window._voiceConversation.stopAudio?.();
                }
                const cm = this.clawdbotMode;
                if (cm) {
                    cm.stopAudio();
                    cm._ttsPlaying = false;
                    // More of the reply may be on its way. Spoken, it would cut him off in the middle of a word.
                    cm._hushed = cm._fetchAbortController;
                    cm._streamingResponseActive = false;
                    cm._settleAfterReply();
                    if (cm._voiceActive || cm._wantsMic()) cm.playNextAudio();   // nothing is left to play: he is heard, as after every voice
                }
                // Un-duck music if it was ducked for TTS
                MusicModule.duck(false);
                // Hide the stop button since audio is stopped
                document.getElementById('stop-button').style.display = 'none';
                // Face back to neutral (not speaking anymore)
                FaceModule.setMood('neutral');
                WaveformModule.setAmplitude(0);
            }
        };

        // ===== CLAWDBOT MODE STYLING =====
        // Controls remain fully functional in Clawdbot mode
        const style = document.createElement('style');
        style.textContent = `
            .controls-left.hidden-in-clawdbot-mode,
            .controls-right.hidden-in-clawdbot-mode {
                /* Controls remain clickable in Clawdbot mode */
                opacity: 1;
            }
        `;
        document.head.appendChild(style);

        // ===== VOICE CONVERSATION =====
        // Orchestrates STT -> Conversation API -> TTS flow
        class VoiceConversation {
            constructor(config) {
                this.config = config;
                this.isConnected = false;
                this.isProcessing = false;
                // Select STT provider from server profile (default: webspeech)
                const sttProvider = window._serverProfile?.stt?.provider || 'webspeech';
                if (sttProvider === 'deepgram-streaming' || sttProvider === 'deepgram') {
                    this.stt = new DeepgramStreamingSTT();
                    console.log('STT provider: Deepgram Streaming (WebSocket)');
                } else if (sttProvider === 'deepgram-batch') {
                    this.stt = new DeepgramSTT();
                    console.log('STT provider: Deepgram Nova-2 (batch)');
                } else if (sttProvider === 'groq') {
                    this.stt = new GroqSTT();
                    console.log('STT provider: Groq Whisper');
                } else if (sttProvider === 'external') {
                    this.stt = new ExternalSTT();
                    console.log('STT provider: External (user-provided API)');
                } else {
                    this.stt = new WebSpeechSTT();
                    console.log('STT provider: Chrome Web Speech');
                }
                this.ttsProvider = 'groq';
                this.ttsVoice = 'F3';
                this.audioContext = null;
                this.analyser = null;
                this.analyserData = null;
                this.analyserAnimationId = null;
                this.restartWakeAfter = false;  // Flag to resume wake detector after conversation
                this.sessionId = null;
                this._fetchAbortController = null;
                this.currentSource = null;

                this.callbacks = {
                    onConnect: () => {},
                    onDisconnect: () => {},
                    onSpeaking: () => {},
                    onListening: () => {},
                    onTranscript: (text, isUser) => {},
                    onError: (error) => {}
                };
            }

            setCallbacks(callbacks) {
                this.callbacks = { ...this.callbacks, ...callbacks };
            }

            setTTSProvider(provider, voice) {
                this.ttsProvider = provider;
                if (voice) this.ttsVoice = voice;
                console.log('TTS Provider set to:', provider, voice);
            }

            async connect() {
                if (this.isConnected || this.isProcessing) return;
                this.isProcessing = true;

                // Generate new session ID for this call
                this.sessionId = `session_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
                window._activeSessionId = this.sessionId;
                console.log('New conversation session:', this.sessionId);

                // Pause wake word detector during conversation
                if (window.wakeDetector && window.wakeDetector.isListening) {
                    window.wakeDetector.stop();
                    this.restartWakeAfter = true;
                } else if (window.ModeManager?.clawdbotMode?._pushWake?.takeOver()) {
                    // Push audio had paused it: this call now owns the restart.
                    this.restartWakeAfter = true;
                }

                if (!this.stt.isSupported()) {
                    this.callbacks.onError('Speech recognition not supported in this browser. Try Chrome!');
                    this.isProcessing = false;
                    return;
                }

                // Initialize audio context for TTS playback
                if (!this.audioContext) {
                    this.audioContext = new (window.AudioContext || window.webkitAudioContext)();
                    this.analyser = this.audioContext.createAnalyser();
                    this.analyser.fftSize = 2048;
                    this.analyser.smoothingTimeConstant = 0.55;
                    this.analyser.minDecibels = -95;
                    this.analyser.maxDecibels = -12;
                    this.analyserData = new Uint8Array(this.analyser.frequencyBinCount);
                    this.analyser.connect(this.audioContext.destination);
                    // Expose for audio-reactive face modules (e.g. HaloSmokeFace)
                    window.audioAnalyser = this.analyser;
                }

                // Set up STT callbacks
                this.stt.onResult = (transcript) => this.handleUserTranscript(transcript);
                this.stt.onError = (error) => {
                    console.error('STT error:', error);
                    if (error === 'not-allowed') {
                        this.callbacks.onError('Microphone access denied');
                        this.disconnect();
                    } else if (error === 'no-device') {
                        this.callbacks.onError('No microphone found');
                        this.disconnect();
                    } else if (error === 'network' || error === 'service-not-allowed') {
                        this.callbacks.onError('Speech recognition unavailable');
                        this.disconnect();
                    }
                };

                // Start listening — but MUTED until greeting finishes.
                // STT must not capture speech before the agent greets, otherwise
                // pre-greeting speech gets sent to the LLM and confuses the session.
                if (await this.stt.start()) {
                    this.stt.pause?.();  // Mute immediately — greeting will resume
                    this.isConnected = true;
                    this.isProcessing = false;
                    this.callbacks.onConnect();

                    // Auto-greet — await so STT stays muted until greeting TTS finishes.
                    // _sendSessionGreeting resumes STT + fires onListening in its finally block.
                    await this._sendSessionGreeting();
                } else {
                    this.isProcessing = false;
                    this.callbacks.onError('Failed to start speech recognition');
                }
            }

            async _sendSessionGreeting() {
                // Global cooldown: same 60s guard as ClawdbotMode._sendGreetingTrigger()
                // prevents double __session_start__ when both modes fire on reconnect.
                const now = Date.now();
                if (now - (window._lastSessionStartSentMs || 0) < 60000) {
                    console.warn('[VoiceConversation] Skipping greeting — global 60s cooldown active');
                    return;
                }
                window._lastSessionStartSentMs = now;
                // Pause STT so it doesn't pick up the agent's own greeting audio
                this.stt.pause?.();

                try {
                    FaceModule.setMood('thinking');
                    StatusModule.update('thinking', 'THINKING');

                    const uiContext = ModeManager.clawdbotMode?.getUIContext?.() || {};
                    const gatewayAgentId = (window._gatewayState.gateway_agent_id || '') || null;
                    const body = {
                        message: '__session_start__',
                        tts_provider: this.ttsProvider,
                        voice: this.ttsVoice,
                        session_id: this.sessionId,
                        ui_context: uiContext,
                        identified_person: window.cameraModule?.currentIdentity || null,
                        ...(gatewayAgentId ? { agent_id: gatewayAgentId } : {}),
                    };

                    const resp = await fetch(`${this.config.serverUrl}/api/conversation`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify(body),
                    });

                    if (!resp.ok) throw new Error('Greeting request failed');
                    const data = await resp.json();

                    FaceModule.setMood('neutral');
                    TranscriptPanel.removeThinking();
                    StatusModule.update('listening', 'LISTENING');

                    if (data.response) {
                        await this._processCommandTags(data.response);
                        let displayText = data.response
                            .replace(/\[CANVAS_MENU\]/gi, '')
                            .replace(/\[CANVAS:[^\]]*\]/gi, '')
                            .replace(/\[CANVAS_URL:[^\]]*\]/gi, '')
                            .replace(/\[CONNECTOR:[^\]]*\]/gi, '')
                            .replace(/\[BROWSE_ACTION:\{[\s\S]*?\}\]/gi, '')
                            .replace(/\[BROWSE:[^\]]*\]/gi, '')
                            .replace(/\[MUSIC_PLAY(?::[^\]]*)?\]/gi, '')
                            .replace(/\[MUSIC_STOP\]/gi, '')
                            .replace(CHARACTER_TAGS, '')
                            .replace(/\[MUSIC_(?:NEXT|MINIMIZE|EXPAND)\]/gi, '')
                            .replace(/\[MUSIC_(?:MINIMIZE|EXPAND)\]/gi, '')
                            .replace(/\[SLEEP\]/gi, '')
                            .replace(/\[MOOD:[^\]]*\]/gi, '')
                            .replace(/\[AIRADIO_[A-Z_]+(?::[^\]]*)?\]/gi, '')
                            .replace(/\[\s*\/?\s*voice\s*(?::[^\]\[]*)?\]/gi, '');  // voice-tool markup (services/voice_markup.py)
                        displayText = (window.__canvasAction?.strip(displayText) ?? displayText).trim();
                        this.callbacks.onTranscript(displayText, false);
                        TranscriptPanel.addMessage('assistant', displayText);
                    }
                    if (data.audio) {
                        await this.playTTS(data.audio);
                    }
                } catch (err) {
                    console.warn('Session greeting failed:', err);
                    FaceModule.setMood('neutral');
                    StatusModule.update('listening', 'LISTENING');
                } finally {
                    this.stt.resume?.();
                    this.callbacks.onListening();
                }
            }

            disconnect() {
                ModeManager?.clawdbotMode?.dropWaiting('the call had ended', true);
                this.stt.stop();
                this.stopAnalyserAnimation();
                this.isConnected = false;
                this.isProcessing = false;
                this.callbacks.onDisconnect();

                // Resume wake word detector after conversation
                if (this.restartWakeAfter && window.wakeDetector && window.wakeDetector.isSupported()) {
                    window.wakeDetector.start();
                    this.restartWakeAfter = false;
                }
            }

            async toggle() {
                if (this.isConnected) {
                    this.disconnect();
                } else {
                    await this.connect();
                }
            }

            async handleUserTranscript(transcript) {
                if (!transcript || !transcript.trim()) {
                    this.stt.resetProcessing();
                    return;
                }

                // ── Interrupt vs Steer (same logic as ClawdbotMode.sendMessage) ──
                // Check ClawdbotMode's _ttsPlaying to decide abort vs steer.
                if (this._fetchAbortController) {
                    const cm = ModeManager?.clawdbotMode;
                    if (cm?._ttsPlaying) {
                        // TTS playing → ABORT (stop spoken output)
                        this._fetchAbortController.abort();
                        this._fetchAbortController = null;
                        console.warn(`⛔ ABORT source: VoiceConversation.handleUserTranscript (TTS playing)`);
                        fetch(`${this.config.serverUrl}${convPath('abort')}`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ source: 'voice-handleUserTranscript', text: transcript.substring(0, 50) }),
                        }).catch(() => {});
                        this.stopAudio();
                    } else {
                        // Agent working silently → INTERJECT (smart routing)
                        console.log(`🔀 INTERJECT: "${transcript.substring(0,50)}" into active run`);
                        const droppedSince = ModeManager?.clawdbotMode?._waitTicket(true) || (() => null);
                        fetch(`${this.config.serverUrl}${convPath('interject')}`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ message: transcript, source: 'voice-handleUserTranscript' }),
                        }).then(r => r.json()).then(data => {
                            // delivered:false = the server handed it to nobody. Send it as the next
                            // turn once this stream is closed; it is already on screen.
                            if (data && data.delivered === false) {
                                const send = () => {
                                    const gone = droppedSince();
                                    if (gone) return TranscriptPanel.markNotSent(transcript, `not sent, ${gone}`);
                                    if (this._fetchAbortController) return setTimeout(send, 300);
                                    ModeManager?.clawdbotMode?._queueAfterRun(transcript, { skipDisplay: true, spoken: true });
                                };
                                send();
                                return;
                            }
                            const lane = data.lane || 'context';
                            const labels = { context: 'Note', steer: 'Steering', fast_lane: 'Quick' };
                            ActionConsole.addEntry('system', `${labels[lane]}: "${transcript.substring(0, 60)}"`);
                            // Fast lane responses come with text — display + TTS them.
                            // Strip + dispatch action tags (parseActionTags never existed —
                            // orphan call threw a swallowed TypeError and rendered raw tags. 2026-07-02)
                            if (lane === 'fast_lane' && data.response) {
                                const clean = (window.__canvasAction?.strip(data.response) ?? data.response).trim();
                                const cm = ModeManager?.clawdbotMode;
                                if (cm) {
                                    cm.displayMessage('assistant', clean);
                                    cm.callbacks.onMessage('assistant', clean);
                                }
                                window.__canvasAction?.dispatchFrom(data.response);
                                TranscriptPanel.addMessage('assistant', clean);
                            }
                        }).catch(() => {
                            ActionConsole.addEntry('system', `Interjecting: "${transcript.substring(0, 60)}"`);
                        });
                        // Show user text, reset STT for next input, and return.
                        // The existing streaming response will receive the steered/queued output.
                        this.callbacks.onTranscript(transcript, true);
                        TranscriptPanel.addMessage('user', transcript);
                        this.stt.resetProcessing();
                        return;
                    }
                } else {
                    this.stopAudio();
                }

                console.log('User said:', transcript);
                this.callbacks.onTranscript(transcript, true);
                TranscriptPanel.addMessage('user', transcript);

                // Show thinking state while waiting for response
                FaceModule.setMood('thinking');
                StatusModule.update('thinking', 'THINKING');
                TranscriptPanel.showThinking();
                document.getElementById('thought-bubbles')?.classList.add('active');
                window.HaloSmokeFace?.setThinking(true);
                window.BigHeadFace?.setThinking(true);

                // NOTE: STT stays running - isProcessing flag blocks new transcripts

                let _localAbortController = null;  // declared here so the finally block can compare it (FE-6)
                try {
                    // Gather UI context so the LLM knows about canvas pages, music state, etc.
                    const uiContext = ModeManager.clawdbotMode?.getUIContext?.() || {};
                    const gatewayAgentId = (window._gatewayState.gateway_agent_id || '') || null;

                    // Get AI response from backend
                    // Capture this stream's own controller so the finally only clears
                    // the shared slot when it still belongs to this stream (FE-6).
                    _localAbortController = new AbortController();
                    this._fetchAbortController = _localAbortController;
                    const response = await fetch(`${this.config.serverUrl}/api/conversation`, {
                        method: 'POST',
                        signal: this._fetchAbortController.signal,
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            message: transcript,
                            lane: 'voice',
                            tts_provider: this.ttsProvider,
                            voice: this.ttsVoice,
                            session_id: this.sessionId,
                            ui_context: uiContext,
                            identified_person: window.cameraModule?.currentIdentity || null,
                            ...(gatewayAgentId ? { agent_id: gatewayAgentId } : {}),
                            ...(window._maxResponseChars ? { max_response_chars: window._maxResponseChars } : {}),
                            ...(window.TranscriptPanel?.textMode ? { skip_tts: true } : {})
                        })
                    });

                    if (!response.ok) {
                        throw new Error('Conversation API failed');
                    }

                    const data = await response.json();

                    if (data.response) {
                        // Clear thinking state
                        FaceModule.setMood('neutral');
                        TranscriptPanel.removeThinking();
                        document.getElementById('thought-bubbles')?.classList.remove('active');
                        window.HaloSmokeFace?.setThinking(false);
                window.BigHeadFace?.setThinking(false);

                        console.log('AI responded:', data.response);
                        window.BigHeadFace?.detectMood(data.response);
                        const rawResponse = data.response;

                        // Process command tags from response
                        await this._processCommandTags(rawResponse);

                        // Strip tags from display text
                        const displayText = rawResponse
                            .replace(/```html[\s\S]*?```/gi, '')
                            .replace(/```[\s\S]*?```/g, '')
                            .replace(/\[CANVAS_MENU\]/gi, '')
                            .replace(/\[CANVAS:[^\]]*\]/gi, '')
                            .replace(/\[CANVAS_URL:[^\]]*\]/gi, '')
                            .replace(/\[CONNECTOR:[^\]]*\]/gi, '')
                            .replace(/\[BROWSE_ACTION:\{[\s\S]*?\}\]/gi, '')
                            .replace(/\[BROWSE:[^\]]*\]/gi, '')
                            .replace(/\[MUSIC_PLAY(?::[^\]]*)?\]/gi, '')
                            .replace(/\[MUSIC_STOP\]/gi, '')
                            .replace(CHARACTER_TAGS, '')
                            .replace(/\[MUSIC_(?:NEXT|MINIMIZE|EXPAND)\]/gi, '')
                            .replace(/\[MUSIC_(?:MINIMIZE|EXPAND)\]/gi, '')
                            .replace(/\[SESSION_RESET\]/gi, '')
                            .replace(/\[SUNO_GENERATE:[^\]]*\]/gi, '')
                            .replace(/\[JINGLE_GENERATE:[^\]]*\]/gi, '')
                            .replace(/\[SPOTIFY:[^\]]*\]/gi, '')
                            .replace(/\[SOUNDCLOUD:[^\]]*\]/gi, '')
                            .replace(/\[SOUNDCLOUD_PAGE:[^\]]*\]/gi, '')
                            .replace(/\[BANDCAMP:[^\]]*\]/gi, '')
                            .replace(/\[BANDCAMP_PAGE:[^\]]*\]/gi, '')
                            .replace(/\[REGISTER_FACE:[^\]]*\]/gi, '')
                            .replace(/\[SLEEP\]/gi, '')
                            .replace(/\[MOOD:[^\]]*\]/gi, '')
                            .replace(/\[AIRADIO_[A-Z_]+(?::[^\]]*)?\]/gi, '')
                            .replace(/\[\s*\/?\s*voice\s*(?::[^\]\[]*)?\]/gi, '');  // voice-tool markup (services/voice_markup.py)
                        const displayTextClean = (window.__canvasAction?.strip(displayText) ?? displayText).trim();

                        this.callbacks.onTranscript(displayTextClean, false);
                        TranscriptPanel.addMessage('assistant', displayTextClean);

                        // Play TTS if audio provided
                        if (data.audio) {
                            await this.playTTS(data.audio);
                        }
                    }

                } catch (error) {
                    if (error.name === 'AbortError') {
                        console.log('Previous request aborted (interrupt)');
                    } else {
                        console.error('Conversation error:', error);
                        this.callbacks.onError(`Failed to get response: ${error.message}`);
                        // Clear thinking on error
                        FaceModule.setMood('sad');
                        setTimeout(() => FaceModule.setMood('neutral'), 2000);
                    }
                } finally {
                    if (this._fetchAbortController === _localAbortController) {
                        this._fetchAbortController = null;
                    }
                    // Reset processing flag to allow new transcripts
                    TranscriptPanel.removeThinking();
                    document.getElementById('thought-bubbles')?.classList.remove('active');
                    window.HaloSmokeFace?.setThinking(false);
                window.BigHeadFace?.setThinking(false);
                    this.stt.resetProcessing();
                    this.callbacks.onListening();
                }
            }

            async _processCommandTags(text) {
                // [CANVAS_MENU]
                if (/\[CANVAS_MENU\]/i.test(text)) {
                    console.log('[Canvas] CANVAS_MENU trigger detected');
                    CanvasControl.showMenu?.() || document.getElementById('canvas-menu-button')?.click();
                }
                // [CANVAS:pagename]
                const canvasMatch = text.match(/\[CANVAS:([^\]]+)\]/i);
                if (canvasMatch) {
                    const pageName = canvasMatch[1].trim();
                    console.log('[Canvas] CANVAS page trigger:', pageName);
                    ActionConsole.addEntry('system', `Canvas: opening ${pageName}`);
                    try {
                        await fetch(`${CONFIG.serverUrl}/api/canvas/manifest/sync`, { method: 'POST' });
                        await window.CanvasMenu?.loadManifest();
                    } catch (e) { console.warn('[Canvas] manifest sync failed:', e); }
                    CanvasControl.showPage?.(pageName);
                }
                // [CANVAS_URL:https://example.com]
                openCanvasUrlTag(text);
                // [CONNECTOR:cx_id]
                window.ConnectorsMenu?.showConnectorTag?.(text);
                // [BROWSE:url] / [BROWSE_ACTION:{...}]
                openBrowseTag(text, { serverUrl: CONFIG.serverUrl });
                runBrowseActionTags(text, { serverUrl: CONFIG.serverUrl });
                // [MUSIC_PLAY] [MUSIC_STOP] [MUSIC_NEXT] [SPOTIFY:] [SOUNDCLOUD:] [BANDCAMP:]
                runMusicTags(text);
                if (/\[MUSIC_MINIMIZE\]/i.test(text)) window.musicPlayer?.collapsePanel();
                if (/\[MUSIC_EXPAND\]/i.test(text)) window.musicPlayer?.expandPanel();
                // [SUNO_GENERATE:prompt] — may appear multiple times
                [...text.matchAll(/\[SUNO_GENERATE:([^\]]+)\]/gi)].forEach(m => {
                    window.sunoModule?.generate(m[1].trim());
                });
                // [SOUNDCLOUD_PAGE:url]
                const soundcloudPageMatch = text.match(/\[SOUNDCLOUD_PAGE:([^\]]+)\]/i);
                if (soundcloudPageMatch) {
                    window.openEmbedCanvasPage?.('soundcloud', soundcloudPageMatch[1].trim());
                }
                // [BANDCAMP_PAGE:url]
                const bandcampPageMatch = text.match(/\[BANDCAMP_PAGE:([^\]]+)\]/i);
                if (bandcampPageMatch) {
                    window.openEmbedCanvasPage?.('bandcamp', bandcampPageMatch[1].trim());
                }
                // [CANVAS_ACTION:{...JSON...}] — voice-path canvas form fill/submit
                // (streaming path handles this in checkCanvasInStream; this covers the
                // non-streamed /api/conversation voice + greeting responses. 2026-07-02)
                window.__canvasAction?.dispatchFrom(text);
                // [REGISTER_FACE:name]
                const registerFaceMatch = text.match(/\[REGISTER_FACE:([^\]]+)\]/i);
                if (registerFaceMatch) {
                    const personName = registerFaceMatch[1].trim();
                    const cam = window.cameraModule;
                    if (cam && cam.stream) {
                        const ctx = cam.canvas.getContext('2d');
                        cam.canvas.width = 640; cam.canvas.height = 480;
                        ctx.drawImage(cam.video, 0, 0, 640, 480);
                        const imageData = cam.canvas.toDataURL('image/jpeg', 0.8);
                        fetch(`${CONFIG.serverUrl}/api/faces/${encodeURIComponent(personName)}`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ image: imageData })
                        }).then(() => {
                            console.log(`[FaceReg] Registered face: ${personName}`);
                            window.FacePanel?.loadFaces();
                            window.FaceID?.loadKnownFaces();
                        }).catch(e => console.error('[FaceReg] Error:', e));
                    }
                }
                // [MOOD:xxx] — agent-driven expression change
                const _moodMatch = text.match(/\[MOOD:(neutral|happy|sad|angry|thinking|surprised|listening)\]/i);
                if (_moodMatch) {
                    console.log('[Mood] Agent set mood:', _moodMatch[1].toLowerCase());
                    FaceModule.setMood(_moodMatch[1].toLowerCase());
                }
                // [SLEEP]
                if (/\[SLEEP\]/i.test(text)) {
                    console.log('[Sleep] Agent requested sleep — will disconnect after audio');
                    window._sleepAfterResponse = true;
                }
                // [AIRADIO_*] — final-pass dispatch. Each unique (verb,data) fires once.
                {
                    const _seen = new Set();
                    const _re = /\[AIRADIO_([A-Z_]+)(?::([^\]]*))?\]/gi;
                    let _m;
                    while ((_m = _re.exec(text)) !== null) {
                        const v = _m[1].toUpperCase();
                        const d = (_m[2] || '').trim();
                        const k = `${v}:${d}`;
                        if (_seen.has(k)) continue;
                        _seen.add(k);
                        window.airadioDispatch?.(v, d);
                    }
                }
                // HTML canvas page
                const htmlMatch =
                    text.match(/```html\s*(<!DOCTYPE\s+html[\s\S]*?<\/html>)/i) ||
                    text.match(/```html\s*(<html[\s\S]*?<\/html>)/i);
                if (htmlMatch && ModeManager.clawdbotMode?._saveAndShowHtml) {
                    console.log('[Canvas] Complete HTML detected, saving...');
                    ModeManager.clawdbotMode._saveAndShowHtml(htmlMatch[1].trim());
                }
            }

            async playTTS(audioBase64) {
                // Skip if user is in text mode
                if (window.TranscriptPanel?.textMode) {
                    console.log('[VoiceConversation] Skipping TTS — text mode active');
                    return;
                }
                // Stop any currently playing audio — only one TTS plays at a time
                this.stopAudio();
                this.callbacks.onSpeaking();

                try {
                    const audioData = this.base64ToArrayBuffer(audioBase64);
                    const audioBuffer = await this.audioContext.decodeAudioData(audioData);

                    // Await audio completion so callers' finally blocks don't fire
                    // onListening() while TTS is still playing (which was restarting
                    // the mic mid-speech and causing echo).
                    await new Promise((resolve) => {
                        const source = this.audioContext.createBufferSource();
                        source.buffer = audioBuffer;
                        source.connect(this.analyser);
                        source.onended = () => {
                            this.stopAnalyserAnimation();
                            WaveformModule.setAmplitude(0);
                            resolve();
                        };
                        this.currentSource = source;
                        source.start(0);
                        this.startAnalyserAnimation();
                    });
                    this.currentSource = null;

                } catch (error) {
                    console.error('TTS playback error:', error);
                    // onListening is called by the caller's finally block
                }
            }

            stopAudio() {
                if (this.currentSource) {
                    try { this.currentSource.stop(); } catch (_) {}
                    this.currentSource = null;
                }
            }

            startAnalyserAnimation() {
                if (this.analyserAnimationId) return;

                const updateAmplitude = () => {
                    if (!this.analyser) {
                        this.analyserAnimationId = null;
                        return;
                    }

                    this.analyser.getByteFrequencyData(this.analyserData);

                    let sum = 0;
                    const voiceRange = Math.floor(this.analyserData.length * 0.6);
                    for (let i = 0; i < voiceRange; i++) {
                        sum += this.analyserData[i];
                    }
                    const average = sum / voiceRange;
                    const normalizedAmplitude = average / 255;

                    // Boost amplitude significantly for visible mouth animation
                    // Minimum 0.3 when any audio detected, max 1.0
                    const boostedAmplitude = normalizedAmplitude > 0.05
                        ? Math.max(0.3, normalizedAmplitude * 2.5)
                        : 0;
                    WaveformModule.setAmplitude(Math.min(1, boostedAmplitude));

                    this.analyserAnimationId = requestAnimationFrame(updateAmplitude);
                };

                updateAmplitude();
            }

            stopAnalyserAnimation() {
                if (this.analyserAnimationId) {
                    cancelAnimationFrame(this.analyserAnimationId);
                    this.analyserAnimationId = null;
                }
            }

            base64ToArrayBuffer(base64) {
                const binary = atob(base64);
                const bytes = new Uint8Array(binary.length);
                for (let i = 0; i < binary.length; i++) {
                    bytes[i] = binary.charCodeAt(i);
                }
                return bytes.buffer;
            }
        }

        // ===== VOICE ADAPTER INTERFACE =====
        // This is the interface that different AI providers implement
        class VoiceAdapter {
            constructor(config) {
                this.config = config;
                this.isConnected = false;
                this.isConnecting = false;
                this.callbacks = {
                    onConnect: () => {},
                    onDisconnect: () => {},
                    onSpeaking: () => {},
                    onListening: () => {},
                    onTranscript: (text, isUser) => {},
                    onError: (error) => {}
                };
            }

            setCallbacks(callbacks) {
                this.callbacks = { ...this.callbacks, ...callbacks };
            }

            async connect() {
                throw new Error('connect() must be implemented by adapter');
            }

            disconnect() {
                throw new Error('disconnect() must be implemented by adapter');
            }

            async toggle() {
                if (this.isConnected) {
                    this.disconnect();
                } else {
                    await this.connect();
                }
            }
        }

        // ===== HUME ADAPTER =====
        class HumeAdapter extends VoiceAdapter {
            constructor(config) {
                super(config);
                this.socket = null;
                this.mediaRecorder = null;
                this.audioContext = null;
                this.analyser = null;
                this.analyserData = null;
                this.audioQueue = [];
                this.isPlayingAudio = false;
                this.analyserAnimationId = null;
                // DJ clip tracking - prevent overlapping clips
                this.clipPlaying = false;
                this.currentClipAudio = null;
                // Wake detector state (like VoiceConversation)
                this.restartWakeAfter = false;
            }

            async getAccessToken() {
                const response = await fetch(`${this.config.serverUrl}/api/hume/token`);
                if (!response.ok) throw new Error('Failed to get Hume access token');
                const data = await response.json();
                if (data.config_id) {
                    this.config.hume = this.config.hume || {};
                    this.config.hume.configId = data.config_id;
                }
                return data.access_token;
            }

            async connect() {
                if (this.isConnecting || this.isConnected) return;
                this.isConnecting = true;

                // Pause wake word detector during Hume conversation
                if (window.wakeDetector && window.wakeDetector.isListening) {
                    window.wakeDetector.stop();
                    this.restartWakeAfter = true;
                } else if (window.ModeManager?.clawdbotMode?._pushWake?.takeOver()) {
                    // Push audio had paused it: this call now owns the restart.
                    this.restartWakeAfter = true;
                }

                try {
                    const accessToken = await this.getAccessToken();
                    const wsUrl = `wss://api.hume.ai/v0/evi/chat?config_id=${this.config.hume.configId}&access_token=${accessToken}`;

                    this.socket = new WebSocket(wsUrl);

                    this.socket.onopen = async () => {
                        this.isConnected = true;
                        this.isConnecting = false;
                        this.callbacks.onConnect();
                        await this.startAudioCapture();
                    };

                    this.socket.onmessage = (event) => {
                        const message = JSON.parse(event.data);
                        this.handleMessage(message);
                    };

                    this.socket.onerror = (error) => {
                        console.error('Hume WebSocket error:', error);
                        this.callbacks.onError('Connection error');
                    };

                    this.socket.onclose = () => {
                        this.isConnected = false;
                        this.isConnecting = false;
                        this.stopAudioCapture();
                        this.callbacks.onDisconnect();
                        // Resume wake word detector after unexpected disconnect
                        if (this.restartWakeAfter && window.wakeDetector && window.wakeDetector.isSupported()) {
                            window.wakeDetector.start();
                            this.restartWakeAfter = false;
                        }
                    };
                } catch (error) {
                    this.isConnecting = false;
                    this.callbacks.onError(error.message);
                    throw error;
                }
            }

            disconnect() {
                if (this.socket) {
                    this.socket.close();
                    this.socket = null;
                }
                this.stopAudioCapture();
                this.isConnected = false;

                // Resume wake word detector after Hume conversation
                if (this.restartWakeAfter && window.wakeDetector && window.wakeDetector.isSupported()) {
                    window.wakeDetector.start();
                    this.restartWakeAfter = false;
                }
            }

            handleMessage(message) {
                switch (message.type) {
                    case 'user_message':
                        if (message.message?.content) {
                            this.callbacks.onTranscript(message.message.content, true);
                        }
                        this.callbacks.onListening();
                        break;

                    case 'assistant_message':
                        if (message.message?.content) {
                            this.callbacks.onTranscript(message.message.content, false);
                        }
                        break;

                    case 'audio_output':
                        if (message.data) {
                            this.callbacks.onSpeaking();
                            this.queueAudio(message.data);
                        }
                        break;

                    case 'assistant_end':
                        this.callbacks.onListening();
                        break;

                    case 'user_interruption':
                        this.audioQueue = [];
                        this.isPlayingAudio = false;
                        break;

                    case 'tool_call':
                        // Handle tool calls from the AI
                        this.handleToolCall(message);
                        break;

                    case 'error':
                        this.callbacks.onError(message.message || 'Unknown error');
                        break;
                }
            }

            async startAudioCapture() {
                try {
                    const stream = await navigator.mediaDevices.getUserMedia({
                        audio: { echoCancellation: true, noiseSuppression: true, sampleRate: 16000 }
                    });

                    const mimeType = MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
                        ? 'audio/webm;codecs=opus' : 'audio/webm';

                    this.mediaRecorder = new MediaRecorder(stream, { mimeType });

                    this.mediaRecorder.ondataavailable = async (event) => {
                        if (event.data.size > 0 && this.socket?.readyState === WebSocket.OPEN) {
                            const arrayBuffer = await event.data.arrayBuffer();
                            const base64 = this.arrayBufferToBase64(arrayBuffer);
                            this.socket.send(JSON.stringify({ type: 'audio_input', data: base64 }));
                        }
                    };

                    this.mediaRecorder.start(100);
                } catch (error) {
                    console.error('Audio capture error:', error);
                    this.callbacks.onError('Microphone access denied');
                }
            }

            stopAudioCapture() {
                if (this.mediaRecorder && this.mediaRecorder.state !== 'inactive') {
                    this.mediaRecorder.stop();
                }
            }

            queueAudio(base64Data) {
                this.audioQueue.push(base64Data);
                if (!this.isPlayingAudio) this.playNextAudio();
            }

            async playNextAudio() {
                if (this.audioQueue.length === 0) {
                    this.isPlayingAudio = false;
                    // Stop analyser animation and reset waveform
                    this.stopAnalyserAnimation();
                    WaveformModule.setAmplitude(0);
                    // Unduck music when done speaking
                    this.callbacks.onListening();
                    return;
                }

                this.isPlayingAudio = true;
                // Duck music when starting to speak
                this.callbacks.onSpeaking();
                const base64Data = this.audioQueue.shift();

                try {
                    if (!this.audioContext) {
                        this.audioContext = new (window.AudioContext || window.webkitAudioContext)();
                    }

                    // Create analyser if not exists
                    if (!this.analyser) {
                        this.analyser = this.audioContext.createAnalyser();
                        this.analyser.fftSize = 2048;
                        this.analyser.smoothingTimeConstant = 0.55;
                        this.analyser.minDecibels = -95;
                        this.analyser.maxDecibels = -12;
                        this.analyserData = new Uint8Array(this.analyser.frequencyBinCount);
                        this.analyser.connect(this.audioContext.destination);
                        // Expose for audio-reactive face modules (e.g. HaloSmokeFace)
                        window.audioAnalyser = this.analyser;
                    }

                    const audioData = this.base64ToArrayBuffer(base64Data);
                    const audioBuffer = await this.audioContext.decodeAudioData(audioData);

                    const source = this.audioContext.createBufferSource();
                    source.buffer = audioBuffer;
                    // Connect through analyser instead of directly to destination
                    source.connect(this.analyser);
                    source.onended = () => this.playNextAudio();
                    source.start(0);

                    // Start real-time amplitude analysis
                    this.startAnalyserAnimation();
                } catch (error) {
                    console.error('Audio playback error:', error);
                    this.playNextAudio();
                }
            }

            startAnalyserAnimation() {
                if (this.analyserAnimationId) return; // Already running

                const updateAmplitude = () => {
                    if (!this.analyser || !this.isPlayingAudio) {
                        this.analyserAnimationId = null;
                        return;
                    }

                    // Get frequency data
                    this.analyser.getByteFrequencyData(this.analyserData);

                    // Calculate average amplitude (focus on voice frequencies)
                    let sum = 0;
                    const voiceRange = Math.floor(this.analyserData.length * 0.6); // Lower 60% = voice
                    for (let i = 0; i < voiceRange; i++) {
                        sum += this.analyserData[i];
                    }
                    const average = sum / voiceRange;
                    const normalizedAmplitude = average / 255;

                    // Boost amplitude significantly for visible mouth animation
                    // Minimum 0.3 when any audio detected, max 1.0
                    const boostedAmplitude = normalizedAmplitude > 0.05
                        ? Math.max(0.3, normalizedAmplitude * 2.5)
                        : 0;
                    WaveformModule.setAmplitude(Math.min(1, boostedAmplitude));

                    this.analyserAnimationId = requestAnimationFrame(updateAmplitude);
                };

                updateAmplitude();
            }

            stopAnalyserAnimation() {
                if (this.analyserAnimationId) {
                    cancelAnimationFrame(this.analyserAnimationId);
                    this.analyserAnimationId = null;
                }
            }

            arrayBufferToBase64(buffer) {
                const bytes = new Uint8Array(buffer);
                let binary = '';
                for (let i = 0; i < bytes.byteLength; i++) {
                    binary += String.fromCharCode(bytes[i]);
                }
                return btoa(binary);
            }

            base64ToArrayBuffer(base64) {
                const binary = atob(base64);
                const bytes = new Uint8Array(binary.length);
                for (let i = 0; i < binary.length; i++) {
                    bytes[i] = binary.charCodeAt(i);
                }
                return bytes.buffer;
            }

            async handleToolCall(message) {
                const toolName = message.name;
                const toolCallId = message.tool_call_id;
                const parameters = JSON.parse(message.parameters || '{}');

                console.log('Tool call:', toolName, parameters);

                let result = { success: false, error: 'Unknown tool' };

                try {
                    // Map song tool names to track files (populated by music library)
                    const songTools = {};

                    // Map sound tool names to sound files
                    const soundTools = {
                        'play_airhorn': 'air_horn',
                        'play_scratch': 'scratch_long',
                        'play_rewind': 'rewind',
                        'play_crowd_cheer': 'crowd_cheer',
                        'play_yeah': 'yeah',
                        'play_lets_go': 'lets_go',
                        'play_sad_trombone': 'sad_trombone'
                    };

                    // DJ Clips - pre-recorded segments (add custom clips to sounds/DJ-clips/)
                    const djClipTools = {};

                    if (songTools[toolName]) {
                        // Individual song tool - play that specific track
                        result = await this.handleSongTool(toolName, songTools[toolName]);
                    } else if (djClipTools[toolName]) {
                        // DJ Clip - pre-recorded segment, duck music and play clip
                        result = await this.handleDJClipTool(toolName, djClipTools[toolName]);
                    } else if (soundTools[toolName]) {
                        // Individual sound tool - play that sound effect
                        DJSoundboard.play(soundTools[toolName]);
                        result = { success: true, message: `Sound effect played. Keep talking - don't pause or wait!` };
                    } else {
                        switch (toolName) {
                            case 'ask_clawdbot':
                                result = await this.handleClawdbotTool(parameters);
                                break;
                            case 'play_music':
                                result = await this.handleMusicTool(parameters);
                                break;
                            case 'dj_soundboard':
                                result = this.handleSoundboardTool(parameters);
                                break;
                            case 'look_and_see':
                                result = await this.handleVisionTool(parameters);
                                break;
                            default:
                                result = { success: false, error: `Unknown tool: ${toolName}` };
                        }
                    }
                } catch (error) {
                    result = { success: false, error: error.message };
                }

                // Send tool response back to Hume
                this.sendToolResponse(toolCallId, result);
            }

            async handleSongTool(toolName, filename) {
                const musicModule = window.musicPlayer;

                // TWO-PHASE APPROACH:
                // Phase 1: Fetch metadata and return context to DJ IMMEDIATELY
                // Phase 2: Start crossfade in background while DJ talks

                try {
                    const url = `${CONFIG.serverUrl}/api/music?action=play&track=${encodeURIComponent(filename)}`;
                    const response = await musicModule._askSignedIn(url);
                    const data = await response.json();

                    if (data.track) {
                        // Build intro context for DJ
                        const track = data.track;
                        let introContext = `Coming up next: ${track.title}.`;

                        // Add DJ intro hints if available
                        if (track.dj_intro_hints && track.dj_intro_hints.length > 0) {
                            const randomHint = track.dj_intro_hints[Math.floor(Math.random() * track.dj_intro_hints.length)];
                            introContext += ` ${randomHint}`;
                        }

                        // Add phone number for sponsored tracks
                        if (track.phone_number) {
                            introContext += ` Phone: ${track.phone_number}.`;
                        }

                        // Add description
                        if (track.description) {
                            introContext += ` ${track.description}`;
                        }

                        console.log('Song tool: Returning context to DJ, starting crossfade async');

                        // PHASE 2: Start crossfade in background (don't await!)
                        // This runs while DJ is talking/introducing the song
                        const trackUrl = `${CONFIG.serverUrl}/music/${track.filename || filename}`;

                        // Use setTimeout to ensure response is sent first
                        setTimeout(() => {
                            if (musicModule.isPlaying) {
                                // Crossfade from current to new
                                musicModule.crossfade(trackUrl, track);
                            } else {
                                // Nothing playing, just start the new track
                                musicModule.audio.src = trackUrl;
                                musicModule.audio.volume = musicModule.volume;
                                musicModule.audio.play();
                                musicModule.isPlaying = true;
                                musicModule.currentTrack = track.filename || filename;
                                musicModule.currentMetadata = track;
                                musicModule.button.classList.add('active');
                                musicModule.panel.classList.add('playing');
                                musicModule._syncPlayButtons(true);
                                if (musicModule.panelState === 'closed') musicModule.openPanel();
                                musicModule.trackName.textContent = track.title || filename;
                            }
                        }, 100);  // Small delay to ensure response goes out first

                        // Return intro context immediately so DJ can talk while song loads
                        return {
                            success: true,
                            message: introContext,
                            track: track
                        };
                    }
                } catch (error) {
                    console.error('Song tool error:', error);
                }

                return { success: false, error: 'Failed to play track' };
            }

            async handleDJClipTool(toolName, clipInfo) {
                const musicModule = window.musicPlayer;

                // Prevent multiple clips from playing at once
                if (this.clipPlaying) {
                    console.log('DJ clip already playing, ignoring:', toolName);
                    return {
                        success: false,
                        message: 'A DJ clip is already playing! Wait for it to finish before playing another.'
                    };
                }

                // DJ Clips are pre-recorded segments - DJ should stay silent
                // Duck the music, play the clip, then restore music volume

                try {
                    console.log('Playing DJ clip:', toolName, clipInfo);
                    this.clipPlaying = true;
                    this.currentClipAudio = new Audio(`${CONFIG.serverUrl}/sounds/${clipInfo.file}`);
                    this.currentClipAudio.volume = 0.9;  // Clip at 90% volume

                    // Duck the music significantly for clips (to 20%)
                    if (musicModule.isPlaying) {
                        const activeAudio = musicModule.activeAudio === 1 ? musicModule.audio1 : musicModule.audio2;
                        activeAudio.volume = musicModule.volume * 0.2;
                    }

                    // Play the clip
                    await this.currentClipAudio.play();

                    // Restore music volume and reset flag when clip ends
                    this.currentClipAudio.addEventListener('ended', () => {
                        this.clipPlaying = false;
                        this.currentClipAudio = null;
                        if (musicModule.isPlaying) {
                            const activeAudio = musicModule.activeAudio === 1 ? musicModule.audio1 : musicModule.audio2;
                            activeAudio.volume = musicModule.volume;
                        }
                        console.log('DJ clip ended, music restored');
                    });

                    // Return immediately - tell DJ to stay silent
                    return {
                        success: true,
                        message: `Playing pre-recorded DJ clip (${clipInfo.duration} seconds). STAY COMPLETELY SILENT until the clip finishes. Do not talk over yourself.`,
                        duration: clipInfo.duration
                    };

                } catch (error) {
                    this.clipPlaying = false;
                    this.currentClipAudio = null;
                    console.error('DJ clip error:', error);
                    return { success: false, error: 'Failed to play DJ clip' };
                }
            }

            async handleMusicTool(params) {
                const action = params.action || 'status';
                const musicModule = window.musicPlayer;

                switch (action) {
                    case 'list':
                        const tracks = musicModule.metadata || {};
                        return {
                            success: true,
                            tracks: Object.entries(tracks).map(([file, info]) => ({
                                file,
                                title: info.title,
                                artist: info.artist,
                                description: info.description
                            }))
                        };
                    case 'play':
                        const started = await musicModule.play(params.track);
                        if (started && !started.ok) return { success: false, error: started.why };
                        // Small delay to ensure metadata is set
                        await new Promise(r => setTimeout(r, 100));
                        const playingTrack = musicModule.currentMetadata;
                        return {
                            success: true,
                            message: `Now playing: ${playingTrack?.title || 'a track'}. ${playingTrack?.description || ''} ${playingTrack?.phone_number ? 'Call ' + playingTrack.phone_number : ''}`,
                            track: playingTrack
                        };
                    case 'pause':
                        musicModule.pause();
                        return { success: true, message: 'Music paused' };
                    case 'stop':
                        musicModule.stop();
                        return { success: true, message: 'Music stopped' };
                    case 'skip':
                        const skipped = await musicModule.next();
                        if (skipped && !skipped.ok) return { success: false, error: skipped.why };
                        // Small delay to ensure metadata is set
                        await new Promise(r => setTimeout(r, 100));
                        const skippedToTrack = musicModule.currentMetadata;
                        return {
                            success: true,
                            message: `Now playing: ${skippedToTrack?.title || 'next track'}. ${skippedToTrack?.description || ''}`,
                            track: skippedToTrack
                        };
                    case 'volume':
                        musicModule.setVolume(params.volume || 80);
                        return { success: true, message: `Volume set to ${params.volume}%` };
                    case 'status':
                        return {
                            success: true,
                            isPlaying: musicModule.isPlaying,
                            track: musicModule.currentMetadata,
                            volume: Math.round(musicModule.volume * 100)
                        };
                    default:
                        return { success: false, error: `Unknown music action: ${action}` };
                }
            }

            handleSoundboardTool(params) {
                const sound = params.sound;
                if (sound) {
                    DJSoundboard.play(sound);
                    return { success: true, message: `Playing sound: ${sound}` };
                }
                return { success: false, error: 'No sound specified' };
            }

            async handleVisionTool(params) {
                const camera = window.cameraModule;
                if (!camera.stream) {
                    return { success: false, error: 'Camera is not active. Please turn on the camera first.' };
                }

                try {
                    // Capture frame and send to server for analysis
                    const canvas = camera.canvas;
                    const ctx = canvas.getContext('2d');
                    canvas.width = 640;
                    canvas.height = 480;
                    ctx.drawImage(camera.video, 0, 0, 640, 480);

                    const imageData = canvas.toDataURL('image/jpeg', 0.8);

                    const response = await fetch(`${this.config.serverUrl}/api/vision`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            image: imageData,
                            prompt: params.prompt || 'Describe what you see'
                        })
                    });

                    const data = await response.json();
                    return {
                        success: true,
                        description: data.description || data.response || 'Unable to analyze image'
                    };
                } catch (error) {
                    return { success: false, error: `Vision error: ${error.message}` };
                }
            }

            async handleClawdbotTool(parameters) {
                try {
                    const response = await fetch(`${CONFIG.serverUrl}/api/conversation`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ message: parameters.message })
                    });
                    const data = await response.json();

                    if (data.error) {
                        return { success: false, error: data.error };
                    }

                    return { success: true, response: data.response };
                } catch (error) {
                    return { success: false, error: `Agent error: ${error.message}` };
                }
            }

            sendToolResponse(toolCallId, result) {
                if (this.socket?.readyState === WebSocket.OPEN) {
                    const response = {
                        type: 'tool_response',
                        tool_call_id: toolCallId,
                        content: JSON.stringify(result)
                    };
                    this.socket.send(JSON.stringify(response));
                    console.log('Tool response sent:', toolCallId, result);
                }
            }
        }

        // ===== INTO A CONVERSATION AND BACK TO WAKE-WORD MODE =====
        // One way for each: a heard wake word and an outside [WAKE]; a reply's [SLEEP] and an outside [SLEEP].

        function conversationOpen() {
            return !!(window.ModeManager?.inCall() || window.ModeManager?.clawdbotMode?._voiceActive);
        }

        // Wake-word mode is on: its detector listens, or waits for a pushed voice to finish.
        function wakeModeOn() {
            return !!(window.wakeDetector?.isListening || window.ModeManager?.clawdbotMode?._pushWake?.paused);
        }

        // -> 'woken' (the call was asked for) | 'open' (it already was) | 'blocked' (camera) | 'off' (switched off meanwhile)
        async function wakeUp() {
            console.log('Wake word detected!');
            const profile  = window._activeProfileData || {};
            const sttCfg   = profile.stt || {};
            const camAuth  = sttCfg.require_camera_auth === true;
            const identifyOnWake = sttCfg.identify_on_wake !== false; // default true
            const camera   = window.cameraModule;
            const camOn    = camera && camera.stream;

            const callButton = document.getElementById('call-button');
            const wakeButton = document.getElementById('wake-button');

            // Always await face ID on wake so currentIdentity is fresh for greeting
            if (identifyOnWake && camOn) {
                StatusModule.update('thinking', 'IDENTIFYING...');
                await camera.identifyFace().catch(() => {});
                if (conversationOpen()) return 'open';      // a call began meanwhile: this face decides nothing about it
                if (camAuth) {
                    const identity = camera.currentIdentity;
                    if (!identity || identity.name === 'unknown' || identity.confidence < 50) {
                        console.log('[CameraAuth] Face not recognized — wake blocked');
                        StatusModule.update('idle', 'NOT RECOGNIZED');
                        setTimeout(() => StatusModule.update('idle', 'READY'), 2500);
                        return 'blocked';
                    }
                    console.log('[CameraAuth] Authorized:', identity.name);
                }
            }

            // The face check takes a while. toggleVoice() would hang up a call that began meanwhile,
            // and nobody may be heard who has switched the wake word off meanwhile.
            if (conversationOpen()) return 'open';
            const ptt = window.PTTButton;
            const talkButton = !!(ptt?.pttMode || ptt?._holding || ptt?._standalone);
            if (talkButton || !wakeModeOn()) {
                StatusModule.update('idle', 'READY');
                return talkButton ? 'talk button' : 'off';
            }

            // Show thinking immediately — user gets feedback before async startup
            FaceModule.setMood('thinking');
            StatusModule.update('thinking', 'CONNECTING...');
            document.getElementById('thought-bubbles')?.classList.add('active');
            window.HaloSmokeFace?.setThinking(true);
            window.BigHeadFace?.setThinking(true);

            // Flash buttons and start conversation
            callButton.classList.add('auto-triggered');
            wakeButton.classList.add('active');
            setTimeout(() => { callButton.classList.remove('auto-triggered'); }, 500);

            const starting = ModeManager.toggleVoice();
            UIModule.setCallButtonState('connected');
            await starting;
            return 'woken';
        }

        // Ends the conversation and starts the wake word. Returns what the detector's start() returned.
        function goToSleep() {
            window._sleepAfterResponse = false;
            ModeManager.endCall();
            if (window.ModeSelector?.currentMode !== 'normal') {
                window.ModeSelector?.select('normal');
            }
            let started;
            if (window.wakeDetector && window.wakeDetector.isSupported()) {
                if (!window.wakeDetector.isListening) {
                    started = window.wakeDetector.start();
                }
                const wakeBtn = document.getElementById('wake-button');
                if (wakeBtn) wakeBtn.classList.add('listening');
                console.log('[Sleep] Wake word detector activated');
            }
            return started;
        }

        // What an outside [SLEEP] or [WAKE] may see and do (src/core/appControl.js).
        function outsideVoice() {
            const mm = window.ModeManager, cm = mm?.clawdbotMode, ptt = window.PTTButton;
            return {
                open: conversationOpen,
                listening: () => !!window.wakeDetector?.isListening,
                paused: () => !!cm?._pushWake?.paused,
                talkButton: () => !!(ptt?.pttMode || ptt?._holding || ptt?._standalone),
                otherMode: () => mm?.currentMode === 'hume',
                speaking: () => !!(cm?.isPlaying || cm?.audioQueue?.length),
                // a question is being answered, or waits to be sent (again)
                answering: () => !!(cm?._fetchAbortController || cm?._sending || cm?._afterRun?.length || cm?._heldSpeech?.length),
                sleepLater: () => { window._sleepAfterResponse = true; },
                sleep: goToSleep,
                wake: wakeUp,
            };
        }

        // ===== WAKE WORD TOGGLE FUNCTION =====
        // Global function for wake button onclick
        window.toggleWakeWord = async function() {
            if (!window.wakeDetector) return;
            if (window.PTTButton?.pttMode) return; // wake word blocked while PTT is active
            // A call and listen mode need the microphone, and the wake word would take it away from them: it begins afterwards.
            if (ModeManager.clawdbotMode?._wantsMic()) { ModeManager.clawdbotMode.restartWakeAfter = true; return; }

            const wakeButton = document.getElementById('wake-button');
            // The user's choice wins over a push-audio pause.
            ModeManager.clawdbotMode?._pushWake?.takeOver();
            const isListening = await window.wakeDetector.toggle();

            if (isListening) {
                wakeButton.classList.add('listening');
                console.log('Wake word detection enabled');
            } else {
                wakeButton.classList.remove('listening');
                console.log('Wake word detection disabled');
            }
        };

        // ===== CLAWDBOT EVENT HANDLERS =====
        // Set up send button and Enter key handlers
        document.addEventListener('DOMContentLoaded', () => {
            const sendBtn = document.getElementById('clawdbot-send-btn');
            const textInput = document.getElementById('clawdbot-text-input');

            if (sendBtn) {
                sendBtn.addEventListener('click', () => {
                    const input = document.getElementById('clawdbot-text-input');
                    const text = input?.value.trim();
                    if (text && ModeManager.clawdbotMode && ModeManager.clawdbotMode.isConnected) {
                        ModeManager.clawdbotMode.sendMessage(text, { inputLane: 'text' });
                        if (input) input.value = '';
                    }
                });
            }

            if (textInput) {
                textInput.addEventListener('keypress', (e) => {
                    if (e.key === 'Enter') {
                        sendBtn?.click();
                    }
                });
            }
        });

        // ===== MAIN INITIALIZATION =====
        async function init() {
            // One-time migration: clear stale localStorage voice settings (v4)
            // Voice/provider now come from server profile, not localStorage
            if (localStorage.getItem('settings_v') !== '4') {
                localStorage.removeItem('voice_provider');
                localStorage.removeItem('voice_voice');
                localStorage.setItem('voice_mode', 'supertonic');
                localStorage.setItem('settings_v', '4');
            }

            console.log('Initializing OpenVoiceUI...');

            // Auth gate FIRST — blocks until user is signed in
            await AuthModule.init();

            // Initialize core modules (always needed)
            WaveformModule.init();
            FaceModule.startRandomBehavior();
            DJSoundboard.init();
            await MusicModule.init();
            CanvasControl.init();
            TranscriptPanel.init();
            window.ConnectorsMenu?.init();
            ActionConsole.init();

            // Initialize ModeManager EARLY so transcript text input works immediately.
            // STT will be attached later when VoiceConversation is ready.
            ModeManager.init(null);

            await CanvasMenu.init();

            // Initialize Provider Manager — sets window._serverProfile
            // which FaceRenderer, VisualizerModule, etc. read for persisted settings
            await ProviderManager.init();

            // Initialize modules that depend on server profile (after profile is loaded)
            await VisualizerModule.init();
            window.ThemeManager?.init();
            window.FaceRenderer?.init();
            window.SettingsPanel?.init();
            window.QuickSettings?.init();

            // Fetch and display version in settings drawer
            fetch('/api/version').then(r => r.ok ? r.json() : null).then(v => {
                if (v) FreshPage.start(v);
                const el = document.getElementById('settings-version');
                if (!el || !v) return;
                const ver = v.version || v.commit || 'unknown';
                let html = `v${ver}`;
                if (v.update_available && v.latest_version) {
                    html += ` <a href="#" onclick="event.preventDefault();document.getElementById('update-apply-btn')?.click()" title="Update to ${v.latest_version}">${v.latest_version} available<span class="update-dot"></span></a>`;
                }
                el.innerHTML = html;
            }).catch(() => {});

            // Initialize Voice Conversation system (Web Speech STT + TTS)
            console.log('Initializing VoiceConversation system...');
            const voiceConversation = new VoiceConversation(CONFIG);
            window._voiceConversation = voiceConversation; // expose for stopAll()

            // Attach shared STT to ModeManager (was initialized early without it)
            ModeManager.attachSTT(voiceConversation.stt);

            // Proactive push channel — open it now, in every voice mode.
            // Background-job results land here the moment they finish. It used to
            // ride only on the /ws/clawdbot socket, which opens only on a mode
            // SWITCH, so in the default mode no browser ever connected.
            const _wsProto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
            const pushChannel = new PushChannel({
                url: `${_wsProto}//${window.location.host}/ws/push`,
                WebSocketImpl: window.WebSocket,
                onPush: (data) => ModeManager.clawdbotMode?.handleMessage(data),
                onSongJob: (data) => window.sunoModule?.jobs?.onFrame(data),
                onReady: (reconnect) => window.sunoModule?.jobs?.connected(reconnect),
                beforeConnect: () => AuthModule.refreshSessionCookie(),
                isVisible: () => document.visibilityState === 'visible',
                isPlaying: () => !!window.musicPlayer?.isAudible(),
                onLate: () => ActionConsole.addEntry('system', 'A command arrived too late and was not run.'),
                log: (msg) => console.log(`[push] ${msg}`),
            });
            window._pushChannel = pushChannel;
            document.addEventListener('visibilitychange', () => pushChannel.reportVisibility());
            pushChannel.start();

            // Restore saved mode (default to supertonic).
            // savedMode may be a profile ID (e.g. 'default') or a transport
            // mode ('supertonic', 'hume'). Map profile IDs → transport mode.
            const savedMode = window._serverProfile?.ui?.voice_mode || localStorage.getItem('voice_mode') || 'supertonic';
            const savedTransport = (savedMode === 'hume' || savedMode === 'hume-evi') ? 'hume' : 'supertonic';
            if (savedTransport !== ModeManager.currentMode) {
                setTimeout(() => {
                    ModeManager.switchMode(savedTransport);
                }, 500);
            }
            // Note: ProviderManager.init() already restored the saved TTS provider from
            // localStorage — do NOT override it here. voiceConversation.setTTSProvider()
            // below will apply it correctly.

            // Initialize Wake Word Detector — matches STT provider
            console.log('Initializing WakeWordDetector...');
            const _sttProv = window._serverProfile?.stt?.provider || 'webspeech';
            const wakeDetector = _sttProv === 'deepgram' ? new DeepgramWakeWordDetector()
                               : _sttProv === 'groq' ? new GroqWakeWordDetector()
                               : _sttProv === 'external' ? new ExternalWakeWordDetector()
                               : new WakeWordDetector();
            window.wakeDetector = wakeDetector;

            // Set up wake word callback to auto-trigger call button
            if (wakeDetector.isSupported()) {
                wakeDetector.onWakeWordDetected = () => { wakeUp(); };

                // Sync button visual state with detector state
                setInterval(() => {
                    const wakeButton = document.getElementById('wake-button');
                    if (!wakeButton) return;
                    if (wakeDetector.isListening) {
                        wakeButton.classList.add('listening');
                    } else {
                        wakeButton.classList.remove('listening');
                    }
                }, 1000);

                console.log('WakeWordDetector ready - say a wake word to start');

                // Wake word detection is manual - user toggles via ear button
                // Auto-start was removed because it conflicts with STT (both use Web Speech API)

                // Opt-in auto-arm for kiosk terminals (?wake=1 or profile stt.wake_on_load).
                // Deferred 3s so STT/provider init completes first — the conflict that got
                // blanket auto-start removed was a load-order race with the STT instance.
                const _wakeOnLoad = new URLSearchParams(window.location.search).get('wake') === '1'
                    || window._serverProfile?.stt?.wake_on_load === true;
                if (_wakeOnLoad) {
                    setTimeout(() => {
                        ModeManager.clawdbotMode.restartWakeAfter = true;
                        ModeManager.clawdbotMode._wakeAgain();      // at once, or after a call that has begun meanwhile
                        console.log('[WakeWord] Auto-armed on load (kiosk wake-on-load)');
                    }, 3000);
                }
            }

            // Set TTS provider from ProviderManager selection
            voiceConversation.setTTSProvider(ProviderManager.selectedProvider, ProviderManager.currentVoice);

            // Set up voice conversation callbacks
            voiceConversation.setCallbacks({
                onConnect: () => {
                    StatusModule.update('connected', 'CONNECTED');
                    UIModule.setCallButtonState('connected');
                    FaceModule.setMood('happy');
                    FaceModule.blink();
                    setTimeout(() => FaceModule.setMood('neutral'), 1000);
                },
                onDisconnect: () => {
                    StatusModule.update('disconnected', 'OFFLINE');
                    UIModule.setCallButtonState('disconnected');
                    FaceModule.setMood('neutral');
                    WaveformModule.setAmplitude(0);
                },
                onSpeaking: () => {
                    StatusModule.update('speaking', 'SPEAKING');
                    FaceModule.setMood('neutral');
                    MusicModule.duck(true);
                    document.getElementById('stop-button').style.display = '';
                    // Clear thinking state when TTS starts — agent is now speaking, not thinking
                    document.getElementById('thought-bubbles')?.classList.remove('active');
                    window.HaloSmokeFace?.setThinking(false);
                window.BigHeadFace?.setThinking(false);
                    TranscriptPanel.removeThinking?.();
                    if (voiceConversation.stt) {
                        console.log('🔇 Muting mic during TTS');
                        if (voiceConversation.stt.mute) {
                            voiceConversation.stt.mute();
                        } else {
                            if (voiceConversation.stt.isListening) voiceConversation.stt.stop();
                            if (voiceConversation.stt.resetProcessing) voiceConversation.stt.resetProcessing();
                        }
                    }
                    if (ModeManager.clawdbotMode) ModeManager.clawdbotMode._ttsPlaying = true;
                    // Reset guard timer — TTS is now actually playing, give it a fresh 20s window
                    if (ModeManager.clawdbotMode?._ttsGuardTimer) clearTimeout(ModeManager.clawdbotMode._ttsGuardTimer);
                    if (ModeManager.clawdbotMode) {
                        ModeManager.clawdbotMode._ttsGuardTimer = setTimeout(() => {
                            if (ModeManager.clawdbotMode?._ttsPlaying && ModeManager.clawdbotMode?._voiceActive) {
                                console.warn('[STT] Hard timeout: _ttsPlaying stuck for 20s — force-clearing');
                                ModeManager.clawdbotMode._ttsPlaying = false;
                                if (ModeManager.clawdbotMode.stt?.resume) ModeManager.clawdbotMode.stt.resume();
                                ModeManager.clawdbotMode.callbacks.onListening();
                            }
                        }, 20000);
                    }
                },
                onListening: () => {
                    StatusModule.update('listening', 'LISTENING');
                    FaceModule.setMood('listening');
                    WaveformModule.setAmplitude(0);
                    MusicModule.duck(false);
                    document.getElementById('stop-button').style.display = 'none';
                    // Cancel guard timer — TTS finished normally
                    if (ModeManager.clawdbotMode?._ttsGuardTimer) { clearTimeout(ModeManager.clawdbotMode._ttsGuardTimer); ModeManager.clawdbotMode._ttsGuardTimer = null; }
                    // _ttsPlaying stays true through brief delay to block echo.
                    // 300ms is enough — DeepgramStreamingSTT mutes its audio pipeline
                    // during TTS so speaker audio can't be captured. Reduced from 1500ms.
                    setTimeout(() => {
                        if (ModeManager.clawdbotMode) ModeManager.clawdbotMode._ttsPlaying = false;
                        if (voiceConversation.stt) {
                            // Skip resume if PTT mode is active or user is holding PTT button
                            if (voiceConversation.stt._pttHolding || voiceConversation.stt._micMuted) return;
                            console.log('🎤 Unmuting mic after TTS');
                            if (voiceConversation.stt.resume) {
                                voiceConversation.stt.resume();
                            } else {
                                if (voiceConversation.stt.resetProcessing) voiceConversation.stt.resetProcessing();
                                if (!voiceConversation.stt.isListening) voiceConversation.stt.start();
                            }
                        }
                    }, 300);
                },
                onTranscript: (text, isUser) => {
                    console.log(`${isUser ? 'User' : 'AI'}: ${text}`);
                    // Check AI responses for DJ sound triggers
                    if (!isUser) {
                        DJSoundboard.checkTriggers(text);
                    }
                },
                onError: (error) => {
                    // CLIENT-FACING RULE (Mike 2026-06-28): neutral toast only;
                    // raw error to devtools, never a visible toast.
                    console.warn('Voice adapter error:', error);
                    UIModule.showError('One moment…');
                    FaceModule.setMood('sad');
                    setTimeout(() => FaceModule.setMood('neutral'), 2000);
                }
            });

            // Expose voice agent for mic button
            window.voiceAgent = voiceConversation;
            window.originalVoiceAgent = voiceConversation;

            // Intercept call button click to run face ID before starting (if camera on)
            const _callBtn = document.getElementById('call-button');
            if (_callBtn) {
                _callBtn.removeAttribute('onclick');
                _callBtn.addEventListener('click', async () => {
                    // If already listening, toggle off via ModeManager — no need to identify
                    if (ModeManager.clawdbotMode?.stt?.isListening) {
                        ModeManager.toggleVoice();
                        return;
                    }

                    const profile        = window._activeProfileData || {};
                    const identifyOnWake = profile?.stt?.identify_on_wake !== false;
                    const camAuth        = profile?.stt?.require_camera_auth === true;
                    const camera         = window.cameraModule;
                    const camOn          = camera && camera.stream;

                    if (camOn && identifyOnWake) {
                        // Always await so currentIdentity is fresh when greeting fires
                        StatusModule.update('thinking', 'IDENTIFYING...');
                        await camera.identifyFace().catch(() => {});
                        if (camAuth) {
                            const id = camera.currentIdentity;
                            if (!id || id.name === 'unknown' || id.confidence < 50) {
                                StatusModule.update('idle', 'NOT RECOGNIZED');
                                setTimeout(() => StatusModule.update('idle', 'READY'), 2500);
                                return;
                            }
                        }
                    } else {
                        // No camera — show thinking immediately so user gets instant feedback
                        FaceModule.setMood('thinking');
                        StatusModule.update('thinking', 'CONNECTING...');
                        document.getElementById('thought-bubbles')?.classList.add('active');
                        window.HaloSmokeFace?.setThinking(true);
                window.BigHeadFace?.setThinking(true);
                    }
                    ModeManager.toggleVoice();
                });
            }

            // If mode is hume, initialize HumeAdapter as voice agent.
            // Server profile is AUTHORITATIVE (VPS = source of truth) — never let a stale
            // per-tab localStorage voice_mode strand the UI in Hume mode, which hides the
            // TTS Voice picker (Hume EVI controls voice itself, so #voice-select-group is
            // hidden). persona-tenant 2026-07-11: localStorage voice_mode='hume' left over from a past
            // Hume session hid the Voice field despite the server profile being supertonic/
            // resemble. Mirror line ~7178's server-first resolution.
            const activeMode = window._serverProfile?.ui?.voice_mode || localStorage.getItem('voice_mode') || 'supertonic';
            if (activeMode === 'hume') {
                // Force switchMode by temporarily setting a different mode
                ModeManager.currentMode = '_init';
                ModeManager.switchMode('hume');
            }

            // Always expose these modules
            window.cameraModule = CameraModule;
            window.musicPlayer = MusicModule;
            enableMusicPanelDrag(document.getElementById('music-panel'), document.getElementById('mp-grip'));
            enableMusicPanelDrag(document.getElementById('music-panel'), document.getElementById('mp-grip-mini'));
            window.faceModule = FaceModule;
            window.sunoModule = SunoModule;
            SunoModule.init();

            // openEmbedCanvasPage — create a full-screen canvas page for a
            // SoundCloud or Bandcamp track and route the UI to it.
            window.openEmbedCanvasPage = async function openEmbedCanvasPage(provider, url) {
                const esc = (s) => String(s || '').replace(/[&<>"']/g, (c) => (
                    {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]
                ));
                let meta = { title: url, artist: provider, artwork: '', embedHtml: '' };

                try {
                    if (provider === 'soundcloud') {
                        // oEmbed direct from browser (CORS-enabled) — avoids server WAF
                        const r = await fetch(`https://soundcloud.com/oembed?format=json&url=${encodeURIComponent(url)}`);
                        if (r.ok) {
                            const oe = await r.json();
                            meta.title = oe.title || url;
                            meta.artist = oe.author_name || provider;
                            meta.artwork = oe.thumbnail_url || '';
                            meta.embedHtml = oe.html || '';
                        }
                    } else if (provider === 'bandcamp') {
                        // Bandcamp has no oEmbed + page needs server-side fetch (no CORS)
                        const r = await fetch(`${CONFIG.serverUrl}/api/music/bandcamp/resolve?url=${encodeURIComponent(url)}`).then(r => r.json());
                        if (r && r.ok) {
                            meta.title = r.title || url;
                            meta.artist = r.artist || provider;
                            meta.artwork = r.artwork || '';
                            meta.embedHtml = r.embed_html || '';
                        }
                    }
                } catch (e) {
                    console.warn('[openEmbedCanvasPage] resolve failed:', e);
                }

                const pageHtml = `<!doctype html><html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>${esc(meta.title)}</title>
<style>
  :root{color-scheme:dark}
  *{box-sizing:border-box}
  body{margin:0;background:linear-gradient(180deg,#0a0a0b 0%,#111 100%);color:#e5e7eb;font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif;min-height:100vh;display:flex;flex-direction:column;align-items:center;padding:24px 16px;}
  .art{width:min(420px,92vw);aspect-ratio:1/1;object-fit:cover;border-radius:14px;box-shadow:0 20px 60px rgba(0,0,0,.55);background:#1a1a1c;}
  h1{margin:22px 0 2px;font-size:22px;font-weight:600;text-align:center;max-width:92vw;overflow-wrap:anywhere}
  .artist{color:#9ca3af;margin-bottom:22px;font-size:14px;}
  .embed{width:min(640px,96vw)}
  .embed iframe{width:100%;border:0;border-radius:8px;background:#1a1a1c;}
  .open{display:inline-block;margin-top:20px;padding:10px 16px;background:#3b82f6;color:#fff;text-decoration:none;border-radius:8px;font-size:14px;font-weight:500;}
  .open:hover{background:#2563eb;}
  .provider{position:fixed;top:14px;right:14px;font-size:11px;padding:4px 10px;background:rgba(255,255,255,.08);border-radius:999px;text-transform:uppercase;letter-spacing:.06em;color:#9ca3af;}
</style></head><body>
<div class="provider">${esc(provider)}</div>
${meta.artwork ? `<img class="art" src="${esc(meta.artwork)}" alt="">` : ''}
<h1>${esc(meta.title) || '(untitled)'}</h1>
<div class="artist">${esc(meta.artist)}</div>
<div class="embed">${meta.embedHtml || `<a class="open" href="${esc(url)}" target="_blank" rel="noopener">Open on ${esc(provider)}</a>`}</div>
</body></html>`;

                const stamp = Date.now().toString(36);
                const filename = `${provider}-${stamp}.html`;
                const pageTitle = meta.title ? `${meta.title}` : `${provider} track`;

                try {
                    const saveRes = await fetch(`${CONFIG.serverUrl}/api/canvas/pages`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ filename, title: pageTitle, html: pageHtml }),
                    }).then(r => r.json());

                    if (saveRes && saveRes.filename) {
                        try {
                            await fetch(`${CONFIG.serverUrl}/api/canvas/manifest/sync`, { method: 'POST' });
                            await window.CanvasMenu?.loadManifest?.();
                        } catch {}
                        const pageId = saveRes.page_id || saveRes.filename.replace(/\.html$/, '');
                        window.CanvasControl?.showPageById?.(pageId);
                    }
                } catch (e) {
                    console.error('[openEmbedCanvasPage] save failed:', e);
                }
            };

            console.log('OpenVoiceUI initialized!');
            console.log('Mode:', activeMode);
            console.log('TTS Provider:', ProviderManager.selectedProvider);
        }

        // ===== CANVAS SYSTEM INTEGRATION =====
        window.CanvasControl = {
            container: null,
            iframe: null,
            isVisible: false,

            init() {
                this.container = document.getElementById('canvas-container');
                this.iframe = document.getElementById('canvas-iframe');

                // Inject dark scrollbar theme into canvas iframe pages
                if (this.iframe) {
                    // Stamp every canvas navigation/reload — the speak gate below uses
                    // this to suppress pages that "announce themselves" on load.
                    this.iframe.addEventListener('load', () => { window._canvasNavAt = Date.now(); });
                    // How often an outside page is shown: a note for the server, its domain at most
                    watchOutsidePages(this.iframe, (outside) => {
                        fetch(`${CONFIG.serverUrl}/api/canvas/context`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ outside })
                        }).catch(() => {});
                    });
                    this.iframe.addEventListener('load', () => {
                        try {
                            const doc = this.iframe.contentDocument;
                            if (doc) {
                                const style = doc.createElement('style');
                                style.textContent = `
                                    * { scrollbar-width: thin; scrollbar-color: var(--neutral-800) var(--bg-deep); }
                                    ::-webkit-scrollbar { width: 6px; height: 6px; }
                                    ::-webkit-scrollbar-track { background: var(--bg-deep); }
                                    ::-webkit-scrollbar-thumb { background: var(--neutral-800); border-radius: 3px; }
                                    ::-webkit-scrollbar-thumb:hover { background: var(--neutral-700); }
                                    ::-webkit-scrollbar-corner { background: var(--bg-deep); }
                                `;
                                doc.head.appendChild(style);
                            }
                        } catch (e) {
                            // Cross-origin pages can't be styled — that's fine
                        }
                    });
                }

                // postMessage bridge: canvas pages can send actions to the parent app
                // Actions: speak (send text to AI), navigate (open canvas page),
                //          open-url (load URL in iframe), menu (open canvas menu), close (close canvas)
                // Only our own pages: an outside website in the frame can ask for none of these.
                window.addEventListener('message', (event) => {
                    if (!event.data || event.data.type !== 'canvas-action') return;
                    if (!isFromOwnPage(event)) {
                        console.warn('[Canvas] ignored a request that is not from one of our pages:', event.origin);
                        return;
                    }
                    const { action, text, page, url } = event.data;
                    console.log('[Canvas] postMessage action:', action, event.data);
                    switch (action) {
                        case 'speak':
                            // Send text as if user spoke it — triggers AI response.
                            // Every speak is a paid agent turn + TTS, so auto-announcements
                            // are gated (Mike 2026-07-11):
                            //  - userInitiated:true (explicit button tap in the page) always passes
                            //  - untagged speaks within 15s of a canvas load/reload are pages
                            //    announcing themselves on open — dropped
                            //  - untagged speaks are also rate-limited to one per 60s
                            if (text && ModeManager.clawdbotMode) {
                                if (event.data.userInitiated !== true) {
                                    const sinceNav = Date.now() - (window._canvasNavAt || 0);
                                    if (sinceNav < 15000) {
                                        console.log('[Canvas] speak suppressed: page-open auto-announce', text.slice(0, 80));
                                        break;
                                    }
                                    if (Date.now() - (window._lastAutoSpeakAt || 0) < 60000) {
                                        console.log('[Canvas] speak suppressed: auto-speak rate limit', text.slice(0, 80));
                                        break;
                                    }
                                    window._lastAutoSpeakAt = Date.now();
                                }
                                ModeManager.clawdbotMode.sendMessage(text,
                                    event.data.userInitiated === true ? {} : { unprompted: true });
                            }
                            break;
                        case 'navigate':
                            // Navigate to another canvas page. The desktop
                            // sends exact page ids here — never fuzzy match.
                            if (page) CanvasControl.showPageById(page);
                            break;
                        case 'open-url':
                            // Load external URL in the iframe
                            if (url) {
                                const resolvedUrl = resolveCanvasUrl(url) || url;
                                const iframe = document.getElementById('canvas-iframe');
                                const container = document.getElementById('canvas-container');
                                if (iframe) iframe.src = resolvedUrl;
                                if (container && event.data.padded) {
                                    container.classList.add('canvas-padded');
                                } else if (container) {
                                    container.classList.remove('canvas-padded');
                                }
                            }
                            break;
                        case 'request-auth-token':
                            // Canvas page requesting a fresh Clerk JWT for API calls
                            AuthModule._pushAuthTokenToCanvas(event.source);
                            break;
                        case 'menu':
                            CanvasControl.showMenu();
                            break;
                        case 'close':
                            CanvasControl.hide();
                            break;
                        case 'pause-music': {
                            // A page starts a song of its own: the app's player stops, and its panel
                            // leaves the page. It is not started again by itself.
                            const player = window.musicPlayer;
                            if (!player) break;
                            if (player.currentPlaylist === 'spotify' || player.currentPlaylist === 'external') player.stop();
                            else { player.pause(); player.audio1?.pause(); player.audio2?.pause(); }
                            break;
                        }
                        case 'play-external':
                            // Canvas page asking the music player to play a SoundCloud/Bandcamp embed
                            // event.data: { type, action: 'play-external', provider: 'soundcloud'|'bandcamp', url }
                            {
                                const prov = event.data.provider;
                                const trackUrl = event.data.url;
                                if (!trackUrl) break;
                                if (prov === 'soundcloud') {
                                    window.musicPlayer?.playSoundCloud(trackUrl);
                                } else if (prov === 'bandcamp') {
                                    window.musicPlayer?.playBandcamp(trackUrl);
                                } else {
                                    console.warn('[Canvas] play-external unknown provider:', prov);
                                }
                            }
                            break;
                        case 'open-embed-page':
                            // Canvas page asking for a full-screen embed canvas page (same as [SOUNDCLOUD_PAGE:url])
                            {
                                const prov = event.data.provider;
                                const trackUrl = event.data.url;
                                if (trackUrl && (prov === 'soundcloud' || prov === 'bandcamp')) {
                                    window.openEmbedCanvasPage?.(prov, trackUrl);
                                }
                            }
                            break;
                    }
                });

                // Canvas error bridge: catch JS errors from sandboxed canvas pages (our own: the
                // text goes to the agent with the next message)
                window._canvasErrorBuffer = [];
                window.addEventListener('message', (event) => {
                    if (!event.data || event.data.type !== 'canvas-error' || !isFromOwnPage(event)) return;
                    const { error, source, line, col } = event.data;
                    console.error(`[Canvas JS Error] ${error} at ${source}:${line}:${col}`);
                    ActionConsole.addEntry('error', `Canvas JS: ${error} (line ${line})`);
                    // Buffer for auto-injection into next agent message
                    window._canvasErrorBuffer.push({ error, line, col, ts: Date.now() });
                    if (window._canvasErrorBuffer.length > 5) window._canvasErrorBuffer.shift();
                });

                // Auto-refresh polling: detect when agent edits the current canvas page
                this._pollInterval = null;
                this._lastMtime = null;
                this._startPoll();

                console.log('Canvas Control initialized');
            },

            _startPoll() {
                // Poll every 10 seconds for file changes on the displayed canvas page
                if (this._pollInterval) return;
                this._pollInterval = setInterval(() => this._checkForUpdates(), 10000);
                // Pause polling when tab is hidden to reduce server load.
                // Register the visibilitychange listener ONCE (FE-7) — _startPoll is
                // re-called from inside this very handler on re-show, so an unguarded
                // addEventListener leaked one extra listener per hide/show cycle.
                if (!this._visibilityBound) {
                    this._visibilityBound = true;
                    document.addEventListener('visibilitychange', () => {
                        if (document.hidden) {
                            if (this._pollInterval) { clearInterval(this._pollInterval); this._pollInterval = null; }
                        } else if (this.isVisible) {
                            this._startPoll();
                        }
                    });
                }
            },

            async _checkForUpdates() {
                if (!this.isVisible || !this.iframe || document.hidden) return;
                const src = this.iframe.src || '';
                // Extract filename from iframe src like "/pages/voice-app-refactor-plan.html"
                const match = src.match(/\/pages\/([^?#]+)/);
                if (!match) return;
                const filename = match[1];
                try {
                    const resp = await fetch(`${CONFIG.serverUrl}/api/canvas/mtime/${filename}`);
                    if (!resp.ok) return;
                    const data = await resp.json();
                    if (this._lastMtime !== null && data.mtime > this._lastMtime) {
                        console.log('Canvas page updated, refreshing:', filename);
                        this.iframe.src = `/pages/${filename}?t=${Date.now()}`;
                    }
                    this._lastMtime = data.mtime;
                } catch (e) {
                    // Silent fail - server might be busy
                }
            },

            async show() {
                if (this.container) {
                    // Lazy-load canvas iframe on first show
                    if (this.iframe && (!this.iframe.src || this.iframe.src.endsWith('about:blank'))) {
                        // Try to load the last viewed page, fall back to default
                        const lastPage = localStorage.getItem('canvas_last_page');
                        if (lastPage) {
                            this.iframe.src = `/pages/${lastPage}`;
                            console.log('Canvas loading last page:', lastPage);
                            // Notify server of what page is displayed
                            try {
                                await fetch(`${CONFIG.serverUrl}/api/canvas/context`, {
                                    method: 'POST',
                                    headers: { 'Content-Type': 'application/json' },
                                    body: JSON.stringify({
                                        page: `/pages/${lastPage}`,
                                        title: lastPage.replace('.html', '').replace(/-/g, ' ')
                                    })
                                });
                            } catch (e) {
                                console.warn('Failed to update canvas context:', e);
                            }
                        } else {
                            this.iframe.src = `/pages/desktop.html`;
                        }
                    }
                    this.container.style.display = 'block';
                    this.isVisible = true;
                    document.body.classList.add('canvas-active');
                    document.getElementById('canvas-button')?.classList.add('active');
                    console.log('Canvas shown');
                }
            },

            hide() {
                if (this.container) {
                    this.container.style.display = 'none';
                    this.isVisible = false;
                    // A page goes on running in a hidden frame: it is told, so that one playing sound pauses.
                    this.iframe?.contentWindow?.postMessage({ type: 'canvas-hidden' }, window.location.origin);
                    // A video goes on playing in a hidden frame: closing ends it (show() then opens the last page).
                    if (/^https:\/\/(www\.)?youtube(-nocookie)?\.com\/embed\//.test(this.iframe?.src || '')) this.iframe.src = 'about:blank';
                    document.body.classList.remove('canvas-active');
                    document.getElementById('canvas-button')?.classList.remove('active');
                    console.log('Canvas hidden');
                }
            },

            toggle() {
                if (this.isVisible) {
                    this.hide();
                } else {
                    this.show();
                }
            },

            openPage(page) {
                if (this.iframe) {
                    this.iframe.src = `/pages/${page}?t=${Date.now()}`;
                    localStorage.setItem('canvas_last_page', page);
                    this._lastMtime = null;  // reset mtime tracking on manual navigation
                }
                console.log('Canvas opening:', page);
                this.show();
            },

            showMenu() {
                // Open the Desktop OS page as the canvas menu
                this.openPage('desktop.html');
            },

            showPageById(pageId) {
                // Exact match ONLY — no fuzzy scoring. Used by the desktop's
                // postMessage navigation and any other caller that already
                // knows the precise page id/filename stem (never voice input).
                if (!pageId) return;
                const menu = window.CanvasMenu;
                const filename = pageId.endsWith('.html') ? pageId : pageId + '.html';
                const stem = filename.replace(/\.html$/, '');
                if (menu?.manifest?.pages?.[stem]) {
                    console.log('[Canvas] showPageById exact:', stem);
                    menu.showPage(menu.manifest.pages[stem].filename);
                    return;
                }
                // Manifest doesn't have it (not synced yet, or a raw filename
                // stem) — direct-load by filename. Still exact, no fuzzy fallback.
                console.log('[Canvas] showPageById direct:', filename);
                if (this.iframe) {
                    this.iframe.src = `/pages/${filename}?t=${Date.now()}`;
                    localStorage.setItem('canvas_last_page', filename);
                    this._lastMtime = null;
                    this.show();
                }
            },

            _directPageFilename(pageName) {
                // Filename for a direct load when the manifest has no match. A page ID
                // (one token, e.g. yt-EFdA5duvOas) keeps its case: the file on disk is
                // named that way and the server is case-sensitive. Only a spoken phrase
                // with spaces ("Marketing Plan") is slugged to lowercase.
                const name = String(pageName).trim();
                const stem = name.replace(/\s+/g, '-');
                return (/\s/.test(name) ? stem.toLowerCase() : stem) + '.html';
            },

            showPageByName(pageName) {
                // Fuzzy-find page by name — for voice commands and agent
                // [CANVAS:pagename] tags where the exact id isn't known.
                if (!pageName) return;
                const menu = window.CanvasMenu;
                if (!menu?.manifest) {
                    // Manifest not loaded yet — try direct filename
                    const filename = this._directPageFilename(pageName);
                    console.log('[Canvas] showPageByName direct:', filename);
                    if (this.iframe) {
                        this.iframe.src = `/pages/${filename}?t=${Date.now()}`;
                        localStorage.setItem('canvas_last_page', filename);
                        this._lastMtime = null;
                        this.show();
                    }
                    return;
                }
                const match = menu.findPageByName(pageName);
                if (match) {
                    console.log('[Canvas] showPageByName matched:', match.page.display_name);
                    menu.showPage(match.page.filename);
                } else {
                    // Fallback: try as-is with .html
                    const filename = this._directPageFilename(pageName);
                    console.log('[Canvas] showPageByName fallback:', filename);
                    if (this.iframe) {
                        this.iframe.src = `/pages/${filename}?t=${Date.now()}`;
                        localStorage.setItem('canvas_last_page', filename);
                        this._lastMtime = null;
                        this.show();
                    }
                }
            },

            showPage(pageName) {
                // Back-compat alias — fuzzy match (voice/agent-tag callers).
                // Programmatic exact-id callers should use showPageById().
                this.showPageByName(pageName);
            },

            async updateDisplay(type, path, title) {
                // Save page for next time if it's a page type
                if (type === 'page' && path) {
                    const filename = path.split('/').pop();
                    localStorage.setItem('canvas_last_page', filename);
                }
                // Send update to Canvas SSE server via our proxy
                try {
                    const response = await fetch(`${CONFIG.serverUrl}/api/canvas/update`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            displayOutput: {
                                type,      // 'page', 'image', 'status'
                                path,      // '/pages/xyz.html' or '/images/xyz.png'
                                title
                            }
                        })
                    });

                    if (response.ok) {
                        console.log(`Canvas updated: ${type} - ${title}`);
                        this.show(); // Auto-show when content is updated
                        return true;
                    } else {
                        console.error('Canvas update failed:', response.status);
                        return false;
                    }
                } catch (error) {
                    console.error('Canvas update error:', error);
                    return false;
                }
            }
        };

        // ===== CANVAS MENU SYSTEM =====
        window.CanvasMenu = {
            manifest: null,
            currentFilter: 'all',
            isVisible: false,
            editMode: false,
            draggedPage: null,
            draggedCategory: null,

            async init() {
                console.log('CanvasMenu initializing...');
                await this.loadManifest();
                this.setupEvents();
                console.log(`CanvasMenu ready: ${Object.keys(this.manifest?.pages || {}).length} pages`);
            },

            async loadManifest() {
                try {
                    // Add cache-busting param to ensure fresh data
                    const response = await fetch(`${CONFIG.serverUrl}/api/canvas/manifest?t=${Date.now()}`);
                    this.manifest = await response.json();
                    console.log('Loaded manifest:', Object.keys(this.manifest.pages || {}).length, 'pages');
                } catch (e) {
                    console.error('Failed to load canvas manifest:', e);
                    this.manifest = { pages: {}, categories: {}, uncategorized: [], recently_viewed: [] };
                }
            },

            async refresh() {
                await this.loadManifest();
                if (this.isVisible) {
                    this.render();
                }
            },

            show() {
                const modal = document.getElementById('canvas-menu-modal');
                const btn = document.getElementById('canvas-menu-button');
                if (modal) {
                    modal.style.display = 'flex';
                    this.isVisible = true;
                    btn?.classList.add('active');
                    this.render();
                    // Only auto-focus search on desktop — on mobile Safari this triggers
                    // keyboard zoom which looks broken to the user
                    if (!('ontouchstart' in window)) {
                        document.getElementById('canvas-search')?.focus();
                    }
                    // Refresh manifest in background so newly created pages appear
                    this.loadManifest().then(() => {
                        if (this.isVisible) this.render();
                    }).catch(() => {});
                }
            },

            hide() {
                const modal = document.getElementById('canvas-menu-modal');
                const btn = document.getElementById('canvas-menu-button');
                if (modal) {
                    modal.style.display = 'none';
                    this.isVisible = false;
                    btn?.classList.remove('active');
                }
            },

            toggle() {
                if (this.isVisible) {
                    this.hide();
                } else {
                    this.show();
                }
            },

            render() {
                const container = document.getElementById('canvas-categories');
                if (!container) return;

                const pageCount = Object.keys(this.manifest.pages || {}).length;
                const countEl = document.getElementById('cmm-page-count');
                if (countEl) countEl.textContent = `${pageCount} pages`;

                console.log('Rendering canvas menu:', pageCount, 'pages, filter:', this.currentFilter);

                if (pageCount === 0) {
                    container.innerHTML = '<div class="cmm-empty">No canvas pages yet</div>';
                    return;
                }

                let html = '';
                const categories = this.manifest.categories || {};
                const expandedDefault = ['favorites', 'dashboards', 'weather']; // Auto-expand these

                // Collect all starred pages for Favorites category
                const allStarred = Object.values(this.manifest.pages || {})
                    .filter(p => p.starred)
                    .sort((a, b) => (a.display_name || '').localeCompare(b.display_name || ''));

                // Render Favorites category at top (unless filter is 'starred' which would be redundant)
                if (allStarred.length > 0 && this.currentFilter !== 'starred') {
                    html += `
                        <div class="cmm-category expanded" data-category="favorites">
                            <div class="cmm-cat-header" draggable="false">
                                <span class="cmm-cat-icon">⭐</span>
                                <span class="cmm-cat-name">Favorites</span>
                                <span class="cmm-cat-count">(${allStarred.length})</span>
                                <span class="cmm-cat-expand">▼</span>
                            </div>
                            <div class="cmm-cat-pages">
                                ${allStarred.map(p => this.renderPage(p)).join('')}
                            </div>
                        </div>
                    `;
                }

                // Render each category (sorted, with starred pages at top within each)
                const sortedCategories = Object.entries(categories).sort((a, b) => {
                    // Sort categories alphabetically
                    return (a[1].name || a[0]).localeCompare(b[1].name || b[0]);
                });

                for (const [catId, cat] of sortedCategories) {
                    let pages = (cat.pages || [])
                        .map(pid => {
                            const page = this.manifest.pages[pid];
                            if (!page) {
                                console.warn('Page ID in category but not in manifest:', pid);
                            }
                            return page;
                        })
                        .filter(p => p);

                    // Sort: starred pages first, then alphabetically
                    pages.sort((a, b) => {
                        if (a.starred && !b.starred) return -1;
                        if (!a.starred && b.starred) return 1;
                        return (a.display_name || '').localeCompare(b.display_name || '');
                    });

                    // Apply filter
                    if (this.currentFilter === 'starred') {
                        pages = pages.filter(p => p.starred);
                    } else if (this.currentFilter === 'recent') {
                        const recent = this.manifest.recently_viewed || [];
                        pages = pages.filter(p => recent.includes(p.filename?.replace('.html', '')));
                    }

                    if (pages.length === 0) continue;

                    const isExpanded = expandedDefault.includes(catId);
                    const catDraggable = this.editMode ? 'true' : 'false';
                    html += `
                        <div class="cmm-category ${isExpanded ? 'expanded' : ''}" data-category="${catId}">
                            <div class="cmm-cat-header" draggable="${catDraggable}">
                                <span class="cmm-cat-icon">${cat.icon || '📄'}</span>
                                <span class="cmm-cat-name">${cat.name}</span>
                                <span class="cmm-cat-count">(${pages.length})</span>
                                <span class="cmm-cat-expand">▼</span>
                            </div>
                            <div class="cmm-cat-pages">
                                ${pages.map(p => this.renderPage(p)).join('')}
                            </div>
                        </div>
                    `;
                }

                container.innerHTML = html || '<div class="cmm-empty">No pages match filter</div>';
            },

            renderPage(page) {
                if (!page || !page.filename) {
                    console.warn('renderPage called with invalid page:', page);
                    return '';
                }
                const starred = page.starred ? 'active' : '';
                const timeAgo = this.timeAgo(page.modified);
                const pageId = page.filename.replace('.html', '');
                const draggable = this.editMode ? 'true' : 'false';
                const displayName = page.display_name || page.filename;

                return `
                    <div class="cmm-page" data-page-id="${pageId}" data-filename="${page.filename}" draggable="${draggable}">
                        <span class="cmm-page-star ${starred}" data-page-id="${pageId}">⭐</span>
                        <span class="cmm-page-name">${displayName}</span>
                        <span class="cmm-page-time">${timeAgo}</span>
                        <span class="cmm-page-delete" data-page-id="${pageId}" data-page-name="${displayName}" title="Delete page">×</span>
                    </div>
                `;
            },

            timeAgo(timestamp) {
                if (!timestamp) return '';
                try {
                    const date = new Date(timestamp);
                    const now = new Date();
                    const hours = Math.floor((now - date) / (1000 * 60 * 60));
                    if (hours < 1) return 'now';
                    if (hours < 24) return `${hours}h`;
                    const days = Math.floor(hours / 24);
                    if (days < 7) return `${days}d`;
                    const weeks = Math.floor(days / 7);
                    return `${weeks}w`;
                } catch {
                    return '';
                }
            },

            setupEvents() {
                // Menu button click — opens Desktop OS canvas page
                document.getElementById('canvas-menu-button')?.addEventListener('click', () => {
                    CanvasControl.openPage('desktop.html');
                });

                // Close button
                document.querySelector('.cmm-close')?.addEventListener('click', () => this.hide());

                // Backdrop click
                document.querySelector('.cmm-backdrop')?.addEventListener('click', () => this.hide());

                // Search input
                const searchInput = document.getElementById('canvas-search');
                searchInput?.addEventListener('input', (e) => {
                    this.filterPages(e.target.value);
                });

                // Quick filter buttons
                document.querySelectorAll('.cmm-qa').forEach(btn => {
                    btn.addEventListener('click', () => {
                        document.querySelectorAll('.cmm-qa').forEach(b => b.classList.remove('active'));
                        btn.classList.add('active');
                        this.currentFilter = btn.dataset.filter;
                        this.render();
                    });
                });

                // Category expand/collapse and page clicks
                const container = document.getElementById('canvas-categories');
                container?.addEventListener('click', (e) => {
                    // Category header click - toggle expand
                    const header = e.target.closest('.cmm-cat-header');
                    if (header) {
                        const category = header.closest('.cmm-category');
                        category.classList.toggle('expanded');
                        return;
                    }

                    // Delete button click
                    if (e.target.classList.contains('cmm-page-delete')) {
                        e.stopPropagation();
                        this.showDeleteConfirm(e.target.dataset.pageId, e.target.dataset.pageName);
                        return;
                    }

                    // Star click
                    if (e.target.classList.contains('cmm-page-star')) {
                        e.stopPropagation();
                        this.toggleStar(e.target.dataset.pageId);
                        return;
                    }

                    // Page click
                    const pageEl = e.target.closest('.cmm-page');
                    if (pageEl) {
                        this.showPage(pageEl.dataset.filename);
                    }
                });

                // Escape key to close
                document.addEventListener('keydown', (e) => {
                    if (e.key === 'Escape' && this.isVisible) {
                        this.hide();
                    }
                });

                // Edit mode toggle
                document.getElementById('cmm-edit-mode')?.addEventListener('click', () => {
                    this.toggleEditMode();
                });

                // Delete confirmation modal handlers
                document.getElementById('cmm-confirm-cancel')?.addEventListener('click', () => {
                    this.hideDeleteConfirm();
                });

                document.getElementById('cmm-confirm-delete')?.addEventListener('click', () => {
                    if (this.pendingDeletePageId) {
                        this.deletePage(this.pendingDeletePageId);
                        this.hideDeleteConfirm();
                    }
                });

                // Close confirm modal on backdrop click
                document.getElementById('cmm-confirm-modal')?.addEventListener('click', (e) => {
                    if (e.target.id === 'cmm-confirm-modal') {
                        this.hideDeleteConfirm();
                    }
                });
            },

            showDeleteConfirm(pageId, pageName) {
                this.pendingDeletePageId = pageId;
                const modal = document.getElementById('cmm-confirm-modal');
                const nameEl = document.getElementById('cmm-confirm-page-name');
                if (modal && nameEl) {
                    nameEl.textContent = pageName || pageId;
                    modal.style.display = 'flex';
                }
            },

            hideDeleteConfirm() {
                const modal = document.getElementById('cmm-confirm-modal');
                if (modal) {
                    modal.style.display = 'none';
                }
                this.pendingDeletePageId = null;
            },

            async deletePage(pageId) {
                console.log('Archiving page:', pageId);

                // Delete from server FIRST
                try {
                    const response = await fetch(`${CONFIG.serverUrl}/api/canvas/manifest/page/${pageId}`, {
                        method: 'DELETE'
                    });
                    if (!response.ok) {
                        throw new Error('Archive failed');
                    }
                    console.log('Server archived page successfully');
                } catch (e) {
                    console.error('Failed to archive page from server:', e);
                    return; // Don't update UI if server failed
                }

                // Reload fresh manifest from server (authoritative)
                await this.loadManifest();

                // Re-render with fresh data
                this.render();
                if (this.editMode) {
                    this.setupDragDrop();
                }
            },

            toggleEditMode() {
                this.editMode = !this.editMode;
                const btn = document.getElementById('cmm-edit-mode');
                const content = document.querySelector('.cmm-content');

                if (this.editMode) {
                    btn?.classList.add('active');
                    btn.textContent = '✓ Done';
                    content?.classList.add('edit-mode');
                } else {
                    btn?.classList.remove('active');
                    btn.textContent = '✏️ Edit';
                    content?.classList.remove('edit-mode');
                }

                // Re-render to update draggable attributes
                this.render();

                // Setup drag-drop handlers after render
                if (this.editMode) {
                    this.setupDragDrop();
                }
            },

            setupDragDrop() {
                const container = document.getElementById('canvas-categories');
                if (!container) return;

                // Page drag handlers
                container.querySelectorAll('.cmm-page').forEach(pageEl => {
                    pageEl.addEventListener('dragstart', (e) => {
                        this.draggedPage = pageEl.dataset.pageId;
                        pageEl.classList.add('dragging');
                        e.dataTransfer.effectAllowed = 'move';
                        e.dataTransfer.setData('text/plain', pageEl.dataset.pageId);
                    });

                    pageEl.addEventListener('dragend', () => {
                        pageEl.classList.remove('dragging');
                        this.draggedPage = null;
                        // Remove all drag-over states
                        document.querySelectorAll('.drag-over').forEach(el => el.classList.remove('drag-over'));
                    });
                });

                // Category pages drop zone handlers
                container.querySelectorAll('.cmm-cat-pages').forEach(catPages => {
                    catPages.addEventListener('dragover', (e) => {
                        e.preventDefault();
                        e.dataTransfer.dropEffect = 'move';
                        catPages.classList.add('drag-over');
                    });

                    catPages.addEventListener('dragleave', (e) => {
                        if (!catPages.contains(e.relatedTarget)) {
                            catPages.classList.remove('drag-over');
                        }
                    });

                    catPages.addEventListener('drop', (e) => {
                        e.preventDefault();
                        catPages.classList.remove('drag-over');

                        const pageId = e.dataTransfer.getData('text/plain');
                        const categoryEl = catPages.closest('.cmm-category');
                        const targetCategory = categoryEl?.dataset.category;

                        if (pageId && targetCategory) {
                            this.movePageToCategory(pageId, targetCategory);
                        }
                    });
                });

                // Category header drag handlers (for reordering categories)
                container.querySelectorAll('.cmm-cat-header').forEach(header => {
                    header.addEventListener('dragstart', (e) => {
                        const category = header.closest('.cmm-category');
                        this.draggedCategory = category.dataset.category;
                        category.classList.add('dragging');
                        e.dataTransfer.effectAllowed = 'move';
                        e.dataTransfer.setData('text/plain', category.dataset.category);
                    });

                    header.addEventListener('dragend', () => {
                        const category = header.closest('.cmm-category');
                        category.classList.remove('dragging');
                        this.draggedCategory = null;
                        document.querySelectorAll('.drag-over').forEach(el => el.classList.remove('drag-over'));
                    });

                    // Allow dropping on other category headers
                    header.addEventListener('dragover', (e) => {
                        e.preventDefault();
                        header.style.background = 'rgba(0, 136, 255, 0.1)'; // matches --blue with alpha
                    });

                    header.addEventListener('dragleave', () => {
                        header.style.background = '';
                    });

                    header.addEventListener('drop', (e) => {
                        e.preventDefault();
                        header.style.background = '';

                        const draggedCat = e.dataTransfer.getData('text/plain');
                        const targetCategory = header.closest('.cmm-category');

                        if (draggedCat && targetCategory && this.draggedCategory !== targetCategory.dataset.category) {
                            this.reorderCategory(draggedCat, targetCategory.dataset.category);
                        }
                    });
                });
            },

            async movePageToCategory(pageId, newCategory) {
                console.log(`Moving page ${pageId} to category ${newCategory}`);

                // Update local manifest
                const page = this.manifest.pages[pageId];
                if (!page) return;

                const oldCategory = page.category;

                // Remove from old category
                if (oldCategory && this.manifest.categories[oldCategory]) {
                    const idx = this.manifest.categories[oldCategory].pages.indexOf(pageId);
                    if (idx > -1) {
                        this.manifest.categories[oldCategory].pages.splice(idx, 1);
                    }
                }
                if (this.manifest.uncategorized?.includes(pageId)) {
                    const idx = this.manifest.uncategorized.indexOf(pageId);
                    if (idx > -1) {
                        this.manifest.uncategorized.splice(idx, 1);
                    }
                }

                // Add to new category
                page.category = newCategory;
                if (!this.manifest.categories[newCategory]) {
                    this.manifest.categories[newCategory] = {
                        name: newCategory.charAt(0).toUpperCase() + newCategory.slice(1),
                        icon: '📄',
                        color: '#00aaff', // matches --blue-bright
                        pages: []
                    };
                }
                if (!this.manifest.categories[newCategory].pages.includes(pageId)) {
                    this.manifest.categories[newCategory].pages.push(pageId);
                }

                // Save to server
                try {
                    await fetch(`${CONFIG.serverUrl}/api/canvas/manifest/page/${pageId}`, {
                        method: 'PATCH',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ category: newCategory })
                    });
                } catch (e) {
                    console.error('Failed to move page:', e);
                    return;
                }

                // Re-render
                this.render();
                this.setupDragDrop();
            },

            async reorderCategory(draggedCatId, targetCatId) {
                console.log(`Reordering: ${draggedCatId} before ${targetCatId}`);

                // Get category keys in order
                const catKeys = Object.keys(this.manifest.categories);
                const draggedIdx = catKeys.indexOf(draggedCatId);
                const targetIdx = catKeys.indexOf(targetCatId);

                if (draggedIdx === -1 || targetIdx === -1) return;

                // Reorder
                catKeys.splice(draggedIdx, 1);
                catKeys.splice(targetIdx, 0, draggedCatId);

                // Rebuild categories object in new order
                const newCategories = {};
                catKeys.forEach(key => {
                    newCategories[key] = this.manifest.categories[key];
                });
                this.manifest.categories = newCategories;

                // Re-render
                this.render();
                this.setupDragDrop();
            },

            filterPages(query) {
                const q = query.toLowerCase().trim();
                document.querySelectorAll('.cmm-page').forEach(el => {
                    const name = el.querySelector('.cmm-page-name')?.textContent.toLowerCase() || '';
                    el.style.display = !q || name.includes(q) ? 'flex' : 'none';
                });
            },

            async showPage(filename) {
                if (!filename) return;
                console.log('CanvasMenu: Showing page', filename);

                const iframe = document.getElementById('canvas-iframe');
                if (iframe) {
                    iframe.src = `/pages/${filename}?t=${Date.now()}`;
                    // Clear padded mode when navigating to a canvas page
                    const container = document.getElementById('canvas-container');
                    if (container) container.classList.remove('canvas-padded');
                    // Reset mtime tracking so auto-refresh doesn't false-trigger on page switch
                    CanvasControl._lastMtime = null;
                    // Remember this page for next time
                    localStorage.setItem('canvas_last_page', filename);
                    CanvasControl.show();
                    this.hide();

                    // Get the display name from manifest
                    const pageId = filename.replace('.html', '');
                    const pageData = this.manifest.pages[pageId];
                    const displayTitle = pageData?.display_name || filename.replace('.html', '').replace(/-/g, ' ');

                    // Track access
                    try {
                        await fetch(`${CONFIG.serverUrl}/api/canvas/manifest/access/${pageId}`, {
                            method: 'POST'
                        });
                    } catch (e) {
                        console.warn('Failed to track page access:', e);
                    }

                    // Notify canvas context with proper title
                    try {
                        await fetch(`${CONFIG.serverUrl}/api/canvas/context`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({
                                page: `/pages/${filename}`,
                                title: displayTitle
                            })
                        });
                        // Also update local window context
                        window.canvasContext = {
                            current_page: `/pages/${filename}`,
                            current_title: displayTitle,
                            updated_at: new Date().toISOString()
                        };
                        console.log('Canvas context updated:', displayTitle);
                    } catch (e) {
                        console.warn('Failed to update canvas context:', e);
                    }

                    // Sync SSE canvas server so canvas-proxy display stays in sync
                    try {
                        await fetch(`${CONFIG.serverUrl}/api/canvas/update`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({
                                displayOutput: { type: 'page', path: `/pages/${filename}`, title: displayTitle }
                            })
                        });
                    } catch (e) {
                        console.warn('Failed to sync SSE canvas server:', e);
                    }
                }
            },

            async toggleStar(pageId) {
                if (!pageId || !this.manifest.pages[pageId]) return;

                const page = this.manifest.pages[pageId];
                page.starred = !page.starred;

                // Update UI immediately
                const starEl = document.querySelector(`.cmm-page-star[data-page-id="${pageId}"]`);
                if (starEl) {
                    starEl.classList.toggle('active', page.starred);
                }

                // Save to server
                try {
                    await fetch(`${CONFIG.serverUrl}/api/canvas/manifest/page/${pageId}`, {
                        method: 'PATCH',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ starred: page.starred })
                    });
                } catch (e) {
                    console.error('Failed to save star:', e);
                    // Revert on error
                    page.starred = !page.starred;
                    if (starEl) {
                        starEl.classList.toggle('active', page.starred);
                    }
                }
            },

            // ===== VOICE COMMAND METHODS =====
            findPageByName(query) {
                /** Find a page by name or voice alias (fuzzy match) */
                if (!query || !this.manifest?.pages) return null;

                const raw = query.trim();
                const q = raw.toLowerCase();
                // Structured id => exact-match only. Spoken phrase => fuzzy. (2026-08-23)
                // Any hyphen/underscore-segmented single token is a PAGE ID, not speech:
                // agents emit [CANVAS:job-2026-0001] / [CANVAS:marketing-plan]; people say
                // "job albums" with spaces. Requiring a digit was too narrow — it left
                // [CANVAS:marketing-plan] fuzzy-matchable by a page aliased "marketing".
                // Real ids are still resolved by the exact-id lookup above, so being strict
                // here costs nothing and closes the whole collision class.
                const _looksLikePageId = (v) => /^[a-z0-9]+(?:[-_][a-z0-9]+)+$/.test(v);
                const _wordish = (hay, needle) => {
                    if (!needle) return false;
                    const i = hay.indexOf(needle);
                    if (i < 0) return false;
                    const isSep = (c) => c === '' || /[^a-z0-9]/.test(c);
                    return isSep(i === 0 ? '' : hay[i - 1]) && isSep(hay[i + needle.length] || '');
                };

                // Exact page ID match (highest priority — agent sends [CANVAS:page-id]).
                // Page ids keep their case (yt-EFdA5duvOas: a YouTube id). Lowercasing the
                // query missed every mixed-case id and the fallback loaded a lowercased
                // filename that 404s (2026-11-24). Try the id as sent, then a case-insensitive
                // match only when it is UNIQUE; two ids differing only by case are ambiguous,
                // so no match (never a guess).
                if (this.manifest.pages[raw]) {
                    return { page: this.manifest.pages[raw], pageId: raw, score: 100 };
                }
                const _ciIds = Object.keys(this.manifest.pages).filter((k) => k.toLowerCase() === q);
                if (_ciIds.length === 1) {
                    return { page: this.manifest.pages[_ciIds[0]], pageId: _ciIds[0], score: 100 };
                }
                if (_ciIds.length > 1) {
                    console.warn('[Canvas] ambiguous page id (differs only by case):', raw, _ciIds);
                    return null;
                }

                let bestMatch = null;
                let bestScore = 0;

                for (const [pageId, page] of Object.entries(this.manifest.pages)) {
                    // Check voice aliases (exact or partial)
                    const aliases = page.voice_aliases || [];
                    for (const alias of aliases) {
                        if (alias.toLowerCase() === q) {
                            return { page, pageId, score: 100 }; // Exact alias match
                        }
                        // GUARD (2026-08-23): `q.includes(alias)` let a SHORT alias swallow a
                        // longer page id. job-albums carries the alias "job", so the agent tag
                        // [CANVAS:job-2026-0001] scored it 83 and opened the CAMERA ALBUM —
                        // four times in a row while Mike asked for the quote. Worse, returning a
                        // confident wrong match skips the else-branch below, which would have
                        // loaded /pages/job-2026-0001.html correctly by URL.
                        // A short substring of a longer, differently-structured id is not a
                        // match; it is a collision. Require the alias to be a WORD-BOUNDARY
                        // match, not any substring.
                        const _a = alias.toLowerCase();
                        // A STRUCTURED PAGE ID (hyphen-segmented AND containing digits, e.g.
                        // "job-2026-0001") is what an agent's [CANVAS:<id>] tag sends. It is
                        // never a spoken phrase, so it must match EXACTLY — never by substring.
                        // Word-boundary alone is insufficient: "-" is a boundary, so the alias
                        // "job" is a boundary-match inside "job-2026-0001" and still wins.
                        // Natural-language queries ("show me the job page") keep fuzzy matching.
                        if (_looksLikePageId(q)) {
                            if (_a !== q) continue;
                            return { page, pageId, score: 100 };
                        }
                        if (_a.length >= 3 && (_wordish(_a, q) || _wordish(q, _a))) {
                            const score = 80 + Math.min(alias.length, 20);
                            if (score > bestScore) {
                                bestScore = score;
                                bestMatch = { page, pageId, score };
                            }
                        }
                    }

                    // Check display name
                    const displayName = (page.display_name || '').toLowerCase();
                    if (displayName === q) {
                        return { page, pageId, score: 95 }; // Exact name match
                    }
                    // Same collision guard on display_name. "Job Albums" must not match
                    // "job-2026-0001" via bare substring containment.
                    if (_looksLikePageId(q)) { continue; }   // structured id: exact-only, handled above
                    if (displayName.length >= 3 && (_wordish(displayName, q) || _wordish(q, displayName))) {
                        const score = 70 + Math.min(displayName.length, 25);
                        if (score > bestScore) {
                            bestScore = score;
                            bestMatch = { page, pageId, score };
                        }
                    }

                    // Check individual words in display name
                    const words = displayName.split(/\s+/);
                    for (const word of words) {
                        if (word.length > 3 && (q.includes(word) || word.includes(q))) {
                            const score = 50 + word.length;
                            if (score > bestScore) {
                                bestScore = score;
                                bestMatch = { page, pageId, score };
                            }
                        }
                    }
                }

                // Reject weak matches — a bare single-word substring hit
                // (score ~53) used to be enough to win and open the wrong
                // page. Require at least a solid partial-name/alias match.
                const MIN_MATCH_SCORE = 70;
                if (bestMatch && bestMatch.score < MIN_MATCH_SCORE) return null;
                return bestMatch;
            },

            async handleVoiceCommand(command) {
                /** Parse and execute voice commands like "show dashboard" */
                if (!command) return null;

                const cmd = command.toLowerCase().trim();
                console.log('CanvasMenu voice command:', cmd);

                // "Show [page name]" or "Open [page name]"
                const showMatch = cmd.match(/^(?:show|open|display|view)\s+(?:me\s+)?(?:the\s+)?(.+?)(?:\s+page)?$/i);
                if (showMatch) {
                    const pageName = showMatch[1].trim();
                    const match = this.findPageByName(pageName);
                    if (match) {
                        console.log(`Voice command: showing page "${match.page.display_name}"`);
                        await this.showPage(match.page.filename);
                        return { action: 'show', page: match.page.display_name };
                    }
                }

                // "Show [category] pages" or "Show [category] category"
                const catMatch = cmd.match(/^(?:show|open|view)\s+(.+?)\s+(?:pages|category|dashboard|panel)$/i);
                if (catMatch) {
                    const categoryName = catMatch[1].trim();
                    const catId = categoryName.toLowerCase().replace(/\s+/g, '');
                    const categories = this.manifest?.categories || {};

                    // Find matching category
                    for (const [cid, cat] of Object.entries(categories)) {
                        if (cid === catId || cat.name.toLowerCase().includes(catId)) {
                            // Find first page in this category and show it
                            const pages = cat.pages || [];
                            if (pages.length > 0 && this.manifest.pages[pages[0]]) {
                                const page = this.manifest.pages[pages[0]];
                                await this.showPage(page.filename);
                                return { action: 'category', category: cat.name, page: page.display_name };
                            }
                        }
                    }
                }

                // "What pages do we have?" / "List pages" / "Show all pages"
                if (cmd.includes('what pages') || cmd.includes('list pages') || cmd.includes('show all pages') || cmd.includes('which pages')) {
                    this.show();
                    // Expand all categories
                    setTimeout(() => {
                        document.querySelectorAll('.cmm-category').forEach(el => {
                            el.classList.add('expanded');
                        });
                    }, 100);
                    return { action: 'list', message: 'Canvas menu opened' };
                }

                // "Star this page" / "Favorite this page"
                if (cmd.includes('star this page') || cmd.includes('favorite this page')) {
                    // Get current page from canvas context
                    const currentPage = window.canvasContext?.current_page;
                    if (currentPage) {
                        const pageId = currentPage.replace('/pages/', '').replace('.html', '');
                        await this.toggleStar(pageId);
                        return { action: 'star', page: pageId };
                    }
                }

                return null;
            },

            listPages() {
                /** Get a formatted list of all pages for voice response */
                const pages = Object.values(this.manifest?.pages || {});
                const categories = this.manifest?.categories || {};

                const result = {
                    total: pages.length,
                    categories: Object.entries(categories).map(([id, cat]) => ({
                        name: cat.name,
                        icon: cat.icon,
                        count: (cat.pages || []).length
                    })).filter(c => c.count > 0),
                    starred: pages.filter(p => p.starred).map(p => p.display_name),
                    recent: (this.manifest?.recently_viewed || []).slice(0, 5).map(pid => {
                        const p = this.manifest?.pages?.[pid];
                        return p?.display_name;
                    }).filter(Boolean)
                };

                return result;
            }
        };

        // ===== TRANSCRIPT PANEL =====
        window.TranscriptPanel = {
            panel: null,
            messages: null,
            button: null,
            unreadDot: null,
            isVisible: false,
            agentName: 'Agent',
            userName: 'User',
            textMode: false,  // false = voice mode (TTS on), true = text mode (TTS off)

            init() {
                this.panel = document.getElementById('transcript-panel');
                this.messages = document.getElementById('transcript-messages');
                this.button = document.getElementById('transcript-button');
                this.unreadDot = document.getElementById('transcript-unread');

                // Paste image support on text input
                const textInput = document.getElementById('tp-text-input');
                if (textInput) {
                    textInput.addEventListener('paste', (e) => {
                        const items = e.clipboardData?.items;
                        if (!items) return;
                        for (const item of items) {
                            if (item.type.startsWith('image/')) {
                                e.preventDefault();
                                const file = item.getAsFile();
                                if (file) this._stageFile(file);
                                return;
                            }
                        }
                    });
                }

                // Drag-and-drop image support on transcript panel
                if (this.panel) {
                    this.panel.addEventListener('dragover', (e) => {
                        e.preventDefault();
                        e.dataTransfer.dropEffect = 'copy';
                        this.panel.classList.add('tp-dragover');
                    });
                    this.panel.addEventListener('dragleave', () => {
                        this.panel.classList.remove('tp-dragover');
                    });
                    this.panel.addEventListener('drop', (e) => {
                        e.preventDefault();
                        this.panel.classList.remove('tp-dragover');
                        const files = e.dataTransfer?.files;
                        if (files && files.length > 1) {
                            this._stageBulkFiles(Array.from(files));
                        } else if (files && files.length === 1) {
                            this._stageFile(files[0]);
                        }
                    });
                }

                // Init voice/text mode toggle
                this._updateModeUI();
                this._initResizeAndMove();
                // Open by default (Mike 2026-11-01): someone can just click in and type. The x and the
                // chat button still close and reopen it.
                this.show();
                console.log('Transcript Panel initialized');
            },

            toggleMode() {
                this.textMode = !this.textMode;
                this._updateModeUI();
                console.log(`[TranscriptPanel] Mode: ${this.textMode ? 'TEXT' : 'VOICE'}`);
                // Switching to text mode: stop any in-progress audio and clear queue
                if (this.textMode) {
                    ModeManager.clawdbotMode?.stopAudio();
                }
            },

            _updateModeUI() {
                const btn = document.getElementById('tp-mode-toggle');
                const icon = document.getElementById('tp-mode-icon');
                const label = document.getElementById('tp-mode-label');
                if (!btn || !icon || !label) return;
                if (this.textMode) {
                    btn.classList.add('text-mode');
                    icon.textContent = '\u2328';  // keyboard icon
                    label.textContent = 'Text';
                    btn.title = 'Text mode — TTS off. Click for voice mode.';
                } else {
                    btn.classList.remove('text-mode');
                    icon.textContent = '\uD83D\uDD0A';  // speaker icon
                    label.textContent = 'Voice';
                    btn.title = 'Voice mode — TTS on. Click for text mode.';
                }
            },

            _stageFile(file) {
                // iOS FILE-HANDLE STALENESS (2026-08-26) ────────────────────────────────
                // A File handle from the phone camera can go dead while it sits staged:
                // iOS suspends Safari during capture, and on return the object still
                // reports .name/.size but its bytes are gone. FormData then serialises to
                // NOTHING, and the server sees content_length=0 with an empty form —
                // observed on test-dev, iOS 18.7/Safari 26.6, two consecutive 400s.
                // Holding the handle and reading it later is the bug. Snapshot the bytes
                // NOW, while the handle is still live, and upload the snapshot.
                // Correct on every platform; only iOS made it load-bearing.
                //
                // UPLOAD ON ATTACH (2026-12-05, Mike on mobile: "very slow, doesnt show any
                // processing ... then the message disapears with the image still attached").
                // The photo used to go up only when Send was pressed, with nothing on screen
                // while it did: the text box emptied, the chip stayed, and no bubble appeared
                // until the upload finished (8 s for a 2.4 MB photo on a 2.5 Mbit/s uplink).
                // Now the chip shows the thumbnail at once and the upload starts right here,
                // with its progress on the chip, while the owner types. The file is on the
                // server the moment it is picked (project rule: uploads go to the server at
                // once, never only browser memory).
                const staged = { file, name: file.name, type: file.type, size: file.size,
                                 thumbUrl: null, upload: null, result: null, error: null };
                this._pendingFile = staged;
                this._pendingBulkFiles = null;
                if (file.type && file.type.startsWith('image/')) {
                    try { staged.thumbUrl = URL.createObjectURL(file); } catch (e) { staged.thumbUrl = null; }
                }
                this._showChip(staged, file.name);
                const snapshot = (typeof file.arrayBuffer === 'function')
                    ? file.arrayBuffer().then((buf) => {
                        staged.blob = new Blob([buf], { type: file.type || 'application/octet-stream' });
                    }).catch((e) => {
                        console.warn('stage: could not snapshot file bytes, will fall back to live handle:', e);
                    })
                    : Promise.resolve();
                staged.upload = snapshot.then(() => this._uploadStaged(staged));
                staged.upload.catch(() => {});   // shown on the chip; Send retries once
                document.getElementById('tp-text-input')?.focus();
                if (!this.isVisible) this.show();
            },

            // Upload one staged file, progress on its chip. Resolves to the /api/upload result.
            _uploadStaged(staged) {
                staged.error = null;
                this._setChipStatus(staged, 'Uploading…');
                const p = this._uploadPatiently(staged.file, staged,
                    (pct) => this._setChipStatus(staged, `Uploading ${pct}%`))
                    .then((result) => {
                        staged.result = result;
                        this._setChipStatus(staged, staged.sending ? 'Sending…' : 'Ready');
                        return result;
                    }, (err) => {
                        staged.error = err;
                        this._setChipStatus(staged, 'Upload failed', true);
                        throw err;
                    });
                staged.upload = p;
                return p;
            },

            _showChip(staged, label) {
                this._chipFor = staged;
                const preview = document.getElementById('tp-file-preview');
                const nameEl = document.getElementById('tp-file-name');
                const thumb = document.getElementById('tp-file-thumb');
                if (nameEl) nameEl.textContent = label.length > 20 ? label.substring(0, 17) + '...' : label;
                if (thumb) {
                    if (staged && staged.thumbUrl) { thumb.src = staged.thumbUrl; thumb.style.display = ''; }
                    else { thumb.removeAttribute('src'); thumb.style.display = 'none'; }
                }
                this._setChipStatus(staged, '');
                if (preview) preview.style.display = 'flex';
            },

            // Status line on the chip (Uploading 40% / Ready / Sending… / failed). Only the
            // attachment the chip is showing may write it.
            _setChipStatus(staged, text, isError) {
                if (staged !== this._chipFor) return;
                const el = document.getElementById('tp-file-status');
                if (!el) return;
                el.textContent = text || '';
                el.classList.toggle('error', !!isError);
            },

            // While a message with an attachment is going, its text and chip stay on screen
            // (box locked, send button busy) and are cleared only once it was handed to the
            // agent. A second message can no longer overtake it without the photo, and a
            // failed upload leaves both in place to send again.
            _setAttachSending(on, staged) {
                this._attachSending = !!on;
                if (staged) staged.sending = !!on;
                const input = document.getElementById('tp-text-input');
                if (input) input.readOnly = !!on;
                const btn = document.querySelector('#tp-input-form .tp-send-btn');
                if (btn) { btn.disabled = !!on; btn.classList.toggle('sending', !!on); }
                const clr = document.querySelector('#tp-file-preview .tp-file-clear');
                if (clr) clr.disabled = !!on;
                if (on && staged && staged.result) this._setChipStatus(staged, 'Sending…');
            },

            _stageBulkFiles(files) {
                this._pendingFile = null;
                this._pendingBulkFiles = files;
                this._showChip(files, `${files.length} files selected`);
                document.getElementById('tp-text-input')?.focus();
                if (!this.isVisible) this.show();
            },

            show() {
                if (this.panel) {
                    this.panel.style.display = 'flex';
                    this.isVisible = true;
                    this.button?.classList.add('active');
                    if (this.unreadDot) this.unreadDot.style.display = 'none';
                    // Scroll to bottom
                    if (this.messages) this.messages.scrollTop = this.messages.scrollHeight;
                }
            },

            hide() {
                if (this.panel) {
                    this.panel.style.display = 'none';
                    this.isVisible = false;
                    this.button?.classList.remove('active');
                }
            },

            toggle() {
                if (this.isVisible) this.hide(); else this.show();
            },

            // ── Size + position (Mike 2026-11-01) ───────────────────────────────────────────────────────
            // Starts small and grows upward with the conversation (CSS max-height). On top of that:
            //   * the grip on the top border (fat, centred: thumb-sized) drags the height, mouse or touch
            //   * on a pointer:fine screen, dragging the header DETACHES the panel; it then moves anywhere,
            //     resizes from its corner, and the dock button puts it back in the corner
            // Pointer events = one path for mouse, pen and touch. Nothing is stored in the browser: every
            // load starts docked at the default size (project rule: no localStorage for UI state).
            detached: false,
            userHeight: null,

            _canDetach() {
                return window.matchMedia('(pointer: fine)').matches && window.innerWidth > 768;
            },

            _clampHeight(h) {
                const r = this.panel.getBoundingClientRect();
                const bottomGap = this.detached ? 0 : (window.innerHeight - r.bottom);
                const max = this.detached ? (window.innerHeight - r.top - 10) : (window.innerHeight - bottomGap - 10);
                return Math.max(140, Math.min(h, max));
            },

            _initResizeAndMove() {
                const grip = document.getElementById('tp-grip');
                const header = document.getElementById('tp-header');
                if (!this.panel || !grip) return;

                // Height drag from the top grip. Docked, the panel is bottom-anchored, so dragging UP grows
                // it; detached, the top edge moves and the bottom stays put.
                grip.addEventListener('pointerdown', (e) => {
                    e.preventDefault();
                    grip.setPointerCapture?.(e.pointerId);
                    const r = this.panel.getBoundingClientRect();
                    const start = { y: e.clientY, h: r.height, top: r.top, bottom: r.bottom };
                    this.panel.classList.add('tp-resizing');
                    const move = (ev) => {
                        const dy = ev.clientY - start.y;
                        if (this.detached) {
                            const top = Math.max(10, Math.min(start.top + dy, start.bottom - 140));
                            this.panel.style.top = `${top}px`;
                            this.panel.style.height = `${start.bottom - top}px`;
                        } else {
                            this.panel.style.height = `${this._clampHeight(start.h - dy)}px`;
                        }
                        this.panel.style.maxHeight = 'none';
                        this.userHeight = this.panel.style.height;
                    };
                    const up = () => {
                        this.panel.classList.remove('tp-resizing');
                        grip.removeEventListener('pointermove', move);
                        grip.removeEventListener('pointerup', up);
                        grip.removeEventListener('pointercancel', up);
                    };
                    grip.addEventListener('pointermove', move);
                    grip.addEventListener('pointerup', up);
                    grip.addEventListener('pointercancel', up);
                });

                // Detach + move by the header (desktop only; a phone keeps the docked bottom sheet).
                if (header) {
                    header.addEventListener('pointerdown', (e) => {
                        if (!this._canDetach() || e.button !== 0) return;
                        if (e.target.closest('button, input, label, a')) return;
                        e.preventDefault();
                        header.setPointerCapture?.(e.pointerId);
                        const r = this.panel.getBoundingClientRect();
                        const off = { x: e.clientX - r.left, y: e.clientY - r.top };
                        let moved = false;
                        const move = (ev) => {
                            if (!moved && Math.hypot(ev.clientX - e.clientX, ev.clientY - e.clientY) < 4) return;
                            if (!moved) { this._detach(r); moved = true; }
                            const w = this.panel.offsetWidth, h = this.panel.offsetHeight;
                            const x = Math.max(0, Math.min(ev.clientX - off.x, window.innerWidth - w));
                            const y = Math.max(0, Math.min(ev.clientY - off.y, window.innerHeight - h));
                            this.panel.style.left = `${x}px`;
                            this.panel.style.top = `${y}px`;
                        };
                        const up = () => {
                            header.removeEventListener('pointermove', move);
                            header.removeEventListener('pointerup', up);
                            header.removeEventListener('pointercancel', up);
                        };
                        header.addEventListener('pointermove', move);
                        header.addEventListener('pointerup', up);
                        header.addEventListener('pointercancel', up);
                    });
                }

                // Keep a detached/resized panel on screen when the window shrinks.
                window.addEventListener('resize', () => {
                    if (!this.panel) return;
                    if (this.detached) {
                        const r = this.panel.getBoundingClientRect();
                        this.panel.style.left = `${Math.max(0, Math.min(r.left, window.innerWidth - r.width))}px`;
                        this.panel.style.top = `${Math.max(0, Math.min(r.top, window.innerHeight - Math.min(r.height, window.innerHeight)))}px`;
                    } else if (this.userHeight) {
                        this.panel.style.height = `${this._clampHeight(parseFloat(this.userHeight))}px`;
                    }
                });
            },

            _detach(r) {
                if (this.detached) return;
                this.detached = true;
                const p = this.panel.style;
                p.transition = 'none';
                p.right = 'auto'; p.bottom = 'auto';
                p.left = `${r.left}px`; p.top = `${r.top}px`;
                p.width = `${r.width}px`; p.height = `${r.height}px`;
                p.maxHeight = 'none';
                this.panel.classList.add('tp-detached');
            },

            dock() {
                if (!this.panel) return;
                this.detached = false;
                this.userHeight = null;
                const p = this.panel.style;
                ['left', 'top', 'width', 'height', 'right', 'bottom', 'maxHeight', 'transition'].forEach((k) => { p[k] = ''; });
                this.panel.classList.remove('tp-detached');
                // re-apply the docked offset (music panel open or not)
                if (typeof MusicModule !== 'undefined' && MusicModule._adjustOverlayPanels) MusicModule._adjustOverlayPanels();
            },

            addMessage(role, text, opts = {}) {
                if (!this.messages || !text) return;

                // Remove any stale thinking bubble before appending an assistant
                // response. The streaming path (startStreaming/finalizeStreaming)
                // already does this, but the non-streaming response path
                // (data.response → addMessage) was leaving the dots floating
                // above the rendered reply.
                if (role === 'assistant') this.removeThinking();

                const msg = document.createElement('div');
                msg.className = `tp-msg ${role === 'user' ? 'user' : 'assistant'}`;

                const now = new Date();
                const time = now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
                const name = role === 'user' ? this.userName : this.agentName;

                // Simple markdown: **bold**, `code`, newlines
                let html = text
                    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
                    .replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>')
                    .replace(/`([^`]+)`/g, '<code>$1</code>')
                    .replace(/\n/g, '<br>');

                // Small image icon beside the message
                let imgIcon = '';
                if (opts.imageUrl) {
                    imgIcon = `<img src="${opts.imageUrl}" class="tp-img-icon" alt="📷" title="Image attached">`;
                }

                msg.innerHTML = `<div class="tp-meta">${name} · ${time}</div><div class="tp-text">${imgIcon}${html}</div>`;
                if (role === 'user') msg._said = text.trim();
                this.messages.appendChild(msg);
                this.messages.scrollTop = this.messages.scrollHeight;

                // Show unread dot if panel is closed
                if (!this.isVisible && this.unreadDot && role === 'assistant') {
                    this.unreadDot.style.display = 'block';
                }
                return msg;
            },

            // A status line on the person's own message: it was not sent, and why. Only shown, never
            // spoken. Speech can be on screen in several pieces (one per final) and be sent as one.
            markNotSent(text, note) {
                if (!this.messages || !text) return;
                const mine = Array.from(this.messages.children).filter((m) => m._said && !m._notSent).reverse();
                const whole = mine.find((m) => m._said === text.trim());
                const found = whole ? [whole] : [];
                let rest = whole ? '' : text.trim();
                for (const m of mine) {
                    if (!rest) break;
                    if (!rest.endsWith(m._said)) continue;
                    found.push(m);
                    rest = rest.slice(0, -m._said.length).trim();
                }
                // Not on screen (cleared, or worded differently): write it there with the mark.
                const at = rest ? this.addMessage('user', text) : found[0];
                if (!at) return;
                (rest ? [at] : found).forEach((m) => { m._notSent = true; });
                const line = document.createElement('div');
                line.className = 'tp-not-sent';
                line.textContent = note;
                at.appendChild(line);
                this.messages.scrollTop = this.messages.scrollHeight;
            },

            clear() {
                if (this.messages) this.messages.innerHTML = '';
            },

            showThinking() {
                if (!this.messages) return;
                this.removeThinking();
                const msg = document.createElement('div');
                msg.className = 'tp-msg assistant tp-thinking';
                // Keep the animated dots visible ALWAYS and put tool/status text
                // as a separate subtitle line that updates without killing the
                // animation. Earlier implementation replaced dots.textContent on
                // every tool_start, producing static text that was easy to
                // misread as "frozen".
                msg.innerHTML = `<div class="tp-meta">${this.agentName}</div>` +
                                `<div class="tp-dots"><span></span><span></span><span></span></div>` +
                                `<div class="tp-tool-status" style="font-size:0.85em;opacity:0.75;margin-top:4px"></div>`;
                this.messages.appendChild(msg);
                this.messages.scrollTop = this.messages.scrollHeight;
                this._thinkingStartedAt = Date.now();
                if (!this.isVisible && this.unreadDot) {
                    this.unreadDot.style.display = 'block';
                }
            },

            removeThinking() {
                if (!this.messages) return;
                const existing = this.messages.querySelector('.tp-thinking');
                if (existing) existing.remove();
            },

            showToolStatus(toolName) {
                const existing = this.messages?.querySelector('.tp-thinking');
                if (!existing) return;
                // Preserve the animated dots — update ONLY the subtitle line.
                // With elapsed time the user sees a live counter even while
                // one tool is churning (so it doesn't feel frozen between
                // discrete tool_start events).
                const status = existing.querySelector('.tp-tool-status');
                if (status) {
                    const elapsed = this._thinkingStartedAt
                        ? Math.floor((Date.now() - this._thinkingStartedAt) / 1000)
                        : 0;
                    status.textContent = `using ${toolName} · ${elapsed}s`;
                }
            },

            // Called by heartbeat events — refreshes the elapsed counter even
            // between tool_start events so the user sees a live clock.
            updateThinkingElapsed(label) {
                const existing = this.messages?.querySelector('.tp-thinking');
                if (!existing) return;
                const status = existing.querySelector('.tp-tool-status');
                if (status) {
                    const elapsed = this._thinkingStartedAt
                        ? Math.floor((Date.now() - this._thinkingStartedAt) / 1000)
                        : 0;
                    status.textContent = label ? `${label} · ${elapsed}s` : `${elapsed}s`;
                }
            },

            // Streaming support: create a message element that updates in real-time
            _streamingEl: null,

            startStreaming() {
                if (!this.messages) return;
                this.removeThinking();
                const msg = document.createElement('div');
                msg.className = 'tp-msg assistant tp-streaming';
                const now = new Date();
                const time = now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
                msg.innerHTML = `<div class="tp-meta">${this.agentName} · ${time}</div><div class="tp-text"></div>`;
                this.messages.appendChild(msg);
                this.messages.scrollTop = this.messages.scrollHeight;
                this._streamingEl = msg;
                if (!this.isVisible && this.unreadDot) {
                    this.unreadDot.style.display = 'block';
                }
            },

            updateStreaming(text) {
                if (!this._streamingEl) return;
                const textEl = this._streamingEl.querySelector('.tp-text');
                if (textEl) {
                    let html = text
                        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
                        .replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>')
                        .replace(/`([^`]+)`/g, '<code>$1</code>')
                        .replace(/\n/g, '<br>');
                    textEl.innerHTML = html;
                }
                if (this.messages) this.messages.scrollTop = this.messages.scrollHeight;
            },

            finalizeStreaming(text, opts = {}) {
                if (this._streamingEl) {
                    this._streamingEl.classList.remove('tp-streaming');
                    if (text) {
                        // APPEND status markers, never overwrite the partial reply.
                        // (2026-08-23, Mike) updateStreaming() does `textEl.innerHTML = html`,
                        // so finalising an ABORTED stream with a marker like "🔀 Redirected."
                        // DESTROYED everything the agent had already streamed. Mike saw his
                        // nudge answered with only "🔀 Redirected." and reported transcript
                        // text "getting removed and replaced by the end of what the agent
                        // said". The record of what was actually said is the thing worth
                        // keeping — the marker is an annotation on it, not a replacement for it.
                        const prior = this._streamingEl.querySelector('.tp-text')?.textContent || '';
                        if (opts.replace || !prior.trim()) {
                            this.updateStreaming(text);
                        } else {
                            const el = this._streamingEl.querySelector('.tp-text');
                            const mark = document.createElement('div');
                            mark.className = 'tp-abort-note';
                            mark.style.cssText = 'margin-top:6px;opacity:0.75;font-size:0.9em';
                            mark.textContent = text;
                            el.appendChild(mark);
                            if (this.messages) this.messages.scrollTop = this.messages.scrollHeight;
                        }
                    }
                    this._streamingEl = null;
                } else if (text) {
                    this.addMessage('assistant', text);
                }
            },

            // --- Text input + file upload ---
            _pendingFile: null,
            _pendingBulkFiles: null,

            async sendText() {
                // Unlock AudioContext synchronously inside the click/Enter user gesture
                // before any async upload or network await, so TTS audio always plays.
                window.ModeManager?.clawdbotMode?._unlockAudio?.();
                // A message with an attachment is still going: its text and chip are on
                // screen with progress, the box is locked. Never start a second one under it.
                if (this._attachSending) return;
                const input = document.getElementById('tp-text-input');
                const text = input?.value?.trim() || '';

                // Need either text or a file
                if (!text && !this._pendingFile && !this._pendingBulkFiles) return;

                const stagedFile = this._pendingFile;
                const stagedBulkFiles = this._pendingBulkFiles;
                const hasAttachment = !!(stagedFile || (stagedBulkFiles && stagedBulkFiles.length));
                // Text only: clear at once so a repeat send has nothing to send. With an
                // attachment the text and chip stay until it was handed over (below).
                if (!hasAttachment && input) input.value = '';
                if (hasAttachment) this._setAttachSending(true, stagedFile);

                let messageToSend = text;
                let imagePath = null;
                let imageThumbUrl = null;

                let notSent = [];
                // Bulk upload — upload all files, send summary to AI
                if (stagedBulkFiles && stagedBulkFiles.length > 0) {
                    try {
                        this.addMessage('assistant', `Uploading ${stagedBulkFiles.length} files...`);
                        const results = await this.uploadBulkFiles(stagedBulkFiles);
                        const succeeded = results.filter(r => !r.error);
                        const failed = results.filter(r => r.error);
                        notSent = stagedBulkFiles.filter((_, i) => results[i].error);
                        if (notSent.length) {
                            this.addMessage('assistant', `Not uploaded: ${notSent.map(f => f.name).join(', ')}. ${failed[0].error}. Tap send to try them again.`);
                        }
                        if (notSent.length === stagedBulkFiles.length) {
                            this._setAttachSending(false);
                            return;   // nothing went: text and files stay staged
                        }

                        let parts = [];
                        if (succeeded.length > 0) {
                            parts.push(`[BULK UPLOAD: ${succeeded.length} files uploaded successfully]`);
                            for (const r of succeeded) {
                                if (r.content_preview) {
                                    parts.push(`\n--- ${r.original_name} (${r.url}) ---\n${r.content_preview}\n--- End ${r.original_name} ---`);
                                } else {
                                    parts.push(`\n- ${r.original_name} → ${r.url} (${r.type})`);
                                }
                            }
                        }
                        if (failed.length > 0) {
                            parts.push(`\n[FAILED: ${failed.length} files]`);
                            for (const r of failed) {
                                parts.push(`\n- ${r.name}: ${r.error}`);
                            }
                        }
                        messageToSend = parts.join('') + (text ? `\n\n${text}` : '');
                    } catch (err) {
                        console.error('Bulk upload failed:', err);
                        this._setAttachSending(false);
                        this.addMessage('assistant', `Bulk upload failed: ${err.message}`);
                        return;   // text and files stay staged: Send tries again
                    }
                }
                // Single file upload — normally already on the server (started on attach)
                else if (stagedFile) {
                    try {
                        let result = stagedFile.result;
                        if (!result) {
                            try {
                                result = await stagedFile.upload;
                            } catch (firstErr) {
                                console.warn('attach upload failed, retrying on send:', firstErr);
                                result = await this._uploadStaged(stagedFile);
                            }
                        }
                        // Full location string so the agent always knows exactly where the
                        // file lives (local path + public URL, indexed in .uploads-index.jsonl)
                        const loc = result.url_full ? `${result.path} (public URL: ${result.url_full})` : result.path;
                        if (result.type === 'image') {
                            // Pass image path so server can run vision analysis
                            imagePath = result.path;
                            // The bubble shows the SERVER copy (the file is permanent there);
                            // the local preview only if the server gave no url.
                            imageThumbUrl = result.url || stagedFile.thumbUrl || null;
                            messageToSend = text || `What do you see in this image? (${result.original_name})`;
                            messageToSend += `\n[IMAGE SAVED: ${loc}]`;
                        } else if (result.content_preview) {
                            const sizeKb = result.file_size ? ` (${(result.file_size / 1024).toFixed(1)} KB)` : '';
                            if (result.content_preview_truncated) {
                                messageToSend = `[USER ATTACHED FILE: ${result.original_name}${sizeKb}, saved at ${loc}]\nFile is large — preview below is TRUNCATED. To read the full file, use your Read tool on the path above.\n--- File preview (truncated) ---\n${result.content_preview}\n--- End preview ---\n${text}`;
                            } else {
                                messageToSend = `[USER ATTACHED FILE: ${result.original_name}${sizeKb}, saved at ${loc}]\n--- File contents ---\n${result.content_preview}\n--- End file ---\n${text}`;
                            }
                        } else {
                            messageToSend = `[USER ATTACHED FILE: ${result.original_name}, saved at ${loc}] ${text}`;
                        }
                    } catch (err) {
                        console.error('File upload failed:', err);
                        this._setAttachSending(false, stagedFile);
                        this._setChipStatus(stagedFile, 'Not sent \u2014 tap send to retry', true);
                        this.addMessage('assistant', `Upload failed: ${err.message}`);
                        return;   // text and photo stay in place: nothing vanishes, nothing rides along
                    }
                }

                if (hasAttachment) {
                    // Handed over: now (and only now) clear what was sent. Clear the chip only
                    // if it still shows THIS attachment.
                    this._setAttachSending(false, stagedFile);
                    if (input) input.value = '';
                    if (this._pendingFile === stagedFile && this._pendingBulkFiles === stagedBulkFiles) this.clearFile();
                    // Some of several did not go: keep those staged, so Send can try them again.
                    if (notSent.length && !this._pendingFile && !this._pendingBulkFiles) this._stageBulkFiles(notSent);
                }

                if (!messageToSend.trim()) return;

                // Show panel if hidden
                if (!this.isVisible) this.show();

                // Send through the existing voice conversation path
                if (window.ModeManager?.clawdbotMode) {
                    window.ModeManager.clawdbotMode.sendMessage(messageToSend, { inputLane: 'text', image_path: imagePath, imageUrl: imageThumbUrl });
                } else {
                    // Fallback: ModeManager not ready — send directly via API
                    console.warn('[TranscriptPanel] ModeManager not ready — sending directly');
                    this.addMessage('user', messageToSend, { imageUrl: imageThumbUrl });
                    try {
                        const resp = await fetch(`${CONFIG.serverUrl}/api/conversation`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ message: messageToSend, lane: 'text', tts_provider: 'groq', voice: 'autumn', ...(this.textMode ? { skip_tts: true } : {}) })
                        });
                        if (!resp.ok) throw new Error(`API error: ${resp.status}`);
                        const data = await resp.json();
                        if (data.response) {
                            this.addMessage('assistant', data.response);
                        } else {
                            this.addMessage('assistant', 'No response received. Try starting a call first.');
                        }
                    } catch (err) {
                        console.error('[TranscriptPanel] Direct send failed:', err);
                        this.addMessage('assistant', 'Failed to send — try starting a call first.');
                    }
                }
            },

            handleUpload(inputEl) {
                const files = inputEl?.files;
                if (!files || files.length === 0) return;
                if (files.length === 1) {
                    this._stageFile(files[0]);
                } else {
                    this._stageBulkFiles(Array.from(files));
                }
            },

            clearFile() {
                if (this._attachSending) return;   // the ✕ is disabled while it goes; belt and braces
                this._pendingFile = null;
                this._pendingBulkFiles = null;
                this._chipFor = null;
                const preview = document.getElementById('tp-file-preview');
                if (preview) preview.style.display = 'none';
                const thumb = document.getElementById('tp-file-thumb');
                if (thumb) { thumb.removeAttribute('src'); thumb.style.display = 'none'; }
                const status = document.getElementById('tp-file-status');
                if (status) { status.textContent = ''; status.classList.remove('error'); }
                const fileInput = document.getElementById('tp-file-input');
                if (fileInput) fileInput.value = '';
            },

            // WebKit bug 319985 (Safari/iOS 26.5+, still open 2026-09-29): a disk-backed File
            // from the picker, handed to fetch/XHR, can go out as Content-Length: 0 with no
            // error anywhere. The networking process is refused read access to the picker's
            // temp copy; the page itself can still read every byte. A Blob built from
            // file.arrayBuffer() uploads intact (the workaround verified on device in that
            // bug). Measured on tenant-i 2026-09-30: an iPhone bulk upload sent every photo empty.
            // Uploads run one at a time, so only one file's bytes are held at once.
            async _readIntoMemory(file, fname) {
                if (!file || typeof file.arrayBuffer !== 'function') return file;
                let buf;
                try {
                    buf = await file.arrayBuffer();
                } catch (e) {
                    console.error('upload: could not read file bytes:', fname, e);
                    throw new Error(`${fname} could not be read — re-attach it and try again`);
                }
                return new Blob([buf], { type: file.type || 'application/octet-stream' });
            },

            // POST with upload progress (fetch has none). Answers like a fetch Response.
            _postWithProgress(url, body, onProgress) {
                return new Promise((resolve, reject) => {
                    const xhr = new XMLHttpRequest();
                    xhr.open('POST', url);
                    xhr.upload.onprogress = (e) => {
                        if (e.lengthComputable && e.total > 0) onProgress(Math.min(99, Math.round(e.loaded * 100 / e.total)));
                    };
                    xhr.onload = () => resolve({
                        ok: xhr.status >= 200 && xhr.status < 300,
                        status: xhr.status,
                        text: async () => xhr.responseText,
                        json: async () => JSON.parse(xhr.responseText),
                    });
                    xhr.onerror = () => reject(new TypeError('network error'));
                    xhr.onabort = () => reject(new TypeError('upload aborted'));
                    xhr.send(body);
                });
            },

            async uploadFile(file, staged, onProgress) {
                const formData = new FormData();
                const fname = (staged && staged.name) || file.name || 'upload';
                // Send bytes the page has read, never the picker's live File (see
                // _readIntoMemory). Prefer the snapshot taken at stage time (see _stageFile);
                // otherwise read it now. The bulk path never had a snapshot, and a single file
                // sent before its stage-time read finished fell back to the live handle.
                const body = (staged && staged.blob) ? staged.blob : await this._readIntoMemory(file, fname);
                if (body && body.size === 0) {
                    throw new Error(`${fname} came back empty — re-attach the photo and try again`);
                }
                formData.append('file', body, fname);

                const serverUrl = window.CONFIG?.serverUrl || '';
                let resp;
                try {
                    resp = (onProgress && typeof XMLHttpRequest !== 'undefined')
                        ? await this._postWithProgress(`${serverUrl}/api/upload`, formData, onProgress)
                        : await fetch(`${serverUrl}/api/upload`, {
                            method: 'POST',
                            body: formData,
                            credentials: 'same-origin'
                        });
                } catch (networkErr) {
                    console.error('Upload network error:', networkErr, 'file:', file.name, 'size:', file.size);
                    throw new Error(`Network error uploading ${file.name} (${(file.size / 1024 / 1024).toFixed(1)}MB)`);
                }

                if (!resp.ok) {
                    const errBody = await resp.text().catch(() => '');
                    console.error('Upload server error:', resp.status, errBody, 'file:', file.name);
                    let msg, code;
                    try { ({ error: msg, code } = JSON.parse(errBody)); } catch(e) {}
                    const err = new Error(msg || `Server error ${resp.status} uploading ${file.name}`);
                    err.status = resp.status;
                    err.code = code;
                    throw err;
                }

                return await resp.json();
            },

            // uploadFile, and again by itself after a pause and a renewed sign-in when those can cure the
            // refusal (lapsed sign-in, a limit, no room; the small limits are only for callers without one). `patience` is shared by the files of one batch, so a
            // long batch that is refused for good does not wait once per file.
            async _uploadPatiently(file, staged, onProgress, patience = { waits: 0 }) {
                for (;;) {
                    try {
                        const result = await this.uploadFile(file, staged, onProgress);
                        patience.waits = 0;
                        return result;
                    } catch (err) {
                        const seconds = [5, 15, 30, 60][patience.waits];
                        const curable = [401, 429, 507].includes(err.status) || err.code === 'anon_too_large';
                        if (!curable || seconds === undefined) throw err;
                        patience.waits++;
                        if (typeof AuthModule !== 'undefined') {
                            await AuthModule.refreshSessionCookie().catch(() => null);
                        }
                        await new Promise((go) => setTimeout(go, seconds * 1000));
                    }
                }
            },

            async uploadBulkFiles(files) {
                const results = [];
                const patience = { waits: 0 };
                // Upload sequentially to avoid overwhelming the server
                for (const file of files) {
                    try {
                        const result = await this._uploadPatiently(file, undefined, undefined, patience);
                        results.push(result);
                    } catch (err) {
                        results.push({ error: err.message, name: file.name });
                    }
                }
                return results;
            }
        };

        // ===== ACTION CONSOLE =====
        // Shows agent actions (tool calls, lifecycle events, system events)
        window.ActionConsole = {
            panel: null,
            entries: null,
            button: null,
            unreadDot: null,
            isVisible: false,

            init() {
                this.panel = document.getElementById('action-console');
                this.entries = document.getElementById('action-entries');
                this.button = document.getElementById('console-button');
                this.unreadDot = document.getElementById('console-unread');
                console.log('Action Console initialized');
            },

            show() {
                if (this.panel) {
                    this.panel.style.display = 'flex';
                    this.isVisible = true;
                    this.button?.classList.add('active');
                    if (this.unreadDot) this.unreadDot.style.display = 'none';
                    if (this.entries) this.entries.scrollTop = this.entries.scrollHeight;
                }
            },

            hide() {
                if (this.panel) {
                    this.panel.style.display = 'none';
                    this.isVisible = false;
                    this.button?.classList.remove('active');
                }
            },

            toggle() {
                if (this.isVisible) this.hide(); else this.show();
            },

            clear() {
                if (this.entries) this.entries.innerHTML = '';
            },

            _formatTime(ts) {
                const d = ts ? new Date(ts * 1000) : new Date();
                return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
            },

            _icons: {
                tool: '🔧',
                lifecycle: '⚡',
                system: '📡',
                error: '❌',
                chat: '💬',
                tts: '🔊',
                stt: '🎤',
            },

            addEntry(type, text, detail = null, ts = null) {
                if (!this.entries) return;
                const entry = document.createElement('div');
                entry.className = `ac-entry ${type}`;
                const icon = this._icons[type] || '•';
                const time = this._formatTime(ts);
                let html = `<span class="ac-ts">${time}</span><span class="ac-icon">${icon}</span>${this._escHtml(text)}`;
                if (detail) {
                    html += `<span class="ac-detail">${this._escHtml(detail)}</span>`;
                }
                entry.innerHTML = html;
                this.entries.appendChild(entry);
                this.entries.scrollTop = this.entries.scrollHeight;

                // Trim to last 200 entries
                while (this.entries.children.length > 200) {
                    this.entries.removeChild(this.entries.firstChild);
                }

                // Show unread dot if panel is closed
                if (!this.isVisible && this.unreadDot) {
                    this.unreadDot.style.display = 'block';
                }
            },

            // Process actions array from API response
            processActions(actions) {
                if (!actions || !actions.length) return;
                for (const action of actions) {
                    if (action.type === 'tool') {
                        const phase = action.phase === 'result' ? '✓' : '→';
                        // Build a readable detail line from the action's fields.
                        // Different gateways emit different shapes:
                        //   OpenClaw: action.input (object with command/path/etc)
                        //             action.result (string) on phase=result
                        //             action.meta (summary string) on phase=result
                        //   Hermes:   action.detail (flat string with the command/target)
                        // The Action Console is the VERBOSE view — show full detail here.
                        // A 2000-char sanity cap prevents a giant file-content fallback from
                        // blowing out the UI but real shell commands and paths always fit.
                        const DETAIL_MAX = 2000;
                        let detail = '';
                        if (action.phase === 'result') {
                            if (action.meta) {
                                detail = String(action.meta).slice(0, DETAIL_MAX);
                            } else {
                                const raw = action.result || '';
                                detail = raw.split('\n').filter(l => l.trim())[0]?.slice(0, DETAIL_MAX) || raw.slice(0, DETAIL_MAX);
                            }
                        } else if (action.detail) {
                            // Hermes format: flat string detail — no truncation at source
                            detail = String(action.detail).slice(0, DETAIL_MAX);
                        } else if (action.input && typeof action.input === 'object' && Object.keys(action.input).length) {
                            // OpenClaw format: nested input object
                            const inp = action.input;
                            detail = inp.command || inp.path || inp.file_path || inp.filePath ||
                                     inp.query || inp.url || inp.pattern ||
                                     inp.oldText?.slice?.(0, 500) ||
                                     inp.content?.slice?.(0, 500) ||
                                     Object.values(inp)[0]?.toString?.()?.slice(0, DETAIL_MAX) || '';
                        }
                        this.addEntry('tool', `${phase} Tool: ${action.name}`, detail, action.ts);
                    } else if (action.type === 'lifecycle') {
                        const label = action.phase === 'start' ? 'Agent started processing' :
                                      action.phase === 'end' ? 'Agent finished' : `Lifecycle: ${action.phase}`;
                        this.addEntry('lifecycle', label, null, action.ts);
                    } else if (action.type === 'subagent') {
                        const label = action.phase === 'spawning' ? '🚀 Subagent spawning...' :
                                      action.phase === 'start' ? '🔄 Subagent running...' :
                                      action.phase === 'end' ? '✅ Subagent completed' : `Subagent: ${action.phase}`;
                        this.addEntry('system', label, action.sessionKey || '', action.ts);
                    }
                }
            },

            async resetSession() {
                try {
                    let data;
                    const request = async () => {
                        const resp = await fetch(`${CONFIG.serverUrl}/api/session/reset`, { method: 'POST' });
                        data = await resp.json();
                        return resp.ok;
                    };
                    const cm = window.ModeManager?.clawdbotMode;
                    const ok = await (cm ? cm.changeTarget('the session was reset', request) : request());
                    if (!ok) throw new Error(data.error || 'refused by the server');
                    this.addEntry('system', `Session reset: ${data.old} → ${data.new}`);
                    this.addEntry('system', 'Next response will be slow (cold start)');
                } catch (e) {
                    this.addEntry('error', `Session reset failed: ${e.message}`);
                }
            },

            async showSessionInfo() {
                try {
                    const resp = await fetch(`${CONFIG.serverUrl}/api/session`);
                    const data = await resp.json();
                    this.addEntry('system', `Session: ${data.sessionKey}`);
                    if (data.consecutiveEmpty > 0) {
                        this.addEntry('system', `Empty responses: ${data.consecutiveEmpty}/3 before auto-reset`);
                    }
                } catch (e) {
                    this.addEntry('error', `Session info failed: ${e.message}`);
                }
            },

            _escHtml(s) {
                if (!s) return '';
                return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
            }
        };

        // ===== FACE RECOGNITION MODULE =====
        window.FaceID = {
            async identify() {
                const statusEl = document.getElementById('face-id-status');
                const btn = document.getElementById('face-id-btn');
                const video = document.getElementById('camera-video');

                if (!video || !video.srcObject) {
                    statusEl.textContent = 'Camera not active';
                    statusEl.className = 'face-id-status';
                    return;
                }

                btn.disabled = true;
                statusEl.textContent = 'Identifying...';

                try {
                    // Capture frame from camera
                    const canvas = document.getElementById('capture-canvas');
                    canvas.width = video.videoWidth || 640;
                    canvas.height = video.videoHeight || 480;
                    canvas.getContext('2d').drawImage(video, 0, 0);
                    const imageData = canvas.toDataURL('image/jpeg', 0.8);

                    const response = await fetch(`${CONFIG.serverUrl}/api/identify`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ image: imageData })
                    });
                    const data = await response.json();

                    if (data.name && data.name !== 'unknown') {
                        statusEl.textContent = `${data.name} (${data.confidence}%)`;
                        statusEl.className = 'face-id-status identified';
                    } else {
                        statusEl.textContent = data.message || 'Not recognized';
                        statusEl.className = 'face-id-status';
                    }
                } catch (error) {
                    statusEl.textContent = 'Error: ' + error.message;
                    statusEl.className = 'face-id-status';
                } finally {
                    btn.disabled = false;
                }
            },

            async loadKnownFaces() {
                try {
                    const response = await fetch(`${CONFIG.serverUrl}/api/faces`);
                    const data = await response.json();
                    const faces = data.faces || [];
                    const el = document.getElementById('face-id-known');
                    if (el) el.textContent = faces.length ? `Known: ${faces.map(f=>f.name).join(', ')}` : 'No faces saved';
                } catch (e) {
                    // ignore
                }
            }
        };

        // Load known faces on init
        window.FaceID.loadKnownFaces();

        // ===== FACE PANEL (Edge Tab) =====
        window.FacePanel = {
            panel: document.getElementById('face-panel'),
            button: document.getElementById('face-button'),
            isOpen: false,

            toggle() {
                this.isOpen ? this.hide() : this.show();
            },

            show() {
                this.panel.classList.add('open');
                this.button.classList.add('active');
                this.isOpen = true;
                this.loadFaces();
            },

            hide() {
                this.panel.classList.remove('open');
                this.button.classList.remove('active');
                this.isOpen = false;
            },

            async loadFaces() {
                try {
                    const response = await fetch(`${CONFIG.serverUrl}/api/faces`);
                    const data = await response.json();
                    const faces = data.faces || [];
                    const list = document.getElementById('fp-face-list');
                    if (faces.length === 0) {
                        list.innerHTML = '<li style="color:var(--text-dim)">No faces registered</li>';
                        return;
                    }
                    list.innerHTML = faces.map(f => {
                        const count = f.photo_count || 0;
                        return `<li><span>${f.name}</span><span class="confidence" style="color:var(--text-dim)">${count} photo${count !== 1 ? 's' : ''}</span>` +
                               `<button onclick="FacePanel.deleteFace('${f.name}')" style="margin-left:8px;font-size:10px;padding:2px 6px;background:transparent;border:1px solid var(--red);color:var(--red);border-radius:3px;cursor:pointer">&#x2715;</button></li>`;
                    }).join('');
                } catch (e) {
                    document.getElementById('fp-face-list').innerHTML = '<li style="color:var(--text-dim)">Could not load faces</li>';
                }
            },

            async deleteFace(name) {
                if (!confirm(`Remove face profile for "${name}"?`)) return;
                try {
                    await fetch(`${CONFIG.serverUrl}/api/faces/${encodeURIComponent(name)}`, { method: 'DELETE' });
                    this.loadFaces();
                } catch (e) { console.error('Delete face error:', e); }
            },

            async identify() {
                const statusEl = document.getElementById('fp-status');
                const video = document.getElementById('camera-video');
                if (!video || !video.srcObject) {
                    statusEl.textContent = 'Turn on camera first';
                    return;
                }
                statusEl.textContent = 'Identifying...';
                try {
                    const canvas = document.getElementById('capture-canvas');
                    canvas.width = video.videoWidth || 640;
                    canvas.height = video.videoHeight || 480;
                    canvas.getContext('2d').drawImage(video, 0, 0);
                    const imageData = canvas.toDataURL('image/jpeg', 0.8);

                    const response = await fetch(`${CONFIG.serverUrl}/api/identify`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ image: imageData })
                    });
                    const data = await response.json();
                    if (data.name && data.name !== 'unknown') {
                        statusEl.textContent = `Recognized: ${data.name} (${data.confidence}%)`;
                        statusEl.style.color = 'var(--green)';
                    } else {
                        statusEl.textContent = data.message || 'Not recognized';
                        statusEl.style.color = 'var(--cyan)';
                    }
                } catch (error) {
                    statusEl.textContent = 'Error: ' + error.message;
                    statusEl.style.color = 'var(--red)';
                }
            },

            async capture() {
                const video = document.getElementById('camera-video');
                const nameInput = document.getElementById('fp-name-input');
                const statusEl = document.getElementById('fp-status');
                const name = nameInput.value.trim();
                if (!name) { statusEl.textContent = 'Enter a name first'; return; }
                if (!video || !video.srcObject) { statusEl.textContent = 'Turn on camera first'; return; }

                const canvas = document.getElementById('capture-canvas');
                canvas.width = video.videoWidth || 640;
                canvas.height = video.videoHeight || 480;
                canvas.getContext('2d').drawImage(video, 0, 0);
                const imageData = canvas.toDataURL('image/jpeg', 0.8);
                await this._savePhoto(name, imageData);
            },

            async handleUpload(input) {
                const nameInput = document.getElementById('fp-name-input');
                const statusEl = document.getElementById('fp-status');
                const name = nameInput.value.trim();
                if (!name) { statusEl.textContent = 'Enter a name first'; input.value = ''; return; }

                for (const file of input.files) {
                    const reader = new FileReader();
                    reader.onload = async (e) => {
                        await this._savePhoto(name, e.target.result);
                    };
                    reader.readAsDataURL(file);
                }
                input.value = '';
            },

            async _savePhoto(name, imageData) {
                const statusEl = document.getElementById('fp-status');
                statusEl.textContent = 'Saving...';
                try {
                    const response = await fetch(`${CONFIG.serverUrl}/api/faces/${encodeURIComponent(name)}`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ image: imageData })
                    });
                    const data = await response.json();
                    statusEl.textContent = data.message || 'Photo saved';
                    statusEl.style.color = 'var(--green)';
                    this.loadFaces();
                    window.FaceID.loadKnownFaces();
                } catch (error) {
                    statusEl.textContent = 'Error: ' + error.message;
                    statusEl.style.color = 'var(--red)';
                }
            }
        };

        // ===== MODE SELECTOR (mode-button) =====
        window.ModeSelector = {
            button:      document.getElementById('mode-button'),
            picker:      document.getElementById('mode-picker'),
            currentMode: 'normal',   // 'normal' | 'listen' | 'a2a'
            isOpen:      false,

            toggle(event) {
                this.isOpen ? this.close() : this.open(event);
            },

            open(event) {
                this.isOpen = true;
                this.picker.classList.add('open');
                this.button.classList.add('active');
                // Position vertically near the button
                if (event) {
                    const rect = this.button.getBoundingClientRect();
                    const top = rect.top + rect.height / 2;
                    const viewH = window.innerHeight;
                    const pickerH = 160; // approx height
                    const clampedTop = Math.min(Math.max(top, pickerH / 2 + 8), viewH - pickerH / 2 - 8);
                    this.picker.style.top = clampedTop + 'px';
                    this.picker.style.transform = 'translateY(-50%)';
                }
                // Close on outside click
                setTimeout(() => document.addEventListener('click', this._outsideClick, { once: true }), 0);
            },

            close() {
                this.isOpen = false;
                this.picker.classList.remove('open');
                if (this.currentMode === 'normal') this.button.classList.remove('active');
                document.removeEventListener('click', this._outsideClick);
            },

            _outsideClick: null,

            select(mode) {
                this.currentMode = mode;
                this.close();

                // Update checkmarks
                ['normal', 'listen', 'a2a'].forEach(m => {
                    const el = document.getElementById('mode-check-' + m);
                    const btn = document.getElementById('mode-opt-' + m);
                    if (el) el.textContent = m === mode ? '✓' : '';
                    if (btn) btn.classList.toggle('active', m === mode);
                });

                // Update button icon to reflect mode
                const icons = { normal: '🎛️', listen: '👂', a2a: '🤝' };
                const iconEl = document.getElementById('mode-button-icon');
                if (iconEl) iconEl.textContent = icons[mode] || '🎛️';

                // Keep button highlighted when non-normal mode is active
                this.button.classList.toggle('active', mode !== 'normal');

                // Activate mode panels
                if (mode === 'a2a') {
                    window.AgentToAgentPanel?.show();
                } else {
                    window.AgentToAgentPanel?.hide();
                }

                if (mode === 'listen') {
                    window.ListenPanel?.open();
                } else {
                    window.ListenPanel?.close();
                }

                // Apply STT behaviour for listen mode. A page has one recogniser for calls, push-to-talk and listen mode:
                // with two of them each start would push the other out, and nobody would be heard.
                const cm = ModeManager.clawdbotMode, stt = cm?.stt;
                if (stt && mode === 'listen') {
                    if (!('_origOnResultListen' in stt)) {
                        stt._origOnResultListen = stt.onResult;
                        stt.onResult = (text) => {
                            window.ListenPanel?.addFinal(text);
                            stt.isProcessing = false;
                            stt.accumulatedText = '';
                        };
                    }
                    if (window.wakeDetector?.isListening) {
                        window.wakeDetector.stop();
                        cm.restartWakeAfter = true;
                    } else if (cm._pushWake?.takeOver()) {
                        cm.restartWakeAfter = true;
                    }
                    cm._openMic(true).then(ok => {
                        if (ok !== false || this.currentMode !== 'listen' || window.PTTButton?.pttMode) return;
                        ModeManager.micProblem(ModeManager._noSpeechHere(cm.stt) ? 'unsupported' : 'unknown', 'listen');
                    });
                } else if (stt && '_origOnResultListen' in stt) {
                    stt.onResult = stt._origOnResultListen;
                    delete stt._origOnResultListen;
                    stt.dropWords?.();   // what was written down in listen mode is not for the assistant
                    if (!cm._ttsPlaying) stt.resetProcessing?.();
                    if (!cm._voiceActive) {
                        cm._shutMic();
                        cm._wakeAgain();
                        console.log('ListenMode: mic stopped (no active call)');
                    }
                }

                console.log('Conversation mode:', mode);
            }
        };
        // Bind outside-click closure after object is created
        window.ModeSelector._outsideClick = (e) => {
            if (!window.ModeSelector.picker.contains(e.target) &&
                e.target !== window.ModeSelector.button) {
                window.ModeSelector.close();
            }
        };

        // ===== AGENT-TO-AGENT PANEL =====
        window.AgentToAgentPanel = {
            panel: document.getElementById('a2a-panel'),
            isOpen: false,
            role:   'default',

            show() {
                this.isOpen = true;
                this.panel.classList.add('open');
            },

            hide() {
                this.isOpen = false;
                this.panel.classList.remove('open');
            },

            setRole(role) {
                this.role = role;
                console.log('A2A role set to:', role);
            },

            setTurnStatus(who, state) {
                const dot   = document.getElementById('a2a-dot');
                const label = document.getElementById('a2a-turn-label');
                if (dot) dot.className = 'a2a-dot ' + (state || '');
                if (label) label.textContent = who || 'Idle';
            },

            appendMessage(who, text) {
                const transcript = document.getElementById('a2a-transcript');
                if (!transcript) return;
                const empty = transcript.querySelector('.a2a-transcript-empty');
                if (empty) empty.remove();
                const msg = document.createElement('div');
                msg.className = 'a2a-msg';
                const whoEl = document.createElement('div');
                whoEl.className = 'a2a-msg-who ' + (who || '');
                whoEl.textContent = who === 'human' ? '👤 Human' : who === 'pgai' ? '🤖 Agent' : '🤖 Assistant';
                const textEl = document.createElement('div');
                textEl.className = 'a2a-msg-text';
                textEl.textContent = text;
                msg.appendChild(whoEl);
                msg.appendChild(textEl);
                transcript.appendChild(msg);
                transcript.scrollTop = transcript.scrollHeight;
            }
        };

        // ===== LISTEN MODE PANEL =====
        // Shows live transcription in a right-side panel.
        // onResult is intercepted to capture text into the buffer instead of sending to agent.
        // "Send as Context" sends the full buffer to the agent as a long voice prompt.
        window.ListenPanel = {
            panel:       document.getElementById('listen-panel'),
            _buffer:     '',   // finalized text
            _interim:    '',   // in-progress speech
            _shownLen:   0,    // length of last thing rendered — never shrink below this

            _render() {
                const container = document.getElementById('listen-transcript');
                if (!container) return;

                const full = this._buffer + (this._interim ? (this._buffer ? ' ' : '') + this._interim : '');

                if (!full) {
                    container.innerHTML = '<span id="listen-empty" style="color:var(--text-dim);font-style:italic">Start speaking - transcript will appear here</span>';
                    this._shownLen = 0;
                    return;
                }

                // Append-only: never let the display shrink (prevents flicker when
                // a phrase finalizes and the next interim hasn't arrived yet)
                if (full.length < this._shownLen) return;
                this._shownLen = full.length;

                if (container.firstChild?.nodeType === 3) {
                    container.firstChild.nodeValue = full;
                } else {
                    container.innerHTML = '';
                    container.appendChild(document.createTextNode(full));
                }
                container.scrollTop = container.scrollHeight;
            },

            open() {
                this.panel?.classList.add('open');
                const stt = ModeManager.clawdbotMode?.stt;
                if (stt) {
                    if (!('_origFinalListen' in stt)) stt._origFinalListen = stt.onListenFinal;
                    stt.onListenFinal = (text) => this.appendWords(text);
                    stt.onInterim     = (text) => this.setInterim(text);
                }
            },

            close() {
                this.panel?.classList.remove('open');
                const stt = ModeManager.clawdbotMode?.stt;
                if (stt && '_origFinalListen' in stt) {
                    stt.onListenFinal = stt._origFinalListen;
                    delete stt._origFinalListen;
                    stt.onInterim = null;
                }
                this._interim = '';
            },

            appendWords(text) {
                if (!text?.trim()) return;
                this._buffer += (this._buffer ? ' ' : '') + text.trim();
                this._interim = '';
                this._render();
                this._updateMeta();
            },

            addFinal(text) { /* no-op */ },

            setInterim(text) {
                this._interim = text || '';
                this._render();
                // Update word count live so it feels responsive
                const container = document.getElementById('listen-transcript');
                if (container) container.scrollTop = container.scrollHeight;
            },

            clear() {
                this._buffer   = '';
                this._interim  = '';
                this._shownLen = 0;
                this._render();
                this._updateMeta();
            },

            _getTitle() {
                return (document.getElementById('listen-title')?.value || '').trim() || 'Untitled';
            },

            _setStatus(msg, type) {
                const el = document.getElementById('listen-save-status');
                if (!el) return;
                el.textContent = msg;
                el.className = 'listen-save-status' + (type ? ' ' + type : '');
                if (type === 'ok') setTimeout(() => { if (el.textContent === msg) el.textContent = ''; }, 3000);
            },

            _updateMeta() {
                const words = this._buffer.trim() ? this._buffer.trim().split(/\s+/).length : 0;
                const wc = document.getElementById('listen-word-count');
                if (wc) wc.textContent = words + (words === 1 ? ' word' : ' words');
                const hasText = words > 0;
                const sendBtn = document.getElementById('listen-send-btn');
                const saveBtn = document.getElementById('listen-save-btn');
                const talkBtn = document.getElementById('listen-talk-btn');
                if (sendBtn) sendBtn.disabled = !hasText;
                if (saveBtn) saveBtn.disabled = !hasText;
                if (talkBtn) talkBtn.disabled = !hasText;
            },

            async save() {
                if (!this._buffer.trim()) return;
                const saveBtn = document.getElementById('listen-save-btn');
                if (saveBtn) saveBtn.disabled = true;
                this._setStatus('Saving…', '');
                try {
                    const res = await fetch('/api/transcripts/save', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ title: this._getTitle(), text: this._buffer.trim() }),
                    });
                    const data = await res.json();
                    if (data.saved) {
                        this._setStatus('✓ Saved — ' + data.path, 'ok');
                        console.log('ListenPanel: saved to', data.path);
                    } else {
                        this._setStatus('Save failed: ' + (data.error || 'unknown'), 'err');
                    }
                } catch (e) {
                    this._setStatus('Save error: ' + e.message, 'err');
                } finally {
                    if (saveBtn) saveBtn.disabled = !this._buffer.trim();
                }
            },

            // Send to agent without saving
            async sendOnly() {
                if (!this._buffer.trim()) return;
                const btn = document.getElementById('listen-send-btn');
                if (btn) { btn.disabled = true; btn.classList.add('sending'); btn.textContent = '⏳ Sending…'; }

                const msg = 'Here\'s some transcribed context I wanted to share with you:\n\n' + this._buffer.trim();
                try {
                    ModeManager?.clawdbotMode?.sendMessage(msg, { inputLane: 'voice' });
                    window.ModeSelector?.select('normal');
                    console.log('ListenPanel: sent to agent');
                    this.clear();
                } catch (e) {
                    console.error('ListenPanel: send failed', e);
                    this._setStatus('Send failed: ' + e.message, 'err');
                    if (btn) { btn.disabled = false; btn.classList.remove('sending'); btn.textContent = '📤 Send'; }
                }
            },

            // Save to server AND start voice call
            async saveAndTalk() {
                if (!this._buffer.trim()) return;
                const btn = document.getElementById('listen-talk-btn');
                if (btn) { btn.disabled = true; btn.classList.add('saving'); btn.textContent = '⏳ Saving…'; }

                // Save first
                try {
                    const res = await fetch('/api/transcripts/save', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ title: this._getTitle(), text: this._buffer.trim() }),
                    });
                    const data = await res.json();
                    if (data.saved) {
                        this._setStatus('✓ Saved — ' + data.path, 'ok');
                        console.log('ListenPanel: saved to', data.path);
                    } else {
                        this._setStatus('Save failed: ' + (data.error || 'unknown'), 'err');
                        if (btn) { btn.disabled = false; btn.classList.remove('saving'); btn.textContent = '📞 Save+Talk'; }
                        return;
                    }
                } catch (e) {
                    this._setStatus('Save error: ' + e.message, 'err');
                    if (btn) { btn.disabled = false; btn.classList.remove('saving'); btn.textContent = '📞 Save+Talk'; }
                    return;
                }

                // Switch to normal mode and start voice call
                try {
                    window.ModeSelector?.select('normal');
                    // Small delay to let mode switch complete
                    await new Promise(r => setTimeout(r, 100));
                    // Start the voice call
                    await ModeManager?.toggleVoice();
                    console.log('ListenPanel: voice call started');
                    this.clear();
                } catch (e) {
                    console.error('ListenPanel: failed to start call', e);
                    this._setStatus('Failed to start call: ' + e.message, 'err');
                    if (btn) { btn.disabled = false; btn.classList.remove('saving'); btn.textContent = '📞 Save+Talk'; }
                }
            }
        };

        // ===== PUSH-TO-TALK BUTTON =====
        // Tap  (<400ms): toggle PTT mode on/off
        //   OFF (default) — normal auto-detect STT
        //   ON  (orange)  — auto-STT blocked, mic only opens on hold
        // Hold (≥400ms) while ON: mic live (red), release → send
        window.PTTButton = {
            button:      document.getElementById('ptt-button'),
            pttMode:     false,
            _holding:    false,
            _pressStart: 0,
            _holdTimer:  null,

            // Always fetch fresh — ModeManager.clawdbotMode.stt is the canonical STT instance
            _getSTT() {
                const cm = ModeManager?.clawdbotMode;
                return (!cm?._sttEarly && cm?.stt) || null;
            },

            init() {
                const btn = this.button;
                if (!btn) return;

                btn.addEventListener('pointerdown', (e) => {
                    e.preventDefault();
                    btn.setPointerCapture(e.pointerId);
                    this._pressStart = Date.now();

                    clearTimeout(this._holdTimer);      // a second finger: else the first timer opens the microphone after both have left
                    if (this.pttMode) {
                        this._holdTimer = setTimeout(() => {
                            this._holding = true;
                            this._activateMic();
                        }, 400);
                    }
                });

                btn.addEventListener('pointerup', () => {
                    clearTimeout(this._holdTimer);
                    const duration = Date.now() - this._pressStart;
                    if (this._holding) {
                        this._holding = false;
                        this._releaseMic();
                    } else if (duration < 400) {
                        this._toggleMode();
                    }
                });

                btn.addEventListener('pointercancel', () => {
                    clearTimeout(this._holdTimer);
                    if (this._holding) { this._holding = false; this._releaseMic(); }
                });

                btn.addEventListener('pointerleave', (e) => {
                    // On mobile, pointerleave fires when finger shifts slightly during tap.
                    // Only cancel if we DON'T have pointer capture (setPointerCapture prevents this
                    // on most browsers, but iOS Safari can be inconsistent).
                    if (btn.hasPointerCapture?.(e.pointerId)) return;
                    clearTimeout(this._holdTimer);      // also before the 400 ms are over: no pointerup may follow
                    if (this._holding) {
                        this._holding = false;
                        this._releaseMic();
                    }
                });
            },

            _toggleMode() {
                this.pttMode = !this.pttMode;
                this.button.classList.toggle('ptt-mode', this.pttMode);
                void this.button.offsetHeight; // force repaint on iOS Safari (prevents stale paint after e.preventDefault on pointerdown)
                const stt = this._getSTT();

                if (this.pttMode) {
                    // --- PTT ON ---
                    if (stt) {
                        stt.pttMute(); // Stop recording, discard audio, set muted
                    }
                    // Stop wake word detector
                    if (window.wakeDetector?.isListening) {
                        this._wakeWasRunning = true;
                        window.wakeDetector.stop();
                        document.getElementById('wake-button')?.classList.remove('active', 'listening');
                    }
                    console.log('PTT: ON — mic muted, hold to talk');
                } else {
                    // --- PTT OFF ---
                    const cm = ModeManager?.clawdbotMode;
                    if (stt) {
                        if (stt.isProcessing && !cm?._ttsPlaying) {
                            stt.isProcessing = false;
                            stt.accumulatedText = '';
                        }
                        stt.pttUnmute();
                        cm?._openMic();
                    }
                    if (this._wakeWasRunning && cm) {
                        this._wakeWasRunning = false;
                        cm.restartWakeAfter = true;
                        cm._wakeAgain();
                    }
                    console.log('PTT: OFF — mic unmuted, auto-detect restored');
                }
            },

            _activateMic() {
                const stt = this._getSTT();
                if (stt?.isSupported?.() === false) {
                    ModeManager.micProblem('unsupported', 'ptt');
                    return;
                }
                this.button.classList.add('holding');
                if (!stt) return;

                const cm = ModeManager?.clawdbotMode;
                if (cm) cm._heldAt = Date.now();
                // ⚡ PTT interrupt: if TTS is playing, kill it immediately
                if (window._interruptionEnabled && cm?._ttsPlaying) {
                    console.log('⚡ PTT interrupt — killing TTS');
                    cm.stopAudio();
                    cm._ttsPlaying = false;
                    if (cm._fetchAbortController) {
                        cm._fetchAbortController.abort();
                        cm._fetchAbortController = null;
                        // Tell server to abort the openclaw run (fire-and-forget)
                        console.warn('⛔ ABORT source: PTT interrupt');
                        const serverUrl = cm.config?.serverUrl || '';
                        fetch(`${serverUrl}${convPath('abort')}`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ source: 'ptt-interrupt' }),
                        }).catch(() => {});
                    }
                    // Also stop VoiceConversation TTS (separate audio path)
                    if (window._voiceConversation) {
                        window._voiceConversation.stopAudio?.();
                        if (window._voiceConversation._fetchAbortController) {
                            window._voiceConversation._fetchAbortController.abort();
                            window._voiceConversation._fetchAbortController = null;
                        }
                    }
                }

                // No call running: this press sends one message, like the transcript text box
                this._beginStandalone(stt);

                // Start recording — pttActivate handles all state
                stt.pttActivate();
            },

            _releaseMic() {
                this.button.classList.remove('holding');
                const stt = this._getSTT();
                if (!stt) return;

                // Stop recording and force transcription — pttRelease handles all state
                // onstop handler will send to Groq and call onResult asynchronously
                stt.pttRelease();

                // Standalone press: if no transcript comes back (nothing was said),
                // still give the mic back.
                if (this._standalone) {
                    clearTimeout(this._standalone.timer);
                    this._standalone.timer = setTimeout(() => this._endStandalone(stt, ''), 6000);
                }
            },

            // ── Standalone PTT (no call running) ──
            // Borrows the shared STT for one utterance and sends it through
            // ClawdbotMode.sendMessage — the same path as the transcript text box —
            // then restores the callbacks and releases the mic. Same borrow pattern
            // as Listen mode in ModeSelector.select().
            _standalone: null,

            _beginStandalone(stt) {
                if (this._standalone) return;              // re-press while the last one finishes
                const cm = ModeManager?.clawdbotMode;
                if (!cm || cm._voiceActive) return;        // a call owns the STT callbacks
                if (stt.isListening || window.ModeSelector?.currentMode === 'listen') return;  // Listen mode owns the mic
                this._standalone = { onResult: stt.onResult, onListenFinal: stt.onListenFinal, timer: null };
                stt.onListenFinal = null;                  // sendMessage shows the user's text itself
                stt.onResult = (text) => this._endStandalone(stt, text);
            },

            _endStandalone(stt, text) {
                const s = this._standalone;
                if (!s) return;
                const message = (text || '').trim();
                if (stt._pttHolding) {
                    // Pressed again before this one finished: send it and keep the
                    // borrow for the press in progress.
                    if (message) ModeManager.clawdbotMode.sendMessage(message, { spoken: true });
                    return;
                }
                this._standalone = null;
                clearTimeout(s.timer);
                if (!ModeManager.clawdbotMode._voiceActive) {      // a call that has begun meanwhile has its own callbacks
                    stt.onResult = s.onResult;
                    stt.onListenFinal = s.onListenFinal;
                    stt.stop();                            // release the mic
                    stt.resetProcessing?.();
                    if (this.pttMode) stt.pttMute();       // stop() clears the provider's PTT mute
                }
                if (message) ModeManager.clawdbotMode.sendMessage(message, { spoken: true });
            },

            // Set PTT mode to a specific target state (idempotent). Delegates to
            // _toggleMode so all the STT-mute / wake-word side-effects run exactly
            // once — never toggling twice. No-op if already in the requested state.
            _setPTT(enabled) {
                if (this.pttMode === !!enabled) return;
                this._toggleMode();
            }
        };
        window.PTTButton.init();

        // ===== PTT HOTKEY =====
        // Global keyboard/mouse-button shortcut that activates PTT.
        // Independently of PTT mode toggle — always works while a call is active.
        // Side mouse buttons (back/forward thumb buttons) are supported.
        // Kept on the server for the signed-in person (/hub/hotkey, same storage as /hub/appearance).
        window.PTTHotkey = {
            _hotkey:    null,    // { type:'key'|'mouse', code:string|number, label:string }
            _capturing: false,
            _held:      false,
            _saveFailed: false,
            _legacyKey: 'ptt_hotkey',

            init() {
                this._bindListeners();
                this._load();
            },

            _validHotkey(h) {
                if (!h || typeof h !== 'object' || Array.isArray(h)) return false;
                if (!('type' in h) || !('code' in h) || !('label' in h)) return false;
                for (const k in h) {
                    if (k !== 'type' && k !== 'code' && k !== 'label') return false;
                }
                if (h.type === 'key') {
                    if (typeof h.code !== 'string' || !h.code || h.code.length > 64) return false;
                } else if (h.type === 'mouse') {
                    if (!Number.isInteger(h.code) || h.code < 0 || h.code > 16) return false;
                } else {
                    return false;
                }
                return typeof h.label === 'string' && h.label.length > 0 && h.label.length <= 64;
            },

            _legacy() {
                try {
                    const raw = localStorage.getItem(this._legacyKey);
                    if (!raw) return null;
                    const parsed = JSON.parse(raw);
                    return this._validHotkey(parsed) ? parsed : null;
                } catch (e) { return null; }
            },

            _forgetLegacy() {
                try { localStorage.removeItem(this._legacyKey); } catch (e) {}
            },

            async _load() {
                const legacy = this._legacy();
                let data = null;
                try {
                    const res = await fetch('/hub/hotkey', { credentials: 'same-origin', headers: { Accept: 'application/json' } });
                    if (!res || !res.ok) throw new Error('hotkey load failed');
                    data = await res.json();
                    if (!data || typeof data !== 'object') throw new Error('hotkey load failed');
                } catch (e) {
                    if (legacy) this._hotkey = legacy;
                    this._saveFailed = !!legacy;      // nothing chosen, nothing to say
                    this._updateUI();
                    return;
                }
                if (this._validHotkey(data.hotkey)) {
                    this._hotkey = data.hotkey;
                    this._saveFailed = false;
                    this._forgetLegacy();
                    this._updateUI();
                    return;
                }
                if (legacy) {
                    this._hotkey = legacy;
                    const ok = await this._saveHotkey(legacy);
                    this._saveFailed = !ok;
                    if (ok) this._forgetLegacy();
                    this._updateUI();
                    return;
                }
                this._hotkey = null;
                this._saveFailed = false;
                this._updateUI();
            },

            async _saveHotkey(hotkey) {
                try {
                    const res = await fetch('/hub/hotkey', {
                        method: 'POST',
                        credentials: 'same-origin',
                        headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
                        body: JSON.stringify({ hotkey }),
                    });
                    if (!res || !res.ok) return false;
                    const data = await res.json();
                    return !!(data && data.saved === true);
                } catch (e) { return false; }
            },

            capture() {
                this._capturing = true;
                const label = document.getElementById('ptt-hotkey-label');
                const status = document.getElementById('ptt-hotkey-status');
                if (label) label.textContent = 'Press a key or mouse button…';
                if (status) status.textContent = 'Esc to cancel';
                console.log('[PTTHotkey] capture mode — waiting for input');
            },

            clear() {
                this._hotkey = null;
                this._capturing = false;
                this._forgetLegacy();
                this._saveFailed = false;
                this._updateUI();
                this._saveHotkey(null).then((ok) => {
                    this._saveFailed = !ok;
                    this._updateUI();
                });
                console.log('[PTTHotkey] cleared');
            },

            _set(hotkey) {
                this._capturing = false;
                this._hotkey = hotkey;
                this._forgetLegacy();
                this._saveFailed = false;
                this._updateUI();
                this._saveHotkey(hotkey).then((ok) => {
                    this._saveFailed = !ok;
                    this._updateUI();
                });
                console.log('[PTTHotkey] set to:', hotkey.label);
            },

            _updateUI() {
                const label  = document.getElementById('ptt-hotkey-label');
                const setBtn = document.getElementById('ptt-hotkey-set');
                const clrBtn = document.getElementById('ptt-hotkey-clear');
                const status = document.getElementById('ptt-hotkey-status');
                const key = this._hotkey;
                if (label)  label.textContent = key ? key.label : 'None';
                if (setBtn) setBtn.textContent = this._saveFailed ? 'Not saved' : (key ? 'Change' : 'Set');
                if (clrBtn) clrBtn.style.display = key ? '' : 'none';
                if (status) {
                    if (key) status.textContent = this._saveFailed ? `Hold ${key.label} = PTT, not saved` : `Hold ${key.label} = PTT`;
                    else status.textContent = this._saveFailed ? 'Not saved' : 'Hold hotkey = hold PTT button';
                }
            },

            _press() {
                // Fires PTTButton._activateMic directly (works even if PTT mode toggle is off)
                window.PTTButton?._activateMic();
            },

            _release() {
                window.PTTButton?._releaseMic();
            },

            _bindListeners() {
                // ── Keyboard ──────────────────────────────────────────────────
                document.addEventListener('keydown', (e) => {
                    if (this._capturing) {
                        if (e.key === 'Escape') {
                            this._capturing = false;
                            this._updateUI();
                            return;
                        }
                        // Ignore bare modifiers as the hotkey
                        if (['Control','Alt','Shift','Meta'].includes(e.key)) return;
                        e.preventDefault();
                        const label = e.code === 'Space' ? 'Space'
                            : e.key.length === 1 ? e.key.toUpperCase()
                            : e.key;
                        this._set({ type: 'key', code: e.code, label });
                        return;
                    }
                    // Typing in a text field is typing, not push-to-talk: a key that produces text (or
                    // Enter/Backspace) in an input/textarea/contenteditable never fires the hotkey.
                    const _t = e.target;
                    const _editable = _t && (_t.isContentEditable ||
                        ['INPUT', 'TEXTAREA', 'SELECT'].includes(_t.tagName));
                    if (_editable && (e.key.length === 1 || e.key === 'Enter' || e.key === 'Backspace')) return;
                    if (!this._held && !e.repeat &&
                        this._hotkey?.type === 'key' && e.code === this._hotkey.code) {
                        e.preventDefault();
                        this._held = true;
                        this._press();
                    }
                });

                document.addEventListener('keyup', (e) => {
                    if (this._held &&
                        this._hotkey?.type === 'key' && e.code === this._hotkey.code) {
                        this._held = false;
                        this._release();
                    }
                });

                // ── Mouse buttons ─────────────────────────────────────────────
                // button 0 = left (skip — needed for UI), 1 = middle, 2 = right,
                // 3 = back (thumb), 4 = forward (thumb)
                const MOUSE_NAMES = { 1: 'Middle Button', 2: 'Right Button', 3: 'Mouse Back', 4: 'Mouse Forward' };

                // capture:true — runs before any element handler, can't be blocked by stopPropagation
                window.addEventListener('mousedown', (e) => {
                    if (this._capturing) {
                        if (e.button === 0) return; // left click — ignore (needed to click UI)
                        e.preventDefault();
                        const label = MOUSE_NAMES[e.button] || `Mouse ${e.button}`;
                        this._set({ type: 'mouse', code: e.button, label });
                        return;
                    }
                    if (!this._held &&
                        this._hotkey?.type === 'mouse' && e.button === this._hotkey.code) {
                        e.preventDefault(); // block browser back/forward navigation on btn 3/4
                        this._held = true;
                        this._press();
                    }
                }, { capture: true });

                window.addEventListener('mouseup', (e) => {
                    if (this._held &&
                        this._hotkey?.type === 'mouse' && e.button === this._hotkey.code) {
                        this._held = false;
                        this._release();
                    }
                }, { capture: true });

                // Also block auxclick (fires after mouseup for aux buttons) to prevent
                // browser back/forward navigation triggering after the PTT release
                window.addEventListener('auxclick', (e) => {
                    if (this._hotkey?.type === 'mouse' && e.button === this._hotkey.code) {
                        e.preventDefault();
                    }
                }, { capture: true });

                // Safety: if window loses focus while held, release
                window.addEventListener('blur', () => {
                    if (this._held) {
                        this._held = false;
                        this._release();
                    }
                    if (this._capturing) {
                        this._capturing = false;
                        this._updateUI();
                    }
                });
            }
        };
        window.PTTHotkey.init();

        // ===== PROFILE RUNTIME WIRING =====
        // Applies all runtime-relevant profile fields whenever a profile is loaded or switched.
        // Called from QuickSettings.init() (on page load) and QuickSettings.switchAgent() (on switch).
        window._activeProfileData = null;
        window._interruptionEnabled = false;
        window._maxResponseChars = null;

        // Listen for admin panel profile switches (BroadcastChannel)
        try {
            const _profileBC = new BroadcastChannel('profile-switch');
            _profileBC.onmessage = function(evt) {
                if (evt.data?.type === 'profile-activated' && evt.data?.profileId) {
                    console.log('[ProfileSync] Admin switched to:', evt.data.profileId);
                    // Reload the profile in the dropdown and apply settings
                    const select = document.getElementById('voice-mode-select');
                    if (select) {
                        select.value = evt.data.profileId;
                        select.dispatchEvent(new Event('change'));
                    }
                }
            };
        } catch(e) { /* BroadcastChannel not supported — user must refresh manually */ }

        window.applyProfile = function(profile) {
            window._activeProfileData = profile;

            // CRITICAL: Sync the active profile ID so all save operations
            // (face, TTS, voice mode) write to the CORRECT profile.
            // Without this, switching profiles leaves _activeProfileId stale
            // and settings changes leak into the previous profile.
            if (profile?.id && window.providerManager) {
                window.providerManager._activeProfileId = profile.id;
            }

            // Each numbered step is wrapped in its own try/catch so one failing step
            // (e.g. a missing PTT method or a face-plugin throw) can't abort the rest
            // of profile setup — the actual damage mechanism behind FE-1.

            // 1. STT silence timeout — applied immediately if STT is live, else deferred to poll
            try {
                const stt = window._sttInstance;
                if (stt) {
                    const ms = profile?.stt?.silence_timeout_ms;
                    if (ms != null) {
                        stt.silenceDelayMs = ms;
                        console.log(`[Profile] stt.silenceDelayMs = ${ms}ms`);
                    }
                    const vt = profile?.stt?.vad_threshold;
                    if (vt != null) {
                        stt.vadThreshold = vt;
                        console.log(`[Profile] stt.vadThreshold = ${vt}`);
                    }
                    const maxRec = profile?.stt?.max_recording_s;
                    if (maxRec != null) {
                        stt.maxRecordingMs = maxRec * 1000;
                        console.log(`[Profile] stt.maxRecordingMs = ${maxRec * 1000}ms`);
                    }
                    const accMs = profile?.stt?.accumulation_delay_ms;
                    if (accMs != null) {
                        stt.accumulationDelayMs = accMs;
                        console.log(`[Profile] stt.accumulationDelayMs = ${accMs}ms`);
                    }
                    // PTT default — auto-enable if profile says so
                    if (profile?.stt?.ptt_default === true && window.PTTButton && !window.PTTButton.pttMode) {
                        window.PTTButton._setPTT(true);
                    }
                }
            } catch (e) { console.error('[Profile] step 1 (STT) failed:', e); }

            // 2. Mode picker — show/hide options based on profile.modes
            try {
                const modes = profile?.modes || {};
                ['normal', 'listen', 'a2a'].forEach(key => {
                    const btn = document.getElementById('mode-opt-' + key);
                    if (btn) btn.style.display = (modes[key] === false) ? 'none' : '';
                });
                // PTT button
                const pttBtn = document.getElementById('ptt-button');
                if (pttBtn) pttBtn.style.display = (modes.ptt === false) ? 'none' : '';
            } catch (e) { console.error('[Profile] step 2 (mode picker) failed:', e); }

            // 3. UI theme preset (maps to CSS data attribute → color overrides)
            try {
                const preset = profile?.ui?.theme_preset || '';
                document.body.dataset.themePreset = preset;
            } catch (e) { console.error('[Profile] step 3 (theme preset) failed:', e); }

            // 4. Mode badge
            try {
                const showBadge = profile?.ui?.show_mode_badge;
                const badgeText = profile?.ui?.mode_badge_text;
                let badge = document.getElementById('profile-mode-badge');
                if (!badge && showBadge) {
                    badge = document.createElement('div');
                    badge.id = 'profile-mode-badge';
                    badge.className = 'profile-mode-badge';
                    document.body.appendChild(badge);
                }
                if (badge) {
                    badge.style.display = showBadge ? '' : 'none';
                    if (badgeText) badge.textContent = badgeText;
                }
            } catch (e) { console.error('[Profile] step 4 (mode badge) failed:', e); }

            // 5. Conversation flags stored for use in API calls and TTS player
            try {
                window._interruptionEnabled = profile?.conversation?.interruption_enabled === true;
                window._maxResponseChars   = profile?.conversation?.max_response_chars || null;
            } catch (e) { console.error('[Profile] step 5 (conversation flags) failed:', e); }

            // 6. Camera auth / identify-on-wake flags (read at wake-time from _activeProfileData)
            // These are read directly from window._activeProfileData in the wake callback —
            // no extra storage needed here.

            // 7. Wake words — update detector when profile overrides them
            try {
                if (window.wakeDetector) {
                    const profileWords = profile?.stt?.wake_words;
                    if (Array.isArray(profileWords) && profileWords.length > 0) {
                        window.wakeDetector.wakeWords = profileWords;
                    } else if (profileWords === null || profileWords === undefined) {
                        // null = use platform default
                        window.wakeDetector.wakeWords = ['wake up'];
                    }
                    // [] = empty array means disable wake word (leave as-is, detector won't match anything)
                    console.log(`[Profile] wakeWords = ${JSON.stringify(window.wakeDetector.wakeWords)}`);
                }
            } catch (e) { console.error('[Profile] step 7 (wake words) failed:', e); }

            // 8. TTS provider/voice — switch ProviderManager to match profile voice settings
            try {
                if (profile?.voice && window.providerManager) {
                    const newProvider = profile.voice.tts_provider;
                    const newVoice = profile.voice.voice_id;
                    if (newProvider) {
                        window.providerManager.selectedProvider = newProvider;
                        if (newVoice) window.providerManager.currentVoice = newVoice;
                        // Update provider dropdown
                        const provSelect = document.getElementById('voice-provider-select');
                        if (provSelect) provSelect.value = newProvider;
                        // Rebuild voice dropdown (includes cloned voices)
                        window.providerManager.updateProviderStatus();
                        window.providerManager.updateVoiceUI();
                        // Update active voice conversation
                        if (window.voiceAgent?.setTTSProvider) {
                            window.voiceAgent.setTTSProvider(newProvider, newVoice || 'autumn');
                        }
                        console.log(`[Profile] TTS: ${newProvider} / ${newVoice}`);
                    }
                }
            } catch (e) { console.error('[Profile] step 8 (TTS provider/voice) failed:', e); }

            // 9. Face plugin — switch mode + config from profile (generic, not face-type-specific)
            try {
                const faceMode = profile?.ui?.face_mode;
                const faceConfig = profile?.ui?.face_config || null;
                if (faceMode && window.FaceRenderer) {
                    if (window.FaceRenderer.currentMode !== faceMode || faceConfig) {
                        // skipPersist: applyProfile is READING the profile, not user-initiated
                        window.FaceRenderer.setMode(faceMode, faceConfig, { skipPersist: true });
                    }
                }
            } catch (e) { console.error('[Profile] step 9 (face plugin) failed:', e); }

            console.log(`[Profile] applied: ${profile?.id} | silence=${profile?.stt?.silence_timeout_ms ?? 'default'}ms | accumulation=${profile?.stt?.accumulation_delay_ms ?? 'default'}ms | interruption=${window._interruptionEnabled} | wakeWords=${JSON.stringify(profile?.stt?.wake_words)} | modes=${JSON.stringify(profile?.modes)} | tts=${profile?.voice?.tts_provider}/${profile?.voice?.voice_id}`);
        };

        // Expose STT instance — lives at ModeManager.clawdbotMode.stt
        // WebSpeechSTT has mute/PTT support built in — no monkey-patching needed.
        const _sttExposePoll = setInterval(() => {
            const stt = ModeManager?.clawdbotMode?.stt;
            if (stt && !stt._exposed) {
                window._sttInstance = stt;
                clearInterval(_sttExposePoll);
                stt._exposed = true;

                const _sttName = stt instanceof DeepgramStreamingSTT ? 'Deepgram Streaming' : stt instanceof DeepgramSTT ? 'Deepgram Nova-2' : stt instanceof GroqSTT ? 'Groq Whisper' : 'Chrome Web Speech';
                console.log(`STT exposed (${_sttName})`);
                // Apply any profile settings that were deferred (profile loaded before STT existed)
                if (window._activeProfileData) {
                    const ms = window._activeProfileData?.stt?.silence_timeout_ms;
                    if (ms != null) {
                        stt.silenceDelayMs = ms;
                        console.log(`[Profile] deferred stt.silenceDelayMs = ${ms}ms`);
                    }
                    const vt = window._activeProfileData?.stt?.vad_threshold;
                    if (vt != null) {
                        stt.vadThreshold = vt;
                        console.log(`[Profile] deferred stt.vadThreshold = ${vt}`);
                    }
                    const maxRec = window._activeProfileData?.stt?.max_recording_s;
                    if (maxRec != null) {
                        stt.maxRecordingMs = maxRec * 1000;
                        console.log(`[Profile] deferred stt.maxRecordingMs = ${maxRec * 1000}ms`);
                    }
                    const accMs = window._activeProfileData?.stt?.accumulation_delay_ms;
                    if (accMs != null) {
                        stt.accumulationDelayMs = accMs;
                        console.log(`[Profile] deferred stt.accumulationDelayMs = ${accMs}ms`);
                    }
                    if (window._activeProfileData?.stt?.ptt_default === true && window.PTTButton && !window.PTTButton.pttMode) {
                        window.PTTButton._setPTT(true);
                    }
                }
                // Wire callbacks if listen panel already open when STT is acquired
                if (window.ModeSelector?.currentMode === 'listen') {
                    stt.onListenFinal = (text) => window.ListenPanel?.appendWords(text);
                    stt.onInterim     = (text) => window.ListenPanel?.setInterim(text);
                }
            }
        }, 200);

        // ------------------------------------------------------------------
        // Camera arbitration bridge — allows canvas iframes (e.g. Camera
        // Capture) to request/release the camera without conflicting with
        // the main vision module.  Without this, iOS mutes the earlier
        // stream when a second getUserMedia fires (WebKit limitation).
        // ------------------------------------------------------------------
        (function () {
            const CAMERA_OWNER_NONE    = 0;
            const CAMERA_OWNER_VISION  = 1;
            const CAMERA_OWNER_CAPTURE = 2;
            let cameraOwner = CAMERA_OWNER_NONE;

            function _releaseVision() {
                const cam = window.cameraModule;
                if (cam && cam.stream) { cam.stop(); }
            }

            window.addEventListener('message', function (e) {
                if (!e.data || e.data.type !== 'camera-arbitration' || !isFromOwnPage(e)) return;
                const action = e.data.action;
                const reply  = (ok, msg) => {
                    e.source.postMessage({ type: 'camera-arbitration-reply', ok, msg, reqId: e.data.reqId }, window.location.origin);
                };

                switch (action) {
                    case 'request': {
                        const who = e.data.owner || 'capture';
                        if (cameraOwner !== CAMERA_OWNER_NONE && cameraOwner !== (who === 'capture' ? CAMERA_OWNER_CAPTURE : CAMERA_OWNER_VISION)) {
                            reply(false, 'camera-busy');
                            return;
                        }
                        if (who === 'capture') {
                            // Release vision camera so the capture iframe can open its own stream
                            _releaseVision();
                            cameraOwner = CAMERA_OWNER_CAPTURE;
                        } else {
                            cameraOwner = CAMERA_OWNER_VISION;
                        }
                        reply(true, 'granted');
                        break;
                    }
                    case 'release': {
                        const who = e.data.owner || 'capture';
                        if ((who === 'capture' && cameraOwner === CAMERA_OWNER_CAPTURE) ||
                            (who === 'vision'  && cameraOwner === CAMERA_OWNER_VISION)) {
                            cameraOwner = CAMERA_OWNER_NONE;
                        }
                        reply(true, 'released');
                        break;
                    }
                }
            });
        })();

        // Release all mic/camera tracks on page exit — iOS keeps "active call" indicator
        // alive until every MediaStreamTrack is explicitly stopped (pagehide fires on iOS;
        // beforeunload fires on desktop/Android).
        (function () {
            function _releaseAllMedia() {
                try { window._voiceConversation?.stream?.getTracks().forEach(t => t.stop()); } catch (_) {}
                try { window._sttInstance?.stream?.getTracks().forEach(t => t.stop()); } catch (_) {}
                try { if (window.wakeDetector) window.wakeDetector.stop(); } catch (_) {}
                try { if (window.cameraModule?.stream) window.cameraModule.stop(); } catch (_) {}
            }
            window.addEventListener('pagehide', _releaseAllMedia);
            window.addEventListener('beforeunload', _releaseAllMedia);
        })();

        // Start initialization
        init().catch(console.error);
