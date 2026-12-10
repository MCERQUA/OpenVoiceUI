"""Client-use refusal for reseller Suno (vendored from skills/suno-music/suno_client_guard.py; host ruling 2026-12-10).

Host ruling 2026-12-10: music from the reseller has no proven commercial rights, so it must not be generated for
client work. Internal tenants (test-dev + allowlist) still allowed. Stdlib only; same logic is vendored in
OpenVoiceUI services/suno_client_guard.py (route needs an image rebuild to take effect).
Kill switch (any one): file <skill dir>/suno-client-refusal.off, file /home/mike/MIKE-AI/data/suno-client-refusal.off,
env SUNO_CLIENT_REFUSAL=off.  Log: /home/mike/MIKE-AI/logs/suno-client-refusal.jsonl (falls back to the skill dir).
[probation] NEWBORN 2026-12-10.
"""
import json, os, time
from pathlib import Path

MESSAGE = ("Client music must be licensed (written terms) or CC0; reseller Suno generation is not cleared "
           "for client use (host ruling 2026-12-10).")
INTERNAL = {"test-dev"}
_HERE = Path(__file__).resolve().parent
_KILL = [_HERE / "suno-client-refusal.off", Path("/home/mike/MIKE-AI/data/suno-client-refusal.off")]
_LOGS = [Path("/home/mike/MIKE-AI/logs/suno-client-refusal.jsonl"), _HERE / "suno-client-refusal.jsonl"]
_ALLOWLIST_FILES = [_HERE / "suno-internal-tenants.txt", Path("/home/mike/MIKE-AI/data/suno-internal-tenants.txt")]


class ClientMusicRefused(RuntimeError):
    pass


def _tenant(tenant=None):
    return (tenant if tenant is not None else os.environ.get("JAMBOT_TENANT", "")).strip().lower()


def _internal_set():
    s = set(INTERNAL)
    for f in _ALLOWLIST_FILES:
        try:
            s |= {l.strip().lower() for l in f.read_text().splitlines() if l.strip() and not l.startswith("#")}
        except Exception:
            pass
    return s


def killed():
    if os.environ.get("SUNO_CLIENT_REFUSAL", "").lower() in ("off", "0", "false"):
        return True
    return any(p.exists() for p in _KILL)


def is_client(tenant=None):
    t = _tenant(tenant)
    # no tenant env = host / direct operator run, treated internal
    return bool(t) and t not in _internal_set()


def check(action="generate", tenant=None, log_path=None):
    """Return None if allowed, else the refusal message (and log it)."""
    if killed() or not is_client(tenant):
        return None
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "tenant": _tenant(tenant),
           "action": str(action), "refused": True}
    for p in ([Path(log_path)] if log_path else _LOGS):
        try:
            with open(p, "a") as fh:
                fh.write(json.dumps(rec) + "\n")
            break
        except Exception:
            continue
    return MESSAGE


def enforce(action="generate", tenant=None, log_path=None):
    m = check(action, tenant, log_path)
    if m:
        raise ClientMusicRefused(m)


if __name__ == "__main__":
    import sys
    m = check(sys.argv[1] if len(sys.argv) > 1 else "cli", sys.argv[2] if len(sys.argv) > 2 else None)
    print(m or "ALLOWED")
    sys.exit(3 if m else 0)
