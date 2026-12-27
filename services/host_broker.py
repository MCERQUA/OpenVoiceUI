"""
host_broker.py — client for the JamBot host provisioning broker (:5200), SEC-059.

On JamBot every tenant's OpenVoiceUI runs in a container. Two things it used to do by
holding the host's docker.sock (root-equivalent on the host):

  1. recreate its own openclaw-<t> / openvoiceui-<t> after a credential save so the new
     env_file values load (services/vault.py);
  2. exec into openclaw-<t> to queue an uploaded image to the vision lane
     (routes/conversation.py).

Both are now requests to the host broker, which binds the CALLER to the tenant two ways
(source address inside the tenant's docker network, and the per-tenant token at
<clients root>/<t>/vault/.sec059-broker-token, visible in-container at /app/runtime/vault).
The broker runs exactly the commands the container used to run; the container holds no
docker capability at all.

Flags (read per call, so a recreate with a new env_file flips them):
  RESTART_VIA_BROKER=1        use the broker for restarts + the vision queue
  VAULT_RESTART_VIA_DOCKER=1  keep the legacy in-container docker subprocess path
                              (explicit opt-in for non-JamBot installs that mount a socket)
  neither                     legacy docker subprocess path, with a loud log line naming
                              both flags — today's behaviour, never a silent change at a
                              fleet roll. See restart_mode().
  OVU_MESH_DOMAIN=<domain>    the agent-mesh address domain: lanes are <name>@<domain>.
                              Unset = no agent mesh; every mesh send refuses honestly.

Nothing here fails silently: an unreachable broker, a 403, a 503 all log at ERROR and
return False / raise BrokerError to the caller, who must report that the action did not
happen (a credential save that did not restart the agent is not "saved").
"""
import ipaddress
import logging
import os
import re
from pathlib import Path
from typing import Optional

import requests

logger = logging.getLogger(__name__)

_CLIENTS_DIR = Path(os.getenv("JAMBOT_CLIENTS_DIR", "").strip()
                    or os.getenv("OVU_CLIENTS_ROOT", "").strip()
                    or "/nonexistent-ovu-clients-root")
TOKEN_NAME = ".sec059-broker-token"
DEFAULT_PORT = "5200"
VISION_LANE_NAME = "vision"


_MESH_DOMAIN_RE = re.compile(r"[a-z0-9.-]+")


def mesh_domain() -> str:
    """The agent-mesh address domain (OVU_MESH_DOMAIN), '' when this install has no mesh.

    The value reaches a shell command string (queue_mesh_task_legacy), so anything outside
    [a-z0-9.-] is refused: it is treated as 'no mesh configured' and logged."""
    d = os.getenv("OVU_MESH_DOMAIN", "").strip()
    if d and not _MESH_DOMAIN_RE.fullmatch(d):
        logger.error("[host-broker] OVU_MESH_DOMAIN refused: only [a-z0-9.-] is allowed")
        return ""
    return d


def lane_uri(name: str) -> str:
    """'<name>@<mesh domain>', or '' when no mesh is configured. Read per call."""
    d = mesh_domain()
    return f"{name}@{d}" if d else ""


def is_lane_uri(uri: str) -> bool:
    """True only for '<[a-z0-9-]{1,64}>@<the configured mesh domain>'."""
    d = mesh_domain()
    return bool(d) and bool(re.fullmatch(r"[a-z0-9-]{1,64}@" + re.escape(d), uri or ""))
SUBJECT_MAX = 120
BODY_MAX = 4000


class BrokerError(RuntimeError):
    """The broker did not do it. .status is the HTTP status (0 = unreachable)."""

    def __init__(self, message: str, status: int = 0, detail: str = "", outcome_unknown: bool = False):
        super().__init__(message)
        self.status = status
        self.detail = detail
        # True when the request REACHED the broker but no answer came back in time (read
        # timeout). The broker may have done the work; the caller must say UNKNOWN, never
        # "did not happen" (PR #541 review D1: client 120 s < broker compose 180 s).
        self.outcome_unknown = outcome_unknown


# ---------------------------------------------------------------------------
# flags
# ---------------------------------------------------------------------------
def restart_mode() -> str:
    """'docker' | 'broker' | 'legacy-docker'. Evaluated per call."""
    if os.getenv("VAULT_RESTART_VIA_DOCKER", "").strip() == "1":
        return "docker"
    if os.getenv("RESTART_VIA_BROKER", "").strip() == "1":
        return "broker"
    return "legacy-docker"


def via_broker() -> bool:
    return restart_mode() == "broker"


# ---------------------------------------------------------------------------
# where is the broker, who am I
# ---------------------------------------------------------------------------
def default_gateway() -> Optional[str]:
    """The container's default route gateway, from /proc/net/route, resolved at call
    time (the per-tenant bridge gateway is where the broker answers; never 172.17.0.1)."""
    try:
        with open("/proc/net/route") as f:
            next(f)
            for line in f:
                fields = line.split()
                if len(fields) > 2 and fields[1] == "00000000":
                    h = fields[2]
                    ip = f"{int(h[6:8], 16)}.{int(h[4:6], 16)}.{int(h[2:4], 16)}.{int(h[0:2], 16)}"
                    ipaddress.ip_address(ip)
                    return ip
    except (OSError, ValueError, StopIteration):
        pass
    return None


def broker_url() -> str:
    port = os.getenv("PROVISION_SERVICE_PORT", DEFAULT_PORT)
    host = os.getenv("PROVISION_SERVICE_HOST", "").strip() or default_gateway() or "172.17.0.1"
    return f"http://{host}:{port}"


_RUNTIME_VAULT_DIR = Path(os.getenv("SEC059_RUNTIME_VAULT_DIR", "/app/runtime/vault"))


def tenant_token_path(tenant: str) -> Path:
    """The tenant's broker token lives in its VAULT dir (host <clients root>/<t>/vault, mounted
    at /app/runtime/vault in the tenant's own OVU container). Measured 2026-10-14: the vault
    mount is present in 23/24 OVU containers and in 0/25 openclaw containers, so the tenant's
    agent cannot read it; the compose dir (the first design) was visible to only 12 OVUs."""
    override = os.getenv("SEC059_TOKEN_FILE", "").strip()
    if override:
        return Path(override)
    if _RUNTIME_VAULT_DIR.is_dir():
        return _RUNTIME_VAULT_DIR / TOKEN_NAME
    return _CLIENTS_DIR / tenant / "vault" / TOKEN_NAME


def tenant_token(tenant: str) -> Optional[str]:
    """The minted token, or None (not minted / not readable). Read per call: a rotate
    on the host takes effect without a restart."""
    try:
        tok = tenant_token_path(tenant).read_text().strip()
    except (OSError, ValueError):
        return None
    return tok or None


def auth_headers(tenant: str) -> dict:
    """Headers for ANY broker call (the broker binds every route, including the hermes
    plugin ones). An absent token sends no header: the old broker ignores it, the new
    one answers 503 'broker not provisioned for tenant' — loud, never a bypass."""
    tok = tenant_token(tenant) if tenant else None
    return {"X-Tenant-Token": tok} if tok else {}


# ---------------------------------------------------------------------------
# operations
# ---------------------------------------------------------------------------
def _post(tenant: str, path: str, body: dict, timeout: float) -> dict:
    url = f"{broker_url()}{path}"
    try:
        resp = requests.post(url, json=body, headers=auth_headers(tenant), timeout=timeout)
    except requests.ReadTimeout as exc:
        # Connected and sent; no answer in `timeout`. The broker may still be (or have
        # finished) doing it. Not success, not failure: UNKNOWN.
        logger.warning("[host-broker] NO ANSWER in %ss from %s (request was delivered): %s", timeout, url, exc)
        raise BrokerError(f"broker gave no answer within {timeout}s at {url} (request delivered; outcome unknown)",
                          status=0, outcome_unknown=True) from exc
    except requests.RequestException as exc:
        logger.error("[host-broker] UNREACHABLE %s: %s", url, exc)
        raise BrokerError(f"broker unreachable at {url}: {exc}", status=0) from exc
    try:
        data = resp.json()
    except ValueError:
        data = {"error": (resp.text or "")[:300]}
    if resp.status_code >= 300 or not data.get("ok", False):
        err = data.get("error", f"HTTP {resp.status_code}")
        logger.error("[host-broker] %s -> %s: %s", path, resp.status_code, err)
        raise BrokerError(f"broker refused {path}: {resp.status_code} {err}",
                          status=resp.status_code, detail=str(data)[:500])
    return data


def restart_container(service: str, tenant: str, dry_run: bool = False) -> dict:
    """POST /restart/<service>/<tenant>. Returns the broker's JSON on success; raises
    BrokerError otherwise. NOTE: recreating openvoiceui-<t> is recreating the process
    making this call — the response may never arrive; the caller treats a dropped
    connection on that service as 'unknown', not as success."""
    if service not in ("openclaw", "openvoiceui"):
        raise BrokerError(f"service must be openclaw|openvoiceui, got {service!r}", status=400)
    # 240 s > the broker's own compose timeout (180 s), so a slow-but-successful recreate
    # answers before we give up (review D1).
    return _post(tenant, f"/restart/{service}/{tenant}", {"dry_run": bool(dry_run)}, timeout=240)


def safe_subject(stem: str, prefix: str = "analyze-", limit: int = 40) -> str:
    """mesh-send subjects become filenames (kebab-case); the broker rejects anything
    outside [A-Za-z0-9._-]. Upload stems carry spaces and worse."""
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", stem or "")
    s = re.sub(r"-{2,}", "-", s).strip("-.")[:limit] or "image"
    return (prefix + s)[:SUBJECT_MAX]


def queue_vision_task(tenant: str, subject: str, body: str) -> dict:
    """POST /mesh-task/<tenant> for the vision lane. Success comes from the broker's
    response (mesh-send exit 0 + delivered path), never from having reached the call."""
    to = lane_uri(VISION_LANE_NAME)
    if not to:
        raise BrokerError("no agent mesh configured (OVU_MESH_DOMAIN unset)", status=503)
    if len(body) > BODY_MAX:
        body = body[:BODY_MAX]
    return _post(tenant, f"/mesh-task/{tenant}",
                 {"to": to, "subject": subject, "body": body}, timeout=20)


def queue_mesh_task(tenant: str, to: str, subject: str, body: str) -> dict:
    """POST /mesh-task/<tenant> for an explicit lane. The broker binds the CALLER to <tenant> and keeps its own
    allow-list of `to` per tenant; callers must derive `to` from the container's own tenant, never from a request."""
    if len(body) > BODY_MAX:
        body = body[:BODY_MAX]
    return _post(tenant, f"/mesh-task/{tenant}", {"to": to, "subject": subject, "body": body}, timeout=20)


def report_key_not_active(tenant: str, cred_id: str, consumers: list) -> bool:
    """Tell the host that a saved key did not reach `consumers`: the catalog id and those names, never a value.
    True only when the broker answers that the host has it. No token (not a brokered install): nothing is sent."""
    if not tenant_token(tenant):
        return False
    try:
        _post(tenant, f"/key-not-active/{tenant}", {"id": cred_id, "consumers": consumers}, timeout=10)
    except Exception as exc:        # the key is saved; telling must never fail the save
        logger.warning("[host-broker] host NOT told about an inactive key (%s): %s", cred_id, exc)
        return False
    return True


def report_key_not_removed(tenant: str, cred_id: str, consumers: list) -> bool:
    """Ask the host to take a removed key out of where `consumers` load it: the catalog id and those names, never a
    value. True only when the broker answers that the host has it; a broker without this route answers no."""
    if not tenant_token(tenant):
        return False
    try:
        _post(tenant, f"/key-not-removed/{tenant}", {"id": cred_id, "consumers": consumers}, timeout=10)
    except Exception as exc:        # the key is out of the vault; telling must never fail the removal
        logger.warning("[host-broker] host NOT told about a removed key (%s): %s", cred_id, exc)
        return False
    return True


def queue_mesh_task_legacy(tenant: str, to: str, subject: str, body: str) -> bool:
    """Legacy (docker exec) twin of queue_mesh_task; same rules as queue_vision_task_legacy."""
    return queue_vision_task_legacy(tenant, subject, body, to=to)


def queue_vision_task_legacy(tenant: str, subject: str, body: str, to: str | None = None) -> bool:
    """Pre-SEC-059 path: exec into the sibling openclaw-<tenant> container (which has
    mesh-send + the mesh mount) through a docker socket mounted into THIS container.
    Used only when restart_mode() is not 'broker'. Lives here, not in
    routes/conversation.py, so the route file carries no docker exec path at all
    (the migration script's P2 gate greps for one).

    CHECK THE RETURN CODE: a mesh-send that exited non-zero queued nothing, and the user
    must not be told an analysis is coming."""
    import subprocess
    if to is None:  # default = the vision lane; an explicit empty/unsafe `to` is refused below
        to = lane_uri(VISION_LANE_NAME)
    # the subject travels as a positional argument ("$1"), never spliced into the shell
    # text; it is also pre-sanitised to [A-Za-z0-9._-] (safe_subject)
    from_lane = lane_uri('openvoiceui')
    if not from_lane:
        logger.error("[host-broker] legacy vision queue refused: no valid OVU_MESH_DOMAIN")
        return False
    cmd = (f"AGENT_URI={from_lane} /mnt/shared-skills/agent-mesh/bin/mesh-send "
           f"--to {to} --kind task --subject \"$1\"")
    if not is_lane_uri(to) or \
            not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", subject or "") or not re.fullmatch(r"[a-z0-9-]{1,64}", tenant or ""):
        logger.error("[host-broker] legacy vision queue refused: unsafe subject/tenant")
        return False
    from services.safe_proc import minimal_env
    try:
        r = subprocess.run(["docker", "exec", "-i", f"openclaw-{tenant}", "bash", "-c", cmd, "_", subject],
                           input=body.encode(), timeout=8, capture_output=True, env=minimal_env())
    except Exception as exc:
        logger.warning("[host-broker] legacy vision queue failed to run for %s: %s", tenant, exc)
        return False
    if r.returncode != 0:
        logger.error("[host-broker] legacy vision queue FAILED rc=%s tenant=%s stderr=%s",
                     r.returncode, tenant, (r.stderr or b"").decode("utf-8", "replace")[:300])
        return False
    return True
