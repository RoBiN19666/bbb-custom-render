#!/bin/bash

# One-shot backfill: rebuild every existing recording that has a supported
# layout.  The bbb-dl lock is acquired per recording, so new recordings and
# retries are not starved for the whole backfill run.

set -u

LOCK_FILE="/home/bigbluebutton/bbb-dl.lock"
PUBLISHED_DIR="/var/bigbluebutton/published/presentation"
CUSTOM_RENDER="/usr/local/bin/run-bbb-custom-render.sh"
STATE_DIR="/var/bigbluebutton/bbb-custom-state"
BACKUP_DIR="/var/bigbluebutton/bbb-custom-originals"

exec 9>>"$LOCK_FILE" || exit 1

echo "backfill start: $(date -Is)"
failures=0

for RECORDING_DIR in "$PUBLISHED_DIR"/*/; do
    RECORDING_DIR="${RECORDING_DIR%/}"
    RECORDING_ID=$(basename "$RECORDING_DIR")
    if [ ! -f "$RECORDING_DIR/metadata.xml" ]; then
        continue
    fi
    if [ -f "$STATE_DIR/$RECORDING_ID.done" ]; then
        echo "already done: $RECORDING_ID"
        continue
    fi
    if [ -f "$STATE_DIR/$RECORDING_ID.skipped-idle" ]; then
        echo "idle skipped: $RECORDING_ID"
        continue
    fi

    if ! flock -w 60 9; then
        echo "busy, skipping for now: $RECORDING_ID"
        continue
    fi
    echo "=== $(date -Is) $RECORDING_ID"
    if ! "$CUSTOM_RENDER" "$RECORDING_ID" </dev/null; then
        failures=$((failures + 1))
        echo "FAILED: $RECORDING_ID"
    fi
    flock -u 9
done

# Remove backups left for already-completed rebuilds (including recordings
# that were rendered before this backfill script existed).
for BACKUP in "$BACKUP_DIR"/*.mp4; do
    [ -e "$BACKUP" ] || continue
    RECORDING_ID=$(basename "$BACKUP" .mp4)
    if [ -f "$STATE_DIR/$RECORDING_ID.done" ]; then
        if flock -w 60 9; then
            rm -f "$BACKUP"
            echo "removed old original: $RECORDING_ID"
            flock -u 9
        fi
    fi
done

echo "backfill done: $(date -Is), failures=$failures"
exit 0
