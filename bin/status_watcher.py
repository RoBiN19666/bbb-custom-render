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
import subprocess
import sys
import time

import render_status


STATUS_DIR = "/var/bigbluebutton/bbb-custom-status"
QUEUE_FILE = os.path.join(STATUS_DIR, "queue.json")
PUBLISHED_DIR = "/var/bigbluebutton/published/presentation"
RETRY_DIR = "/var/bigbluebutton/bbb-custom-retry"
STATE_DIR = "/var/bigbluebutton/bbb-custom-state"
IDLE_GUARD = "/opt/bbb-custom/activity_guard.py"
STALE_PROCESSING_SECONDS = 900
ORPHAN_CLEANUP_INTERVAL = 60
IDLE_SCAN_INTERVAL = 60
IDLE_SCAN_GRACE_SECONDS = 120
IDLE_GUARD_TIMEOUT = 60
RECORDING_RE = re.compile(r"^[A-Fa-f0-9]{40,}-\d{10,}$")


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


def reconcile_processing(statuses, active_source, active_render, now=None):
    """Mark abandoned processing states as failed.

    A worker can be killed before it writes its final status.  The UI then
    shows a permanent spinner and the retry API (which accepts only
    ``failed``) cannot recover it.  Do not touch the two recordings that are
    actually being processed.
    """

    now = time.time() if now is None else now
    changed = []
    for status in statuses:
        state = status.get("state")
        recording = status.get("recording")
        if not recording:
            continue
        if state not in ("source", "render", "encoding"):
            continue
        if state == "source" and recording == active_source:
            continue
        if state in ("render", "encoding") and recording == active_render:
            continue
        try:
            age = now - float(status.get("updated") or 0)
        except (TypeError, ValueError):
            age = STALE_PROCESSING_SECONDS + 1
        if age < STALE_PROCESSING_SECONDS:
            continue
        render_status.write_status(
            os.path.join(STATUS_DIR, recording + ".json"),
            recording,
            "failed",
            0,
            "Ошибка обработки",
            "Процесс рендера не найден",
        )
        changed.append(recording)
    return changed


def orphan_status_ids(statuses, active_ids=()):
    """Return terminal status IDs that no longer have a published recording."""

    try:
        published = {
            name for name in os.listdir(PUBLISHED_DIR)
            if os.path.isdir(os.path.join(PUBLISHED_DIR, name))
        }
    except OSError:
        return []
    active = set(active_ids)
    result = []
    for status in statuses:
        recording = status.get("recording")
        if not recording or recording in published or recording in active:
            continue
        if status.get("state") not in ("done", "skipped", "failed"):
            continue
        if os.path.isfile(os.path.join(RETRY_DIR, recording + ".request")):
            continue
        result.append(recording)
    return result


def idle_candidates(statuses, active_ids=(), now=None):
    """Find newly published recordings that no renderer has looked at yet.

    The full rebuild loop can hold the bbb-dl lock for hours.  Recordings
    created during that time have no status file and would otherwise look
    like "video not ready" in the admin UI even when they are completely
    idle.  Only recordings without a video, status, done marker, or active
    process are candidates; the activity guard decides whether to skip.
    """

    now = time.time() if now is None else now
    known = {
        status.get("recording")
        for status in statuses
        if status.get("recording")
    }
    active = {recording for recording in active_ids if recording}
    try:
        names = os.listdir(PUBLISHED_DIR)
    except OSError:
        return []

    result = []
    for recording in names:
        if (recording in known or recording in active
                or not RECORDING_RE.match(recording)):
            continue
        directory = os.path.join(PUBLISHED_DIR, recording)
        metadata = os.path.join(directory, "metadata.xml")
        if not os.path.isdir(directory) or not os.path.isfile(metadata):
            continue
        if os.path.isfile(os.path.join(directory, "video.mp4")):
            continue
        if os.path.isfile(os.path.join(STATE_DIR, recording + ".done")):
            continue
        try:
            modified = max(
                os.path.getmtime(directory),
                os.path.getmtime(metadata),
            )
        except OSError:
            continue
        if now - modified < IDLE_SCAN_GRACE_SECONDS:
            continue
        result.append((recording, modified))
    return result


def mark_idle_recordings(candidates, cache=None):
    """Write skipped status/marker for candidates that the guard considers idle."""

    changed = []
    for recording, modified in candidates:
        if cache is not None and cache.get(recording) == modified:
            continue
        marker = os.path.join(STATE_DIR, recording + ".skipped-idle")
        skip = os.path.isfile(marker)
        if not skip:
            try:
                result = subprocess.run(
                    [sys.executable, IDLE_GUARD, recording],
                    capture_output=True,
                    text=True,
                    timeout=IDLE_GUARD_TIMEOUT,
                )
            except (OSError, subprocess.SubprocessError) as error:
                print(
                    "idle scan failed for %s: %s" % (recording, error),
                    flush=True,
                )
                if cache is not None:
                    cache[recording] = modified
                continue
            if result.returncode not in (0, 2, 3):
                print(
                    "idle scan error for %s: rc=%s %s"
                    % (recording, result.returncode, (result.stderr or "").strip()),
                    flush=True,
                )
            skip = result.returncode == 3
        if cache is not None:
            cache[recording] = modified
        if not skip:
            continue
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            if not os.path.isfile(marker):
                open(marker, "a").close()
        except OSError:
            pass
        render_status.write_status(
            os.path.join(STATUS_DIR, recording + ".json"),
            recording,
            "skipped",
            0,
            "Пропущено",
            "Нет активности",
        )
        changed.append(recording)
    return changed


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
    last_housekeeping = 0.0
    last_idle_scan = 0.0
    idle_cache = {}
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
            changed = reconcile_processing(statuses, recording, render_id)
            if changed:
                statuses = read_statuses()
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
            now = time.time()
            if now - last_housekeeping >= ORPHAN_CLEANUP_INTERVAL:
                for orphan in orphan_status_ids(
                    statuses, [recording, render_id],
                ):
                    try:
                        os.remove(os.path.join(STATUS_DIR, orphan + ".json"))
                    except OSError:
                        pass
                statuses = read_statuses()
                last_housekeeping = now
            if now - last_idle_scan >= IDLE_SCAN_INTERVAL:
                idle = idle_candidates(
                    statuses, [recording, render_id], now,
                )
                if mark_idle_recordings(idle, idle_cache):
                    statuses = read_statuses()
                idle_cache = {
                    recording: modified
                    for recording, modified in idle
                }
                last_idle_scan = now
            write_queue(statuses)
        except Exception:
            pass
        time.sleep(5)


if __name__ == "__main__":
    main()
