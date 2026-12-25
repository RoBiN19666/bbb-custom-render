#!/bin/bash

# Папка, где лежат обработанные презентации
PUBLISHED_DIR="/var/bigbluebutton/published/presentation"
BBB_DL="/opt/bbb-dl-env/venv/bin/bbb-dl"
CUSTOM_RENDER="/usr/local/bin/run-bbb-custom-render.sh"
ACTIVITY_GUARD="/opt/bbb-custom/activity_guard.py"
CUSTOM_STATE_DIR="/var/bigbluebutton/bbb-custom-state"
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

    duration=$(ffprobe -v error -show_entries format=duration -of default=nw=1:nk=1 "$file" 2>/dev/null) || return 1
    case "$duration" in
        ''|*N/A*|*nan*) return 1 ;;
    esac
    awk -v d="$duration" 'BEGIN { exit !(d > 0.5) }' || return 1

    ffprobe -v error -select_streams v:0 -show_entries stream=codec_type -of csv=p=0 "$file" 2>/dev/null | grep -qx 'video' || return 1
    return 0
}

failures=0

for RECORDING_DIR in "$PUBLISHED_DIR"/*/; do
    RECORDING_DIR="${RECORDING_DIR%/}"
    RECORDING_ID=$(basename "$RECORDING_DIR")
    VIDEO="$RECORDING_DIR/video.mp4"
    TMP_VIDEO="$RECORDING_DIR/video.part.mp4"

    if [ -f "$CUSTOM_STATE_DIR/$RECORDING_ID.skipped-idle" ]; then
        echo "Пропуск idle-записи: $RECORDING_ID"
        continue
    fi

    if [ -f "$VIDEO" ] && is_valid_video "$VIDEO"; then
        continue
    fi

    if [ -f "$VIDEO" ]; then
        echo "Битый video.mp4: $RECORDING_ID, сохраняю в $BROKEN_DIR и перерисовываю."
        mv -f "$VIDEO" "$BROKEN_DIR/$RECORDING_ID-$(date +%Y%m%d-%H%M%S).mp4" || rm -f "$VIDEO"
    fi

    if [ ! -f "$RECORDING_DIR/metadata.xml" ]; then
        continue
    fi

    if [ -f "$ACTIVITY_GUARD" ]; then
        python3 "$ACTIVITY_GUARD" "$RECORDING_ID"
        guard_rc=$?
        if [ "$guard_rc" -eq 2 ] || [ "$guard_rc" -eq 3 ]; then
            mkdir -p "$CUSTOM_STATE_DIR"
            touch "$CUSTOM_STATE_DIR/$RECORDING_ID.skipped-idle"
            echo "Запись без активности или с очень большим простоем, рендер пропущен: $RECORDING_ID"
            continue
        fi
    fi

    echo "Начинаю рендеринг для $RECORDING_ID..."
    rm -f "$TMP_VIDEO"

    "$BBB_DL" -scv -sw -od "$RECORDING_DIR" -f "$(basename "$TMP_VIDEO")" \
        "$BBB_BASE_URL/$RECORDING_ID"

    if is_valid_video "$TMP_VIDEO"; then
        mv -f "$TMP_VIDEO" "$VIDEO"
        if [ -x "$CUSTOM_RENDER" ]; then
            echo "Кастомный рендер для $RECORDING_ID..."
            if ! "$CUSTOM_RENDER" "$RECORDING_ID"; then
                echo "Ошибка кастомного рендера для $RECORDING_ID; оставлен оригинал bbb-dl."
                failures=$((failures + 1))
            fi
        fi
        echo "Готово: $RECORDING_ID"
    else
        echo "Ошибка: видео для $RECORDING_ID не создалось или повреждено."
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
