#!/bin/sh
# Waits for the OpenClaw gateway's TCP port to accept connections before
# starting the Flask app. Docker restarts sibling containers without
# compose `depends_on` ordering (e.g. after a host reboot), so
# openvoiceui can otherwise come up before openclaw is listening — the
# boot warm-up thread in server.py now retries indefinitely, but starting
# the app only after the port answers avoids the failed-attempt noise in
# the common case. Bounded: proceeds after GATEWAY_WAIT_MAX_SECONDS (default
# 10s) regardless, since server.py's warm-up and per-request lazy connect are
# the real fallback and must never be blocked for minutes by this wait
# (especially on gateway-off tenants where openclaw intentionally sleeps).
#
# Reads CLAWDBOT_GATEWAY_URL (ws://host:port[/path]) — the same env var
# server.py and services/gateways/openclaw.py read. Skips the wait immediately
# if CLAWDBOT_GATEWAY_URL is unset, OPENCLAW_GATEWAY is off/false/0/disabled,
# or SKIP_GATEWAY_WAIT is 1/true/yes.

set -e

GATEWAY_URL="${CLAWDBOT_GATEWAY_URL:-}"
GW_FLAG=$(printf '%s' "${OPENCLAW_GATEWAY:-}" | tr '[:upper:]' '[:lower:]')
SKIP_FLAG=$(printf '%s' "${SKIP_GATEWAY_WAIT:-}" | tr '[:upper:]' '[:lower:]')

SKIP_WAIT_REASON=""
case "$GW_FLAG" in
    off|false|0|disabled)
        SKIP_WAIT_REASON="OPENCLAW_GATEWAY=${OPENCLAW_GATEWAY}"
        ;;
esac
if [ -z "$SKIP_WAIT_REASON" ]; then
    case "$SKIP_FLAG" in
        1|true|yes)
            SKIP_WAIT_REASON="SKIP_GATEWAY_WAIT=${SKIP_GATEWAY_WAIT}"
            ;;
    esac
fi

if [ -n "$SKIP_WAIT_REASON" ]; then
    echo "entrypoint: ${SKIP_WAIT_REASON} — skipping gateway wait"
elif [ -n "$GATEWAY_URL" ]; then
    # Strip scheme, then trailing path, then split host:port.
    HOSTPORT=$(echo "$GATEWAY_URL" | sed -E 's#^wss?://##' | cut -d/ -f1)
    GW_HOST=$(echo "$HOSTPORT" | cut -d: -f1)
    GW_PORT=$(echo "$HOSTPORT" | cut -d: -f2)

    if [ -n "$GW_HOST" ] && [ -n "$GW_PORT" ]; then
        WAITED=0
        MAX_WAIT="${GATEWAY_WAIT_MAX_SECONDS:-10}"
        case "$MAX_WAIT" in
            ''|*[!0-9]*) MAX_WAIT=10 ;;
        esac
        LAST_LOG=-10
        while ! python3 -c "
import os, socket, sys
if str(os.getenv('OPENCLAW_GATEWAY', 'on')).lower() in ('off', '0', 'false'):
    sys.exit(0)
vb_port = int(os.getenv('VOICE_BRIDGE_PORT', '18797'))
for port in ($GW_PORT, vb_port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2)
    try:
        s.connect(('$GW_HOST', port))
        sys.exit(0)
    except Exception:
        pass
    finally:
        s.close()
sys.exit(1)
" 2>/dev/null; do
            if [ "$WAITED" -ge "$MAX_WAIT" ]; then
                echo "entrypoint: gateway $GW_HOST:$GW_PORT not up after ${MAX_WAIT}s — starting anyway (lazy connect will retry)"
                break
            fi
            if [ $((WAITED - LAST_LOG)) -ge 10 ]; then
                echo "entrypoint: waiting for gateway $GW_HOST:$GW_PORT ... (${WAITED}s)"
                LAST_LOG=$WAITED
            fi
            sleep 2
            WAITED=$((WAITED + 2))
        done
    fi
fi

exec "$@"
