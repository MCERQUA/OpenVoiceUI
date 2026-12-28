"""
profiles/manager.py — ProfileManager class (P5-T4)

Loads, validates, and manages agent profiles stored as JSON files.
ADR-002: Profile storage as JSON files.
ADR-003: Abstract base class + registry pattern.
"""

import copy
import dataclasses
import json
import logging
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)


def _dc_from_dict(cls, data: dict):
    """Construct a dataclass from a dict, silently ignoring unknown keys."""
    known = {f.name for f in dataclasses.fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in known})


def _keep_unknown(typed: dict, stored: dict, schema: dict) -> dict:
    """`typed` plus every key of `stored` that the schema (Profile.to_dict()) has no field for.

    Only sections with fixed fields are looked into: in a free-form dict (adapter_config, parameters, face_config)
    a key that is gone was taken out on purpose.
    """
    out = dict(typed)
    for key, value in stored.items():
        if key not in schema:
            out.setdefault(key, value)
        elif schema[key] and all(isinstance(d, dict) for d in (schema[key], value, out.get(key))):
            out[key] = _keep_unknown(out[key], value, schema[key])
    return out


@dataclass
class LLMQueueConfig:
    """OpenClaw Gateway queue + streaming behaviour. null = use gateway default."""
    mode: Optional[str] = None                   # collect | steer | steer-backlog | None
    block_streaming_chunk: Optional[int] = None  # min chars before TTS sentence fires
    block_streaming_coalesce: Optional[bool] = None


@dataclass
class LLMConfig:
    provider: str = "zai"
    model: Optional[str] = None
    parameters: Dict = field(default_factory=dict)
    queue: LLMQueueConfig = field(default_factory=LLMQueueConfig)

    @classmethod
    def from_dict(cls, data: dict) -> "LLMConfig":
        queue_data = data.pop("queue", {}) or {}
        obj = _dc_from_dict(cls, data)
        obj.queue = _dc_from_dict(LLMQueueConfig, queue_data)
        return obj

    def to_dict(self) -> dict:
        d = asdict(self)
        d["queue"] = asdict(self.queue)
        return d


@dataclass
class VoiceConfig:
    tts_provider: str = "groq"
    voice_id: str = "autumn"
    speed: float = 1.0
    parameters: Dict = field(default_factory=dict)
    parallel_sentences: Optional[bool] = None
    min_sentence_chars: Optional[int] = None
    inter_sentence_gap_ms: Optional[int] = None
    # Opt-in: the engine + voice to speak with when tts_provider fails for this
    # profile (e.g. the tailnet stream host is down). Unset = the global chain.
    fallback_provider: Optional[str] = None
    fallback_voice: Optional[str] = None
    # Opt-out kill switch for raw PCM chunk streaming on qwen3-mlx (null/true = enabled).
    pcm_stream: Optional[bool] = None


@dataclass
class STTConfig:
    provider: str = "webspeech"
    language: str = "en-US"
    silence_timeout_ms: Optional[int] = None
    accumulation_delay_ms: Optional[int] = None
    tts_echo_cooldown_ms: Optional[int] = None
    continuous: Optional[bool] = None
    wake_words: Optional[list] = None
    wake_word_required: Optional[bool] = None
    ptt_default: Optional[bool] = None
    # FFT-average VAD gate for the wake-word detector (kiosk mics vary widely)
    wake_vad_threshold: Optional[int] = None


@dataclass
class ContextConfig:
    enable_fts: bool = True
    enable_briefing: bool = True
    enable_history: bool = True
    max_history_messages: int = 12


@dataclass
class FeatureConfig:
    canvas: bool = True
    vision: bool = True
    music: bool = False
    tools: bool = False


@dataclass
class UIConfig:
    theme: str = "dark"
    theme_preset: Optional[str] = None
    face_enabled: bool = True
    face_mode: str = "halo-smoke"
    face_mood: str = "neutral"
    face_config: Dict = field(default_factory=dict)
    transcript_panel: bool = True
    thought_bubbles: bool = True
    show_mode_badge: bool = False
    mode_badge_text: Optional[str] = None
    voice_mode: str = "supertonic"
    visualizer_enabled: bool = True
    music_autoplay: bool = False


@dataclass
class ConversationConfig:
    """Conversation flow: greeting, timeouts, interruption, response cap."""
    greeting: Optional[str] = None
    auto_hangup_silence_ms: Optional[int] = None
    interruption_enabled: Optional[bool] = None
    max_response_chars: Optional[int] = None
    # Hold speech heard while a reply is in flight and send it when the reply ends
    # (default: dropped — the STT is deaf from submit until the reply's TTS ends).
    hold_speech_while_thinking: Optional[bool] = None
    # False = the agent never speaks UNPROMPTED: the session-start greeting, background
    # pushes (sub-agent completions) and untagged canvas auto-speaks are shown as text
    # with no TTS. Replies to what the user says/asks still speak. null/true = speak.
    speak_unprompted: Optional[bool] = None
    # False = revert to legacy serial call startup (await greeting before stt.start()).
    # null/true = start STT in parallel with greeting so users can talk immediately.
    parallel_call_start: Optional[bool] = None


@dataclass
class ModesConfig:
    """Which UI input/output modes are available for this agent."""
    normal: bool = True
    listen: bool = False
    ptt: bool = True
    a2a: bool = False


@dataclass
class SessionConfig:
    """Gateway session key strategy."""
    key_strategy: Optional[str] = None   # persistent | per-call | per-message | None
    key_prefix: Optional[str] = None


@dataclass
class AuthConfig:
    """Per-profile auth override."""
    required: Optional[bool] = None
    allowed_roles: Optional[list] = None


@dataclass
class Profile:
    id: str
    name: str
    description: str = ""
    version: str = "1.0"
    system_prompt: str = ""
    adapter: str = "clawdbot"
    llm: LLMConfig = field(default_factory=LLMConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)
    stt: STTConfig = field(default_factory=STTConfig)
    context: ContextConfig = field(default_factory=ContextConfig)
    features: FeatureConfig = field(default_factory=FeatureConfig)
    ui: UIConfig = field(default_factory=UIConfig)
    conversation: ConversationConfig = field(default_factory=ConversationConfig)
    modes: ModesConfig = field(default_factory=ModesConfig)
    session: SessionConfig = field(default_factory=SessionConfig)
    auth: AuthConfig = field(default_factory=AuthConfig)
    adapter_config: Dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Dict) -> "Profile":
        # LLM needs special handling for nested queue sub-object
        llm_data = dict(data.get("llm", {}))
        llm_queue = _dc_from_dict(LLMQueueConfig, llm_data.pop("queue", {}) or {})
        llm = _dc_from_dict(LLMConfig, llm_data)
        llm.queue = llm_queue

        return cls(
            id=data["id"],
            name=data["name"],
            description=data.get("description", ""),
            version=data.get("version", "1.0"),
            system_prompt=data.get("system_prompt", ""),
            adapter=data.get("adapter", "clawdbot"),
            llm=llm,
            voice=_dc_from_dict(VoiceConfig, data.get("voice", {})),
            stt=_dc_from_dict(STTConfig, data.get("stt", {})),
            context=_dc_from_dict(ContextConfig, data.get("context", {})),
            features=_dc_from_dict(FeatureConfig, data.get("features", {})),
            ui=_dc_from_dict(UIConfig, data.get("ui", {})),
            conversation=_dc_from_dict(ConversationConfig, data.get("conversation", {})),
            modes=_dc_from_dict(ModesConfig, data.get("modes", {})),
            session=_dc_from_dict(SessionConfig, data.get("session", {})),
            auth=_dc_from_dict(AuthConfig, data.get("auth", {})),
            adapter_config=data.get("adapter_config", {}),
        )

    def to_dict(self) -> Dict:
        llm_dict = asdict(self.llm)
        llm_dict["queue"] = asdict(self.llm.queue)
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "system_prompt": self.system_prompt,
            "adapter": self.adapter,
            "llm": llm_dict,
            "voice": asdict(self.voice),
            "stt": asdict(self.stt),
            "context": asdict(self.context),
            "features": asdict(self.features),
            "ui": asdict(self.ui),
            "conversation": asdict(self.conversation),
            "modes": asdict(self.modes),
            "session": asdict(self.session),
            "auth": asdict(self.auth),
            "adapter_config": self.adapter_config,
        }


# Every fixed field; a free-form dict is empty here.
_SCHEMA = Profile(id="", name="").to_dict()


class ProfileManager:
    _instance: Optional["ProfileManager"] = None

    def __init__(self, profiles_dir: str = "profiles"):
        self.profiles_dir = Path(profiles_dir)
        self._profiles: Dict[str, Profile] = {}
        self._default_id: str = "default"
        self._load_profiles()

    @classmethod
    def get_instance(cls) -> "ProfileManager":
        if cls._instance is None:
            import os
            # Use runtime profiles dir if mounted (persists across container recreates)
            runtime_profiles = Path("/app/runtime/profiles")
            if runtime_profiles.is_dir():
                profiles_path = str(runtime_profiles)
            else:
                # Fallback to bundled profiles (read-only in image)
                project_root = Path(__file__).parent.parent
                profiles_path = str(project_root / "profiles")
            cls._instance = ProfileManager(profiles_path)
        return cls._instance

    @classmethod
    def reset_instance(cls):
        """For testing: discard the cached singleton."""
        cls._instance = None

    def _load_profiles(self):
        if not self.profiles_dir.exists():
            self.profiles_dir.mkdir(parents=True)
            logger.warning("Created profiles directory: %s", self.profiles_dir)
            return

        for file_path in sorted(self.profiles_dir.glob("*.json")):
            if file_path.name == "schema.json":
                continue
            try:
                with open(file_path) as f:
                    data = json.load(f)
                profile = Profile.from_dict(data)
                self._profiles[profile.id] = profile
                logger.info("Loaded profile: %s", profile.id)
            except Exception as exc:
                logger.error("Failed to load profile %s: %s", file_path, exc)

    def get_profile(self, profile_id: str = None) -> Optional[Profile]:
        if profile_id is None:
            profile_id = self._default_id
        profile = self._profiles.get(profile_id)
        if not profile:
            logger.warning("Profile '%s' not found, falling back to default", profile_id)
            profile = self._profiles.get(self._default_id)
        return profile

    def list_profiles(self) -> List[Dict]:
        return [
            {
                "id": p.id,
                "name": p.name,
                "description": p.description,
                "version": p.version,
                "adapter_config": p.adapter_config,
            }
            for p in self._profiles.values()
        ]

    def profile_exists(self, profile_id: str) -> bool:
        return profile_id in self._profiles

    def _stored(self, profile_id: str) -> Dict:
        """The profile's file as it stands, {} when there is none or it cannot be read."""
        try:
            data = json.loads((self.profiles_dir / f"{profile_id}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def full_dict(self, profile: Profile) -> Dict:
        """The profile as it is saved: to_dict() plus the keys of its file that have no field here."""
        return _keep_unknown(profile.to_dict(), self._stored(profile.id), _SCHEMA)

    def save_profile(self, profile: Profile, data: Optional[Dict] = None) -> bool:
        """Write the profile. Keys without a field here (other code reads them from the file) stay in the file;
        `data` brings new values for such keys."""
        try:
            file_path = self.profiles_dir / f"{profile.id}.json"
            out = _keep_unknown(profile.to_dict(), data or {}, _SCHEMA)
            out = _keep_unknown(out, self._stored(profile.id), _SCHEMA)
            with open(file_path, "w") as f:
                json.dump(out, f, indent=2)
            self._profiles[profile.id] = profile
            logger.info("Saved profile: %s", profile.id)
            return True
        except Exception as exc:
            logger.error("Failed to save profile %s: %s", profile.id, exc)
            return False

    def delete_profile(self, profile_id: str) -> bool:
        if profile_id == self._default_id:
            logger.warning("Cannot delete default profile '%s'", profile_id)
            return False
        if profile_id not in self._profiles:
            return False
        try:
            file_path = self.profiles_dir / f"{profile_id}.json"
            if file_path.exists():
                file_path.unlink()
            del self._profiles[profile_id]
            logger.info("Deleted profile: %s", profile_id)
            return True
        except Exception as exc:
            logger.error("Failed to delete profile %s: %s", profile_id, exc)
            return False

    def validate_profile(self, data: Dict) -> List[str]:
        errors = []

        pid = data.get("id", "")
        if not pid:
            errors.append("id is required")
        elif not all(c.isalnum() or c in "-_" for c in pid):
            errors.append("id must be alphanumeric (hyphens and underscores allowed)")

        if not data.get("name"):
            errors.append("name is required")

        if not data.get("system_prompt"):
            errors.append("system_prompt is required")

        llm = data.get("llm", {})
        if not llm.get("provider"):
            errors.append("llm.provider is required")

        voice = data.get("voice", {})
        if not voice.get("tts_provider"):
            errors.append("voice.tts_provider is required")
        else:
            from services.voice_catalog import voice_mismatch
            mismatch = voice_mismatch(voice.get("tts_provider"), voice.get("voice_id"))
            if mismatch:
                errors.append(f"voice.voice_id: {mismatch}")
            if voice.get("fallback_provider"):
                fb_mismatch = voice_mismatch(voice.get("fallback_provider"), voice.get("fallback_voice"))
                if fb_mismatch:
                    errors.append(f"voice.fallback_voice: {fb_mismatch}")

        return errors

    def apply_partial_update(self, profile_id: str, updates: Dict) -> Optional[Profile]:
        """
        Apply a partial update (dict) to an existing profile and save it.
        Returns the updated Profile, or None if the profile does not exist.
        """
        profile = self._profiles.get(profile_id)
        if not profile:
            return None

        # Merge at the top-level sub-dict level (one level deep), into the file as it stands: a
        # field nobody changed keeps its saved value, and no default is written for one never saved.
        stored = self._stored(profile_id)
        base = copy.deepcopy(stored) if stored else profile.to_dict()
        for key, value in updates.items():
            if isinstance(value, dict) and isinstance(base.get(key), dict):
                base[key] = {**base[key], **value}
            else:
                base[key] = value

        # A voice/engine pair is only valid TOGETHER: an update that changes just one of
        # them can strand the other (tenant-g 2026-09-23..10-02: groq+"M1", then
        # supertonic+"troy" -> ten days of silent replies). Judge the MERGED result.
        from services.voice_catalog import voice_mismatch
        merged_voice = Profile.from_dict(copy.deepcopy(base)).to_dict()["voice"]
        mismatch = voice_mismatch(merged_voice.get("tts_provider"), merged_voice.get("voice_id"))
        if mismatch:
            raise ValueError(mismatch)
        if merged_voice.get("fallback_provider"):
            fb_mismatch = voice_mismatch(merged_voice.get("fallback_provider"),
                                         merged_voice.get("fallback_voice"))
            if fb_mismatch:
                raise ValueError(f"fallback: {fb_mismatch}")

        updated = Profile.from_dict(copy.deepcopy(base))
        if base != stored:      # nothing changed: the file is not rewritten
            try:
                (self.profiles_dir / f"{profile_id}.json").write_text(
                    json.dumps(base, indent=2, ensure_ascii=False), encoding="utf-8")
            except OSError as exc:
                logger.error("Failed to save profile %s: %s", profile_id, exc)
                return None
        self._profiles[profile_id] = updated
        return updated


def get_profile_manager() -> ProfileManager:
    """Convenience accessor for the ProfileManager singleton."""
    return ProfileManager.get_instance()
