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
import render_chat
from render_timeline import RecordingTimeline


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


def clamp(intervals, duration):
    result = []
    for start, end in intervals:
        start = max(0.0, start)
        end = min(duration, end)
        if end > start:
            result.append((start, end))
    return result


def transitions(intervals, duration, length=1.0):
    result = []
    for start, _end in intervals:
        end = min(duration, start + length)
        if end > start:
            result.append((max(0.0, start), end))
    return merge(result)


def parse_talking_activity(events, timeline):
    state = {}
    raw_intervals = []
    for event in events:
        if event.attrib.get("eventname") != "ParticipantTalkingEvent":
            continue
        user_id = event.findtext("participant")
        time_ms = timeline.event_time_ms(event)
        if not user_id or time_ms is None:
            continue
        talking = (event.findtext("talking") or "").lower() == "true"
        info = state.get(user_id)
        if info is None:
            state[user_id] = {
                "talking": talking,
                "start": time_ms if talking else None,
            }
            continue
        if info["talking"] and not talking:
            raw_intervals.append((info["start"], time_ms))
        if info["talking"] != talking:
            info["talking"] = talking
            info["start"] = time_ms if talking else None

    end_ms = timeline.stop_ms if timeline.stop_ms is not None else timeline.last_event_ms
    if end_ms is not None:
        for info in state.values():
            if info["talking"] and info["start"] is not None:
                raw_intervals.append((info["start"], end_ms))

    published = []
    for start_ms, end_ms in raw_intervals:
        published.extend(timeline.clip_interval(start_ms, end_ms))
    return merge(published)


def parse_share_activity(events, timeline):
    starts = {}
    intervals = {"webcam": [], "desktop": []}
    event_kinds = {
        "StartWebRTCShareEvent": ("webcam", "start"),
        "StopWebRTCShareEvent": ("webcam", "stop"),
        "StartWebcamShareEvent": ("webcam", "start"),
        "StopWebcamShareEvent": ("webcam", "stop"),
        "StartWebRTCDesktopShareEvent": ("desktop", "start"),
        "StopWebRTCDesktopShareEvent": ("desktop", "stop"),
        "DeskshareStartedEvent": ("desktop", "start"),
        "DeskshareStoppedEvent": ("desktop", "stop"),
    }
    for event in events:
        event_name = event.attrib.get("eventname")
        if event_name not in event_kinds:
            continue
        kind, action = event_kinds[event_name]
        filename = (
            event.findtext("filename")
            or event.findtext("file")
            or event.findtext("stream")
        )
        time_ms = timeline.event_time_ms(event)
        if not filename or time_ms is None:
            continue
        key = (kind, os.path.basename(filename))
        if action == "start":
            starts[key] = time_ms
        elif key in starts:
            raw_start = starts.pop(key)
            for start, end in timeline.clip_interval(raw_start, time_ms):
                intervals[kind].append((start, end))
    end_ms = timeline.stop_ms if timeline.stop_ms is not None else timeline.last_event_ms
    if end_ms is not None:
        for (kind, _filename), raw_start in starts.items():
            for start, end in timeline.clip_interval(raw_start, end_ms):
                intervals[kind].append((start, end))
    return {
        "webcam": merge(intervals["webcam"]),
        "desktop": merge(intervals["desktop"]),
    }


def parse_chat_activity(events, timeline, chat_xml, duration):
    chats = render_chat.load_chats(events, timeline, chat_xml=chat_xml)
    intervals = []
    for chat in chats:
        start = chat.get("time")
        if start is None:
            continue
        end = min(duration, start + 1.0)
        if end > start:
            intervals.append((max(0.0, start), end))
    return merge(intervals)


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


def parse_poll_activity(events, timeline, duration):
    polls = render_polls.parse_polls(events, 0, timeline=timeline)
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
        trim_coarse = []
        trim_intervals = []
        has_events = False
        content_present = False
    else:
        try:
            root = ET.parse(events_path).getroot()
            events = root.findall("event")
            timeline = RecordingTimeline(events)
            chat_xml = os.path.join(published_dir, "slides_new.xml")
            chats = clamp(
                parse_chat_activity(events, timeline, chat_xml, duration),
                duration,
            )
            talking = clamp(parse_talking_activity(events, timeline), duration)
            shares = parse_share_activity(events, timeline)
            webcam = clamp(shares["webcam"], duration)
            desktop_raw = clamp(shares["desktop"], duration)
            polls = clamp(
                parse_poll_activity(events, timeline, duration), duration,
            )
            slide_intervals = clamp(
                parse_slides(published_dir, duration), duration,
            )
            deskshare_intervals = clamp(
                parse_deskshare(published_dir, duration), duration,
            )
            desktop_content = merge(deskshare_intervals + desktop_raw)
            content_intervals = merge(slide_intervals + desktop_content)

            # A static slide or a static shared screen is content, not a
            # reason to keep a multi-hour idle pause.  For trimming we use
            # speech, chat, webcams, polls and content changes (slide/screen
            # transitions); the full content intervals below are still used
            # for the skip heuristics so a content-only recording is kept.
            slide_transitions = transitions(slide_intervals, duration)
            desktop_transitions = transitions(desktop_content, duration)
            trim_intervals = merge(
                chats + talking + webcam + polls
                + slide_transitions + desktop_transitions
            )
            trim_intervals = clamp(trim_intervals, duration)
            activity = merge(trim_intervals + content_intervals)
            windows = merge(activity, gap=WINDOW_GAP_SECONDS)
            fine_windows = merge(trim_intervals, gap=PAUSE_GAP_SECONDS)
            trim_coarse = merge(trim_intervals, gap=WINDOW_GAP_SECONDS)
            has_events = True
            content_present = bool(content_intervals)
        except Exception as exc:
            print(json.dumps({
                "recording": recording_id,
                "error": str(exc),
            }, ensure_ascii=False))
            return 1
    coarse_trim_windows = merge([
        (
            max(0.0, start - TRIM_PADDING_SECONDS),
            min(duration, end + TRIM_PADDING_SECONDS),
        )
        for start, end in trim_coarse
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
        trim = bool(trim_windows)
        if trim:
            reason = "pauses"
        else:
            reason = "static_content_only" if content_present else "active"
    elif (
        (duration > MIN_LONG_RECORDING_SECONDS and ratio < MIN_LONG_ACTIVITY_RATIO)
        or max_idle > TRIM_IDLE_GAP_SECONDS
    ):
        skip = False
        trim = bool(trim_windows)
        if trim:
            reason = (
                "mostly_idle" if ratio < MIN_LONG_ACTIVITY_RATIO else "long_idle"
            )
        else:
            reason = "static_content_only" if content_present else "active"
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
        "trim_active_seconds": round(interval_total(trim_intervals), 3),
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
