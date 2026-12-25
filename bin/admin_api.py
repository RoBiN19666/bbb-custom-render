#!/usr/bin/env python3
"""Loopback admin API for server status, render limits, cleanup and favicon."""

import base64
import io
import json
import os
import re
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from PIL import Image


STATUS_DIR = "/var/bigbluebutton/bbb-custom-status"
SETTINGS_DIR = "/etc/bbb-custom-render"
SETTINGS_FILE = os.path.join(SETTINGS_DIR, "admin-settings.json")
RETENTION_FILE = os.path.join(SETTINGS_DIR, "retention.conf")
FAVICON_DIR = "/var/bigbluebutton/bbb-custom-favicon"
FAVICON_FILE = os.path.join(FAVICON_DIR, "favicon.ico")
GREENLIGHT_SESSION_URL = "http://127.0.0.1:5050/api/v1/sessions.json"

DEFAULT_SETTINGS = {
    "render": {
        "mode": "manual",
        "bbb_dl": {"cpu_cores": 1, "memory_gb": 14},
        "backfill": {"cpu_cores": 4, "memory_gb": 6},
    },
    "retention": {
        "recordings_days": 90,
        "trash_days": 30,
    },
}

LOG_UNITS = {
    "bbb-dl": ["journalctl", "-u", "bbb-dl.service"],
    "backfill": ["journalctl", "-u", "bbb-custom-backfill.service"],
    "status": ["journalctl", "-u", "bbb-custom-status.service"],
    "retry": ["journalctl", "-u", "bbb-custom-retry.service"],
    "retry-api": ["journalctl", "-u", "bbb-custom-retry-api.service"],
    "admin-api": ["journalctl", "-u", "bbb-custom-admin-api.service"],
    "bbb-web": ["journalctl", "-u", "bbb-web.service"],
    "nginx": ["journalctl", "-u", "nginx.service"],
    "greenlight": ["docker", "logs", "--tail"],
    "cleanup-old": [],
    "cleanup-trash": [],
    "custom-retry": [],
}

LOG_FILES = {
    "cleanup-old": "/var/log/bbb-old-recordings-cleanup.log",
    "cleanup-trash": "/var/log/bbb-cleanup.log",
    "retry": "/home/bigbluebutton/bbb-custom-retry.log",
    "custom-retry": "/home/bigbluebutton/bbb-custom-retry.log",
}


def deep_merge(base, override):
    result = json.loads(json.dumps(base))
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def load_settings():
    if not os.path.isfile(SETTINGS_FILE):
        return deep_merge(DEFAULT_SETTINGS, {})
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as source:
            return deep_merge(DEFAULT_SETTINGS, json.load(source))
    except (OSError, ValueError):
        return deep_merge(DEFAULT_SETTINGS, {})


def save_json(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as output:
        json.dump(payload, output, ensure_ascii=False, indent=2)
    os.replace(temporary, path)


def meminfo():
    values = {}
    with open("/proc/meminfo", encoding="utf-8") as source:
        for line in source:
            if ":" in line:
                key, value = line.split(":", 1)
                values[key] = int(value.strip().split()[0]) * 1024
    return values


def cpu_sample():
    def read():
        with open("/proc/stat", encoding="utf-8") as source:
            parts = source.readline().split()
        numbers = [int(value) for value in parts[1:]]
        total = sum(numbers)
        idle = numbers[3] + (numbers[4] if len(numbers) > 4 else 0)
        return total, idle

    first_total, first_idle = read()
    time.sleep(0.15)
    second_total, second_idle = read()
    total_delta = second_total - first_total
    idle_delta = second_idle - first_idle
    if total_delta <= 0:
        return 0.0
    return round(100.0 * (1.0 - idle_delta / total_delta), 1)


def service_state(unit):
    try:
        result = subprocess.run(
            ["systemctl", "is-active", unit],
            capture_output=True, text=True, timeout=3,
        )
        return result.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def disk_info(path):
    usage = shutil.disk_usage(path)
    return {
        "path": path,
        "total_gb": round(usage.total / 1024 ** 3, 1),
        "used_gb": round(usage.used / 1024 ** 3, 1),
        "free_gb": round(usage.free / 1024 ** 3, 1),
        "percent": round(100.0 * usage.used / usage.total, 1),
    }


def system_info():
    memory = meminfo()
    total_memory = memory.get("MemTotal", 0)
    available_memory = memory.get("MemAvailable", 0)
    used_memory = total_memory - available_memory
    try:
        with open("/proc/uptime", encoding="utf-8") as source:
            uptime = float(source.readline().split()[0])
    except (OSError, ValueError):
        uptime = 0
    try:
        load = list(os.getloadavg())
    except OSError:
        load = [0, 0, 0]
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as source:
            cpu_model = next(
                (line.split(":", 1)[1].strip()
                 for line in source if line.startswith("model name")),
                "unknown",
            )
    except OSError:
        cpu_model = "unknown"
    return {
        "hostname": socket.gethostname(),
        "cpu_model": cpu_model,
        "cpu_cores": os.cpu_count() or 1,
        "cpu_load": [round(value, 2) for value in load],
        "cpu_usage_percent": cpu_sample(),
        "memory_total_gb": round(total_memory / 1024 ** 3, 1),
        "memory_used_gb": round(used_memory / 1024 ** 3, 1),
        "memory_available_gb": round(available_memory / 1024 ** 3, 1),
        "memory_percent": round(100.0 * used_memory / total_memory, 1) if total_memory else 0,
        "disk": disk_info("/var/bigbluebutton"),
        "uptime_seconds": round(uptime),
        "services": {
            unit: service_state(unit)
            for unit in (
                "bbb-web",
                "bbb-html5",
                "bbb-dl.service",
                "bbb-custom-backfill.service",
                "bbb-custom-status.service",
                "bbb-custom-retry-api.service",
                "bbb-custom-retry.timer",
                "nginx",
            )
        },
    }


def queue_info():
    try:
        with open(os.path.join(STATUS_DIR, "queue.json"), encoding="utf-8") as source:
            return json.load(source)
    except (OSError, ValueError):
        return {}


def auto_limits(cores, ram_gb):
    bbb_dl_cores = max(1, min(2, max(1, cores // 8)))
    backfill_cores = max(1, min(8, max(1, cores // 4)))
    bbb_dl_memory = max(2, min(14, int(ram_gb * 0.5)))
    backfill_memory = max(2, min(8, int(ram_gb * 0.25)))
    return {
        "bbb_dl": {"cpu_cores": bbb_dl_cores, "memory_gb": bbb_dl_memory},
        "backfill": {"cpu_cores": backfill_cores, "memory_gb": backfill_memory},
    }


def validate_settings(payload, system):
    render = payload.get("render") or {}
    retention = payload.get("retention") or {}
    mode = render.get("mode", "manual")
    if mode not in ("manual", "auto"):
        raise ValueError("Режим должен быть manual или auto")

    cores = int(system["cpu_cores"])
    memory = max(1, int(system["memory_total_gb"]))

    def limits(section, name):
        try:
            cpu = int(section.get("cpu_cores"))
            ram = int(section.get("memory_gb"))
        except (TypeError, ValueError):
            raise ValueError("Некорректные значения CPU/RAM")
        if not 1 <= cpu <= cores:
            raise ValueError("CPU для %s должно быть от 1 до %d" % (name, cores))
        if not 1 <= ram <= memory:
            raise ValueError("RAM для %s должна быть от 1 до %d ГБ" % (name, memory))
        return {"cpu_cores": cpu, "memory_gb": ram}

    bbb_dl = limits(render.get("bbb_dl") or {}, "bbb-dl")
    backfill = limits(render.get("backfill") or {}, "фонового рендера")
    try:
        recordings_days = int(retention.get("recordings_days"))
        trash_days = int(retention.get("trash_days"))
    except (TypeError, ValueError):
        raise ValueError("Некорректные сроки хранения")
    if not 1 <= recordings_days <= 3650:
        raise ValueError("Срок хранения записей должен быть от 1 до 3650 дней")
    if not 1 <= trash_days <= 3650:
        raise ValueError("Срок хранения корзины должен быть от 1 до 3650 дней")

    return {
        "render": {
            "mode": mode,
            "bbb_dl": bbb_dl,
            "backfill": backfill,
        },
        "retention": {
            "recordings_days": recordings_days,
            "trash_days": trash_days,
        },
    }


def apply_limits(settings):
    for unit, values in (
        ("bbb-dl.service", settings["render"]["bbb_dl"]),
        ("bbb-custom-backfill.service", settings["render"]["backfill"]),
    ):
        subprocess.run(
            [
                "systemctl", "set-property", unit,
                "CPUQuota=%d%%" % (values["cpu_cores"] * 100),
                "MemoryMax=%dG" % values["memory_gb"],
            ],
            check=True, capture_output=True, text=True, timeout=10,
        )


def write_retention(settings):
    os.makedirs(SETTINGS_DIR, exist_ok=True)
    with open(RETENTION_FILE, "w", encoding="utf-8") as output:
        output.write(
            "RECORDING_RETENTION_DAYS=%d\nTRASH_RETENTION_DAYS=%d\n"
            % (
                settings["retention"]["recordings_days"],
                settings["retention"]["trash_days"],
            )
        )
    os.chmod(RETENTION_FILE, 0o644)


def tail_file(path, lines):
    try:
        with open(path, encoding="utf-8", errors="replace") as source:
            content = source.readlines()
        return "".join(content[-lines:])
    except OSError as error:
        return str(error)


def read_logs(name, lines):
    if name in LOG_FILES:
        return tail_file(LOG_FILES[name], lines)
    if name == "greenlight":
        command = ["docker", "logs", "--tail", str(lines), "greenlight-v3"]
    else:
        command = LOG_UNITS.get(name)
        if not command:
            raise ValueError("Неизвестный журнал")
        command += ["-n", str(lines), "--no-pager", "--output=short-iso"]
    result = subprocess.run(
        command, capture_output=True, text=True, timeout=10,
        errors="replace",
    )
    return (result.stdout + result.stderr)[-100000:]


class Handler(BaseHTTPRequestHandler):
    server_version = "BBBCustomAdmin/1.0"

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
        allowed = str(permissions.get("ManageSiteSettings", "")).lower() == "true"
        if not allowed and user.get("super_admin") is True:
            allowed = True
        if not allowed:
            return False, "Недостаточно прав"
        return True, ""

    def _authorized(self, write=False):
        if write and self.headers.get("X-BBB-Admin") != "1":
            self._json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "bad request"})
            return False
        allowed, error = self._signed_in_admin()
        if allowed:
            return True
        status = HTTPStatus.UNAUTHORIZED if "вход" in error else HTTPStatus.FORBIDDEN
        self._json(status, {"ok": False, "error": error})
        return False

    def _payload(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length > 5 * 1024 * 1024:
            raise ValueError("Слишком большой запрос")
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self._json(HTTPStatus.OK, {"ok": True})
            return
        if not self._authorized():
            return
        if parsed.path == "/stats":
            self._json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "system": system_info(),
                    "queue": queue_info(),
                    "settings": load_settings(),
                },
            )
            return
        if parsed.path == "/settings":
            system = system_info()
            settings = load_settings()
            self._json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "settings": settings,
                    "recommended": auto_limits(
                        system["cpu_cores"], system["memory_total_gb"]
                    ),
                    "system": system,
                },
            )
            return
        if parsed.path == "/logs":
            query = parse_qs(parsed.query)
            name = (query.get("unit") or ["bbb-dl"])[0]
            try:
                lines = max(20, min(1000, int((query.get("lines") or ["250"])[0])))
            except ValueError:
                lines = 250
            try:
                content = read_logs(name, lines)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(error)})
                return
            self._json(HTTPStatus.OK, {"ok": True, "unit": name, "text": content})
            return
        self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/settings":
            if not self._authorized(write=True):
                return
            try:
                incoming = self._payload()
                system = system_info()
                render = incoming.get("render") or {}
                if render.get("mode") == "auto":
                    recommended = auto_limits(
                        system["cpu_cores"], system["memory_total_gb"]
                    )
                    render = {
                        "mode": "auto",
                        "bbb_dl": recommended["bbb_dl"],
                        "backfill": recommended["backfill"],
                    }
                    incoming["render"] = render
                settings = validate_settings(incoming, system)
                apply_limits(settings)
                write_retention(settings)
                save_json(SETTINGS_FILE, settings)
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(error)})
                return
            self._json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "settings": settings,
                    "recommended": auto_limits(
                        system["cpu_cores"], system["memory_total_gb"]
                    ),
                },
            )
            return
        if path == "/favicon":
            if not self._authorized(write=True):
                return
            try:
                payload = self._payload()
                data = payload.get("data", "")
                if "," in data:
                    data = data.split(",", 1)[1]
                raw = base64.b64decode(data, validate=True)
                if len(raw) > 4 * 1024 * 1024:
                    raise ValueError("Файл больше 4 МБ")
                image = Image.open(io.BytesIO(raw)).convert("RGBA")
                side = max(image.size)
                square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
                square.paste(image, ((side - image.width) // 2, (side - image.height) // 2))
                square.thumbnail((256, 256), Image.LANCZOS)
                os.makedirs(FAVICON_DIR, exist_ok=True)
                temporary = FAVICON_FILE + ".tmp"
                square.save(
                    temporary, format="ICO",
                    sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
                )
                os.replace(temporary, FAVICON_FILE)
                os.chmod(FAVICON_FILE, 0o644)
            except (ValueError, OSError, TypeError) as error:
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(error)})
                return
            self._json(
                HTTPStatus.OK,
                {"ok": True, "url": "/favicon.ico?v=%d" % int(time.time())},
            )
            return
        self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})

    def do_DELETE(self):
        if urlparse(self.path).path != "/favicon":
            self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})
            return
        if not self._authorized(write=True):
            return
        try:
            os.remove(FAVICON_FILE)
        except FileNotFoundError:
            pass
        except OSError as error:
            self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(error)})
            return
        self._json(HTTPStatus.OK, {"ok": True, "url": "/favicon.ico"})

    def log_message(self, format, *args):
        print("%s - %s" % (self.address_string(), format % args), flush=True)


def main():
    os.makedirs(STATUS_DIR, exist_ok=True)
    os.makedirs(SETTINGS_DIR, exist_ok=True)
    os.makedirs(FAVICON_DIR, exist_ok=True)
    if not os.path.isfile(SETTINGS_FILE):
        save_json(SETTINGS_FILE, deep_merge(DEFAULT_SETTINGS, {}))
    if not os.path.isfile(RETENTION_FILE):
        write_retention(load_settings())
    server = ThreadingHTTPServer(("127.0.0.1", 8098), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
