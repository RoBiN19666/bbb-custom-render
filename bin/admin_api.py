#!/usr/bin/env python3
"""Loopback admin API for server status, render limits, cleanup and favicon."""

import base64
import binascii
import io
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import admin_auth
from PIL import Image


STATUS_DIR = "/var/bigbluebutton/bbb-custom-status"
SETTINGS_DIR = "/etc/bbb-custom-render"
SETTINGS_FILE = os.path.join(SETTINGS_DIR, "admin-settings.json")
RETENTION_FILE = os.path.join(SETTINGS_DIR, "retention.conf")
FAVICON_DIR = "/var/lib/bbb-custom"
FAVICON_FILE = os.path.join(FAVICON_DIR, "favicon.ico")
MAX_FAVICON_BYTES = 4 * 1024 * 1024
MAX_FAVICON_PIXELS = 16_000_000
FAVICON_FORMATS = {"PNG", "JPEG", "WEBP", "ICO"}
Image.MAX_IMAGE_PIXELS = MAX_FAVICON_PIXELS * 2

HISTORY_LIMIT = 60
HISTORY_INTERVAL = 5.0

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
    "custom-retry": ["journalctl", "-u", "bbb-custom-retry.service"],
}

LOG_FILES = {
    "cleanup-old": "/var/log/bbb-old-recordings-cleanup.log",
    "cleanup-trash": "/var/log/bbb-cleanup.log",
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


def history_sample():
    memory = meminfo()
    total_memory = memory.get("MemTotal", 0)
    available_memory = memory.get("MemAvailable", 0)
    return {
        "timestamp": round(time.time(), 3),
        "cpu_usage_percent": cpu_sample(),
        "memory_percent": (
            round(100.0 * (total_memory - available_memory) / total_memory, 1)
            if total_memory else 0.0
        ),
    }


class SystemHistory:
    """Small in-memory ring of host CPU/RAM samples for the admin sparklines."""

    def __init__(self, limit=HISTORY_LIMIT, interval=HISTORY_INTERVAL, sampler=None):
        self._samples = deque(maxlen=limit)
        self._lock = threading.Lock()
        self._interval = max(0.1, float(interval))
        self._sampler = sampler or history_sample
        self._thread = None

    def sample_now(self):
        sample = self._sampler()
        with self._lock:
            self._samples.append(sample)
        return sample

    def snapshot(self):
        with self._lock:
            return list(self._samples)

    def start(self):
        if self._thread is not None:
            return
        try:
            self.sample_now()
        except Exception as error:
            print("system history initial sample failed: %s" % error, flush=True)
        self._thread = threading.Thread(
            target=self._run,
            name="bbb-system-history",
            daemon=True,
        )
        self._thread.start()

    def _run(self):
        while True:
            time.sleep(self._interval)
            try:
                self.sample_now()
            except Exception as error:
                print("system history sample failed: %s" % error, flush=True)


SYSTEM_HISTORY = SystemHistory()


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
                "bbb-custom-retry.service",
                "bbb-custom-admin-api.service",
                "bbb-idle-watchdog.service",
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
    # Keep the two renderers inside the host's RAM, leaving a quarter for
    # BBB itself whenever that is possible.
    total_memory = max(1, int(ram_gb))
    reserve = max(1, int(ram_gb * 0.25))
    budget = max(1, total_memory - reserve)
    bbb_dl_memory = max(1, min(14, int(budget * 0.65)))
    backfill_memory = max(1, min(8, budget - bbb_dl_memory))
    if bbb_dl_memory + backfill_memory > total_memory:
        backfill_memory = max(1, total_memory - bbb_dl_memory)
    if bbb_dl_memory + backfill_memory > total_memory:
        bbb_dl_memory = max(1, total_memory - backfill_memory)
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
    temporary = RETENTION_FILE + ".tmp"
    with open(temporary, "w", encoding="utf-8") as output:
        output.write(
            "RECORDING_RETENTION_DAYS=%d\nTRASH_RETENTION_DAYS=%d\n"
            % (
                settings["retention"]["recordings_days"],
                settings["retention"]["trash_days"],
            )
        )
    os.chmod(temporary, 0o644)
    os.replace(temporary, RETENTION_FILE)


def tail_file(path, lines):
    try:
        with open(path, "rb") as source:
            source.seek(0, os.SEEK_END)
            position = source.tell()
            chunks = []
            newlines = 0
            while position > 0 and newlines <= lines:
                step = min(65536, position)
                position -= step
                source.seek(position)
                chunk = source.read(step)
                chunks.append(chunk)
                newlines += chunk.count(b"\n")
        data = b"".join(reversed(chunks))
        text = data.decode("utf-8", "replace")
        return "".join(text.splitlines(keepends=True)[-lines:])
    except OSError as error:
        return str(error)


def read_logs(name, lines):
    if name in LOG_FILES:
        return tail_file(LOG_FILES[name], lines)
    if name == "greenlight":
        command = ["docker", "logs", "--tail", str(lines), "greenlight-v3"]
    else:
        command = list(LOG_UNITS.get(name) or [])
        if not command:
            raise ValueError("Неизвестный журнал")
        command.extend(["-n", str(lines), "--no-pager", "--output=short-iso"])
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
        return admin_auth.authorize(cookie, "ManageSiteSettings")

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
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except (TypeError, ValueError):
            raise ValueError("Некорректный Content-Length")
        if length < 0 or length > 8 * 1024 * 1024:
            raise ValueError("Слишком большой запрос")
        raw = self.rfile.read(length) if length else b"{}"
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Ожидается JSON-объект")
        return payload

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
                    "history": SYSTEM_HISTORY.snapshot(),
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
                previous = load_settings()
                try:
                    apply_limits(settings)
                    write_retention(settings)
                    save_json(SETTINGS_FILE, settings)
                except Exception:
                    # Do not leave a half-applied configuration behind.
                    for action in (
                        lambda: apply_limits(previous),
                        lambda: write_retention(previous),
                        lambda: save_json(SETTINGS_FILE, previous),
                    ):
                        try:
                            action()
                        except Exception:
                            pass
                    raise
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
                if not isinstance(data, str):
                    raise ValueError("Некорректные данные изображения")
                if "," in data:
                    data = data.split(",", 1)[1]
                raw = base64.b64decode(data, validate=True)
                if not raw:
                    raise ValueError("Пустой файл")
                if len(raw) > MAX_FAVICON_BYTES:
                    raise ValueError("Файл больше 4 МБ")
                with Image.open(io.BytesIO(raw)) as opened:
                    if opened.format not in FAVICON_FORMATS:
                        raise ValueError("Неподдерживаемый формат изображения")
                    if opened.width * opened.height > MAX_FAVICON_PIXELS:
                        raise ValueError("Слишком большое изображение")
                    image = opened.convert("RGBA")
                side = max(image.size)
                square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
                square.paste(image, ((side - image.width) // 2, (side - image.height) // 2))
                square.thumbnail((256, 256), Image.LANCZOS)
                os.makedirs(FAVICON_DIR, mode=0o755, exist_ok=True)
                descriptor, temporary = tempfile.mkstemp(
                    prefix=".favicon-", suffix=".tmp", dir=FAVICON_DIR,
                )
                os.close(descriptor)
                try:
                    square.save(
                        temporary, format="ICO",
                        sizes=[
                            (16, 16), (32, 32), (48, 48),
                            (64, 64), (128, 128), (256, 256),
                        ],
                    )
                    os.chmod(temporary, 0o644)
                    os.replace(temporary, FAVICON_FILE)
                    os.chmod(FAVICON_FILE, 0o644)
                finally:
                    if os.path.exists(temporary):
                        os.unlink(temporary)
            except (
                ValueError, OSError, TypeError, binascii.Error,
                Image.DecompressionBombError,
            ) as error:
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
    os.makedirs(FAVICON_DIR, mode=0o755, exist_ok=True)
    if not os.path.isfile(SETTINGS_FILE):
        save_json(SETTINGS_FILE, deep_merge(DEFAULT_SETTINGS, {}))
    if not os.path.isfile(RETENTION_FILE):
        write_retention(load_settings())
    SYSTEM_HISTORY.start()
    server = ThreadingHTTPServer(("127.0.0.1", 8098), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
