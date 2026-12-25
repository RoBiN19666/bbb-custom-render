#!/usr/bin/env python3
"""Decide whether a recording has enough real activity to render.

Activity is based on raw BBB events and published presentation data:
  - participants talking;
  - active webcam/screen-share tracks;
  - presentation slide intervals;
  - chat messages;
  - visible poll windows (recent votes and published results).

Participant presence alone is intentionally not activity: a meeting left open
overnight must not trigger a multi-hour render.

Exit codes:
  0  render the full recording
  2  trim: render only the active windows (with padding)
  3  skip: no meaningful activity
  1  guard error (callers should not treat this as an idle decision)
"""

import argparse
import json
import os
import sys
import xml.etree.ElementTree as ET

import render_polls


PUBLISHED_ROOT = "/var/bigbluebutton/published/presentation"
RAW_ROOT = "/var/bigbluebutton/recording/raw"

# A gap of up to five minutes is treated as continuous activity for purpose of
# reporting active windows. It does not inflate the measured active volume.
WINDOW_GAP_SECONDS = 300
MIN_ACTIVITY_SECONDS = 30
MIN_LONG_RECORDING_SECONDS = 7200
MIN_LONG_ACTIVITY_RATIO = 0.05
TRIM_IDLE_GAP_SECONDS = 1800
TRIM_PADDING_SECONDS = 30
PAUSE_GAP_SECONDS = 5
PAUSE_PADDING_SECONDS = 2.5


def merge(intervals, gap=0.0):
    items = sorted((a, b) for a, b in intervals if b > a)
    result = []
    for start, end in items:
        if result and start <= result[-1][1] + gap:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    return result


def interval_total(intervals):
    return sum(max(0.0, end - start) for start, end in intervals)


def parse_duration(published_dir):
    root = ET.parse(os.path.join(published_dir, "metadata.xml")).getroot()
    playback = root.find("playback")
    value = playback.findtext("duration") if playback is not None else None
    if not value:
        value = root.findtext("duration")
    if not value:
        raise ValueError("metadata duration not found")
    return float(value) / 1000.0


def parse_chat_and_talking(events_path, duration):
    root = ET.parse(events_path).getroot()
    events = root.findall("event")
    timestamps = [int(e.findtext("timestampUTC")) for e in events if e.findtext("timestampUTC")]
    if not timestamps:
        return [], [], []
    t0 = min(timestamps)

    chats = []
    talking_events = []
    share_events = []
    for event in events:
        value = event.findtext("timestampUTC")
        if not value:
            continue
        t = (int(value) - t0) / 1000.0
        name = event.attrib.get("eventname")
        if name == "PublicChatEvent":
            chats.append((t, min(duration, t + 1.0)))
        elif name == "ParticipantTalkingEvent":
            talking_events.append((
                t,
                event.findtext("participant"),
                (event.findtext("talking") or "").lower() == "true",
            ))
        elif name in (
            "StartWebRTCShareEvent", "StopWebRTCShareEvent",
            "StartWebRTCDesktopShareEvent", "StopWebRTCDesktopShareEvent",
        ):
            share_events.append((
                t, name, event.findtext("userId"), event.findtext("filename"),
            ))

    state = {}
    talking = []
    for t, user_id, value in sorted(talking_events):
        if not user_id:
            continue
        previous = state.get((user_id, "talking"))
        if previous is None:
            state[(user_id, "talking")] = (t, value)
        else:
            start, current = previous
            if current and not value:
                talking.append((start, t))
            if current != value:
                state[(user_id, "talking")] = (t, value)
    for (user_id, kind), (start, current) in state.items():
        if kind == "talking" and current:
            talking.append((start, duration))

    starts = {}
    shares = []
    for t, name, user_id, filename in sorted(share_events):
        if not filename:
            continue
        if name.startswith("Start"):
            starts[filename] = t
        elif name.startswith("Stop") and filename in starts:
            shares.append((starts.pop(filename), t))
    for filename, start in starts.items():
        shares.append((start, duration))

    return chats, talking, shares


def parse_deskshare(published_dir, duration):
    path = os.path.join(published_dir, "deskshare.xml")
    if not os.path.isfile(path):
        return []
    root = ET.parse(path).getroot()
    result = []
    for event in root.findall("event"):
        try:
            start = float(event.attrib["start_timestamp"])
            end = min(duration, float(event.attrib["stop_timestamp"]))
        except (KeyError, ValueError):
            continue
        if end > start:
            result.append((start, end))
    return result


def parse_poll_activity(events_path, duration):
    root = ET.parse(events_path).getroot()
    events = root.findall("event")
    timestamps = [
        int(event.findtext("timestampUTC"))
        for event in events if event.findtext("timestampUTC")
    ]
    if not timestamps:
        return []
    t0 = min(timestamps)
    polls = render_polls.parse_polls(events, t0)
    return render_polls.activity_intervals(polls, duration)


def parse_slides(published_dir, duration):
    path = os.path.join(published_dir, "shapes.svg")
    if not os.path.isfile(path):
        return []
    root = ET.parse(path).getroot()
    result = []
    for element in root.iter():
        if not isinstance(element.tag, str) or not element.tag.endswith("image"):
            continue
        href = (
            element.attrib.get("{http://www.w3.org/1999/xlink}href")
            or element.attrib.get("xlink:href")
            or ""
        )
        if not href or "logo.png" in href or "deskshare.png" in href:
            continue
        if "slide" not in element.attrib.get("class", ""):
            continue
        try:
            start = float(element.attrib["in"])
            end = min(duration, float(element.attrib["out"]))
        except (KeyError, ValueError):
            continue
        if end > start:
            result.append((start, end))
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("recording_id")
    parser.add_argument("--windows-only", action="store_true")
    parser.add_argument("--aggressive", action="store_true")
    args = parser.parse_args()
    recording_id = args.recording_id
    published_dir = os.path.join(PUBLISHED_ROOT, recording_id)
    events_path = os.path.join(RAW_ROOT, recording_id, "events.xml")
    try:
        duration = parse_duration(published_dir)
    except Exception as exc:
        print(json.dumps({"recording": recording_id, "error": str(exc)}))
        return 1

    if not os.path.isfile(events_path):
        activity = []
        windows = []
        fine_windows = []
        has_events = False
    else:
        chats, talking, shares = parse_chat_and_talking(events_path, duration)
        intervals = list(chats) + list(talking) + list(shares)
        intervals.extend(parse_deskshare(published_dir, duration))
        intervals.extend(parse_slides(published_dir, duration))
        intervals.extend(parse_poll_activity(events_path, duration))
        activity = merge(intervals)
        windows = merge(activity, gap=WINDOW_GAP_SECONDS)
        fine_windows = merge(activity, gap=PAUSE_GAP_SECONDS)
        has_events = True
    coarse_trim_windows = merge([
        (
            max(0.0, start - TRIM_PADDING_SECONDS),
            min(duration, end + TRIM_PADDING_SECONDS),
        )
        for start, end in windows
    ])
    fine_trim_windows = merge([
        (
            max(0.0, start - PAUSE_PADDING_SECONDS),
            min(duration, end + PAUSE_PADDING_SECONDS),
        )
        for start, end in fine_windows
    ])
    trim_windows = fine_trim_windows if args.aggressive else coarse_trim_windows
    padding_seconds = (
        PAUSE_PADDING_SECONDS if args.aggressive else TRIM_PADDING_SECONDS
    )

    active_seconds = interval_total(activity)
    ratio = active_seconds / duration if duration > 0 else 0.0
    max_idle = 0.0
    if windows:
        max_idle = max(windows[0][0], duration - windows[-1][1])
        for index in range(1, len(windows)):
            max_idle = max(max_idle, windows[index][0] - windows[index - 1][1])

    if not has_events:
        skip = duration > 600
        trim = False
        reason = "no_events" if skip else "short_without_events"
    elif active_seconds <= 0:
        skip = True
        trim = False
        reason = "no_activity"
    elif active_seconds < MIN_ACTIVITY_SECONDS and duration > 600:
        skip = True
        trim = False
        reason = "almost_no_activity"
    elif args.aggressive:
        skip = False
        trim = True
        reason = "pauses"
    elif (
        (duration > MIN_LONG_RECORDING_SECONDS and ratio < MIN_LONG_ACTIVITY_RATIO)
        or max_idle > TRIM_IDLE_GAP_SECONDS
    ):
        skip = False
        trim = True
        reason = "mostly_idle" if ratio < MIN_LONG_ACTIVITY_RATIO else "long_idle"
    else:
        skip = False
        trim = False
        reason = "active"

    if args.windows_only:
        for start, end in trim_windows:
            print(f"{start:.3f} {end - start:.3f}")
        return 0

    print(json.dumps({
        "recording": recording_id,
        "duration_seconds": round(duration, 3),
        "active_seconds": round(active_seconds, 3),
        "active_ratio": round(ratio, 5),
        "windows": [[round(a, 3), round(b, 3)] for a, b in trim_windows],
        "report_windows": [[round(a, 3), round(b, 3)] for a, b in windows],
        "fine_windows": [[round(a, 3), round(b, 3)] for a, b in fine_windows],
        "padding_seconds": padding_seconds,
        "max_idle_seconds": round(max_idle, 3),
        "skip": skip,
        "trim": trim,
        "reason": reason,
    }, ensure_ascii=False))
    if skip:
        return 3
    if trim:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
