#!/bin/bash

# Post-process one recording after bbb-dl has produced video.mp4.
#
# Modes:
#   screenshare - deskshare/deskshare.webm exists; render the shared screen
#                 with participants/chat, falling back to the participant
#                 gallery outside screen-share intervals.
#   slides      - shapes.svg has slide intervals; render slides with the same
#                 participant/chat sidebar.
#   gallery     - no deskshare/slides; render participant gallery + webcams +
#                 chat.
# Idle recordings are skipped by activity_guard.py before rendering.

set -u

RECORDING_ID="${1:-}"
DRY_RUN=0
FORCE=0
if [ "${2:-}" = "--dry-run" ]; then
    DRY_RUN=1
elif [ "${2:-}" = "--force" ]; then
    FORCE=1
fi

if [ -z "$RECORDING_ID" ]; then
    echo "usage: $0 <recording-id> [--dry-run|--force]"
    exit 2
fi

PUBLISHED_DIR="/var/bigbluebutton/published/presentation"
RECORDING_DIR="$PUBLISHED_DIR/$RECORDING_ID"
VIDEO="$RECORDING_DIR/video.mp4"
RAW_DIR="/var/bigbluebutton/recording/raw/$RECORDING_ID"
EVENTS="$RAW_DIR/events.xml"
WORK_DIR="/var/bigbluebutton/bbb-custom-work/$RECORDING_ID"
BACKUP_DIR="/var/bigbluebutton/bbb-custom-originals"
STATE_DIR="/var/bigbluebutton/bbb-custom-state"
STATUS_DIR="/var/bigbluebutton/bbb-custom-status"
RENDER_STARTED=""
GALLERY_RENDER="/opt/bbb-custom/render_pilot.py"
SCREEN_RENDER="/opt/bbb-custom/render_screenshare_pilot.py"
ACTIVITY_GUARD="/opt/bbb-custom/activity_guard.py"
CUSTOM_AUDIO_FILTER="loudnorm=I=-16:TP=-1.5:LRA=11"

DESKSHARE_VIDEO="$RECORDING_DIR/deskshare/deskshare.webm"
DESKSHARE_XML="$RECORDING_DIR/deskshare.xml"
STATE_FILE="$STATE_DIR/$RECORDING_ID.done"
IDLE_MARKER="$STATE_DIR/$RECORDING_ID.skipped-idle"
STATUS_FILE="$STATUS_DIR/$RECORDING_ID.json"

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

write_status() {
    local state="$1"
    local percent="$2"
    local stage="$3"
    local message="${4:-}"

    [ "$DRY_RUN" -eq 1 ] && return 0
    mkdir -p "$STATUS_DIR" 2>/dev/null || return 0
    local temporary="$STATUS_DIR/.$RECORDING_ID.$$.tmp"
    local started_field=""
    if [ -n "$RENDER_STARTED" ]; then
        started_field=",\"started\":$RENDER_STARTED"
    fi
    printf '{"recording":"%s","state":"%s","percent":%s,"stage":"%s","message":"%s","updated":%s%s}\n' \
        "$RECORDING_ID" "$state" "$percent" "$stage" "$message" "$(date +%s)" "$started_field" \
        > "$temporary" 2>/dev/null || return 0
    mv -f "$temporary" "$STATUS_FILE" 2>/dev/null || rm -f "$temporary"
    chmod 644 "$STATUS_FILE" 2>/dev/null || true
}

if [ "$DRY_RUN" -eq 0 ] && [ "$FORCE" -eq 0 ] && [ -f "$STATE_FILE" ]; then
    echo "custom render already done: $RECORDING_ID"
    write_status "done" 100 "Готово" "Видео уже готово"
    exit 0
fi
if [ "$FORCE" -eq 0 ] && [ -f "$IDLE_MARKER" ]; then
    echo "custom render skipped (idle recording): $RECORDING_ID"
    write_status "skipped" 0 "Пропущено" "Нет активности"
    exit 0
fi

if [ ! -f "$RECORDING_DIR/metadata.xml" ]; then
    echo "custom render skipped (missing metadata): $RECORDING_ID"
    write_status "failed" 0 "Ошибка обработки" "Нет metadata.xml"
    exit 0
fi

TRIM=0
if [ "$DRY_RUN" -eq 0 ] && [ -f "$ACTIVITY_GUARD" ]; then
    guard_json=$(python3 "$ACTIVITY_GUARD" "$RECORDING_ID" --aggressive)
    guard_rc=$?
    printf '%s\n' "$guard_json"
    if [ "$guard_rc" -eq 3 ]; then
        mkdir -p "$STATE_DIR"
        touch "$IDLE_MARKER"
        write_status "skipped" 0 "Пропущено" "Нет активности"
        echo "custom render skipped (idle recording): $RECORDING_ID"
        exit 0
    elif [ "$guard_rc" -eq 2 ]; then
        TRIM=1
    elif [ "$guard_rc" -eq 1 ]; then
        echo "activity guard failed; continuing with full render: $RECORDING_ID"
    fi
fi

if ! is_valid_video "$VIDEO"; then
    echo "custom render skipped (missing/invalid source video): $RECORDING_ID"
    write_status "failed" 0 "Ошибка обработки" "Нет исходного видео"
    exit 0
fi

if [ ! -f "$EVENTS" ]; then
    echo "custom render skipped (raw events missing): $RECORDING_ID"
    write_status "failed" 0 "Ошибка обработки" "Нет events.xml"
    exit 0
fi

MODE=""
if [ -f "$DESKSHARE_VIDEO" ] && [ -s "$DESKSHARE_XML" ]; then
    MODE="screenshare"
elif [ -f "$RECORDING_DIR/shapes.svg" ] && grep -q 'svgs/slide' "$RECORDING_DIR/shapes.svg" 2>/dev/null; then
    MODE="slides"
else
    vinfo=$(ffprobe -v error -select_streams v:0 -show_entries stream=duration,nb_frames -of csv=p=0 "$VIDEO" 2>/dev/null | head -1)
    IFS=',' read -r VDUR VFRAMES <<< "$vinfo"
    STATIC=0
    case "$VDUR" in
        ''|*N*|*n*) ;;
        *) if awk -v d="$VDUR" 'BEGIN { exit !(d < 2.0) }'; then STATIC=1; fi ;;
    esac
    case "$VFRAMES" in
        ''|*N*|*n*) ;;
        *) if [ "$VFRAMES" -le 2 ] 2>/dev/null; then STATIC=1; fi ;;
    esac
    IMAGE_COUNT=""
    if [ -f "$RECORDING_DIR/shapes.svg" ]; then
        IMAGE_COUNT=$(grep -o '<image[ >]' "$RECORDING_DIR/shapes.svg" 2>/dev/null | wc -l)
    fi

    if [ "$STATIC" -eq 1 ]; then
        MODE="gallery"
    elif [ -n "$IMAGE_COUNT" ] && [ "$IMAGE_COUNT" -le 1 ] 2>/dev/null; then
        # A single image is the usual BBB logo-only shell of a meeting that
        # has no presentation slides (for example, a webcam-only call).
        MODE="gallery"
    fi
fi

if [ -z "$MODE" ]; then
    echo "custom render skipped (not screenshare and not a static recording): $RECORDING_ID"
    write_status "skipped" 0 "Пропущено" "Неподдерживаемый формат"
    if [ "$DRY_RUN" -eq 0 ]; then
        mkdir -p "$STATE_DIR"
        touch "$STATE_FILE"
    fi
    exit 0
fi

if [ "$DRY_RUN" -eq 1 ]; then
    echo "custom render mode for $RECORDING_ID: $MODE"
    exit 0
fi

RENDER_STARTED=$(date +%s)
write_status "render" 0 "Рендер видео" "Подготовка"

# If a backup already exists but the state marker disappeared (crash during a
# previous run), do not render a video that may already be the custom one.
if [ "$FORCE" -eq 0 ] && [ -f "$BACKUP_DIR/$RECORDING_ID.mp4" ] && [ ! -f "$STATE_FILE" ]; then
    echo "custom render skipped (backup exists without state marker): $RECORDING_ID"
    write_status "failed" 0 "Ошибка обработки" "Есть резервная копия без отметки"
    exit 1
fi

mkdir -p "$WORK_DIR" "$BACKUP_DIR" "$STATE_DIR" || exit 1
rm -rf "$WORK_DIR"
mkdir -p "$WORK_DIR" || exit 1
CUSTOM_TMP="$WORK_DIR/video.custom.mp4"
FRAMES_DIR="$WORK_DIR/frames"

render_segment() {
    local out="$1"
    local start="$2"
    local duration="$3"
    local elapsed_offset="$4"
    local progress_base="$5"
    local progress_span="$6"

    if [ "$MODE" = "screenshare" ]; then
        python3 "$SCREEN_RENDER" \
            --events "$EVENTS" \
            --video "$VIDEO" \
            --deskshare-video "$DESKSHARE_VIDEO" \
            --deskshare-xml "$DESKSHARE_XML" \
            --out "$out" \
            --frames-dir "$FRAMES_DIR" \
            --start "$start" --duration "$duration" \
            --video-only --elapsed-offset "$elapsed_offset" \
            --status-file "$STATUS_FILE" \
            --status-recording "$RECORDING_ID" \
            --status-base "$progress_base" \
            --status-span "$progress_span" \
            --fallback-gallery
    elif [ "$MODE" = "slides" ]; then
        python3 "$SCREEN_RENDER" \
            --events "$EVENTS" \
            --video "$VIDEO" \
            --slides-svg "$RECORDING_DIR/shapes.svg" \
            --slides-video "$VIDEO" \
            --tldraw-json "$RECORDING_DIR/tldraw.json" \
            --panzooms "$RECORDING_DIR/panzooms.xml" \
            --out "$out" \
            --frames-dir "$FRAMES_DIR" \
            --start "$start" --duration "$duration" \
            --video-only --elapsed-offset "$elapsed_offset" \
            --status-file "$STATUS_FILE" \
            --status-recording "$RECORDING_ID" \
            --status-base "$progress_base" \
            --status-span "$progress_span" \
            --fallback-gallery
    else
        python3 "$GALLERY_RENDER" \
            --events "$EVENTS" \
            --video "$VIDEO" \
            --out "$out" \
            --frames-dir "$FRAMES_DIR" \
            --start "$start" --duration "$duration" \
            --video-only --elapsed-offset "$elapsed_offset" \
            --status-file "$STATUS_FILE" \
            --status-recording "$RECORDING_ID" \
            --status-base "$progress_base" \
            --status-span "$progress_span"
    fi
}

probe_segment_duration() {
    local file="$1"
    local duration

    duration=$(ffprobe -v error -show_entries format=duration -of default=nw=1:nk=1 "$file" 2>/dev/null) || return 1
    case "$duration" in
        ''|*N/A*|*nan*) return 1 ;;
    esac
    awk -v d="$duration" 'BEGIN { exit !(d > 0.01) }' || return 1
    printf '%s\n' "$duration"
}

SEGMENT_LIST="$WORK_DIR/segments.txt"
: > "$SEGMENT_LIST"
SEGMENT_FILES=()
SEGMENT_STARTS=()
SEGMENT_DURATIONS=()
elapsed_offset=0

if [ "$TRIM" -eq 1 ]; then
    mapfile -t TRIM_WINDOWS < <(
        python3 "$ACTIVITY_GUARD" "$RECORDING_ID" --aggressive --windows-only
    )
    if [ "${#TRIM_WINDOWS[@]}" -eq 0 ]; then
        echo "custom render failed: no trim windows for $RECORDING_ID"
        write_status "failed" 0 "Ошибка обработки" "Нет активных окон"
        rm -rf "$WORK_DIR"
        exit 1
    fi
    total_requested=0
    for window in "${TRIM_WINDOWS[@]}"; do
        read -r _window_start window_duration <<< "$window"
        total_requested=$(awk -v a="$total_requested" -v b="$window_duration" 'BEGIN { printf "%.6f", a + b }')
    done
    segment_index=0
    progress_done=0
    for window in "${TRIM_WINDOWS[@]}"; do
        read -r segment_start segment_duration <<< "$window"
        segment_file="$WORK_DIR/segment_$(printf '%04d' "$segment_index").mp4"
        if awk -v t="$total_requested" 'BEGIN { exit !(t > 0) }'; then
            progress_base=$(awk -v done="$progress_done" -v total="$total_requested" 'BEGIN { printf "%.6f", done / total }')
            progress_span=$(awk -v d="$segment_duration" -v total="$total_requested" 'BEGIN { printf "%.6f", d / total }')
        else
            progress_base=0
            progress_span=1
        fi
        echo "custom render: $MODE segment $segment_start +$segment_duration for $RECORDING_ID"
        if ! render_segment "$segment_file" "$segment_start" "$segment_duration" "$elapsed_offset" "$progress_base" "$progress_span"; then
            echo "custom render failed: $RECORDING_ID"
            write_status "failed" 0 "Ошибка обработки" "Ошибка рендера сегмента"
            rm -rf "$WORK_DIR"
            exit 1
        fi
        actual_duration=$(probe_segment_duration "$segment_file") || {
            echo "custom render failed: invalid segment duration for $RECORDING_ID"
            write_status "failed" 0 "Ошибка обработки" "Некорректный сегмент"
            rm -rf "$WORK_DIR"
            exit 1
        }
        SEGMENT_FILES+=("$segment_file")
        SEGMENT_STARTS+=("$segment_start")
        SEGMENT_DURATIONS+=("$actual_duration")
        elapsed_offset=$(awk -v a="$elapsed_offset" -v b="$actual_duration" 'BEGIN { printf "%.6f", a + b }')
        progress_done=$(awk -v a="$progress_done" -v b="$segment_duration" 'BEGIN { printf "%.6f", a + b }')
        printf "file '%s'\n" "$segment_file" >> "$SEGMENT_LIST"
        segment_index=$((segment_index + 1))
    done
else
    echo "custom render: $MODE layout for $RECORDING_ID"
    segment_file="$WORK_DIR/segment_0000.mp4"
    if ! render_segment "$segment_file" 0 0 0 0 1; then
        echo "custom render failed: $RECORDING_ID"
        write_status "failed" 0 "Ошибка обработки" "Ошибка рендера"
        rm -rf "$WORK_DIR"
        exit 1
    fi
    actual_duration=$(probe_segment_duration "$segment_file") || {
        echo "custom render failed: invalid segment duration for $RECORDING_ID"
        write_status "failed" 0 "Ошибка обработки" "Некорректный сегмент"
        rm -rf "$WORK_DIR"
        exit 1
    }
    SEGMENT_FILES+=("$segment_file")
    SEGMENT_STARTS+=("0")
    SEGMENT_DURATIONS+=("$actual_duration")
    printf "file '%s'\n" "$segment_file" >> "$SEGMENT_LIST"
fi

segment_count=${#SEGMENT_FILES[@]}
if [ "$segment_count" -eq 1 ]; then
    VIDEO_INPUT="${SEGMENT_FILES[0]}"
else
    VIDEO_INPUT="$WORK_DIR/video-only.mp4"
    echo "custom render: concatenating $segment_count video segment(s) for $RECORDING_ID"
    if ! ffmpeg -y -loglevel warning -f concat -safe 0 -i "$SEGMENT_LIST" \
        -c copy -an -movflags +faststart "$VIDEO_INPUT"; then
        echo "custom render failed concatenating segments: $RECORDING_ID"
        write_status "failed" 0 "Ошибка обработки" "Ошибка склейки сегментов"
        rm -rf "$WORK_DIR"
        exit 1
    fi
fi

AUDIO_FILTER=""
for ((index = 0; index < segment_count; index++)); do
    segment_start="${SEGMENT_STARTS[$index]}"
    segment_duration_actual="${SEGMENT_DURATIONS[$index]}"
    segment_end=$(awk -v a="$segment_start" -v b="$segment_duration_actual" 'BEGIN { printf "%.6f", a + b }')
    part="[1:a]atrim=start=${segment_start}:end=${segment_end},asetpts=PTS-STARTPTS[a${index}]"
    if [ -n "$AUDIO_FILTER" ]; then
        AUDIO_FILTER+=";"
    fi
    AUDIO_FILTER+="$part"
done
if [ "$segment_count" -eq 1 ]; then
    AUDIO_FILTER+=";[a0]loudnorm=I=-16:TP=-1.5:LRA=11[aout]"
else
    AUDIO_LABELS=""
    for ((index = 0; index < segment_count; index++)); do
        AUDIO_LABELS+="[a${index}]"
    done
    AUDIO_FILTER+=";${AUDIO_LABELS}concat=n=${segment_count}:v=0:a=1[aconcat];[aconcat]loudnorm=I=-16:TP=-1.5:LRA=11[aout]"
fi

echo "custom render: encoding $segment_count segment(s) with one audio timeline for $RECORDING_ID"
write_status "encoding" 99.5 "Сборка видео" "Финальная аудиодорожка"
if ! ffmpeg -y -loglevel warning -fflags +genpts \
    -i "$VIDEO_INPUT" -i "$VIDEO" \
    -filter_complex "$AUDIO_FILTER" \
    -map 0:v:0 -map "[aout]" \
    -c:v copy -c:a aac -b:a 160k -ar 48000 -ac 2 \
    -shortest \
    -movflags +faststart "$CUSTOM_TMP"; then
    echo "custom render failed final audio/video assembly: $RECORDING_ID"
    write_status "failed" 0 "Ошибка обработки" "Ошибка финальной сборки"
    rm -rf "$WORK_DIR"
    exit 1
fi

if ! is_valid_video "$CUSTOM_TMP"; then
    echo "custom render produced invalid video: $RECORDING_ID"
    write_status "failed" 0 "Ошибка обработки" "Некорректный итоговый файл"
    rm -rf "$WORK_DIR"
    exit 1
fi

if [ ! -f "$BACKUP_DIR/$RECORDING_ID.mp4" ]; then
    cp -a "$VIDEO" "$BACKUP_DIR/$RECORDING_ID.mp4" || {
        echo "custom render could not back up original: $RECORDING_ID"
        write_status "failed" 0 "Ошибка обработки" "Ошибка резервной копии"
        rm -rf "$WORK_DIR"
        exit 1
    }
fi

mv -f "$CUSTOM_TMP" "$VIDEO" || {
    write_status "failed" 0 "Ошибка обработки" "Не удалось заменить видео"
    exit 1
}
chmod 644 "$VIDEO" 2>/dev/null || true

if ! is_valid_video "$VIDEO"; then
    echo "custom render failed final validation: $RECORDING_ID"
    if [ -f "$BACKUP_DIR/$RECORDING_ID.mp4" ]; then
        cp -a "$BACKUP_DIR/$RECORDING_ID.mp4" "$VIDEO" || true
    fi
    write_status "failed" 0 "Ошибка обработки" "Финальная проверка не прошла"
    rm -rf "$WORK_DIR"
    exit 1
fi

touch "$STATE_FILE"
write_status "done" 100 "Готово" "Видео готово"
# The rendered video is validated and active; old originals are removed so
# they do not consume space after the rebuild.
rm -f "$BACKUP_DIR/$RECORDING_ID.mp4"
rm -rf "$WORK_DIR"
echo "custom render done: $RECORDING_ID ($MODE)"
exit 0
