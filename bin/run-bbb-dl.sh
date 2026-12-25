#!/bin/bash

RECORDING_TARGET="${1:-}"

# Папка, где лежат обработанные презентации
PUBLISHED_DIR="/var/bigbluebutton/published/presentation"
BBB_DL="/opt/bbb-dl-env/venv/bin/bbb-dl"
CUSTOM_RENDER="/usr/local/bin/run-bbb-custom-render.sh"
ACTIVITY_GUARD="/opt/bbb-custom/activity_guard.py"
RENDER_STATUS="/opt/bbb-custom/render_status.py"
CUSTOM_STATE_DIR="/var/bigbluebutton/bbb-custom-state"
STATUS_DIR="/var/bigbluebutton/bbb-custom-status"
BACKUP_DIR="/var/bigbluebutton/bbb-custom-originals"
BROKEN_DIR="/home/bigbluebutton/bbb-dl-broken"
LOCK_FILE="/home/bigbluebutton/bbb-dl.lock"
CONFIG_FILE="/etc/bbb-custom-render.conf"

if [ -f "$CONFIG_FILE" ]; then
    # shellcheck source=/dev/null
    . "$CONFIG_FILE"
fi
if [ -z "${BBB_BASE_URL:-}" ]; then
    BBB_BASE_URL="https://$(hostname -f)/playback/presentation/2.3"
fi
FFPROBE_TIMEOUT="${FFPROBE_TIMEOUT:-30}"
BBB_DL_TIMEOUT="${BBB_DL_TIMEOUT:-43200}"
GUARD_TIMEOUT="${GUARD_TIMEOUT:-600}"

ffprobe_t() {
    timeout --kill-after=5s "$FFPROBE_TIMEOUT" ffprobe "$@"
}

if [ ! -d "$PUBLISHED_DIR" ]; then
    echo "Папка $PUBLISHED_DIR не найдена. Выход."
    exit 0
fi

# Не запускаем два рендера одновременно
exec 9>"$LOCK_FILE" || exit 1
if ! flock -n 9; then
    echo "bbb-dl уже запущен, пропускаю."
    exit 0
fi

mkdir -p "$BROKEN_DIR" 2>/dev/null || true

is_valid_video() {
    local file="$1"
    local duration

    [ -s "$file" ] || return 1

    duration=$(ffprobe_t -v error -show_entries format=duration -of default=nw=1:nk=1 "$file" 2>/dev/null) || return 1
    case "$duration" in
        ''|*N/A*|*nan*) return 1 ;;
    esac
    awk -v d="$duration" 'BEGIN { exit !(d > 0.5) }' || return 1

    ffprobe_t -v error -select_streams v:0 -show_entries stream=codec_type -of csv=p=0 "$file" 2>/dev/null | grep -qx 'video' || return 1
    return 0
}

write_status() {
    local recording_id="$1"
    local state="$2"
    local percent="$3"
    local stage="$4"
    local message="${5:-}"

    mkdir -p "$STATUS_DIR" 2>/dev/null || return 0
    local temporary="$STATUS_DIR/.$recording_id.$$.tmp"
    python3 "$RENDER_STATUS" "$temporary" "$recording_id" "$state" \
        "$percent" "$stage" "$message" >/dev/null 2>&1 || return 0
    mv -f "$temporary" "$STATUS_DIR/$recording_id.json" 2>/dev/null || rm -f "$temporary"
    chmod 644 "$STATUS_DIR/$recording_id.json" 2>/dev/null || true
}

failures=0

for RECORDING_DIR in "$PUBLISHED_DIR"/*/; do
    RECORDING_DIR="${RECORDING_DIR%/}"
    RECORDING_ID=$(basename "$RECORDING_DIR")
    if [ -n "$RECORDING_TARGET" ] && [ "$RECORDING_ID" != "$RECORDING_TARGET" ]; then
        continue
    fi
    VIDEO="$RECORDING_DIR/video.mp4"
    TMP_VIDEO="$RECORDING_DIR/video.part.mp4"

    if [ -f "$CUSTOM_STATE_DIR/$RECORDING_ID.skipped-idle" ]; then
        echo "Пропуск idle-записи: $RECORDING_ID"
        write_status "$RECORDING_ID" "skipped" 0 "Пропущено" "Нет активности"
        continue
    fi

    if [ -f "$VIDEO" ] && is_valid_video "$VIDEO"; then
        continue
    fi

    if [ -f "$VIDEO" ]; then
        echo "Битый video.mp4: $RECORDING_ID, сохраняю в $BROKEN_DIR и перерисовываю."
        mv -f "$VIDEO" "$BROKEN_DIR/$RECORDING_ID-$(date +%Y%m%d-%H%M%S).mp4" || rm -f "$VIDEO"
        rm -f "$CUSTOM_STATE_DIR/$RECORDING_ID.done"
        rm -f "$BACKUP_DIR/$RECORDING_ID.mp4"
    fi

    if [ ! -f "$RECORDING_DIR/metadata.xml" ]; then
        continue
    fi

    if [ -f "$ACTIVITY_GUARD" ]; then
        timeout --kill-after=30s "$GUARD_TIMEOUT" \
            python3 "$ACTIVITY_GUARD" "$RECORDING_ID"
        guard_rc=$?
        if [ "$guard_rc" -eq 2 ] || [ "$guard_rc" -eq 3 ]; then
            mkdir -p "$CUSTOM_STATE_DIR"
            touch "$CUSTOM_STATE_DIR/$RECORDING_ID.skipped-idle"
            write_status "$RECORDING_ID" "skipped" 0 "Пропущено" "Нет активности"
            echo "Запись без активности или с очень большим простоем, рендер пропущен: $RECORDING_ID"
            continue
        fi
    fi

    echo "Начинаю рендеринг для $RECORDING_ID..."
    write_status "$RECORDING_ID" "source" 0 "Пересборка исходника" "bbb-dl"
    rm -f "$TMP_VIDEO"

    timeout --kill-after=30s "$BBB_DL_TIMEOUT" \
        "$BBB_DL" -scv -sw -od "$RECORDING_DIR" -f "$(basename "$TMP_VIDEO")" \
        "$BBB_BASE_URL/$RECORDING_ID" </dev/null

    if is_valid_video "$TMP_VIDEO"; then
        mv -f "$TMP_VIDEO" "$VIDEO"
        # The source was rebuilt (for example with -sw); any previous
        # custom-render marker/backup no longer describes it.
        rm -f "$CUSTOM_STATE_DIR/$RECORDING_ID.done"
        rm -f "$BACKUP_DIR/$RECORDING_ID.mp4"
        if [ -x "$CUSTOM_RENDER" ]; then
            echo "Кастомный рендер для $RECORDING_ID..."
            if ! "$CUSTOM_RENDER" "$RECORDING_ID" </dev/null; then
                echo "Ошибка кастомного рендера для $RECORDING_ID; оставлен оригинал bbb-dl."
                write_status "$RECORDING_ID" "failed" 0 "Ошибка обработки" "Кастомный рендер не удался"
                failures=$((failures + 1))
            fi
        fi
        echo "Готово: $RECORDING_ID"
    else
        echo "Ошибка: видео для $RECORDING_ID не создалось или повреждено."
        write_status "$RECORDING_ID" "failed" 0 "Ошибка обработки" "bbb-dl не создал видео"
        if [ -f "$TMP_VIDEO" ]; then
            mv -f "$TMP_VIDEO" "$BROKEN_DIR/$RECORDING_ID-$(date +%Y%m%d-%H%M%S)-partial.mp4"
        fi
        failures=$((failures + 1))
    fi
done

if [ "$failures" -gt 0 ]; then
    echo "Ошибок рендеринга: $failures"
    exit 1
fi

exit 0
