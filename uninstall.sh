#!/usr/bin/env bash
#
# Remove the bbb-custom-render integration.  Recordings and the custom data
# directories under /var/bigbluebutton are intentionally left in place.
#
# Usage:
#   sudo ./uninstall.sh
#   sudo ./uninstall.sh --restore [BACKUP_DIR]
#
# --restore removes the integration, then restores the files recorded in
# BACKUP_DIR/MANIFEST.tsv (default: /root/bbb-custom-render-install-latest).

set -euo pipefail

GREENLIGHT_CUSTOM_DIR="${GREENLIGHT_CUSTOM_DIR:-/root/greenlight-v3/custom}"
GREENLIGHT_COMPOSE="$(dirname "$GREENLIGHT_CUSTOM_DIR")/docker-compose.yml"
GREENLIGHT_CONTAINER="${GREENLIGHT_CONTAINER:-greenlight-v3}"
RESTORE_DIR=""

if [ "${1:-}" = "--restore" ]; then
    RESTORE_DIR="${2:-/root/bbb-custom-render-install-latest}"
    if [ ! -f "$RESTORE_DIR/MANIFEST.tsv" ]; then
        echo "Backup manifest not found: $RESTORE_DIR/MANIFEST.tsv" >&2
        exit 1
    fi
elif [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
    sed -n '2,14p' "$0"
    exit 0
elif [ "$#" -gt 0 ]; then
    echo "Unknown option: $1" >&2
    exit 2
fi

if [ "$(id -u)" -ne 0 ]; then
    echo "Run this uninstaller as root." >&2
    exit 1
fi

units=(
    bbb-custom-admin-api.service
    bbb-custom-retry-api.service
    bbb-custom-retry.service
    bbb-custom-status.service
    bbb-custom-backfill.service
    bbb-idle-watchdog.service
    bbb-dl.service
    bbb-custom-retry.timer
)

echo "Stopping custom services..."
for unit in "${units[@]}"; do
    systemctl disable --now "$unit" >/dev/null 2>&1 || true
done
systemctl stop bbb-dl.service >/dev/null 2>&1 || true
systemctl revert bbb-dl.service bbb-custom-backfill.service \
    >/dev/null 2>&1 || true
systemctl disable --now bbb-dl.path bbb-dl.timer >/dev/null 2>&1 || true

echo "Removing systemd units..."
for unit in "${units[@]}"; do
    rm -f "/etc/systemd/system/$unit"
done
rm -f /etc/systemd/system/bbb-dl.path /etc/systemd/system/bbb-dl.timer

echo "Removing cron, logrotate and nginx integration..."
rm -f /etc/cron.d/cleanup-bbb-old-recordings \
      /etc/logrotate.d/bbb-custom-render \
      /etc/bigbluebutton/nginx/bbb-custom-status.nginx
if [ -L /etc/cron.daily/cleanup-bbb-deleted ] \
    && [ "$(readlink -f /etc/cron.daily/cleanup-bbb-deleted 2>/dev/null || true)" \
        = "/usr/local/bin/cleanup-bbb-deleted.sh" ]; then
    rm -f /etc/cron.daily/cleanup-bbb-deleted
fi

echo "Removing custom scripts and configuration..."
rm -f /usr/local/bin/run-bbb-dl.sh \
      /usr/local/bin/run-bbb-custom-render.sh \
      /usr/local/bin/backfill-bbb-custom-render.sh \
      /usr/local/bin/run-bbb-custom-retry.sh \
      /usr/local/bin/run-bbb-custom-retry-daemon.sh \
      /usr/local/bin/cleanup-bbb-old-recordings.sh \
      /usr/local/bin/cleanup-bbb-deleted.sh \
      /etc/bbb-custom-render.conf
rm -rf /opt/bbb-custom /etc/bbb-custom-render /var/lib/bbb-custom

echo "Removing Greenlight customizations..."
if [ -f "$GREENLIGHT_CUSTOM_DIR/application.html.erb" ]; then
    sed -i -E '/bbb-theme\.js|bbb-theme\.css|video-button\.js|bbb-admin-extras\.js/d' \
        "$GREENLIGHT_CUSTOM_DIR/application.html.erb"
fi
rm -f "$GREENLIGHT_CUSTOM_DIR/video-button.js" \
      "$GREENLIGHT_CUSTOM_DIR/bbb-theme.js" \
      "$GREENLIGHT_CUSTOM_DIR/bbb-theme.css" \
      "$GREENLIGHT_CUSTOM_DIR/bbb-admin-extras.js"
if [ -f "$GREENLIGHT_CUSTOM_DIR/ru.json" ]; then
    sed -i 's/"lighten": "Дополнительный"/"lighten": "Светлый"/' \
        "$GREENLIGHT_CUSTOM_DIR/ru.json"
fi
if [ -f "$GREENLIGHT_CUSTOM_DIR/en.json" ]; then
    sed -i 's/"lighten": "Secondary"/"lighten": "Lighten"/' \
        "$GREENLIGHT_CUSTOM_DIR/en.json"
fi
compose_changed=0
if [ -f "$GREENLIGHT_COMPOSE" ] \
    && grep -qE 'custom/(bbb-theme\.js|bbb-theme\.css|video-button\.js|bbb-admin-extras\.js):' "$GREENLIGHT_COMPOSE"; then
    sed -i -E '/custom\/(bbb-theme\.js|bbb-theme\.css|video-button\.js|bbb-admin-extras\.js):\/usr\/src\/app\/public\//d' \
        "$GREENLIGHT_COMPOSE"
    compose_changed=1
fi

systemctl daemon-reload
if nginx -t >/dev/null 2>&1; then
    systemctl reload nginx >/dev/null 2>&1 || true
else
    echo "nginx -t failed; review /etc/nginx after uninstall." >&2
fi
if command -v docker >/dev/null 2>&1; then
    if [ "$compose_changed" -eq 1 ]; then
        docker compose -f "$GREENLIGHT_COMPOSE" up -d "$GREENLIGHT_CONTAINER" \
            >/dev/null 2>&1 || true
    fi
    docker restart "$GREENLIGHT_CONTAINER" >/dev/null 2>&1 || true
fi

if [ -n "$RESTORE_DIR" ]; then
    echo "Restoring files from $RESTORE_DIR..."
    while IFS=$'\t' read -r source backup_name; do
        [ -n "$source" ] || continue
        [ -e "$RESTORE_DIR/$backup_name" ] || continue
        rm -rf "$source"
        mkdir -p "$(dirname "$source")"
        cp -a "$RESTORE_DIR/$backup_name" "$source"
        echo "  restored $source"
    done < "$RESTORE_DIR/MANIFEST.tsv"

    systemctl daemon-reload
    for unit in \
        bbb-dl.path \
        bbb-dl.timer \
        bbb-idle-watchdog.service \
        bbb-custom-backfill.service \
        bbb-custom-status.service \
        bbb-custom-retry.service \
        bbb-custom-retry-api.service \
        bbb-custom-admin-api.service; do
        if [ -f "/etc/systemd/system/$unit" ]; then
            systemctl enable --now "$unit" >/dev/null 2>&1 || true
        fi
    done
    if nginx -t >/dev/null 2>&1; then
        systemctl reload nginx >/dev/null 2>&1 || true
    fi
    if command -v docker >/dev/null 2>&1; then
        if [ -f "$GREENLIGHT_COMPOSE" ]; then
            docker compose -f "$GREENLIGHT_COMPOSE" up -d "$GREENLIGHT_CONTAINER" \
                >/dev/null 2>&1 || true
        fi
        docker restart "$GREENLIGHT_CONTAINER" >/dev/null 2>&1 || true
    fi
fi

echo
echo "Uninstall complete."
echo "Recordings and /var/bigbluebutton/bbb-custom-* data were left intact."
if [ -z "$RESTORE_DIR" ]; then
    echo "To restore the files that existed before the install:"
    echo "  sudo ./uninstall.sh --restore /root/bbb-custom-render-install-<timestamp>"
fi
