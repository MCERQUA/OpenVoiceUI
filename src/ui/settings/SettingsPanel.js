/**
 * SettingsPanel - Modular settings UI
 * Theme picker, face mode selector, and other settings
 */

window.SettingsPanel = {
    isOpen: false,
    currentPanel: null,
    container: null,
    _voicePreview: null,     // TTSVoicePreview instance
    _playlistEditor: null,   // PlaylistEditor instance
    _profileSwitcher: null,  // ProfileSwitcher instance

    init() {
        // Create settings modal container
        this.createContainer();

        // Listen for escape key
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && this.isOpen) {
                this.close();
            }
        });
    },

    createContainer() {
        // Check if already exists
        if (document.getElementById('settings-panel-container')) return;

        const container = document.createElement('div');
        container.id = 'settings-panel-container';
        container.innerHTML = `
            <div class="settings-overlay" onclick="SettingsPanel.close()"></div>
            <div class="settings-modal">
                <div class="settings-header">
                    <h2>Settings</h2>
                    <button class="settings-close" onclick="SettingsPanel.close()">&times;</button>
                </div>
                <div class="settings-content" id="settings-content">
                    <!-- Dynamic content loaded here -->
                </div>
            </div>
        `;
        document.body.appendChild(container);
        this.container = container;
    },

    open(panel = 'themes') {
        if (!this.container) this.createContainer();

        this.isOpen = true;
        this.currentPanel = panel;
        this.container.classList.add('open');

        // Load panel content
        this.loadPanel(panel);
    },

    close() {
        this.isOpen = false;
        if (this.container) {
            this.container.classList.remove('open');
        }
        // Clean up voice preview player on close
        if (this._voicePreview) {
            this._voicePreview.destroy();
            this._voicePreview = null;
        }
        // Clean up playlist editor on close
        if (this._playlistEditor) {
            this._playlistEditor.destroy();
            this._playlistEditor = null;
        }
        // Clean up profile switcher on close
        if (this._profileSwitcher) {
            this._profileSwitcher.destroy();
            this._profileSwitcher = null;
        }
    },

    loadPanel(panel) {
        const content = document.getElementById('settings-content');
        if (!content) return;

        switch (panel) {
            case 'themes':
                content.innerHTML = this.renderThemesPanel();
                this.attachThemeListeners();
                break;
            case 'face':
                content.innerHTML = this.renderFacePanel();
                this.attachFaceListeners();
                break;
            case 'voice':
                content.innerHTML = this.renderVoicePanel();
                this.attachReplyMode();
                this.attachTTSProviderControls();
                this.mountVoicePreview();
                this.attachSilenceSlider();
                break;
            case 'playlist':
                content.innerHTML = this.renderPlaylistPanel();
                this.mountPlaylistEditor();
                break;
            case 'profiles':
                content.innerHTML = this.renderProfilesPanel();
                this.mountProfileSwitcher();
                break;
            case 'full':
            default:
                content.innerHTML = this.renderFullPanel();
                this.attachAllListeners();
                break;
        }
    },

    renderFullPanel() {
        return `
            <div class="settings-section">
                <h3 onclick="SettingsPanel.toggleSection(this)">
                    <span class="section-arrow">&#9660;</span> Themes & Colors
                </h3>
                <div class="section-content">
                    ${this.renderThemesContent()}
                </div>
            </div>
            <div class="settings-section">
                <h3 onclick="SettingsPanel.toggleSection(this)">
                    <span class="section-arrow">&#9660;</span> Face Display
                </h3>
                <div class="section-content">
                    ${this.renderFaceContent()}
                </div>
            </div>
            ${this.renderReplyMode()}
            <div class="settings-section" id="voice-preview-section" hidden>
                <h3 onclick="SettingsPanel.toggleSection(this)">
                    <span class="section-arrow">&#9660;</span> Voice Preview
                </h3>
                <div class="section-content">
                    <div id="voice-preview-root"><div class="tts-preview-loading">Loading voices\u2026</div></div>
                </div>
            </div>
            <div class="settings-section">
                <h3 onclick="SettingsPanel.toggleSection(this)">
                    <span class="section-arrow">&#9660;</span> Speech Detection
                </h3>
                <div class="section-content">
                    ${this._renderSilenceSlider()}
                </div>
            </div>
            <div class="settings-section">
                <h3 onclick="SettingsPanel.toggleSection(this)">
                    <span class="section-arrow">&#9660;</span> Playlist Editor
                </h3>
                <div class="section-content">
                    <div id="playlist-editor-root"><div class="pe-loading">Loading playlist\u2026</div></div>
                </div>
            </div>
            <div class="settings-section">
                <h3 onclick="SettingsPanel.toggleSection(this)">
                    <span class="section-arrow">&#9660;</span> Agent Profiles
                </h3>
                <div class="section-content">
                    <div id="profile-switcher-root"><div class="ps-loading">Loading profiles\u2026</div></div>
                </div>
            </div>
        `;
    },

    renderThemesPanel() {
        return `
            <div class="settings-section open">
                <h3>Themes & Colors</h3>
                <div class="section-content">
                    ${this.renderThemesContent()}
                </div>
            </div>
        `;
    },

    renderThemesContent() {
        const theme = window.ThemeManager?.getCurrentTheme() || {};
        const presets = window.ThemeManager?.presets || {};

        return `
            <div class="theme-presets">
                <label>Presets</label>
                <div class="preset-grid">
                    ${Object.entries(presets).map(([name, colors]) => `
                        <button class="preset-btn" data-preset="${name}" style="background: linear-gradient(135deg, ${colors.primary}, ${colors.accent});">
                            ${name}
                        </button>
                    `).join('')}
                </div>
            </div>
            <div class="theme-custom">
                <label>Custom Colors</label>
                <div class="color-pickers">
                    <div class="color-picker-group">
                        <label>Primary</label>
                        <input type="color" id="theme-primary" value="${theme.primary || '#0088ff'}"> <!-- fallback matches --blue -->
                    </div>
                    <div class="color-picker-group">
                        <label>Accent</label>
                        <input type="color" id="theme-accent" value="${theme.accent || '#00ffff'}"> <!-- fallback matches --cyan -->
                    </div>
                </div>
                <button class="reset-btn" onclick="SettingsPanel.resetTheme()">Reset to Default</button>
            </div>
        `;
    },

    renderFacePanel() {
        return `
            <div class="settings-section open">
                <h3>Face Display</h3>
                <div class="section-content">
                    ${this.renderFaceContent()}
                </div>
            </div>
        `;
    },

    renderFaceContent() {
        // Kept for backwards compatibility — used when FacePicker is unavailable
        const currentMode = window.FaceRenderer?.getCurrentMode() || 'eyes';
        const modes = window.FaceRenderer?.getAvailableModes() || [];

        const benchRow = window.FaceBench ? `
            <div class="face-bench-row" style="margin-top:10px;">
                <button type="button" id="face-bench-btn"
                    style="width:100%;padding:10px 12px;min-height:44px;background:rgba(59,130,246,0.12);
                           border:1px solid rgba(59,130,246,0.45);border-radius:8px;color:#3b82f6;
                           font-size:13px;font-weight:600;cursor:pointer;">
                    Run Face Benchmark
                </button>
                <div style="margin-top:4px;font-size:11px;opacity:0.6;text-align:center;">
                    Measures each face's FPS on this device (~25s, keep tab in foreground)
                </div>
            </div>` : '';

        return `
            <div class="face-modes">
                <label>Display Mode</label>
                <div class="mode-grid">
                    ${modes.map(mode => `
                        <button class="mode-btn ${mode.id === currentMode ? 'active' : ''}" data-mode="${mode.id}">
                            <span class="mode-name">${mode.name}</span>
                            <span class="mode-desc">${mode.description}</span>
                        </button>
                    `).join('')}
                </div>
                ${benchRow}
            </div>
        `;
    },

    renderReplyMode() {
        return `
            <div class="settings-section reply-mode">
                <label>
                    Replies as text only
                    <input id="reply-text-only" type="checkbox" role="switch"
                           aria-describedby="reply-mode-help" disabled>
                </label>
                <p id="reply-mode-help">You can still speak into the microphone. Replies appear as text without sound.</p>
                <div id="reply-mode-status" role="status">Loading…</div>
            </div>
        `;
    },

    async attachReplyMode() {
        const toggle = document.getElementById('reply-text-only');
        const status = document.getElementById('reply-mode-status');
        const preview = document.getElementById('voice-preview-section');
        let confirmed = false;
        const sync = async (save) => {
            toggle.disabled = true;
            if (save) status.textContent = 'Saving…';
            try {
                const response = await fetch('/api/tts/replies', save ? {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ text_only: toggle.checked }),
                } : { cache: 'no-store' });
                if (!response.ok) throw new Error('Request failed');
                const data = await response.json();
                if (typeof data.text_only !== 'boolean') throw new Error('Invalid preference');
                confirmed = data.text_only;
                preview.hidden = confirmed;
                status.textContent = '';
                toggle.disabled = false;
            } catch {
                status.textContent = save
                    ? 'Could not save. Reopen settings to check before speaking.'
                    : 'Could not load this setting. Reopen settings to retry.';
                toggle.disabled = !save;
            }
            toggle.checked = confirmed;
        };
        // Reopening while a save is in flight must read the committed value.
        await this._replySave;
        await sync(false);
        toggle.addEventListener('change', () => (this._replySave = sync(true)));
    },

    renderVoicePanel() {
        const currentMs = window._sttInstance?.silenceDelayMs
            ?? window._activeProfileData?.stt?.silence_timeout_ms
            ?? 1400;
        const currentSec = (currentMs / 1000).toFixed(1);
        return `
            ${this.renderReplyMode()}
            <div class="settings-section open">
                <h3>TTS Provider &amp; Voice</h3>
                <div class="section-content">
                    <div class="settings-group" style="margin-bottom:10px;">
                        <label for="sp-voice-provider-select" style="display:block;margin-bottom:4px;">TTS Provider</label>
                        <select id="sp-voice-provider-select" style="width:100%;padding:6px 8px;border-radius:6px;background:rgba(255,255,255,0.08);color:inherit;border:1px solid rgba(255,255,255,0.18);">
                            <option value="">Loading providers…</option>
                        </select>
                    </div>
                    <div class="settings-group" id="sp-voice-select-group" style="margin-bottom:6px;">
                        <label for="sp-voice-select" style="display:block;margin-bottom:4px;">Voice</label>
                        <select id="sp-voice-select" style="width:100%;padding:6px 8px;border-radius:6px;background:rgba(255,255,255,0.08);color:inherit;border:1px solid rgba(255,255,255,0.18);">
                        </select>
                    </div>
                </div>
            </div>
            <div class="settings-section open" id="voice-preview-section" hidden>
                <h3>Voice Preview</h3>
                <div class="section-content">
                    <p class="tts-preview-hint">Click a voice to hear a sample.</p>
                    <div id="voice-preview-root"><div class="tts-preview-loading">Loading voices\u2026</div></div>
                </div>
            </div>
            <div class="settings-section open">
                <h3>Speech Detection</h3>
                <div class="section-content">
                    <div class="stt-silence-setting">
                        <label for="stt-silence-slider">Silence before sending</label>
                        <div class="stt-silence-row">
                            <input type="range" id="stt-silence-slider" min="500" max="8000" step="250" value="${currentMs}">
                            <span id="stt-silence-value">${currentSec}s</span>
                        </div>
                        <p class="stt-silence-hint">How long to wait after you stop speaking before sending to AI. Increase if you need time to think.</p>
                    </div>
                </div>
            </div>
        `;
    },

    renderPlaylistPanel() {
        return `
            <div class="settings-section open">
                <h3>Playlist Editor</h3>
                <div class="section-content">
                    <div id="playlist-editor-root"><div class="pe-loading">Loading playlist\u2026</div></div>
                </div>
            </div>
        `;
    },

    async mountPlaylistEditor() {
        const root = document.getElementById('playlist-editor-root');
        if (!root) return;

        if (this._playlistEditor) {
            this._playlistEditor.destroy();
            this._playlistEditor = null;
        }

        try {
            const mod = await import('/src/ui/settings/PlaylistEditor.js');
            const PlaylistEditor = mod.PlaylistEditor || mod.default;
            this._playlistEditor = new PlaylistEditor();
            await this._playlistEditor.mount(root);
        } catch (err) {
            console.error('[SettingsPanel] Failed to load PlaylistEditor:', err);
            root.innerHTML = '<div class="pe-error">Playlist editor unavailable.</div>';
        }
    },

    attachTTSProviderControls() {
        const provSel = document.getElementById('sp-voice-provider-select');
        const voiceSel = document.getElementById('sp-voice-select');
        const voiceGrp = document.getElementById('sp-voice-select-group');
        if (!provSel || !voiceSel) return;

        const pm = window.providerManager;
        const populateVoices = (providerId) => {
            const providers = pm?.providers || [];
            const p = providers.find(x => x.provider_id === providerId);
            const voices = p?.voices || [];
            const cloned = p?.cloned_voices || [];
            if (voices.length === 0 && cloned.length === 0) {
                if (voiceGrp) voiceGrp.style.display = 'none';
                return;
            }
            if (voiceGrp) voiceGrp.style.display = '';
            voiceSel.innerHTML = '';
            voices.forEach(v => {
                const o = document.createElement('option');
                o.value = v;
                o.textContent = v;
                voiceSel.appendChild(o);
            });
            if (cloned.length > 0) {
                const og = document.createElement('optgroup');
                og.label = 'Cloned Voices';
                cloned.forEach(c => {
                    const o = document.createElement('option');
                    o.value = c.voice_id;
                    o.textContent = c.name || c.voice_id;
                    og.appendChild(o);
                });
                voiceSel.appendChild(og);
            }
            if (pm?.currentVoice) voiceSel.value = pm.currentVoice;
        };

        const renderFromManager = () => {
            const providers = pm?.providers || [];
            provSel.innerHTML = '';
            providers.forEach(p => {
                const o = document.createElement('option');
                o.value = p.provider_id;
                if (p.status !== 'active') {
                    o.disabled = true;
                    o.textContent = `${p.name || p.provider_id} [Unavailable]`;
                } else {
                    const cost = p.cost_per_minute === 0 ? 'Free' : `$${p.cost_per_minute}/min`;
                    o.textContent = `${p.name || p.provider_id} (${cost})`;
                }
                provSel.appendChild(o);
            });
            if (pm?.selectedProvider) {
                provSel.value = pm.selectedProvider;
                populateVoices(pm.selectedProvider);
            }
        };

        if (pm?.providers?.length) {
            renderFromManager();
        } else if (pm?.loadProviders) {
            pm.loadProviders().then(() => { pm.initProviderUI?.(); renderFromManager(); }).catch(() => {});
        }

        provSel.addEventListener('change', () => {
            pm?.switchProvider?.(provSel.value);
            populateVoices(provSel.value);
        });
        voiceSel.addEventListener('change', () => {
            pm?.setVoice?.(voiceSel.value);
        });
    },

    async mountVoicePreview() {
        const root = document.getElementById('voice-preview-root');
        if (!root) return;

        // Destroy previous instance if any
        if (this._voicePreview) {
            this._voicePreview.destroy();
            this._voicePreview = null;
        }

        // Try to load TTSVoicePreview module dynamically
        try {
            const mod = await import('/src/ui/settings/TTSVoicePreview.js');
            const TTSVoicePreview = mod.TTSVoicePreview || mod.default;
            this._voicePreview = new TTSVoicePreview();
            await this._voicePreview.mount(root);
        } catch (err) {
            console.error('[SettingsPanel] Failed to load TTSVoicePreview:', err);
            root.innerHTML = '<div class="tts-preview-error">Voice preview unavailable.</div>';
        }
    },

    renderProfilesPanel() {
        return `
            <div class="settings-section open">
                <h3>Agent Profiles</h3>
                <div class="section-content">
                    <p class="ps-hint">Select a profile to switch the agent's personality, voice, and settings.</p>
                    <div id="profile-switcher-root"><div class="ps-loading">Loading profiles\u2026</div></div>
                </div>
            </div>
        `;
    },

    async mountProfileSwitcher() {
        const root = document.getElementById('profile-switcher-root');
        if (!root) return;

        if (this._profileSwitcher) {
            this._profileSwitcher.destroy();
            this._profileSwitcher = null;
        }

        try {
            const mod = await import('/src/ui/ProfileSwitcher.js');
            const ProfileSwitcher = mod.ProfileSwitcher || mod.default;
            this._profileSwitcher = new ProfileSwitcher();
            await this._profileSwitcher.mount(root);
        } catch (err) {
            console.error('[SettingsPanel] Failed to load ProfileSwitcher:', err);
            root.innerHTML = '<div class="ps-error">Profile switcher unavailable.</div>';
        }
    },

    attachAllListeners() {
        this.attachReplyMode();
        this.attachThemeListeners();
        this.attachFaceListeners();
        this.attachSilenceSlider();
        // Voice preview mounts async after render — trigger it now if the root exists
        const voiceRoot = document.getElementById('voice-preview-root');
        if (voiceRoot) {
            this.mountVoicePreview();
        }
        // Playlist editor mounts async
        const playlistRoot = document.getElementById('playlist-editor-root');
        if (playlistRoot) {
            this.mountPlaylistEditor();
        }
        // Profile switcher mounts async
        const profileRoot = document.getElementById('profile-switcher-root');
        if (profileRoot) {
            this.mountProfileSwitcher();
        }
    },

    _renderSilenceSlider() {
        const currentMs = window._sttInstance?.silenceDelayMs
            ?? window._activeProfileData?.stt?.silence_timeout_ms
            ?? 1400;
        const currentSec = (currentMs / 1000).toFixed(1);
        return `
            <div class="stt-silence-setting">
                <label for="stt-silence-slider">Silence before sending</label>
                <div class="stt-silence-row">
                    <input type="range" id="stt-silence-slider" min="500" max="8000" step="250" value="${currentMs}">
                    <span id="stt-silence-value">${currentSec}s</span>
                </div>
                <p class="stt-silence-hint">How long to wait after you stop speaking before sending to AI. Increase if you need time to think.</p>
            </div>
        `;
    },

    attachSilenceSlider() {
        const slider = document.getElementById('stt-silence-slider');
        if (!slider) return;

        let saveTimer = null;
        slider.addEventListener('input', () => {
            const ms = parseInt(slider.value, 10);
            const label = document.getElementById('stt-silence-value');
            if (label) label.textContent = (ms / 1000).toFixed(1) + 's';

            // Apply immediately to the live STT instance
            if (window._sttInstance) window._sttInstance.silenceDelayMs = ms;
            // Also update the legacy inline STT if present
            const legacyStt = window.ModeManager?.clawdbotMode?.stt;
            if (legacyStt && legacyStt !== window._sttInstance) legacyStt.silenceDelayMs = ms;

            // Debounce save to profile
            clearTimeout(saveTimer);
            saveTimer = setTimeout(() => {
                const profileId = window._activeProfileData?.id || 'default';
                fetch('/api/profiles/' + profileId, {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ stt: { silence_timeout_ms: ms } }),
                }).catch(() => {});
                console.log(`[Settings] silence_timeout_ms = ${ms}`);
            }, 600);
        });
    },

    attachThemeListeners() {
        // Color picker listeners
        const primaryPicker = document.getElementById('theme-primary');
        const accentPicker = document.getElementById('theme-accent');

        if (primaryPicker) {
            primaryPicker.addEventListener('input', (e) => {
                window.ThemeManager?.setPrimaryColor(e.target.value);
            });
        }

        if (accentPicker) {
            accentPicker.addEventListener('input', (e) => {
                window.ThemeManager?.setAccentColor(e.target.value);
            });
        }

        // Preset buttons
        document.querySelectorAll('.preset-btn').forEach(btn => {
            btn.addEventListener('click', () => {
                const preset = btn.dataset.preset;
                window.ThemeManager?.applyPreset(preset);

                // Update color pickers
                const theme = window.ThemeManager?.getCurrentTheme();
                if (primaryPicker && theme) primaryPicker.value = theme.primary;
                if (accentPicker && theme) accentPicker.value = theme.accent;
            });
        });
    },

    attachFaceListeners() {
        this.attachBenchButton();

        const root = document.getElementById('face-picker-root');
        if (root && window.FacePicker) {
            window.FacePicker.mount(root);
            return;
        }

        // Legacy fallback: plain mode buttons (FacePicker not loaded)
        document.querySelectorAll('.mode-btn').forEach(btn => {
            btn.addEventListener('click', () => {
                const mode = btn.dataset.mode;
                window.FaceRenderer?.setMode(mode);

                document.querySelectorAll('.mode-btn').forEach(b => b.classList.remove('active'));
                btn.classList.add('active');
            });
        });
    },

    attachBenchButton() {
        const benchBtn = document.getElementById('face-bench-btn');
        if (!benchBtn || benchBtn._benchWired) return;
        benchBtn._benchWired = true;
        benchBtn.addEventListener('click', async () => {
            if (!window.FaceBench) return;
            // Close the settings modal first — its full-screen overlay adds
            // compositing load that drags EVERY face's numbers down equally
            // (measured: floor fps halved with the modal open).
            this.close();
            try {
                await window.FaceBench.run();
            } catch (e) {
                console.warn('[SettingsPanel] Face benchmark failed:', e);
            }
        });
    },

    toggleSection(header) {
        const section = header.parentElement;
        section.classList.toggle('open');
        const arrow = header.querySelector('.section-arrow');
        if (arrow) {
            arrow.innerHTML = section.classList.contains('open') ? '&#9660;' : '&#9654;';
        }
    },

    resetTheme() {
        window.ThemeManager?.resetTheme();

        // Update pickers
        const theme = window.ThemeManager?.getCurrentTheme();
        const primaryPicker = document.getElementById('theme-primary');
        const accentPicker = document.getElementById('theme-accent');
        if (primaryPicker && theme) primaryPicker.value = theme.primary;
        if (accentPicker && theme) accentPicker.value = theme.accent;
    }
};
