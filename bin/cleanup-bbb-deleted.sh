#!/bin/bash

# Delete recordings from the trash and remove their custom-render artifacts.

set -u

DELETE_ROOT="/var/bigbluebutton/deleted"
PUBLISHED_ROOT="/var/bigbluebutton/published"
CUSTOM_ROOT="/var/bigbluebutton"
STATE_DIR="$CUSTOM_ROOT/bbb-custom-state"
STATUS_DIR="$CUSTOM_ROOT/bbb-custom-status"
RETRY_DIR="$CUSTOM_ROOT/bbb-custom-retry"
WORK_DIR="$CUSTOM_ROOT/bbb-custom-work"
ORIGINALS_DIR="$CUSTOM_ROOT/bbb-custom-originals"
LOCK_FILE="/home/bigbluebutton/bbb-dl.lock"
BBB_USER="bigbluebutton"
RETENTION_CONFIG="/etc/bbb-custom-render/retention.conf"
LOG_FILE="/var/log/bbb-cleanup.log"

if [ -f "$RETENTION_CONFIG" ]; then
    # shellcheck source=/dev/null
    . "$RETENTION_CONFIG"
fi
DAYS="${TRASH_RETENTION_DAYS:-30}"
case "$DAYS" in
    ''|*[!0-9]*) DAYS=30 ;;
esac

if [ ! -e "$LOCK_FILE" ]; then
    install -o "$BBB_USER" -g "$BBB_USER" -m 0664 /dev/null "$LOCK_FILE" \
        >/dev/null 2>&1 || true
fi
exec 9>>"$LOCK_FILE" || exit 1
if ! flock -n 9; then
    printf '%s\n' "=== Очистка корзины пропущена: bbb-dl занят ($(date)) ===" \
        >> "$LOG_FILE"
    exit 0
fi

echo "--- Начало очистки корзины (> $DAYS дней): $(date) ---" >> "$LOG_FILE"

if [ ! -d "$DELETE_ROOT" ]; then
    echo "ОШИБКА: Директория $DELETE_ROOT не найдена!" >> "$LOG_FILE"
    exit 1
fi

failures=0
for format_dir in "$DELETE_ROOT"/*/; do
    [ -d "$format_dir" ] || continue
    for folder in "$format_dir"*/; do
        [ -d "$folder" ] || continue
        if [ -z "$(find "$folder" -maxdepth 0 -ctime +"$DAYS" -print -quit 2>/dev/null)" ]; then
            continue
        fi
        recording_id=$(basename "$folder")
        echo "Удаляем: $folder" >> "$LOG_FILE"
        if ! rm -rf "$folder"; then
            echo "ОШИБКА: не удалось удалить $folder" >> "$LOG_FILE"
            failures=$((failures + 1))
            continue
        fi

        # Remove custom artifacts only when the recording is gone from all
        # published and trashed formats.  Trash may contain several formats
        # of the same recording.
        if [ -z "$(find "$PUBLISHED_ROOT" "$DELETE_ROOT" -mindepth 2 -maxdepth 2 \
            -type d -name "$recording_id" -print -quit 2>/dev/null)" ]; then
            rm -rf "$WORK_DIR/$recording_id"
            rm -f "$STATUS_DIR/$recording_id.json" \
                  "$RETRY_DIR/$recording_id.request" \
                  "$ORIGINALS_DIR/$recording_id.mp4" \
                  "$STATE_DIR/$recording_id."*
        fi
    done
done

if [ "$failures" -gt 0 ]; then
    echo "--- Очистка корзины завершена с ошибками ($failures) ---" >> "$LOG_FILE"
    exit 1
fi
echo "--- Очистка корзины завершена успешно ---" >> "$LOG_FILE"
exit 0
