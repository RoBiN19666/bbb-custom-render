#!/bin/bash

# Optional first-run helper: install base BigBlueButton 4.0 on a fresh Ubuntu
# 24.04 host, then apply the custom overlay from this repository.
#
# The base BBB installer still needs internet access (and therefore VPN in
# regions where the BBB package/Elasticsearch infrastructure is unreachable).

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ "$(id -u)" -ne 0 ]; then
    echo "Run as root: sudo bash bootstrap.sh" >&2
    exit 1
fi

if ! command -v bbb-conf >/dev/null 2>&1; then
    : "${BBB_HOSTNAME:?Set BBB_HOSTNAME=meet.example.com (also DNS must point here)}"
    : "${BBB_EMAIL:?Set BBB_EMAIL=admin@example.com for Let us Encrypt}"
    BBB_VERSION="${BBB_VERSION:-noble-400}"
    BBB_INSTALL_COMMIT="${BBB_INSTALL_COMMIT:-3e5473675f054f0b31c8fa613c6c6b69f3502161}"
    BBB_INSTALL_SHA256="${BBB_INSTALL_SHA256:-9f376b7c0a95b589ac2810fc310c0ceacbb0c63d014925293095f368fbe6b411}"
    BBB_INSTALL_URL="${BBB_INSTALL_URL:-https://raw.githubusercontent.com/bigbluebutton/bbb-install/${BBB_INSTALL_COMMIT}/bbb-install.sh}"
    echo "Installing base BigBlueButton $BBB_VERSION on $BBB_HOSTNAME"
    installer_dir=$(mktemp -d)
    chmod 700 "$installer_dir"
    trap 'rm -rf "$installer_dir"' EXIT
    installer="$installer_dir/bbb-install.sh"
    wget -qO "$installer" "$BBB_INSTALL_URL"
    actual_sha256=$(sha256sum "$installer" | awk '{print $1}')
    if [ "$actual_sha256" != "$BBB_INSTALL_SHA256" ]; then
        echo "bbb-install.sh checksum mismatch; refusing to run it." >&2
        echo "expected: $BBB_INSTALL_SHA256" >&2
        echo "actual:   $actual_sha256" >&2
        exit 1
    fi
    bash "$installer" -w -g -v "$BBB_VERSION" \
        -s "$BBB_HOSTNAME" -e "$BBB_EMAIL"
fi

exec bash "$PROJECT_DIR/install.sh" "$@"
