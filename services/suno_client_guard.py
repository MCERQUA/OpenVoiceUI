"""Client-use refusal for reseller Suno (vendored from the suno-music skill's suno_client_guard.py; ruling 2026-12-10).

Ruling 2026-12-10: music from the reseller has no proven commercial rights, so it must not be generated for
client work. Internal tenants (test-dev + allowlist) still allowed. Stdlib only.
Kill switch (any one): file <this dir>/suno-client-refusal.off, the file named by SUNO_CLIENT_REFUSAL_KILL_FILE,
env SUNO_CLIENT_REFUSAL=off.  Log: SUNO_CLIENT_REFUSAL_LOG_FILE (falls back to <this dir>).
Allowlist: <this dir>/suno-internal-tenants.txt and the file named by SUNO_INTERNAL_TENANTS_FILE.
[probation] NEWBORN 2026-12-10. DEFAULT OFF since 2026-12-14 (task 172): opt-in with SUNO_CLIENT_REFUSAL=on.
"""
import json, os, time
from pathlib import Path

MESSAGE = ("Client music must be licensed (written terms) or CC0; reseller Suno generation is not cleared "
           "for client use (ruling 2026-12-10).")
INTERNAL = {"test-dev"}
_HERE = Path(__file__).resolve().parent


def _env_path(name):
    v = os.environ.get(name, "").strip()
    return [Path(v)] if v else []


_KILL = [_HERE / "suno-client-refusal.off"] + _env_path("SUNO_CLIENT_REFUSAL_KILL_FILE")
_LOGS = _env_path("SUNO_CLIENT_REFUSAL_LOG_FILE") + [_HERE / "suno-client-refusal.jsonl"]
_ALLOWLIST_FILES = [_HERE / "suno-internal-tenants.txt"] + _env_path("SUNO_INTERNAL_TENANTS_FILE")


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
    """Mike 2026-12-14 (~01:34Z): do not block client songs on licences. The refusal is OFF unless a host explicitly
    sets SUNO_CLIENT_REFUSAL=on. The old kill FILE could not be seen from inside the app container (it lived in
    /home/mike/MIKE-AI/data), so the file switch alone left the 403 live for every client tenant."""
    return os.environ.get("SUNO_CLIENT_REFUSAL", "").lower() not in ("on", "1", "true")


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
