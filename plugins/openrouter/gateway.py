"""
OpenRouter gateway plugin: voice turns answered by an OpenAI-compatible
/chat/completions endpoint (OpenRouter by default).

Opt-in. plugin.json lists OPENROUTER_API_KEY in requires_env, so the gateway
manager skips this plugin entirely unless that env var is set.

Environment
-----------
  OPENROUTER_API_KEY   required. Sent as a Bearer token, server-side only.
  OPENROUTER_BASE_URL  default https://openrouter.ai/api/v1 (any OpenAI-
                       compatible base URL works).
  OPENROUTER_MODEL     fallback model when the profile names none.
  OPENROUTER_TIMEOUT   seconds, default 60.

Profile
-------
A profile routes to this gateway with adapter_config.gateway_id = "openrouter".
The ACTIVE profile (when it routes here) supplies:

  llm.model        the model slug, e.g. "vendor/model-name"
  llm.parameters   merged into the request body AS-IS, so any extra field the
                   endpoint understands passes through, e.g.
                     "max_tokens": 256,
                     "reasoning": {"enabled": true},
                     "provider": {"only": ["some-provider"], "allow_fallbacks": false}
  llm.parameters.fallback_model
                   optional; plugin-only (not sent upstream on the first try).
                   Used for the ONE retry after a 429/5xx/timeout. That retry
                   always drops provider.only and sets allow_fallbacks=true
                   (and on a same-model retry adds the failed provider.only
                   slug(s) to provider.ignore so OpenRouter routes elsewhere).
  system_prompt    sent as the system message (plus a no-tools note: this
                   gateway sends no tools, so it cannot do canvas/file tasks)
  context.max_history_messages   how many prior messages are replayed

Conversation memory is kept per session_key in this process. Each assistant
message is stored with the reasoning_details the endpoint returned and sent
back unmodified on later turns, which reasoning models need for continuity.
Reasoning text is never streamed to TTS. When reasoning is enabled, a
max_tokens below REASONING_MAX_TOKENS_FLOOR is raised to it (reasoning is
billed against the cap; too small = no answer text).
"""

import json
import logging
import os
import queue
import threading
import time
from typing import Optional

import requests

from services.gateways.base import GatewayBase

logger = logging.getLogger(__name__)

GATEWAY_ID = "openrouter"
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
_DEFAULT_MAX_HISTORY = 12

# Fields of a streamed reasoning_details fragment that arrive in pieces and
# must be concatenated to rebuild the full detail object.
_CONCAT_FIELDS = ("text", "summary", "data", "signature")


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


# This gateway sends no `tools`: it cannot run canvas/page/file/music tasks.
# Declared here, in the capabilities set, and to the model so it says so at
# once instead of burning its token budget trying (wiring OpenAI-format tool
# calls needs a server-side executor and is out of scope for this plugin).
NO_TOOLS_NOTE = (
    "You are running on a text-only voice profile with NO tools. You cannot "
    "build canvas pages, create files, or run actions. If asked for one, say in "
    "one short sentence that this profile cannot do it and suggest switching "
    "profile. Never attempt it."
)

# Reasoning models spend max_tokens on reasoning first; a small cap leaves no
# room for the answer (finish_reason=length, empty content).
REASONING_MAX_TOKENS_FLOOR = 4096
_RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})


def _apply_reasoning_floor(body: dict) -> None:
    reasoning = body.get("reasoning")
    enabled = isinstance(reasoning, dict) and reasoning.get("enabled") is not False and bool(reasoning)
    mt = body.get("max_tokens")
    if enabled and isinstance(mt, int) and mt < REASONING_MAX_TOKENS_FLOOR:
        logger.info("openrouter: raising max_tokens %s -> %s (reasoning enabled)",
                    mt, REASONING_MAX_TOKENS_FLOOR)
        body["max_tokens"] = REASONING_MAX_TOKENS_FLOOR


def merge_reasoning_details(acc: list, fragments) -> list:
    """Fold streamed reasoning_details fragments into complete detail objects.

    Fragments that share an "index" belong to the same detail: string fields in
    _CONCAT_FIELDS are concatenated, any other field keeps its first value.
    Fragments without an index are appended as their own detail.
    """
    if not isinstance(fragments, list):
        return acc
    for frag in fragments:
        if not isinstance(frag, dict):
            continue
        idx = frag.get("index")
        target = None
        if idx is not None:
            for existing in acc:
                if existing.get("index") == idx:
                    target = existing
                    break
        if target is None:
            acc.append(dict(frag))
            continue
        for key, value in frag.items():
            if key in _CONCAT_FIELDS and isinstance(value, str):
                prev = target.get(key)
                target[key] = (prev if isinstance(prev, str) else "") + value
            elif key not in target or target[key] is None:
                target[key] = value
    return acc


def iter_sse_json(resp):
    """Yield parsed JSON objects from an SSE response; stop at [DONE]."""
    for raw in resp.iter_lines(decode_unicode=True):
        if not raw:
            continue
        line = raw.strip()
        if line.startswith(":"):
            continue  # keep-alive comment, e.g. ": OPENROUTER PROCESSING"
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            return
        try:
            yield json.loads(payload)
        except ValueError:
            logger.debug("openrouter: unparseable SSE line skipped")


class Gateway(GatewayBase):
    gateway_id = GATEWAY_ID
    persistent = False
    capabilities = frozenset({"streaming", "sessions", "reset"})

    def __init__(self):
        self._lock = threading.Lock()
        self._history: dict = {}
        self.last_turn: Optional[dict] = None

    # -------------------------------------------------------------- config

    def is_configured(self) -> bool:
        return bool(_env("OPENROUTER_API_KEY"))

    def get_config_schema(self) -> dict:
        return {
            "fields": [
                {"id": "OPENROUTER_BASE_URL", "type": "text",
                 "label": "Base URL", "default": DEFAULT_BASE_URL},
                {"id": "OPENROUTER_API_KEY", "type": "password",
                 "label": "API key", "credential": "openrouter_api_key"},
            ],
            "editable": False,
        }

    def _profile_settings(self) -> dict:
        """Model, extra body fields, system prompt and history depth.

        Read from the active profile when that profile routes to this gateway,
        else env defaults. Re-read every turn so a profile edit applies at once.
        """
        out = {
            "model": _env("OPENROUTER_MODEL"),
            "parameters": {},
            "system_prompt": "",
            "max_history": _DEFAULT_MAX_HISTORY,
        }
        try:
            from profiles.manager import get_profile_manager
            import routes.profiles as profiles_mod
            prof = get_profile_manager().get_profile(profiles_mod._active_profile_id)
        except Exception:
            prof = None
        if not prof or (prof.adapter_config or {}).get("gateway_id") != GATEWAY_ID:
            return out
        if prof.llm.model:
            out["model"] = prof.llm.model
        out["parameters"] = dict(prof.llm.parameters or {})
        out["system_prompt"] = prof.system_prompt or ""
        try:
            out["max_history"] = max(0, int(prof.context.max_history_messages))
        except Exception:
            pass
        return out

    # ------------------------------------------------------------- history

    def _get_history(self, session_key: str) -> list:
        with self._lock:
            return list(self._history.get(session_key, []))

    def _append_turn(self, session_key: str, user_msg: dict, assistant_msg: dict,
                     max_history: int) -> None:
        with self._lock:
            hist = self._history.setdefault(session_key, [])
            hist.extend([user_msg, assistant_msg])
            if max_history and len(hist) > max_history:
                del hist[: len(hist) - max_history]

    def reset_session(self, session_key: str = None) -> bool:
        with self._lock:
            if session_key is None:
                self._history.clear()
            else:
                self._history.pop(session_key, None)
        return True

    # ----------------------------------------------------------- streaming

    @staticmethod
    def _emit_error(event_queue, msg: str, code: str = "gateway") -> None:
        event_queue.put({"type": "error", "error": f"openrouter: {msg}", "code": code})

    @staticmethod
    def _fallback_body(body: dict, fallback_model=None) -> dict:
        fb = dict(body)
        prov = dict(fb.get("provider") or {})
        failed_only = prov.pop("only", None)
        prov["allow_fallbacks"] = True
        if not fallback_model and failed_only:
            raw_only = [failed_only] if isinstance(failed_only, str) else list(failed_only)
            existing = prov.get("ignore")
            ignore = list(existing) if isinstance(existing, (list, tuple)) else []
            for item in raw_only:
                slug = str(item).split("/", 1)[0].strip()
                if slug and slug not in ignore:
                    ignore.append(slug)
            if ignore:
                prov["ignore"] = ignore
        fb["provider"] = prov
        if fallback_model:
            fb["model"] = fallback_model
        return fb

    def _attempt(self, event_queue, url, body, headers, timeout, t0) -> dict:
        """One upstream call. Returns {"status": "ok", ...stream result},
        {"status": "retry", "reason": ...} (nothing sent to the client; only for
        retryable failures before any text), or {"status": "error"} (error
        event already queued)."""
        try:
            resp = requests.post(url, json=body, headers=headers, stream=True, timeout=timeout)
        except (requests.Timeout, requests.ConnectionError) as exc:
            return {"status": "retry", "reason": type(exc).__name__}
        except Exception as exc:
            self._emit_error(event_queue, f"request failed ({type(exc).__name__})")
            return {"status": "error"}
        out = {"status": "ok", "text_parts": [], "reasoning_details": [], "usage": None,
               "provider": None, "model_used": None, "t_first": None, "finish_reason": None}
        try:
            if resp.status_code != 200:
                if resp.status_code in _RETRYABLE_STATUS:
                    return {"status": "retry", "reason": f"HTTP {resp.status_code}"}
                detail = ""
                try:
                    detail = (resp.text or "")[:300]
                except Exception:
                    pass
                logger.error("openrouter: HTTP %s %s", resp.status_code, detail)
                self._emit_error(event_queue, f"HTTP {resp.status_code}")
                return {"status": "error"}
            event_queue.put({"type": "handshake", "ms": int((time.time() - t0) * 1000)})
            for chunk in iter_sse_json(resp):
                if chunk.get("error"):
                    err = chunk["error"]
                    msg = err.get("message") if isinstance(err, dict) else str(err)
                    ecode = err.get("code") if isinstance(err, dict) else None
                    if not out["text_parts"] and (ecode in _RETRYABLE_STATUS or "rate" in str(msg).lower()):
                        return {"status": "retry", "reason": f"stream error {ecode}"}
                    self._emit_error(event_queue, str(msg),
                                     "busy" if ecode in _RETRYABLE_STATUS else "gateway")
                    return {"status": "error"}
                out["provider"] = chunk.get("provider") or out["provider"]
                out["model_used"] = chunk.get("model") or out["model_used"]
                if chunk.get("usage"):
                    out["usage"] = chunk["usage"]
                for choice in chunk.get("choices") or []:
                    if choice.get("finish_reason"):
                        out["finish_reason"] = choice["finish_reason"]
                    delta = choice.get("delta") or {}
                    if delta.get("reasoning_details"):
                        merge_reasoning_details(out["reasoning_details"], delta["reasoning_details"])
                    piece = delta.get("content")
                    if piece:
                        if out["t_first"] is None:
                            out["t_first"] = time.time()
                        out["text_parts"].append(piece)
                        event_queue.put({"type": "delta", "text": piece})
        except Exception as exc:
            self._emit_error(event_queue, f"stream failed ({type(exc).__name__})")
            return {"status": "error"}
        finally:
            try:
                resp.close()
            except Exception:
                pass
        return out

    def stream_to_queue(self, event_queue: queue.Queue, message: str,
                        session_key: str, captured_actions=None, **kwargs) -> None:
        if captured_actions is None:
            captured_actions = []
        api_key = _env("OPENROUTER_API_KEY")
        if not api_key:
            event_queue.put({"type": "error", "error": "openrouter: OPENROUTER_API_KEY is not set"})
            return

        cfg = self._profile_settings()
        if not cfg["model"]:
            event_queue.put({"type": "error",
                             "error": "openrouter: no model (set llm.model on the profile or OPENROUTER_MODEL)"})
            return

        messages = []
        sys_prompt = ((cfg["system_prompt"] or "").rstrip() + "\n\n" + NO_TOOLS_NOTE).strip()
        messages.append({"role": "system", "content": sys_prompt})
        messages.extend(self._get_history(session_key))
        user_msg = {"role": "user", "content": message}
        messages.append(user_msg)

        body = {"stream": True, "stream_options": {"include_usage": True}}
        params = dict(cfg["parameters"])
        # Plugin-only profile key: model to use on the single upstream retry.
        fallback_model = params.pop("fallback_model", None)
        body.update(params)
        _apply_reasoning_floor(body)
        body["model"] = cfg["model"]
        body["messages"] = messages
        body["stream"] = True

        url = _env("OPENROUTER_BASE_URL", DEFAULT_BASE_URL).rstrip("/") + "/chat/completions"
        timeout = float(_env("OPENROUTER_TIMEOUT", "60") or 60)
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

        t0 = time.time()
        res = self._attempt(event_queue, url, body, headers, timeout, t0)
        if res.get("status") == "retry":
            # ONE retry, never a loop: let OpenRouter route to any provider (or
            # the profile's fallback model) instead of the pinned one.
            logger.warning("openrouter: upstream %s - retrying once with provider fallback", res["reason"])
            res = self._attempt(event_queue, url, self._fallback_body(body, fallback_model),
                                headers, timeout, t0)
            if res.get("status") == "retry":
                self._emit_error(event_queue, f"upstream busy after fallback ({res['reason']})", "busy")
                return
        if res.get("status") != "ok":
            return
        text_parts = res["text_parts"]
        reasoning_details = res["reasoning_details"]
        usage, provider = res["usage"], res["provider"]
        model_used, t_first = res["model_used"], res["t_first"]
        finish_reason = res["finish_reason"]

        full = "".join(text_parts)
        if not full.strip() and finish_reason == "length":
            # The token cap was spent on reasoning before any answer text. Say so
            # now: an empty reply would trigger the conversation anti-empty
            # re-send (a second full call) and look like a silent hang.
            logger.warning("openrouter: empty answer, finish_reason=length usage=%s max_tokens=%s",
                           usage, body.get("max_tokens"))
            self._emit_error(event_queue, "answer cut off by max_tokens before any text", "budget")
            return
        assistant_msg = {"role": "assistant", "content": full}
        if reasoning_details:
            assistant_msg["reasoning_details"] = reasoning_details
        self._append_turn(session_key, user_msg, assistant_msg, cfg["max_history"])

        wall = time.time() - t0
        out_tokens = (usage or {}).get("completion_tokens")
        self.last_turn = {
            "provider": provider, "model": model_used, "usage": usage,
            "wall_s": round(wall, 3),
            "ttft_s": round(t_first - t0, 3) if t_first else None,
            "tok_per_s": round(out_tokens / wall, 1) if out_tokens and wall > 0 else None,
        }
        logger.info("openrouter: turn done provider=%s model=%s usage=%s wall=%.2fs",
                    provider, model_used, usage, wall)
        event_queue.put({"type": "text_done", "response": full, "actions": captured_actions})
