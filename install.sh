#!/usr/bin/env bash
#
# Install/update the BBB custom recording renderer on a BigBlueButton host.
#
# Tested on Ubuntu 24.04 with BBB 3.0.17 and bbb-dl 1.0.13.

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BBB_USER="bigbluebutton"
BBB_DL_VENV="/opt/bbb-dl-env/venv"
BBB_DL_BIN="$BBB_DL_VENV/bin/bbb-dl"
CUSTOM_DIR="/opt/bbb-custom"
CONFIG_FILE="/etc/bbb-custom-render.conf"
PUBLISHED_DIR="/var/bigbluebutton/published/presentation"
BACKUP_DIR="/root/bbb-custom-render-install-$(date +%Y%m%d-%H%M%S)"

SKIP_DEPS=0
DO_BACKFILL=0
BASE_URL_ARG="${BBB_BASE_URL:-}"

usage() {
    cat <<'EOF'
Usage: sudo ./install.sh [options]

Options:
  --base-url URL   Full BBB playback base URL, for example:
                   https://bbb.example/playback/presentation/2.3
                   If omitted, the installer reads bigbluebutton.web.serverURL
                   from /etc/bigbluebutton/bbb-web.properties.
  --skip-deps      Do not run apt-get or pip. Useful for offline installations.
  --backfill       Start a background backfill of existing recordings after install.
  -h, --help       Show this help.
EOF
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --base-url)
            BASE_URL_ARG="${2:-}"
            shift 2
            ;;
        --skip-deps)
            SKIP_DEPS=1
            shift
            ;;
        --backfill)
            DO_BACKFILL=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [ "$(id -u)" -ne 0 ]; then
    echo "Run this installer as root." >&2
    exit 1
fi
if ! id "$BBB_USER" >/dev/null 2>&1; then
    echo "BigBlueButton user '$BBB_USER' not found. Is BBB installed?" >&2
    exit 1
fi
if [ ! -d "$PUBLISHED_DIR" ]; then
    echo "Directory $PUBLISHED_DIR not found. Is BBB installed?" >&2
    exit 1
fi

mkdir -p "$BACKUP_DIR"

backup_item() {
    local source="$1"
    [ -e "$source" ] || return 0
    local name
    name=$(printf '%s' "$source" | sed 's#^/##; s#/#_#g')
    cp -a "$source" "$BACKUP_DIR/$name"
}

echo "Backing up existing files to $BACKUP_DIR"
backup_item /usr/local/bin/run-bbb-dl.sh
backup_item /usr/local/bin/run-bbb-custom-render.sh
backup_item /usr/local/bin/backfill-bbb-custom-render.sh
backup_item /opt/bbb-custom
backup_item /etc/bbb-custom-render.conf
backup_item /etc/systemd/system/bbb-dl.service
backup_item /etc/systemd/system/bbb-dl.path
backup_item /etc/systemd/system/bbb-dl.timer
backup_item /etc/systemd/system/bbb-idle-watchdog.service
backup_item /etc/systemd/system/bbb-custom-backfill.service

if [ "$SKIP_DEPS" -eq 0 ]; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y \
        python3 python3-venv python3-pip python3-pil python3-cairosvg \
        ffmpeg fonts-dejavu-core util-linux curl redis-tools
fi

if [ ! -x "$BBB_DL_BIN" ]; then
    echo "Installing bbb-dl 1.0.13 into $BBB_DL_VENV"
    python3 -m venv "$BBB_DL_VENV"
    "$BBB_DL_VENV/bin/pip" install --upgrade pip setuptools wheel
    "$BBB_DL_VENV/bin/pip" install "bbb-dl==1.0.13"
fi

if [ ! -x "$BBB_DL_VENV/bin/playwright" ]; then
    echo "Playwright is missing in the bbb-dl venv." >&2
    exit 1
fi

if ! command -v node >/dev/null 2>&1; then
    echo "Node.js is required for tldraw annotation overlays." >&2
    exit 1
fi
if [ ! -d /usr/local/bigbluebutton/bbb-export-annotations/shapes ]; then
    echo "BigBlueButton's annotation shape renderers are missing." >&2
    exit 1
fi

if [ ! -d /home/bigbluebutton/.cache/ms-playwright ]; then
    echo "Installing Playwright Chromium for the bbb-dl service"
    "$BBB_DL_VENV/bin/playwright" install-deps chromium
    runuser -u "$BBB_USER" -- env \
        HOME=/home/bigbluebutton \
        "$BBB_DL_VENV/bin/playwright" install chromium
fi

CURRENT_CONFIG_BASE=""
if [ -f "$CONFIG_FILE" ]; then
    CURRENT_CONFIG_BASE=$(sed -n 's/^BBB_BASE_URL=//p' "$CONFIG_FILE" | tr -d '"' | tail -1 || true)
fi

BASE_URL="${BASE_URL_ARG:-$CURRENT_CONFIG_BASE}"
if [ -z "$BASE_URL" ]; then
    SERVER_URL=$(sed -n 's/^bigbluebutton\.web\.serverURL=//p' \
        /etc/bigbluebutton/bbb-web.properties 2>/dev/null | tail -1 || true)
    if [ -n "$SERVER_URL" ]; then
        BASE_URL="${SERVER_URL%/}/playback/presentation/2.3"
    fi
fi
if [ -z "$BASE_URL" ] && [ -t 0 ]; then
    read -r -p "BBB playback base URL (https://host/playback/presentation/2.3): " BASE_URL
fi
if [ -z "$BASE_URL" ]; then
    echo "Could not determine the BBB playback URL. Re-run with --base-url." >&2
    exit 1
fi
BASE_URL="${BASE_URL%/}"

install -d -m 755 "$CUSTOM_DIR"
install -m 755 "$PROJECT_DIR/renderers/render_pilot.py" "$CUSTOM_DIR/render_pilot.py"
install -m 755 "$PROJECT_DIR/renderers/render_screenshare_pilot.py" "$CUSTOM_DIR/render_screenshare_pilot.py"
install -m 755 "$PROJECT_DIR/renderers/render_polls.py" "$CUSTOM_DIR/render_polls.py"
install -m 755 "$PROJECT_DIR/renderers/render_status.py" "$CUSTOM_DIR/render_status.py"
install -m 644 "$PROJECT_DIR/renderers/tldraw_overlay.py" "$CUSTOM_DIR/tldraw_overlay.py"
install -m 644 "$PROJECT_DIR/renderers/render_annotations.mjs" "$CUSTOM_DIR/render_annotations.mjs"
install -m 755 "$PROJECT_DIR/renderers/activity_guard.py" "$CUSTOM_DIR/activity_guard.py"
install -m 755 "$PROJECT_DIR/bin/idle_watchdog.py" "$CUSTOM_DIR/idle_watchdog.py"
install -m 755 "$PROJECT_DIR/bin/status_watcher.py" "$CUSTOM_DIR/status_watcher.py"
install -m 755 "$PROJECT_DIR/bin/retry_api.py" "$CUSTOM_DIR/retry_api.py"
install -m 755 "$PROJECT_DIR/bin/admin_api.py" "$CUSTOM_DIR/admin_api.py"
install -m 755 "$PROJECT_DIR/bin/run-bbb-dl.sh" /usr/local/bin/run-bbb-dl.sh
install -m 755 "$PROJECT_DIR/bin/run-bbb-custom-render.sh" /usr/local/bin/run-bbb-custom-render.sh
install -m 755 "$PROJECT_DIR/bin/backfill-bbb-custom-render.sh" /usr/local/bin/backfill-bbb-custom-render.sh
install -m 755 "$PROJECT_DIR/bin/run-bbb-custom-retry.sh" /usr/local/bin/run-bbb-custom-retry.sh
install -m 755 "$PROJECT_DIR/bin/run-bbb-custom-retry-daemon.sh" /usr/local/bin/run-bbb-custom-retry-daemon.sh
install -m 755 "$PROJECT_DIR/bin/cleanup-bbb-old-recordings.sh" /usr/local/bin/cleanup-bbb-old-recordings.sh
install -m 755 "$PROJECT_DIR/bin/cleanup-bbb-deleted.sh" /usr/local/bin/cleanup-bbb-deleted.sh

printf 'BBB_BASE_URL="%s"\n' "$BASE_URL" > "$CONFIG_FILE"
chown root:root "$CONFIG_FILE"
chmod 644 "$CONFIG_FILE"

install -m 644 "$PROJECT_DIR/systemd/bbb-dl.service" /etc/systemd/system/bbb-dl.service
install -m 644 "$PROJECT_DIR/systemd/bbb-dl.path" /etc/systemd/system/bbb-dl.path
install -m 644 "$PROJECT_DIR/systemd/bbb-dl.timer" /etc/systemd/system/bbb-dl.timer
install -m 644 "$PROJECT_DIR/systemd/bbb-idle-watchdog.service" /etc/systemd/system/bbb-idle-watchdog.service
install -m 644 "$PROJECT_DIR/systemd/bbb-custom-backfill.service" /etc/systemd/system/bbb-custom-backfill.service
install -m 644 "$PROJECT_DIR/systemd/bbb-custom-status.service" /etc/systemd/system/bbb-custom-status.service
install -m 644 "$PROJECT_DIR/systemd/bbb-custom-retry.service" /etc/systemd/system/bbb-custom-retry.service
install -m 644 "$PROJECT_DIR/systemd/bbb-custom-retry-api.service" /etc/systemd/system/bbb-custom-retry-api.service
install -m 644 "$PROJECT_DIR/systemd/bbb-custom-admin-api.service" /etc/systemd/system/bbb-custom-admin-api.service
install -m 644 "$PROJECT_DIR/config/bbb-custom-status.nginx" \
    /etc/bigbluebutton/nginx/bbb-custom-status.nginx

GREENLIGHT_CUSTOM_DIR="${GREENLIGHT_CUSTOM_DIR:-/root/greenlight-v3/custom}"
if [ -d "$GREENLIGHT_CUSTOM_DIR" ]; then
    install -m 644 "$PROJECT_DIR/greenlight/video-button.js" \
        "$GREENLIGHT_CUSTOM_DIR/video-button.js"
    install -m 644 "$PROJECT_DIR/greenlight/bbb-theme.js" \
        "$GREENLIGHT_CUSTOM_DIR/bbb-theme.js"
    install -m 644 "$PROJECT_DIR/greenlight/bbb-theme.css" \
        "$GREENLIGHT_CUSTOM_DIR/bbb-theme.css"
    install -m 644 "$PROJECT_DIR/greenlight/bbb-admin-extras.js" \
        "$GREENLIGHT_CUSTOM_DIR/bbb-admin-extras.js"
    if [ -f "$GREENLIGHT_CUSTOM_DIR/ru.json" ]; then
        sed -i 's/"lighten": "Светлый"/"lighten": "Дополнительный"/' \
            "$GREENLIGHT_CUSTOM_DIR/ru.json"
    fi
    if [ -f "$GREENLIGHT_CUSTOM_DIR/en.json" ]; then
        sed -i 's/"lighten": "Lighten"/"lighten": "Secondary"/' \
            "$GREENLIGHT_CUSTOM_DIR/en.json"
    fi
    if [ ! -f "$GREENLIGHT_CUSTOM_DIR/application.html.erb" ]; then
        install -m 644 "$PROJECT_DIR/greenlight/application.html.erb" \
            "$GREENLIGHT_CUSTOM_DIR/application.html.erb"
    else
        cp -a "$GREENLIGHT_CUSTOM_DIR/application.html.erb" \
            "$GREENLIGHT_CUSTOM_DIR/application.html.erb.bak-video-status"
        layout_changed=0
        if ! grep -q 'bbb-theme.js' "$GREENLIGHT_CUSTOM_DIR/application.html.erb"; then
            sed -i 's#<head>#<head>\n    <script src="/bbb-theme.js?v=20261225-5"></script>#' \
                "$GREENLIGHT_CUSTOM_DIR/application.html.erb"
            layout_changed=1
        fi
        if ! grep -q 'bbb-theme.css' "$GREENLIGHT_CUSTOM_DIR/application.html.erb"; then
            sed -i 's#</head>#    <link rel="stylesheet" href="/bbb-theme.css?v=20261225-19">\n  </head>#' \
                "$GREENLIGHT_CUSTOM_DIR/application.html.erb"
            layout_changed=1
        fi
        if ! grep -q 'video-button.js' "$GREENLIGHT_CUSTOM_DIR/application.html.erb"; then
            sed -i 's#</head>#    <script src="/video-button.js?v=20261225-12"></script>\n  </head>#' \
                "$GREENLIGHT_CUSTOM_DIR/application.html.erb"
            layout_changed=1
        fi
        if ! grep -q 'bbb-admin-extras.js' "$GREENLIGHT_CUSTOM_DIR/application.html.erb"; then
            sed -i 's#</head>#    <script src="/bbb-admin-extras.js?v=20261225-6"></script>\n  </head>#' \
                "$GREENLIGHT_CUSTOM_DIR/application.html.erb"
            layout_changed=1
        fi
    fi
    GREENLIGHT_COMPOSE="$(dirname "$GREENLIGHT_CUSTOM_DIR")/docker-compose.yml"
    compose_changed=0
    if [ -f "$GREENLIGHT_COMPOSE" ] \
        && ! grep -q 'custom/bbb-theme.js:/usr/src/app/public/bbb-theme.js' "$GREENLIGHT_COMPOSE"; then
        cp -a "$GREENLIGHT_COMPOSE" "$GREENLIGHT_COMPOSE.bak-theme"
        sed -i '/custom\/video-button.js:\/usr\/src\/app\/public\/video-button.js/a\      - ./custom/bbb-theme.js:/usr/src/app/public/bbb-theme.js\n      - ./custom/bbb-theme.css:/usr/src/app/public/bbb-theme.css' \
            "$GREENLIGHT_COMPOSE"
        compose_changed=1
    fi
    if [ -f "$GREENLIGHT_COMPOSE" ] \
        && ! grep -q 'custom/bbb-admin-extras.js:/usr/src/app/public/bbb-admin-extras.js' "$GREENLIGHT_COMPOSE"; then
        sed -i '/custom\/bbb-theme.css:\/usr\/src\/app\/public\/bbb-theme.css/a\      - ./custom/bbb-admin-extras.js:/usr/src/app/public/bbb-admin-extras.js' \
            "$GREENLIGHT_COMPOSE"
        compose_changed=1
    fi
    if command -v docker >/dev/null 2>&1; then
        if [ "$compose_changed" -eq 1 ]; then
            docker compose -f "$GREENLIGHT_COMPOSE" up -d greenlight-v3 >/dev/null 2>&1 || true
        fi
        docker restart greenlight-v3 >/dev/null 2>&1 || true
    fi
fi

install -d -o "$BBB_USER" -g "$BBB_USER" -m 775 \
    /var/bigbluebutton/bbb-custom-work \
    /var/bigbluebutton/bbb-custom-originals \
    /var/bigbluebutton/bbb-custom-state \
    /var/bigbluebutton/bbb-custom-status \
    /var/bigbluebutton/bbb-custom-retry \
    /var/bigbluebutton/bbb-custom-favicon \
    /home/bigbluebutton/bbb-dl-broken

if [ ! -e /etc/cron.daily/cleanup-bbb-deleted ]; then
    ln -s /usr/local/bin/cleanup-bbb-deleted.sh /etc/cron.daily/cleanup-bbb-deleted
fi
if [ ! -f /etc/cron.d/cleanup-bbb-old-recordings ] \
    && ! crontab -l 2>/dev/null | grep -q 'cleanup-bbb-old-recordings'; then
    install -m 644 "$PROJECT_DIR/config/cleanup-bbb-old-recordings.cron" \
        /etc/cron.d/cleanup-bbb-old-recordings
fi

systemctl daemon-reload
nginx -t
systemctl reload nginx
systemctl enable --now bbb-dl.path bbb-dl.timer
systemctl enable --now bbb-idle-watchdog.service
systemctl enable --now bbb-custom-status.service
systemctl enable --now bbb-custom-retry-api.service
systemctl disable --now bbb-custom-retry.timer >/dev/null 2>&1 || true
rm -f /etc/systemd/system/bbb-custom-retry.timer
systemctl enable --now bbb-custom-retry.service
systemctl enable --now bbb-custom-admin-api.service
systemctl enable bbb-custom-backfill.service

echo
echo "Installation complete."
echo "Playback base URL: $BASE_URL"
echo "New recordings will be rendered automatically."
echo "Inspect the log with: journalctl -u bbb-dl.service -f"
echo "Backfill existing recordings with:"
echo "  sudo -u $BBB_USER /usr/local/bin/backfill-bbb-custom-render.sh"

if [ "$DO_BACKFILL" -eq 1 ]; then
    echo "Starting backfill in the background..."
    runuser -u "$BBB_USER" -- bash -c \
        'nohup /usr/local/bin/backfill-bbb-custom-render.sh >/tmp/bbb-custom-backfill.out 2>&1 &'
fi
