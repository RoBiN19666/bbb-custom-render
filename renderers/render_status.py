"""Small atomic JSON status writer used by the custom render pipeline."""

import json
import os
import subprocess
import time


def write_status(path, recording, state, percent, stage, message="", started=None):
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        if started is None and state in ("render", "encoding"):
            try:
                with open(path, encoding="utf-8") as source:
                    existing = json.load(source)
                started = existing.get("started")
            except (OSError, ValueError):
                started = None
            if not started:
                started = time.time()
        value = float(percent)
        value = max(0.0, min(100.0, value))
        payload = {
            "recording": recording or "",
            "state": state,
            "percent": round(value, 1),
            "stage": stage,
            "message": message,
            "updated": time.time(),
        }
        if started:
            payload["started"] = started
        temporary = "{}.{}.tmp".format(path, os.getpid())
        with open(temporary, "w", encoding="utf-8") as output:
            json.dump(payload, output, ensure_ascii=False)
        os.replace(temporary, path)
    except OSError:
        pass


def run_ffmpeg_with_progress(
    command, status_file, recording, base, span, duration,
    stage="Кодирование видео",
):
    """Run an encoding command and publish real progress from ffmpeg."""
    if not status_file:
        subprocess.run(command, check=True)
        return

    progress_command = [
        command[0], "-progress", "pipe:1", "-nostats",
    ] + command[1:]
    process = subprocess.Popen(
        progress_command,
        stdout=subprocess.PIPE,
        stderr=None,
        text=True,
        bufsize=1,
    )
    last_update = 0.0
    try:
        for line in process.stdout:
            line = line.strip()
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    value_us = int(line.split("=", 1)[1])
                except ValueError:
                    continue
                fraction = 0.0
                if duration and duration > 0:
                    fraction = min(1.0, max(0.0, value_us / 1_000_000 / duration))
                percent = 100.0 * (
                    base + span * (0.75 + 0.24 * fraction)
                )
                now = time.time()
                if now - last_update >= 1.0:
                    write_status(
                        status_file, recording, "encoding",
                        percent, stage,
                    )
                    last_update = now
            elif line == "progress=end":
                write_status(
                    status_file, recording, "encoding",
                    100.0 * (base + span * 0.99), stage,
                )
    finally:
        process.stdout.close()
        returncode = process.wait()
    if returncode:
        raise subprocess.CalledProcessError(returncode, command)
