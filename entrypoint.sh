#!/bin/bash
set -u

USER_NAME="${JELLYFIN_USERNAME:-admin}"
PASS="${JELLYFIN_PASSWORD:-changeme}"
PORT="${PORT:-10000}"
BASE="http://127.0.0.1:8096"

mkdir -p /config /cache /music

# Jellyfin itself.
/jellyfin/jellyfin &
JELLY_PID=$!
trap 'kill -TERM "$JELLY_PID" 2>/dev/null' TERM INT

# Wait for the API to be fully ready (not just returning "still starting").
echo "[entrypoint] waiting for Jellyfin API..."
READY=0
for i in $(seq 1 120); do
    PING_BODY="$(curl -fsS "$BASE/System/Ping" 2>/dev/null || true)"
    if echo "$PING_BODY" | grep -qi "Jellyfin Server"; then
        echo "[entrypoint] Jellyfin API ready after check #$i"
        READY=1
        break
    fi
    sleep 2
done
if [ "$READY" -ne 1 ]; then
    echo "[entrypoint] WARNING: Jellyfin API did not report 'Jellyfin Server' in time"
fi

# Seed the first-boot wizard so the fixed account from env works right away.
echo "[entrypoint] seeding first-boot wizard for user '${USER_NAME}'..."
for attempt in $(seq 1 10); do
    CFG_CODE="$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/Startup/Configuration" \
        -H 'Content-Type: application/json' \
        -d '{"UICulture":"en-US","MetadataCountryCode":"US","PreferredMetadataLanguage":"en"}' || echo "000")"
    echo "[entrypoint] attempt $attempt: /Startup/Configuration -> HTTP $CFG_CODE"
    if [ "$CFG_CODE" = "200" ] || [ "$CFG_CODE" = "204" ]; then
        break
    fi
    sleep 3
done

# Ensure /Startup/User is initialized (Jellyfin expects GET or POST once config is set).
curl -s -o /dev/null "$BASE/Startup/User" || true
for attempt in $(seq 1 10); do
    USR_CODE="$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/Startup/User" \
        -H 'Content-Type: application/json' \
        -d "{\"Name\":\"${USER_NAME}\",\"Password\":\"${PASS}\"}" || echo "000")"
    echo "[entrypoint] attempt $attempt: /Startup/User -> HTTP $USR_CODE"
    if [ "$USR_CODE" = "200" ] || [ "$USR_CODE" = "204" ]; then
        break
    fi
    sleep 3
done

CMP_CODE="$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/Startup/Complete" || echo "000")"
echo "[entrypoint] /Startup/Complete -> HTTP $CMP_CODE"

# Start playlist mirror daemon AFTER user seeding completes (avoids initial 401).
python3 /opt/sync/sync.py &

# The host (Render, Codespaces, HF...) routes public traffic to $PORT.
socat TCP-LISTEN:${PORT},fork,reuseaddr TCP:127.0.0.1:8096 &

wait "$JELLY_PID"
