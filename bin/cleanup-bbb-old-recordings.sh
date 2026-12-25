#!/bin/bash

# Удаление старых опубликованных записей. Срок задаётся в админке.

PUBLISHED_DIR="/var/bigbluebutton/published/presentation"
RETENTION_CONFIG="/etc/bbb-custom-render/retention.conf"
LOG_FILE="/var/log/bbb-old-recordings-cleanup.log"

if [ -f "$RETENTION_CONFIG" ]; then
    # shellcheck source=/dev/null
    . "$RETENTION_CONFIG"
fi
DAYS="${RECORDING_RETENTION_DAYS:-90}"

echo "--- Начало очистки старых записей (> $DAYS дней): $(date) ---" >> "$LOG_FILE"

if [ -d "$PUBLISHED_DIR" ]; then
    find "$PUBLISHED_DIR" -mindepth 1 -maxdepth 1 -type d | while read -r dir; do
        age_target="$dir"
        if [ -f "$dir/metadata.xml" ]; then
            age_target="$dir/metadata.xml"
        fi
        if [ -z "$(find "$age_target" -mtime +$DAYS -print -quit)" ]; then
            continue
        fi

        meeting_id=$(basename "$dir")
        echo "Удаляем запись: $meeting_id" >> "$LOG_FILE"
        sudo bbb-record --delete "$meeting_id" >> "$LOG_FILE" 2>&1

        if [ -d "/var/bigbluebutton/learning-dashboard/$meeting_id" ]; then
            echo "  -> Удаляем статистику для $meeting_id" >> "$LOG_FILE"
            sudo rm -rf "/var/bigbluebutton/learning-dashboard/$meeting_id"
        fi
        if [ -d "/var/bigbluebutton/recording/raw/$meeting_id" ]; then
            sudo rm -rf "/var/bigbluebutton/recording/raw/$meeting_id"
        fi
        sudo rm -f "/var/bigbluebutton/bbb-custom-status/$meeting_id.json"
        sudo rm -f "/var/bigbluebutton/bbb-custom-retry/$meeting_id.request"
        sudo rm -f "/var/bigbluebutton/bbb-custom-originals/$meeting_id.mp4"
        sudo rm -rf "/var/bigbluebutton/bbb-custom-work/$meeting_id"
    done
    echo "--- Очистка завершена успешно ---" >> "$LOG_FILE"
else
    echo "ОШИБКА: Директория $PUBLISHED_DIR не найдена!" >> "$LOG_FILE"
fi
