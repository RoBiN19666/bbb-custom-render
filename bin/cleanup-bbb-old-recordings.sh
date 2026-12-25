#!/bin/bash

# Delete old published recordings and their custom-render artifacts.

set -u

PUBLISHED_ROOT="/var/bigbluebutton/published"
RAW_ROOT="/var/bigbluebutton/recording/raw"
LEARNING_DASHBOARD="/var/bigbluebutton/learning-dashboard"
CUSTOM_ROOT="/var/bigbluebutton"
STATE_DIR="$CUSTOM_ROOT/bbb-custom-state"
STATUS_DIR="$CUSTOM_ROOT/bbb-custom-status"
RETRY_DIR="$CUSTOM_ROOT/bbb-custom-retry"
WORK_DIR="$CUSTOM_ROOT/bbb-custom-work"
ORIGINALS_DIR="$CUSTOM_ROOT/bbb-custom-originals"
BROKEN_DIR="/home/bigbluebutton/bbb-dl-broken"
LOCK_FILE="/home/bigbluebutton/bbb-dl.lock"
BBB_USER="bigbluebutton"
RETENTION_CONFIG="/etc/bbb-custom-render/retention.conf"
LOG_FILE="/var/log/bbb-old-recordings-cleanup.log"

if [ -f "$RETENTION_CONFIG" ]; then
    # shellcheck source=/dev/null
    . "$RETENTION_CONFIG"
fi
DAYS="${RECORDING_RETENTION_DAYS:-90}"
case "$DAYS" in
    ''|*[!0-9]*) DAYS=90 ;;
esac

log() {
    printf '%s\n' "$*" >> "$LOG_FILE"
}

if [ ! -e "$LOCK_FILE" ]; then
    install -o "$BBB_USER" -g "$BBB_USER" -m 0664 /dev/null "$LOCK_FILE" \
        >/dev/null 2>&1 || true
fi
exec 9>>"$LOCK_FILE" || {
    log "ERROR: cannot open $LOCK_FILE"
    exit 1
}
if ! flock -n 9; then
    log "=== Очистка пропущена: bbb-dl выполняет рендер ($(date)) ==="
    exit 0
fi

active_recording() {
    local recording_id="$1"
    local state

    [ ! -d "$WORK_DIR/$recording_id" ] || return 0
    [ ! -f "$RETRY_DIR/$recording_id.request" ] || return 0
    [ -f "$STATUS_DIR/$recording_id.json" ] || return 1
    state=$(python3 - "$STATUS_DIR/$recording_id.json" <<'PY' 2>/dev/null
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as source:
        print(json.load(source).get("state", ""))
except (OSError, ValueError):
    pass
PY
)
    case "$state" in
        source|render|encoding|queued) return 0 ;;
        *) return 1 ;;
    esac
}

echo "--- Начало очистки старых записей (> $DAYS дней): $(date) ---" >> "$LOG_FILE"

if [ ! -d "$PUBLISHED_ROOT" ]; then
    log "ОШИБКА: Директория $PUBLISHED_ROOT не найдена!"
    exit 1
fi
# Broken-download archives are diagnostics only; prune them by age.
if [ -d "$BROKEN_DIR" ]; then
    find "$BROKEN_DIR" -maxdepth 1 -type f -name '*.mp4' \
        -mtime +30 -delete >> "$LOG_FILE" 2>&1 || true
fi
if ! command -v bbb-record >/dev/null 2>&1; then
    log "ОШИБКА: команда bbb-record не найдена, записи не удаляются."
    exit 1
fi

failures=0
declare -A SEEN=()
for format_dir in "$PUBLISHED_ROOT"/*/; do
    [ -d "$format_dir" ] || continue
    for recording_dir in "$format_dir"*/; do
        [ -d "$recording_dir" ] || continue
        recording_id=$(basename "$recording_dir")
        [ -z "${SEEN[$recording_id]:-}" ] || continue
        SEEN[$recording_id]=1

        age_target="$recording_dir"
        if [ -f "$recording_dir/metadata.xml" ]; then
            age_target="$recording_dir/metadata.xml"
        fi
        if [ -z "$(find "$age_target" -mtime +"$DAYS" -print -quit 2>/dev/null)" ]; then
            continue
        fi
        if active_recording "$recording_id"; then
            log "Пропуск активной записи: $recording_id"
            continue
        fi

        log "Удаляем запись: $recording_id"
        if ! bbb-record --delete "$recording_id" >> "$LOG_FILE" 2>&1; then
            log "ОШИБКА: bbb-record --delete завершился неудачно для $recording_id"
            failures=$((failures + 1))
            continue
        fi

        rm -rf "$LEARNING_DASHBOARD/$recording_id" \
               "$RAW_ROOT/$recording_id" \
               "$WORK_DIR/$recording_id"
        rm -f "$STATUS_DIR/$recording_id.json" \
              "$RETRY_DIR/$recording_id.request" \
              "$ORIGINALS_DIR/$recording_id.mp4" \
              "$STATE_DIR/$recording_id."*
    done
done

if [ "$failures" -gt 0 ]; then
    log "--- Очистка завершена с ошибками: $failures ---"
    exit 1
fi
log "--- Очистка завершена успешно ---"
exit 0
