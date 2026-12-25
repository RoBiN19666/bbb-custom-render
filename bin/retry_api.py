#!/usr/bin/env python3
"""Small loopback API for queuing failed custom renders for another attempt."""

import json
import os
import re
import time
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from render_status import write_status


STATUS_DIR = "/var/bigbluebutton/bbb-custom-status"
RETRY_DIR = "/var/bigbluebutton/bbb-custom-retry"
GREENLIGHT_SESSION_URL = "http://127.0.0.1:5050/api/v1/sessions.json"
RECORDING_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{20,}$")


class Handler(BaseHTTPRequestHandler):
    server_version = "BBBCustomRetry/1.0"

    def _json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _signed_in_admin(self):
        cookie = self.headers.get("Cookie", "")
        if not cookie:
            return False, "Требуется вход в Greenlight"

        request = urllib.request.Request(
            GREENLIGHT_SESSION_URL,
            headers={
                "Cookie": cookie,
                "Accept": "application/json",
                "Host": self.headers.get("Host", "big.zsfond.ru"),
                "X-Forwarded-Proto": "https",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (OSError, ValueError, urllib.error.URLError):
            return False, "Greenlight недоступен"

        user = payload.get("data") or {}
        if user.get("signed_in") is not True:
            return False, "Требуется вход в Greenlight"
        permissions = user.get("permissions") or {}
        allowed = str(permissions.get("ManageRecordings", "")).lower() == "true"
        if not allowed and user.get("super_admin") is True:
            allowed = True
        if not allowed:
            return False, "Недостаточно прав"
        return True, ""

    def do_GET(self):
        if urlparse(self.path).path == "/health":
            self._json(HTTPStatus.OK, {"ok": True})
            return
        self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        match = re.match(r"^/retry/([a-zA-Z0-9_-]+)$", path)
        if not match:
            self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})
            return
        if self.headers.get("X-BBB-Retry") != "1":
            self._json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "bad request"})
            return

        recording_id = match.group(1)
        if not RECORDING_ID_RE.match(recording_id):
            self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "bad recording id"})
            return

        allowed, error = self._signed_in_admin()
        if not allowed:
            status = HTTPStatus.UNAUTHORIZED if "вход" in error else HTTPStatus.FORBIDDEN
            self._json(status, {"ok": False, "error": error})
            return

        status_path = os.path.join(STATUS_DIR, recording_id + ".json")
        try:
            with open(status_path, encoding="utf-8") as source:
                recording_status = json.load(source)
        except (OSError, ValueError):
            self._json(
                HTTPStatus.NOT_FOUND,
                {"ok": False, "error": "Статус записи не найден"},
            )
            return

        if recording_status.get("state") != "failed":
            self._json(
                HTTPStatus.CONFLICT,
                {"ok": False, "error": "Перезапуск доступен только для ошибки"},
            )
            return

        os.makedirs(RETRY_DIR, exist_ok=True)
        request_path = os.path.join(RETRY_DIR, recording_id + ".request")
        temporary = request_path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as output:
            json.dump(
                {"recording": recording_id, "requested": time.time()},
                output,
                ensure_ascii=False,
            )
        os.replace(temporary, request_path)
        os.chmod(request_path, 0o644)
        write_status(
            status_path,
            recording_id,
            "queued",
            0,
            "Перезапуск рендера",
            "Ожидает повтора",
        )
        self._json(HTTPStatus.ACCEPTED, {"ok": True, "queued": True})

    def log_message(self, format, *args):
        # Keep the systemd log concise.
        print("%s - %s" % (self.address_string(), format % args), flush=True)


def main():
    os.makedirs(RETRY_DIR, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", 8099), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
