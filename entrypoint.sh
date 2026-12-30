#!/bin/bash
set -u

USER_NAME="${JELLYFIN_USERNAME:-admin}"
PASS="${JELLYFIN_PASSWORD:-changeme}"
PORT="${PORT:-10000}"
BASE="http://127.0.0.1:8096"

mkdir -p /config /cache /music

# Playlist mirror daemon (waits INITIAL_DELAY, then loops forever).
python3 /opt/sync/sync.py &

# Jellyfin itself.
/jellyfin/jellyfin &
JELLY_PID=$!
trap 'kill -TERM "$JELLY_PID" 2>/dev/null' TERM INT

# Wait for the API to answer (first boot initialises the database).
for _ in $(seq 1 90); do
    curl -fsS "$BASE/System/Ping" >/dev/null 2>&1 && break
    sleep 2
done

# Seed the first-boot wizard so the fixed account from env works right away.
curl -s -o /dev/null -X POST "$BASE/Startup/Configuration" \
    -H 'Content-Type: application/json' \
    -d '{"UICulture":"en-US","MetadataCountryCode":"US","PreferredMetadataLanguage":"en"}' || true

curl -s -o /dev/null -X POST "$BASE/Startup/User" \
    -H 'Content-Type: application/json' \
    -d "{\"Name\":\"${USER_NAME}\",\"Password\":\"${PASS}\"}" || true

curl -s -o /dev/null -X POST "$BASE/Startup/Complete" || true

# The host (Render, Codespaces, HF...) routes public traffic to $PORT.
socat TCP-LISTEN:${PORT},fork,reuseaddr TCP:127.0.0.1:8096 &

wait "$JELLY_PID"
