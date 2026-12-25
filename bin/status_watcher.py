#!/usr/bin/env python3
"""Expose the current custom-render queue for the Greenlight admin UI.

Per-recording status files are written by the renderers. This watcher adds
the missing source-download state for the active bbb-dl process and writes a
small aggregate queue.json used by the admin download button.
"""

import glob
import json
import os
import re
import time

import render_status


STATUS_DIR = "/var/bigbluebutton/bbb-custom-status"
QUEUE_FILE = os.path.join(STATUS_DIR, "queue.json")


def active_bbbdl_recording():
    for path in glob.glob("/proc/[0-9]*/cmdline"):
        try:
            with open(path, "rb") as source:
                parts = [
                    part.decode("utf-8", "ignore")
                    for part in source.read().split(b"\0") if part
                ]
        except OSError:
            continue
        if not any(part.endswith("/bbb-dl") or part == "bbb-dl" for part in parts):
            continue
        try:
            index = parts.index("-od")
            return os.path.basename(parts[index + 1].rstrip("/"))
        except (ValueError, IndexError):
            continue
    return None


def process_start_epoch(pid):
    try:
        with open("/proc/%s/stat" % pid, encoding="utf-8", errors="ignore") as source:
            fields = source.read().rsplit(")", 1)[1].split()
        start_ticks = int(fields[19])
        boot_time = None
        with open("/proc/stat", encoding="utf-8") as source:
            for line in source:
                if line.startswith("btime "):
                    boot_time = int(line.split()[1])
                    break
        if boot_time is None:
            return 0
        return boot_time + start_ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return 0


def active_render_process():
    for path in glob.glob("/proc/[0-9]*/cmdline"):
        try:
            with open(path, "rb") as source:
                parts = [
                    part.decode("utf-8", "ignore")
                    for part in source.read().split(b"\0") if part
                ]
        except OSError:
            continue
        if not any(part.endswith("/run-bbb-custom-render.sh") for part in parts):
            continue
        recording = next(
            (part for part in parts if re.match(r"^[A-Fa-f0-9]{40,}-\d{10,}$", part)),
            None,
        )
        if recording:
            return recording, process_start_epoch(path.split("/")[2])
    return None, None


def read_statuses():
    result = []
    for path in glob.glob(os.path.join(STATUS_DIR, "*.json")):
        if os.path.basename(path) == "queue.json":
            continue
        try:
            with open(path, encoding="utf-8") as source:
                data = json.load(source)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            result.append(data)
    return result


def write_queue(statuses):
    counts = {
        "done": 0,
        "queued": 0,
        "processing": 0,
        "failed": 0,
        "skipped": 0,
    }
    active = None
    for status in statuses:
        state = status.get("state", "")
        if state in ("source", "render", "encoding"):
            counts["processing"] += 1
            if active is None or status.get("updated", 0) > active.get("updated", 0):
                active = status
        elif state in counts:
            counts[state] += 1
    payload = {
        "updated": time.time(),
        "total": sum(counts.values()),
        **counts,
        "active": (
            {
                "recording": active.get("recording", ""),
                "state": active.get("state", ""),
                "stage": active.get("stage", ""),
                "percent": active.get("percent", 0),
                "started": active.get("started", 0),
            }
            if active else None
        ),
    }
    temporary = QUEUE_FILE + ".tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as output:
            json.dump(payload, output, ensure_ascii=False)
        os.replace(temporary, QUEUE_FILE)
        os.chmod(QUEUE_FILE, 0o644)
    except OSError:
        pass


def main():
    os.makedirs(STATUS_DIR, exist_ok=True)
    while True:
        try:
            recording = active_bbbdl_recording()
            statuses = read_statuses()
            if recording:
                current = next(
                    (item for item in statuses if item.get("recording") == recording),
                    None,
                )
                if current is None or current.get("state") in ("queued", "source"):
                    render_status.write_status(
                        os.path.join(STATUS_DIR, recording + ".json"),
                        recording,
                        "source",
                        0,
                        "Пересборка исходника",
                        "bbb-dl",
                    )
                    statuses = read_statuses()
            render_id, render_started = active_render_process()
            if render_id and render_started:
                current = next(
                    (item for item in statuses if item.get("recording") == render_id),
                    None,
                )
                if (
                    current
                    and current.get("state") in ("render", "encoding")
                    and not current.get("started")
                ):
                    render_status.write_status(
                        os.path.join(STATUS_DIR, render_id + ".json"),
                        render_id,
                        current.get("state", "render"),
                        current.get("percent", 0),
                        current.get("stage", ""),
                        current.get("message", ""),
                        started=render_started,
                    )
                    statuses = read_statuses()
            write_queue(statuses)
        except Exception:
            pass
        time.sleep(5)


if __name__ == "__main__":
    main()
