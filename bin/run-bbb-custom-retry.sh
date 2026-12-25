#!/bin/bash

# Process failed-render retry requests. The normal bbb-dl lock is held while
# rendering so retries cannot race the production queue.

set -u

STATUS_DIR="/var/bigbluebutton/bbb-custom-status"
RETRY_DIR="/var/bigbluebutton/bbb-custom-retry"
PUBLISHED_DIR="/var/bigbluebutton/published/presentation"
STATE_DIR="/var/bigbluebutton/bbb-custom-state"
CUSTOM_RENDER="/usr/local/bin/run-bbb-custom-render.sh"
RUN_BBB_DL="/usr/local/bin/run-bbb-dl.sh"
LOCK_FILE="/home/bigbluebutton/bbb-dl.lock"
FFPROBE_TIMEOUT=30

mkdir -p "$RETRY_DIR" "$STATUS_DIR"

exec 9>"$LOCK_FILE" || exit 1
if ! flock -n 9; then
    exit 0
fi

is_valid_video() {
    local file="$1"
    local duration

    [ -s "$file" ] || return 1
    duration=$(timeout --kill-after=5s "$FFPROBE_TIMEOUT" ffprobe -v error -show_entries format=duration -of default=nw=1:nk=1 "$file" 2>/dev/null) || return 1
    case "$duration" in
        ''|*N/A*|*nan*) return 1 ;;
    esac
    awk -v d="$duration" 'BEGIN { exit !(d > 0.5) }' || return 1
    timeout --kill-after=5s "$FFPROBE_TIMEOUT" ffprobe -v error -select_streams v:0 -show_entries stream=codec_type -of csv=p=0 "$file" 2>/dev/null | grep -qx 'video' || return 1
    return 0
}

status_state() {
    python3 - "$1" <<'PY' 2>/dev/null
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as source:
        print(json.load(source).get("state", ""))
except (OSError, ValueError):
    pass
PY
}

for request in "$RETRY_DIR"/*.request; do
    [ -e "$request" ] || continue
    recording_id=$(basename "$request" .request)
    case "$recording_id" in
        *[!a-zA-Z0-9_-]*|"") rm -f "$request"; continue ;;
    esac

    status_file="$STATUS_DIR/$recording_id.json"
    if [ ! -f "$status_file" ]; then
        rm -f "$request"
        continue
    fi
    state=$(status_state "$status_file")
    case "$state" in
        # The API publishes ``queued`` before the request file.  Only
        # process requests that have passed that transition.
        queued) ;;
        *)
            rm -f "$request"
            continue
            ;;
    esac

    video="$PUBLISHED_DIR/$recording_id/video.mp4"
    echo "retry start: $recording_id ($(date -Is), state=$state)"
    if is_valid_video "$video"; then
        "$CUSTOM_RENDER" "$recording_id" --force </dev/null
        result=$?
    else
        # run-bbb-dl needs the same lock; release it for the source rebuild.
        flock -u 9
        "$RUN_BBB_DL" "$recording_id" </dev/null
        result=$?
        if ! flock -n 9; then
            echo "retry lock busy after bbb-dl: $recording_id"
            exit 0
        fi
        state=$(status_state "$status_file")
        if [ "$state" = "queued" ] && is_valid_video "$video"; then
            "$CUSTOM_RENDER" "$recording_id" --force </dev/null
            result=$?
        fi
    fi
    rm -f "$request"
    echo "retry done: $recording_id (rc=$result)"
done

exit 0
