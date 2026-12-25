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
GREENLIGHT_CUSTOM_DIR="${GREENLIGHT_CUSTOM_DIR:-/root/greenlight-v3/custom}"
GREENLIGHT_COMPOSE="$(dirname "$GREENLIGHT_CUSTOM_DIR")/docker-compose.yml"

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
chmod 700 "$BACKUP_DIR"
ln -sfn "$BACKUP_DIR" /root/bbb-custom-render-install-latest
: > "$BACKUP_DIR/MANIFEST.tsv"
backup_index=0

backup_item() {
    local source="$1"
    [ -e "$source" ] || return 0
    local name
    backup_index=$((backup_index + 1))
    name=$(printf '%04d_%s' "$backup_index" "$(basename "$source" | tr '/ ' '__')")
    if cp -a "$source" "$BACKUP_DIR/$name"; then
        printf '%s\t%s\n' "$source" "$name" >> "$BACKUP_DIR/MANIFEST.tsv"
    fi
}

echo "Backing up existing files to $BACKUP_DIR"
backup_item /usr/local/bin/run-bbb-dl.sh
backup_item /usr/local/bin/run-bbb-custom-render.sh
backup_item /usr/local/bin/backfill-bbb-custom-render.sh
backup_item /usr/local/bin/run-bbb-custom-retry.sh
backup_item /usr/local/bin/run-bbb-custom-retry-daemon.sh
backup_item /usr/local/bin/cleanup-bbb-deleted.sh
backup_item /usr/local/bin/cleanup-bbb-old-recordings.sh
backup_item /opt/bbb-custom
backup_item /etc/bbb-custom-render.conf
backup_item /etc/bbb-custom-render
backup_item /etc/systemd/system/bbb-dl.service
backup_item /etc/systemd/system/bbb-dl.path
backup_item /etc/systemd/system/bbb-dl.timer
backup_item /etc/systemd/system/bbb-idle-watchdog.service
backup_item /etc/systemd/system/bbb-custom-backfill.service
backup_item /etc/systemd/system/bbb-custom-status.service
backup_item /etc/systemd/system/bbb-custom-retry.service
backup_item /etc/systemd/system/bbb-custom-retry-api.service
backup_item /etc/systemd/system/bbb-custom-admin-api.service
backup_item /etc/systemd/system/bbb-custom-retry.timer
backup_item /etc/bigbluebutton/nginx/bbb-custom-status.nginx
backup_item /etc/cron.d/cleanup-bbb-old-recordings
backup_item /etc/cron.daily/cleanup-bbb-deleted
backup_item /etc/logrotate.d/bbb-custom-render
backup_item /etc/nginx/sites-available/bigbluebutton
backup_item /etc/nginx/sites-enabled/bigbluebutton
backup_item "$GREENLIGHT_CUSTOM_DIR"
backup_item "$GREENLIGHT_COMPOSE"
backup_item /var/lib/bbb-custom
backup_item /var/bigbluebutton/bbb-custom-favicon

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
install -m 755 "$PROJECT_DIR/renderers/render_chat.py" "$CUSTOM_DIR/render_chat.py"
install -m 755 "$PROJECT_DIR/renderers/render_timeline.py" "$CUSTOM_DIR/render_timeline.py"
install -m 755 "$PROJECT_DIR/renderers/render_status.py" "$CUSTOM_DIR/render_status.py"
install -m 644 "$PROJECT_DIR/renderers/tldraw_overlay.py" "$CUSTOM_DIR/tldraw_overlay.py"
install -m 644 "$PROJECT_DIR/renderers/render_annotations.mjs" "$CUSTOM_DIR/render_annotations.mjs"
install -m 755 "$PROJECT_DIR/renderers/activity_guard.py" "$CUSTOM_DIR/activity_guard.py"
install -m 755 "$PROJECT_DIR/bin/idle_watchdog.py" "$CUSTOM_DIR/idle_watchdog.py"
install -m 755 "$PROJECT_DIR/bin/status_watcher.py" "$CUSTOM_DIR/status_watcher.py"
install -m 755 "$PROJECT_DIR/bin/retry_api.py" "$CUSTOM_DIR/retry_api.py"
install -m 755 "$PROJECT_DIR/bin/admin_api.py" "$CUSTOM_DIR/admin_api.py"
install -m 755 "$PROJECT_DIR/bin/admin_auth.py" "$CUSTOM_DIR/admin_auth.py"
install -m 755 "$PROJECT_DIR/bin/run-bbb-dl.sh" /usr/local/bin/run-bbb-dl.sh
install -m 755 "$PROJECT_DIR/bin/run-bbb-custom-render.sh" /usr/local/bin/run-bbb-custom-render.sh
install -m 755 "$PROJECT_DIR/bin/backfill-bbb-custom-render.sh" /usr/local/bin/backfill-bbb-custom-render.sh
install -m 755 "$PROJECT_DIR/bin/run-bbb-custom-retry.sh" /usr/local/bin/run-bbb-custom-retry.sh
install -m 755 "$PROJECT_DIR/bin/run-bbb-custom-retry-daemon.sh" /usr/local/bin/run-bbb-custom-retry-daemon.sh
install -m 755 "$PROJECT_DIR/bin/cleanup-bbb-old-recordings.sh" /usr/local/bin/cleanup-bbb-old-recordings.sh
install -m 755 "$PROJECT_DIR/bin/cleanup-bbb-deleted.sh" /usr/local/bin/cleanup-bbb-deleted.sh

CONFIG_TMP="$(mktemp)"
if [ -f "$CONFIG_FILE" ]; then
    awk -v url="$BASE_URL" '
        BEGIN { written = 0 }
        /^BBB_BASE_URL=/ {
            if (!written) {
                print "BBB_BASE_URL=\"" url "\""
                written = 1
            }
            next
        }
        { print }
        END {
            if (!written) print "BBB_BASE_URL=\"" url "\""
        }
    ' "$CONFIG_FILE" > "$CONFIG_TMP"
else
    printf 'BBB_BASE_URL="%s"\n' "$BASE_URL" > "$CONFIG_TMP"
fi
install -m 644 -o root -g root "$CONFIG_TMP" "$CONFIG_FILE"
rm -f "$CONFIG_TMP"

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
# BigBlueButton often stores /var/bigbluebutton on a separate volume via a
# symlink.  Resolve it before nginx's strict disable_symlinks check, otherwise
# the status JSON files become unreachable.
BBB_STATUS_ROOT="$(readlink -f /var/bigbluebutton)"
if [ -n "$BBB_STATUS_ROOT" ] && [ "$BBB_STATUS_ROOT" != "/var/bigbluebutton" ]; then
    sed -i "s#root /var/bigbluebutton;#root ${BBB_STATUS_ROOT};#" \
        /etc/bigbluebutton/nginx/bbb-custom-status.nginx
fi
install -m 644 "$PROJECT_DIR/config/bbb-custom-render.logrotate" \
    /etc/logrotate.d/bbb-custom-render

# Remove the old nginx sub_filter injection that duplicated video-button.js
# on the HTTP site.  The layout tag is now the single injection point.
for site_config in /etc/nginx/sites-available/bigbluebutton \
    /etc/nginx/sites-enabled/bigbluebutton; do
    [ -f "$site_config" ] || continue
    if grep -qF "sub_filter '</body>' '<script src=\"/video-button.js\"></script></body>';" "$site_config"; then
        sed -i "\#sub_filter '</body>' '<script src=\"/video-button.js\"></script></body>';#d" "$site_config"
        if ! grep -q 'sub_filter ' "$site_config"; then
            sed -i '/sub_filter_once on;/d' "$site_config"
        fi
    fi
done

file_version() {
    sha256sum "$1" | cut -c1-12
}
upsert_script_tag() {
    local layout="$1"
    local source="$2"
    local version="$3"
    if grep -qF "src=\"$source" "$layout"; then
        sed -i -E "s#src=\"${source}(\\?v=[^\"]*)?\"#src=\"${source}?v=${version}\"#g" "$layout"
    else
        sed -i "s#</head>#    <script src=\"${source}?v=${version}\"></script>\\n  </head>#" "$layout"
    fi
}
upsert_style_tag() {
    local layout="$1"
    local source="$2"
    local version="$3"
    if grep -qF "href=\"$source" "$layout"; then
        sed -i -E "s#href=\"${source}(\\?v=[^\"]*)?\"#href=\"${source}?v=${version}\"#g" "$layout"
    else
        sed -i "s#</head>#    <link rel=\"stylesheet\" href=\"${source}?v=${version}\">\\n  </head>#" "$layout"
    fi
}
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
    GREENLIGHT_LAYOUT="$GREENLIGHT_CUSTOM_DIR/application.html.erb"
    if [ ! -f "$GREENLIGHT_LAYOUT" ]; then
        install -m 644 "$PROJECT_DIR/greenlight/application.html.erb" \
            "$GREENLIGHT_LAYOUT"
    fi
    if grep -q '^<html>$' "$GREENLIGHT_LAYOUT"; then
        sed -i 's#^<html>#<html lang="<%= I18n.locale %>">#' "$GREENLIGHT_LAYOUT"
    fi
    if grep -q '<title>BigGoldButton ZSFond</title>' "$GREENLIGHT_LAYOUT"; then
        sed -i 's#<title>BigGoldButton ZSFond</title>#<title><%= page_title %></title>#' \
            "$GREENLIGHT_LAYOUT"
    fi
    if [ ! -f "$GREENLIGHT_LAYOUT.bak-video-status" ]; then
        cp -a "$GREENLIGHT_LAYOUT" "$GREENLIGHT_LAYOUT.bak-video-status"
    fi
    # Recompute every cache-busting query on every install.  Existing tags
    # previously kept their old ?v= value forever.
    upsert_script_tag "$GREENLIGHT_LAYOUT" "/bbb-theme.js" \
        "$(file_version "$GREENLIGHT_CUSTOM_DIR/bbb-theme.js")"
    upsert_style_tag "$GREENLIGHT_LAYOUT" "/bbb-theme.css" \
        "$(file_version "$GREENLIGHT_CUSTOM_DIR/bbb-theme.css")"
    upsert_script_tag "$GREENLIGHT_LAYOUT" "/video-button.js" \
        "$(file_version "$GREENLIGHT_CUSTOM_DIR/video-button.js")"
    upsert_script_tag "$GREENLIGHT_LAYOUT" "/bbb-admin-extras.js" \
        "$(file_version "$GREENLIGHT_CUSTOM_DIR/bbb-admin-extras.js")"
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
    /home/bigbluebutton/bbb-dl-broken

install -d -o root -g root -m 755 /var/lib/bbb-custom
if [ -f /var/bigbluebutton/bbb-custom-favicon/favicon.ico ] \
    && [ ! -f /var/lib/bbb-custom/favicon.ico ]; then
    install -m 644 -o root -g root \
        /var/bigbluebutton/bbb-custom-favicon/favicon.ico \
        /var/lib/bbb-custom/favicon.ico
fi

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
systemctl restart bbb-dl.path bbb-dl.timer
systemctl disable --now bbb-custom-retry.timer >/dev/null 2>&1 || true
rm -f /etc/systemd/system/bbb-custom-retry.timer
systemctl enable bbb-idle-watchdog.service \
    bbb-custom-status.service \
    bbb-custom-retry-api.service \
    bbb-custom-retry.service \
    bbb-custom-admin-api.service
# enable --now is a no-op for units that are already active, so restart the
# long-running daemons explicitly to load the new files.  bbb-dl.service is
# deliberately not restarted: it is a oneshot that may be rendering.
systemctl restart \
    bbb-idle-watchdog.service \
    bbb-custom-status.service \
    bbb-custom-retry-api.service \
    bbb-custom-retry.service \
    bbb-custom-admin-api.service
systemctl enable bbb-custom-backfill.service

echo
echo "Installation complete."
echo "Playback base URL: $BASE_URL"
echo "New recordings will be rendered automatically."
echo "Inspect the log with: journalctl -u bbb-dl.service -f"
echo "Backfill existing recordings with:"
echo "  sudo systemctl start bbb-custom-backfill.service"

if [ "$DO_BACKFILL" -eq 1 ]; then
    echo "Starting backfill through systemd (with resource limits)..."
    systemctl start --no-block bbb-custom-backfill.service
fi
