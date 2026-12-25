"""Small atomic JSON status writer used by the custom render pipeline."""

import json
import os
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
