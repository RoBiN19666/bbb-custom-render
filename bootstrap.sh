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
    : "${BBB_EMAIL:?Set BBB_EMAIL=admin@example.com for Let's Encrypt}"
    BBB_VERSION="${BBB_VERSION:-noble-400}"
    echo "Installing base BigBlueButton $BBB_VERSION on $BBB_HOSTNAME"
    wget -qO /tmp/bbb-install.sh \
        https://raw.githubusercontent.com/bigbluebutton/bbb-install/v4.0.x-release/bbb-install.sh
    bash /tmp/bbb-install.sh -w -g -v "$BBB_VERSION" \
        -s "$BBB_HOSTNAME" -e "$BBB_EMAIL"
fi

exec bash "$PROJECT_DIR/install.sh" "$@"
