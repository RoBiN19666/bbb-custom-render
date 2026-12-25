#!/bin/bash

# Wait for retry requests instead of waking systemd every 30 seconds.

set -u

RETRY_DIR="/var/bigbluebutton/bbb-custom-retry"

while true; do
    if compgen -G "$RETRY_DIR/*.request" >/dev/null 2>&1; then
        /usr/local/bin/run-bbb-custom-retry.sh || true
    fi
    sleep 5
done
