#!/bin/bash

# One-shot backfill: rebuild every existing recording that has a supported
# layout (screen share, or no slides / participant gallery).
#
# The bbb-dl lock is held for the whole job so a new bbb-dl run cannot change
# source files while they are being rendered.  Successful rebuilds remove the
# original video backup after their final validation.

set -u

LOCK_FILE="/home/bigbluebutton/bbb-dl.lock"
LOG_FILE="/home/bigbluebutton/bbb-custom-backfill.log"
PUBLISHED_DIR="/var/bigbluebutton/published/presentation"
CUSTOM_RENDER="/usr/local/bin/run-bbb-custom-render.sh"
STATE_DIR="/var/bigbluebutton/bbb-custom-state"
BACKUP_DIR="/var/bigbluebutton/bbb-custom-originals"

: >"$LOG_FILE"
exec >>"$LOG_FILE" 2>&1

echo "backfill start: $(date -Is)"
exec 9>"$LOCK_FILE" || exit 1
if ! flock -n 9; then
    echo "bbb-dl is busy; waiting for the lock..."
    flock 9
fi
echo "lock acquired: $(date -Is)"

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
    echo "=== $(date -Is) $RECORDING_ID"
    if ! "$CUSTOM_RENDER" "$RECORDING_ID"; then
        failures=$((failures + 1))
        echo "FAILED: $RECORDING_ID"
    fi
done

# Remove backups left for already-completed rebuilds (including recordings
# that were rendered before this backfill script existed).
for BACKUP in "$BACKUP_DIR"/*.mp4; do
    [ -e "$BACKUP" ] || continue
    RECORDING_ID=$(basename "$BACKUP" .mp4)
    if [ -f "$STATE_DIR/$RECORDING_ID.done" ]; then
        rm -f "$BACKUP"
        echo "removed old original: $RECORDING_ID"
    fi
done

echo "backfill done: $(date -Is), failures=$failures"
exit 0
