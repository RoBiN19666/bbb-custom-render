#!/bin/bash

# Удаление записей из корзины. Срок задаётся в админке.

DELETE_DIR="/var/bigbluebutton/deleted/presentation"
RETENTION_CONFIG="/etc/bbb-custom-render/retention.conf"
LOG_FILE="/var/log/bbb-cleanup.log"

if [ -f "$RETENTION_CONFIG" ]; then
    # shellcheck source=/dev/null
    . "$RETENTION_CONFIG"
fi
DAYS="${TRASH_RETENTION_DAYS:-30}"

echo "--- Начало очистки корзины (> $DAYS дней): $(date) ---" >> "$LOG_FILE"

if [ -d "$DELETE_DIR" ]; then
    find "$DELETE_DIR" -mindepth 1 -maxdepth 1 -type d -ctime +$DAYS | while read -r folder; do
        echo "Удаляем: $folder" >> "$LOG_FILE"
        rm -rf "$folder"
    done
    echo "--- Очистка завершена успешно ---" >> "$LOG_FILE"
else
    echo "ОШИБКА: Директория $DELETE_DIR не найдена!" >> "$LOG_FILE"
fi
