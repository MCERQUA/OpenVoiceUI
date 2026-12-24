/**
 * AppShell — injects the application DOM structure into document.body
 *
 * Extracted from index.html (P3-T9: thin shell). Call inject() before
 * any module that queries DOM elements by ID.
 *
 * Usage:
 *   import { inject } from './ui/AppShell.js';
 *   inject(); // must be first, before DOM queries
 */
import { TTS_PROVIDERS, TRANSCRIPT_UPLOAD_ACCEPT, CANVAS_SANDBOX_PERMISSIONS } from '../core/constants.js';
import { lineIcon } from './icons.js';

export function inject() {
    document.body.insertAdjacentHTML('afterbegin', buildShellHTML());
    // Activity chip style — light grey on dark grey, no backdrop-filter
    const chipStyle = document.createElement('style');
    chipStyle.textContent = `.agent-activity-chip{background:var(--bg-elevated)!important;border:1px solid rgba(180,190,210,0.3)!important;color:var(--text-primary)!important;backdrop-filter:none!important;box-shadow:0 2px 12px rgba(0,0,0,0.6),inset 0 1px 0 rgba(255,255,255,0.07)!important;overflow:hidden!important;}`;
    document.head.appendChild(chipStyle);
}

/** Build TTS provider <option> elements from constants */
function buildProviderOptions() {
    return TTS_PROVIDERS.map(
        p => `<option value="${p.id}">${p.label}</option>`
    ).join('\n                    ');
}

function buildShellHTML() {
return `
    <!-- Canvas Menu Button - Top Left Corner (Desktop) -->
    <button id="canvas-menu-button" title="All pages" aria-label="All pages"><svg viewBox="0 0 48 48" width="22" height="22" aria-hidden="true" style="vertical-align:middle;filter:drop-shadow(0 0 2px rgba(0,200,255,0.4))"><circle cx="24" cy="24" r="20" style="fill:var(--green)"/><circle cx="24" cy="24" r="20" fill="url(#globe-g)" opacity="0.7"/><ellipse cx="24" cy="24" rx="10" ry="20" fill="none" stroke="rgba(255,255,255,0.45)" stroke-width="1.5"/><line x1="4" y1="24" x2="44" y2="24" stroke="rgba(255,255,255,0.45)" stroke-width="1.5"/><ellipse cx="24" cy="15" rx="17" ry="5" fill="none" stroke="rgba(255,255,255,0.25)" stroke-width="1"/><ellipse cx="24" cy="33" rx="17" ry="5" fill="none" stroke="rgba(255,255,255,0.25)" stroke-width="1"/><circle cx="24" cy="24" r="20" fill="none" style="stroke:var(--cyan)" stroke-width="1" opacity="0.5"/><defs><radialGradient id="globe-g" cx="35%" cy="35%"><stop offset="0%" stop-color="#3b82f6"/><stop offset="100%" stop-color="#059669"/></radialGradient></defs></svg></button>

    <!-- Canvas Menu Modal -->
    <div id="canvas-menu-modal" class="canvas-menu-modal" role="dialog" aria-modal="true" aria-label="Canvas pages" style="display: none;">
        <div class="cmm-backdrop"></div>
        <div class="cmm-content">
            <div class="cmm-header">
                <input type="text" id="canvas-search" placeholder="Search canvas pages..." aria-label="Search your pages">
                <button class="cmm-close" title="Close" aria-label="Close canvas menu">×</button>
            </div>
            <div class="cmm-quick-actions">
                <button class="cmm-qa active" data-filter="all" title="Show all pages">All</button>
                <button class="cmm-qa" data-filter="recent" title="Recently viewed">🕐 Recent</button>
                <button class="cmm-qa" data-filter="starred" title="Starred pages">⭐ Starred</button>
                <a id="cmm-business-hub-link" class="cmm-hub-link" href="/hub/" target="_blank" rel="noopener" title="Open Business Hub in a new tab">Business Hub ↗</a>
            </div>
            <div class="cmm-categories" id="canvas-categories">
                <div class="cmm-loading">Loading canvas pages...</div>
            </div>
            <div class="cmm-footer">
                <span id="cmm-page-count">0 pages</span>
                <button id="cmm-edit-mode" title="Edit or archive pages">✏️ Edit</button>
            </div>
        </div>
    </div>

    <!-- Delete Confirmation Modal -->
    <div id="cmm-confirm-modal" class="cmm-confirm-modal" role="alertdialog" aria-modal="true" aria-label="Confirm archive" style="display: none;">
        <div class="cmm-confirm-box">
            <div class="cmm-confirm-icon">🗑️</div>
            <div class="cmm-confirm-title">Archive Canvas Page?</div>
            <div class="cmm-confirm-message">This will remove the page from the menu and archive it. The file will be renamed to .bak for safety.</div>
            <div class="cmm-confirm-page-name" id="cmm-confirm-page-name">Page Name</div>
            <div class="cmm-confirm-buttons">
                <button class="cmm-confirm-btn cancel" id="cmm-confirm-cancel" title="Cancel">Cancel</button>
                <button class="cmm-confirm-btn delete" id="cmm-confirm-delete" title="Archive this page">Archive</button>
            </div>
        </div>
    </div>

    <!-- Canvas System - Full Screen Visual Display -->
    <div id="canvas-container" style="display: none; position: fixed; top: 0; left: 0; width: 100vw; height: 100vh; z-index: 150; background: var(--bg-deep); touch-action: manipulation;">
        <iframe
            id="canvas-iframe"
            src="about:blank"
            data-canvas-src=""
            sandbox="${CANVAS_SANDBOX_PERMISSIONS}"
            style="width: 100vw; height: 100vh; border: none; display: block; touch-action: manipulation;"
            allow="autoplay; fullscreen; microphone; camera; pointer-lock; geolocation">
        </iframe>
    </div>

    <!-- Action Console (bottom-left popup) -->
    <button class="console-button" id="console-button" onclick="ActionConsole.toggle()" title="Action Console" aria-label="Action console">
        <span aria-hidden="true">&gt;_</span>
        <div class="unread-dot" id="console-unread"></div>
    </button>
    <div id="action-console">
        <div class="ac-header">
            <span>Actions</span>
            <div style="display:flex;gap:6px;align-items:center;">
                <button class="ac-clear" onclick="ActionConsole.showSessionInfo()" title="Session Info" style="font-size:13px;">ℹ️ Session</button>
                <button class="ac-clear" style="color:var(--red);" onclick="ActionConsole.resetSession()" title="Reset Session">🔄 Reset</button>
                <button class="ac-clear" onclick="ActionConsole.clear()" title="Clear console">Clear</button>
                <button class="ac-close" onclick="ActionConsole.hide()" title="Close console" aria-label="Close console">&times;</button>
            </div>
        </div>
        <div class="ac-entries" id="action-entries"></div>
    </div>

    <!-- Talk and Type: what a new owner needs first. One row at the lower edge, under the transcript. -->
    <div class="talk-bar" id="talk-bar">
        <button type="button" class="talk-btn call-button" id="call-button" onclick="ModeManager.toggleVoice()" title="Start a voice call"><span id="call-word">Talk</span></button>
        <button type="button" class="talk-btn transcript-button" id="transcript-button" onclick="TranscriptPanel.type()" title="Type a message">
            <span>Type</span>
            <span class="unread-dot" id="transcript-unread"></span>
        </button>
    </div>

    <!-- Read out by a screen reader when an answer has come (TranscriptPanel._announce) -->
    <div class="for-readers" id="tp-live" role="status" aria-live="polite"></div>

    <!-- Transcript Panel (bottom-right popup) -->
    <div id="transcript-panel">
        <!-- Grip: drag (mouse or touch) to change the height. Fat on purpose so a thumb finds it. -->
        <div class="tp-grip" id="tp-grip" title="Drag to resize"><span class="tp-grip-bar"></span></div>
        <div class="tp-header" id="tp-header">
            <span>Transcript</span>
            <div class="tp-header-controls">
                <button class="tp-mode-toggle" id="tp-mode-toggle" onclick="TranscriptPanel.toggleMode()" title="Switch between voice and text mode">
                    <span class="tp-mode-icon" id="tp-mode-icon" aria-hidden="true"></span>
                    <span class="tp-mode-label" id="tp-mode-label">Voice</span>
                </button>
                <button class="tp-dock" id="tp-dock" onclick="TranscriptPanel.dock()" title="Dock back to the corner" aria-label="Back to the corner">&#8690;</button>
                <button class="tp-close" onclick="TranscriptPanel.hide()" title="Close transcript" aria-label="Close transcript">&times;</button>
            </div>
        </div>
        <div class="tp-messages" id="transcript-messages"></div>
        <div class="tp-active-connectors" id="tp-active-connectors" style="display:none" aria-label="Active connectors"></div>
        <!-- A FORM, so Enter, a phone keyboard's Send/Go key and the send icon all take ONE path (submit),
             and an IME composition Enter does not send half a word. Every other button in here MUST be
             type="button" or it submits the form. -->
        <form class="tp-input-bar" id="tp-input-form" autocomplete="off"
              onsubmit="event.preventDefault();TranscriptPanel.sendText()">
            <button type="button" class="tp-plus-btn" id="tp-plus-btn"
                    aria-label="Open tools and connectors menu"
                    aria-expanded="false" aria-haspopup="dialog"
                    title="Attach files or manage connectors">
                <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                    <line x1="12" y1="5" x2="12" y2="19"></line>
                    <line x1="5" y1="12" x2="19" y2="12"></line>
                </svg>
            </button>
            <label class="tp-upload-btn" title="Attach file">
                <span aria-hidden="true">${lineIcon('paperclip')}</span>
                <input type="file" id="tp-file-input" class="for-readers" aria-label="Attach a file or photo" multiple
                       accept="${TRANSCRIPT_UPLOAD_ACCEPT}"
                       onchange="TranscriptPanel.handleUpload(this)">
            </label>
            <div class="tp-file-preview" id="tp-file-preview" style="display:none">
                <img class="tp-file-thumb" id="tp-file-thumb" alt="" style="display:none">
                <span class="tp-file-label"><span id="tp-file-name"></span><span class="tp-file-status" id="tp-file-status" aria-live="polite"></span></span>
                <button type="button" class="tp-file-clear" onclick="TranscriptPanel.clearFile()" title="Remove attachment" aria-label="Remove attachment">✕</button>
            </div>
            <input type="text" class="tp-text-input" id="tp-text-input"
                   placeholder="Type a message..." aria-label="Your message" enterkeyhint="send">
            <button type="submit" class="tp-send-btn" title="Send" aria-label="Send">${lineIcon('send-horizontal')}</button>
        </form>
    </div>

    <!-- User Auth Section -->
    <div id="auth-section">
        <div id="user-button"></div>
        <div id="sign-in-button" style="display: none;">
            <button id="login-btn" title="Sign in to your account">Login</button>
        </div>
    </div>

    <!-- Login Modal -->
    <div id="clerk-modal" style="display: none; position: fixed; top: 0; left: 0; width: 100%; height: 100%; background: rgba(0,0,0,0.8); z-index: 2000; justify-content: center; align-items: center;">
        <div id="sign-in-container" style="background: var(--panel-bg); padding: 20px; border-radius: 10px; border: 1px solid var(--blue);"></div>
    </div>

    <!-- Settings Drawer (top-center dropdown) -->
    <div class="settings-drawer" id="settings-drawer">
        <button type="button" class="settings-tab" onclick="document.getElementById('settings-drawer').classList.toggle('open')"><span class="status-dot" id="status-dot"></span> SETTINGS</button>
        <div class="settings-panel">
            <div class="settings-group">
                <label for="voice-mode-select">Agent</label>
                <select id="voice-mode-select" onchange="window.QuickSettings?.switchAgent(this.value)">
                    <option value="" disabled>Loading agents…</option>
                </select>
                <div class="provider-status" id="agent-status"></div>
            </div>
            <div class="settings-divider"></div>
            <div class="settings-group">
                <label for="voice-provider-select">Voice service</label>
                <select id="voice-provider-select" onchange="window.providerManager?.switchProvider(this.value)">
                    ${buildProviderOptions()}
                </select>
                <div class="provider-status" id="provider-status"></div>
            </div>
            <div class="settings-group" id="voice-select-group">
                <label for="voice-select">Voice</label>
                <select id="voice-select" onchange="window.providerManager?.setVoice(this.value)">
                </select>
            </div>
            <div class="settings-divider"></div>
            <div class="settings-group settings-key">
                <label>Talk with a key</label>
                <div class="ptt-hotkey-row">
                    <span class="ptt-hotkey-label" id="ptt-hotkey-label">None</span>
                    <button class="ptt-hotkey-btn" id="ptt-hotkey-set" onclick="window.PTTHotkey?.capture()" title="Choose a key to hold while you speak">Set</button>
                    <button class="ptt-hotkey-btn ptt-hotkey-clear" id="ptt-hotkey-clear" onclick="window.PTTHotkey?.clear()" title="Remove this key" aria-label="Remove this key">✕</button>
                </div>
                <div class="provider-status" id="ptt-hotkey-status">Choose a key to hold while you speak</div>
            </div>
            <div class="settings-divider"></div>
            <div class="settings-group">
                <a id="settings-business-hub-link" class="settings-hub-link" href="/hub/" target="_blank" rel="noopener" title="Open Business Hub in a new tab">Business Hub ↗</a>
            </div>
            <div class="settings-divider"></div>
            <div class="settings-version" id="settings-version"></div>
        </div>
    </div>

    <!-- Agent activity chip — top-center, below settings -->
    <div class="agent-activity-chip" id="agent-activity-chip" style="display:none">
        <span class="chip-icon" id="chip-icon">${lineIcon('refresh-cw')}</span>
        <span class="chip-text" id="chip-text">Agent working...</span>
    </div>

    <!-- Clawdbot Chat UI (hidden - voice-only mode) -->
    <div class="clawdbot-container" id="clawdbot-container" style="display: none !important;">
        <div class="clawdbot-status">
            <span class="clawdbot-status-dot" id="clawdbot-status-dot"></span>
            <span id="clawdbot-status-text">Disconnected</span>
        </div>
        <div class="chat-history" id="chat-history">
            <div class="message message-system">Welcome to Clawdbot mode! Select Clawdbot from the mode selector to connect.</div>
        </div>
        <div class="input-container">
            <input type="text" id="clawdbot-text-input" placeholder="Type your message to Clawdbot..." disabled>
            <button id="clawdbot-send-btn" disabled title="Send message">Send</button>
        </div>
    </div>

    <!-- Status text (hidden, kept for JS compatibility) -->
    <span id="status-text" style="display:none;">OFFLINE</span>

    <!-- PARTY EFFECTS - Behind face, visible when music plays with FX enabled -->
    <div class="party-effects-container" id="party-effects-container">
        <div class="center-glow" id="center-glow"></div>
        <div class="ripple-container" id="ripple-container"></div>
        <div class="explosion-container" id="explosion-container"></div>
        <div class="fireworks-container" id="fireworks-container"></div>
        <div class="party-particle-container" id="party-particle-container"></div>
        <div class="disco-container" id="disco-container"></div>
        <div class="oscilloscope-container" id="oscilloscope-container">
            <canvas id="oscilloscope-canvas"></canvas>
        </div>
        <div class="beat-flash" id="beat-flash"></div>
    </div>

    <!-- Main Face -->
    <div class="face-container">
        <div class="face-box" id="face-box">
            <div class="eyes-container">
                <!-- Left Eye -->
                <div class="eye left-eye" id="left-eye">
                    <div class="eye-white">
                        <div class="pupil-container" id="left-pupil-container">
                            <div class="pupil"></div>
                        </div>
                    </div>
                    <div class="eyelid-top"></div>
                    <div class="eyelid-bottom"></div>
                    <div class="eye-cap-top"></div>
                </div>

                <!-- Right Eye -->
                <div class="eye right-eye" id="right-eye">
                    <div class="eye-white">
                        <div class="pupil-container" id="right-pupil-container">
                            <div class="pupil"></div>
                        </div>
                    </div>
                    <div class="eyelid-top"></div>
                    <div class="eyelid-bottom"></div>
                    <div class="eye-cap-top"></div>
                </div>

                <!-- Thought Bubbles -->
                <div class="thought-bubbles" id="thought-bubbles">
                    <div class="thought-bubble tb-1"></div>
                    <div class="thought-bubble tb-2"></div>
                    <div class="thought-bubble tb-3"></div>
                </div>
            </div>

            <!-- Waveform Mouth -->
            <div class="mouth-container">
                <canvas id="waveform-canvas"></canvas>
            </div>

            <!-- Side visualizers - inside face box so they extend from sides -->
            <div class="side-visualizer left" id="left-viz">
                <!-- Bars added by JS -->
            </div>
            <div class="side-visualizer right" id="right-viz">
                <!-- Bars added by JS -->
            </div>

            <!-- Top/Bottom visualizers - inside face box -->
            <div class="visualizer-container top" id="top-viz">
                <!-- Bars added by JS -->
            </div>
            <div class="visualizer-container bottom" id="bottom-viz">
                <!-- Bars added by JS -->
            </div>
        </div>
    </div>

    <!-- Face notification -->
    <div class="face-notification" id="face-notification"></div>

    <!-- Error message -->
    <div class="error-message" id="error-message"></div>

    <!-- Control buttons — Edge Tabs -->
    <div class="controls-left">
        <button class="edge-tab left stop-button" id="stop-button" onclick="ModeManager.stopAll()" title="Stop speaking" aria-label="Stop speaking" style="display: none;">
            <span id="stop-icon" aria-hidden="true">${lineIcon('square')}</span><span class="tab-word">Stop</span>
        </button>
        <button class="edge-tab left wake-button" id="wake-button" onclick="window.toggleWakeWord?.()" title="Wake word: say it to start a call" aria-label="Wake word">
            <span id="wake-icon" aria-hidden="true">${lineIcon('ear')}</span><span class="tab-word">Wake</span>
        </button>
        <button class="edge-tab left mode-button" id="mode-button" onclick="window.ModeSelector?.toggle(event)" title="Conversation mode" aria-label="Mode: how you talk with it">
            <span id="mode-button-icon" aria-hidden="true">${lineIcon('sliders-horizontal')}</span><span class="tab-word">Mode</span>
        </button>
        <button class="edge-tab left ptt-button" id="ptt-button" title="Push to talk: tap to switch it on, then hold and speak" aria-label="Hold to talk">
            <span id="ptt-icon" aria-hidden="true">${lineIcon('mic')}</span><span class="tab-word">Hold</span>
        </button>
    </div>

    <div class="controls-right">
        <button class="edge-tab right music-button" id="music-button" onclick="window.musicPlayer?.togglePanel()" title="Music player" aria-label="Music">
            <span id="music-icon" aria-hidden="true">${lineIcon('music')}</span><span class="tab-word">Music</span>
        </button>
        <button class="edge-tab right canvas-button" id="canvas-button" onclick="CanvasControl.toggle()" title="Show or hide your pages" aria-label="Pages">
            <span id="canvas-icon" aria-hidden="true">${lineIcon('app-window')}</span><span class="tab-word">Pages</span>
        </button>
        <button class="edge-tab right face-button" id="face-button" onclick="window.FacePanel?.toggle()" title="Faces it knows" aria-label="Faces it knows">
            <span id="face-icon" aria-hidden="true">${lineIcon('users')}</span><span class="tab-word">Faces</span>
        </button>
        <button class="edge-tab right camera-button" id="camera-button" onclick="window.cameraModule?.toggle()" title="Camera" aria-label="Camera">
            <span class="camera-icon" aria-hidden="true">${lineIcon('camera')}</span><span class="tab-word">Camera</span>
            <video id="camera-video" autoplay playsinline muted></video>
        </button>
    </div>

    <!-- Face Recognition Panel — slide-out from right edge -->
    <div class="face-panel" id="face-panel">
        <div class="fp-header">
            <span>👥 Recognized Faces</span>
            <button class="fp-close" onclick="window.FacePanel?.hide()" title="Close" aria-label="Close">&times;</button>
        </div>
        <ul class="fp-face-list" id="fp-face-list">
            <!-- Populated by JS -->
        </ul>
        <div class="fp-actions">
            <button class="fp-btn" id="fp-identify-btn" onclick="window.FacePanel?.identify()" title="Identify who you are">📷 Identify Me</button>
            <div class="fp-status" id="fp-status"></div>
        </div>
        <div class="fp-register" id="fp-register">
            <input type="text" id="fp-name-input" placeholder="Enter your name..." aria-label="Your name" maxlength="30">
            <div class="fp-register-btns">
                <button class="fp-btn" onclick="window.FacePanel?.capture()" title="Take a photo with camera">📷 Capture</button>
                <button class="fp-btn fp-upload" onclick="document.getElementById('fp-file-input').click()" title="Upload a photo">📁 Upload</button>
            </div>
            <input type="file" id="fp-file-input" accept="image/*" multiple style="display:none"
                   onchange="window.FacePanel?.handleUpload(this)">
            <div class="fp-photos" id="fp-photos"></div>
        </div>
    </div>

    <!-- Mode Picker Popup — floats beside the mode button -->
    <div class="mode-picker" id="mode-picker">
        <div class="mode-picker-label">CONVERSATION MODE</div>
        <button class="mode-option" id="mode-opt-normal" onclick="window.ModeSelector?.select('normal')" title="Voice auto-detects speech">
            <span class="mode-opt-icon">${lineIcon('mic')}</span>
            <span class="mode-opt-info">
                <span class="mode-opt-name">Normal</span>
                <span class="mode-opt-desc">Auto-detect speech, 3s silence</span>
            </span>
            <span class="mode-opt-check" id="mode-check-normal">✓</span>
        </button>
        <button class="mode-option" id="mode-opt-listen" onclick="window.ModeSelector?.select('listen')" title="Transcribe speech, send manually">
            <span class="mode-opt-icon">${lineIcon('ear')}</span>
            <span class="mode-opt-info">
                <span class="mode-opt-name">Listen</span>
                <span class="mode-opt-desc">Accumulate, send manually</span>
            </span>
            <span class="mode-opt-check" id="mode-check-listen"></span>
        </button>
        <button class="mode-option" id="mode-opt-a2a" onclick="window.ModeSelector?.select('a2a')" title="AI agents talk to each other">
            <span class="mode-opt-icon">${lineIcon('handshake')}</span>
            <span class="mode-opt-info">
                <span class="mode-opt-name">Agent to Agent</span>
                <span class="mode-opt-desc">AI room — human can interject</span>
            </span>
            <span class="mode-opt-check" id="mode-check-a2a"></span>
        </button>
    </div>

    <!-- Listen Mode Panel — slide-out from right edge (shown in Listen mode) -->
    <div class="listen-panel" id="listen-panel">
        <div class="listen-header">
            <span>👂 Live Transcription</span>
            <button class="listen-close" onclick="window.ModeSelector?.select('normal')" title="Close and return to normal mode" aria-label="Close">&times;</button>
        </div>
        <input class="listen-title-input" id="listen-title" type="text"
               placeholder="Session title (optional)" aria-label="Session title" maxlength="80" />
        <div class="listen-meta">
            <span id="listen-word-count">0 words</span>
            <button class="listen-clear-btn" onclick="window.ListenPanel?.clear()" title="Clear transcript">Clear</button>
        </div>
        <div class="listen-transcript" id="listen-transcript">
            <span id="listen-empty" style="color:var(--text-dim);font-style:italic">Start speaking - transcript will appear here</span>
        </div>
        <div class="listen-interim" id="listen-interim"></div>
        <div class="listen-actions">
            <button class="listen-action-btn listen-save-btn" id="listen-save-btn" onclick="window.ListenPanel?.save()" disabled title="Save to server">
                💾 Save
            </button>
            <button class="listen-action-btn listen-send-btn" id="listen-send-btn" onclick="window.ListenPanel?.sendOnly()" disabled title="Send to agent">
                📤 Send
            </button>
            <button class="listen-action-btn listen-talk-btn" id="listen-talk-btn" onclick="window.ListenPanel?.saveAndTalk()" disabled title="Save and start voice call">
                📞 Save+Talk
            </button>
        </div>
        <div class="listen-save-status" id="listen-save-status"></div>
    </div>

    <!-- Agent-to-Agent Panel — slide-out from left edge (shown in A2A mode) -->
    <div class="a2a-panel" id="a2a-panel">
        <div class="a2a-header">
            <span>🤝 Agent-to-Agent</span>
            <button class="a2a-close" onclick="window.AgentToAgentPanel?.hide()" title="Close" aria-label="Close">&times;</button>
        </div>
        <div class="a2a-config">
            <label class="a2a-label" for="a2a-role">This client is:</label>
            <select id="a2a-role" onchange="window.AgentToAgentPanel?.setRole(this.value)">
                <option value="default">Assistant</option>
                <option value="pgai">PGAI</option>
                <option value="observer">Observer (Human)</option>
            </select>
        </div>
        <div class="a2a-status-row">
            <div class="a2a-turn-indicator" id="a2a-turn-indicator">
                <span class="a2a-dot" id="a2a-dot"></span>
                <span id="a2a-turn-label">Idle</span>
            </div>
            <div class="a2a-room-id" id="a2a-room-id"></div>
        </div>
        <div class="a2a-controls">
            <button class="a2a-btn a2a-start" id="a2a-start-btn" onclick="window.AgentToAgentRoom?.start()" title="Start agent-to-agent room">▶ Start Room</button>
            <button class="a2a-btn a2a-stop" id="a2a-stop-btn" onclick="window.AgentToAgentRoom?.stop()" title="Stop room" style="display:none">⏹ Stop</button>
        </div>
        <div class="a2a-transcript" id="a2a-transcript">
            <div class="a2a-transcript-empty">Conversation will appear here</div>
        </div>
    </div>

    <!-- Music Panel — slide-up card -->
    <div class="music-panel" id="music-panel">
        <!-- FULL VIEW (Concept T — Waveform Bar) -->
        <div class="mp-full" id="mp-full">
            <div class="mp-waveform-bg" id="mp-waveform">
                <div class="bar" style="height:12px;--d:0.6s"></div><div class="bar" style="height:22px;--d:0.9s"></div>
                <div class="bar" style="height:18px;--d:0.7s"></div><div class="bar" style="height:28px;--d:1.1s"></div>
                <div class="bar" style="height:14px;--d:0.5s"></div><div class="bar" style="height:24px;--d:0.8s"></div>
                <div class="bar" style="height:10px;--d:1.0s"></div><div class="bar" style="height:30px;--d:0.65s"></div>
                <div class="bar" style="height:20px;--d:0.85s"></div><div class="bar" style="height:16px;--d:0.75s"></div>
                <div class="bar" style="height:26px;--d:0.55s"></div><div class="bar" style="height:12px;--d:0.95s"></div>
                <div class="bar" style="height:22px;--d:0.7s"></div><div class="bar" style="height:18px;--d:1.05s"></div>
                <div class="bar" style="height:28px;--d:0.6s"></div><div class="bar" style="height:14px;--d:0.9s"></div>
                <div class="bar" style="height:24px;--d:0.8s"></div><div class="bar" style="height:10px;--d:0.55s"></div>
                <div class="bar" style="height:20px;--d:1.1s"></div><div class="bar" style="height:16px;--d:0.75s"></div>
            </div>
            <div class="mp-grip" id="mp-grip" title="Drag to move (double-tap to re-dock)" aria-label="Move player"><span></span></div>
            <button class="mp-collapse" onclick="window.musicPlayer?.collapsePanel()" title="Minimize" aria-label="Minimize player">${lineIcon('chevron-down')}</button>
            <div class="mp-info-row">
                <div class="mp-track-info">
                    <span class="track-label" id="track-label">MUSIC</span>
                    <span class="track-name says" id="track-name">Nothing is playing</span>
                </div>
                <select id="playlist-select" onchange="window.switchPlaylist?.(this.value)" title="Switch Playlist" aria-label="Playlist">
                    <option value="generated" selected>Generated Tracks</option>
                    <option value="music">Playlist 1</option>
                </select>
            </div>
            <div class="mp-timeline-row">
                <span class="mp-time" id="mp-time-cur">0:00</span>
                <div class="mp-timeline-wrap">
                    <input type="range" class="mp-timeline" id="mp-timeline" min="0" max="100" value="0" aria-label="Place in the song">
                    <div class="mp-timeline-fill" id="mp-timeline-fill" style="width:0%"></div>
                </div>
                <span class="mp-time" id="mp-time-dur">0:00</span>
            </div>
            <div class="mp-controls-row">
                <button onclick="window.musicPlayer?.prev()" title="Previous track" aria-label="Previous track">${lineIcon('skip-back')}</button>
                <button class="mp-play" onclick="window.musicPlayer?.togglePlay()" id="play-pause-btn" title="Play" aria-label="Play">${lineIcon('play')}</button>
                <button onclick="window.musicPlayer?.next()" title="Next track" aria-label="Next track">${lineIcon('skip-forward')}</button>
                <input type="range" class="mp-vol" id="volume-slider" min="0" max="100" value="85" aria-label="Volume"
                       onchange="window.musicPlayer?.setVolume(this.value)">
                <div class="mp-toggle"><input type="checkbox" id="autoplay-checkbox"
                     onchange="window.toggleAutoplay?.(this.checked)"><label for="autoplay-checkbox">Auto</label></div>
                <div class="mp-toggle"><input type="checkbox" id="visualizer-checkbox"
                     onchange="window.toggleVisualizer?.(this.checked)" checked><label for="visualizer-checkbox">FX</label></div>
                <button type="button" class="mp-songs-btn" onclick="window.musicPlayer?.openSongs()" title="Manage songs and playlists" aria-label="Manage songs and playlists" aria-haspopup="dialog">
                    <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M4 6h16M4 12h16M4 18h10"/></svg>
                </button>
            </div>
        </div>
        <!-- MINI VIEW -->
        <div class="mp-mini" id="mp-mini" style="display:none">
            <div class="mp-grip mp-grip-mini" id="mp-grip-mini" title="Drag to move" aria-label="Move player"><span></span></div>
            <button onclick="window.musicPlayer?.prev()" title="Previous track" aria-label="Previous track">${lineIcon('skip-back')}</button>
            <button class="mp-play" onclick="window.musicPlayer?.togglePlay()" id="play-pause-btn-mini" title="Play" aria-label="Play">${lineIcon('play')}</button>
            <button onclick="window.musicPlayer?.next()" title="Next track" aria-label="Next track">${lineIcon('skip-forward')}</button>
            <input type="range" class="mp-vol mp-mini-vol" min="0" max="100" value="85" aria-label="Volume"
                   onchange="window.musicPlayer?.setVolume(this.value)">
            <button class="mp-expand" onclick="window.musicPlayer?.expandPanel()" title="Expand" aria-label="Large player">${lineIcon('chevron-up')}</button>
        </div>
    </div>

    <!-- TTS Provider Selector (moved to settings drawer) -->
    <div class="voice-provider-selector" id="voice-provider-selector" style="display: none;"></div>

    <!-- Voice-only UI - no text input, voice-to-voice only -->

    <!-- Hidden elements -->
    <audio id="music-player" style="display: none;" crossorigin="anonymous"></audio>
    <audio id="music-player-2" style="display: none;" crossorigin="anonymous"></audio>
    <canvas id="capture-canvas" style="display: none;"></canvas>

    <!-- Issue Report Button — top, halfway between center and right edge -->
    <button id="issue-report-btn" class="issue-report-btn" title="Report a problem" aria-label="Report a problem" onclick="window.IssueReporter?.open()">
        <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/>
            <line x1="12" y1="9" x2="12" y2="13"/>
            <line x1="12" y1="17" x2="12.01" y2="17"/>
        </svg>
    </button>

    <!-- Issue Report Modal -->
    <div id="issue-report-modal" class="issue-report-modal" style="display:none;" onclick="if(event.target===this)window.IssueReporter?.close()">
        <div class="irm-box">
            <div class="irm-header">
                <span class="irm-title">
                    <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:middle;margin-right:6px;color:var(--yellow)">
                        <path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/>
                        <line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>
                    </svg>
                    Report a problem
                </span>
                <button class="irm-close" onclick="window.IssueReporter?.close()" title="Close" aria-label="Close">&times;</button>
            </div>
            <div class="irm-body">
                <div class="irm-field">
                    <label class="irm-label" for="irm-type">What is it about?</label>
                    <select id="irm-type" class="irm-select">
                        <option value="stt">It does not hear me</option>
                        <option value="tts">I cannot hear the voice</option>
                        <option value="connection">It does not connect or answer</option>
                        <option value="canvas">A page looks wrong</option>
                        <option value="slow">It is slow</option>
                        <option value="bug">Something else</option>
                        <option value="feedback">An idea or a wish</option>
                    </select>
                </div>
                <div class="irm-field">
                    <label class="irm-label" for="irm-description">What happened?</label>
                    <textarea id="irm-description" class="irm-textarea" placeholder="What were you doing? What went wrong?" rows="4" maxlength="2000"></textarea>
                </div>
                <div class="irm-context-row" id="irm-context-row">
                    <span class="irm-context-label">Sent along:</span>
                    <span class="irm-context-value" id="irm-context-preview"></span>
                </div>
            </div>
            <div class="irm-footer">
                <span class="irm-status" id="irm-status"></span>
                <div class="irm-btns">
                    <button class="irm-btn irm-cancel" onclick="window.IssueReporter?.close()">Cancel</button>
                    <button class="irm-btn irm-submit" id="irm-submit-btn" onclick="window.IssueReporter?.submit()">Send</button>
                </div>
            </div>
        </div>
    </div>
`;
}
