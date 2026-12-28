#!/usr/bin/env python3
"""Pilot renderer for a BBB raw events recording.

This is a visual prototype only. It builds a participant gallery from
events.xml and displays chat messages in a sidebar. It is not connected to
the bbb-dl service yet.
"""

import argparse
import bisect
import datetime as dt
import glob
import html
import math
import os
import re
import shutil
import subprocess
import sys
import zlib
from collections import defaultdict
from xml.etree import ElementTree as ET

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

import render_polls
import render_chat
import render_status
from render_timeline import RecordingTimeline


W, H = 1920, 1080
RENDER_FPS = 5
MARGIN = 20
TOP_H = 64
CONTENT_Y = TOP_H + 20
CONTENT_H = H - CONTENT_Y - MARGIN
SIDEBAR_W = 430
GAP = 20
POLL_OVERLAY_WIDTH = 400
POLL_OVERLAY_MARGIN = 20
MAIN_W = W - MARGIN * 2 - SIDEBAR_W - GAP
SIDEBAR_X = MARGIN + MAIN_W + GAP

BG = "#0b1220"
PANEL = "#111827"
PANEL_2 = "#1e293b"
PANEL_3 = "#334155"
TEXT = "#f8fafc"
MUTED = "#94a3b8"
ACCENT = "#22c55e"
ACCENT_SOFT = "#14532d"

# Keep a recent speaker in the large/highlighted state through short pauses.
# This prevents the stage/grid layout from flickering when a teacher pauses
# for a couple of seconds while writing or thinking.
SPEAKING_HOLD_SECONDS = 10.0

# Moderator and presenter role markers share the top-left corner. Small
# tiles use a single-letter marker; a large tile can show the full word.
MODERATOR_FULL_LABEL = "Модератор"
MODERATOR_SHORT_LABEL = "М"
PRESENTER_FULL_LABEL = "Ведущий"
PRESENTER_SHORT_LABEL = "В"
MODERATOR_COLOR = "#fbbf24"
PRESENTER_COLOR = "#c084fc"
MODERATOR_CHAT_BG = "#2a2111"
PRESENTER_CHAT_BG = "#241c3a"
ROLE_BADGE_LARGE_MIN_TILE = 320
ROLE_BADGE_GAP = 8
BADGE_PAD_X = 10
BADGE_PAD_Y = 5

PALETTE = [
    "#60a5fa", "#f472b6", "#34d399", "#fbbf24", "#a78bfa",
    "#f87171", "#22d3ee", "#fb923c", "#818cf8", "#4ade80",
]

FONT_REGULAR = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def font(size, bold=False):
    return ImageFont.truetype(FONT_BOLD if bold else FONT_REGULAR, size)


def probe_duration(path):
    out = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=nw=1:nk=1", path,
    ], text=True, timeout=120)
    return float(out.strip())


def parse_time(event, t0):
    value = event.findtext("timestampUTC")
    if value:
        return (int(value) - t0) / 1000.0
    value = event.attrib.get("timestamp")
    if value:
        return int(value) / 1000.0
    return None


def initials(name):
    parts = [p for p in re.split(r"\s+", name.strip()) if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[1][0]).upper()


def color_for(key):
    return PALETTE[zlib.crc32(key.encode("utf-8")) % len(PALETTE)]


def clean_html(value):
    value = value or ""
    value = html.unescape(value)
    value = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def wrap_text(draw, text, fnt, max_width):
    lines = []
    for paragraph in (text or "").splitlines() or [""]:
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        current = words[0]
        for word in words[1:]:
            candidate = current + " " + word
            if draw.textlength(candidate, font=fnt) <= max_width:
                current = candidate
            else:
                lines.append(current)
                current = word
        lines.append(current)
    return lines or [""]


def fit_text(draw, text, fnt, max_width):
    if draw.textlength(text, font=fnt) <= max_width:
        return text
    suffix = "…"
    while text and draw.textlength(text + suffix, font=fnt) > max_width:
        text = text[:-1]
    return (text + suffix) if text else suffix


def format_elapsed(seconds):
    total = max(0, int(seconds))
    return f"{total // 3600:02d}:{(total % 3600) // 60:02d}:{total % 60:02d}"


def active_at(interval, t):
    return interval["start"] <= t and (interval["end"] is None or t < interval["end"])


def talk_state(events, t):
    if not events or t < events[0][0]:
        return False
    times = [e[0] for e in events]
    idx = bisect.bisect_right(times, t) - 1
    return bool(events[idx][1]) if idx >= 0 else False


def _merge_intervals(intervals):
    result = []
    for start, end in sorted(intervals):
        if end <= start:
            continue
        if result and start <= result[-1][1] + 1e-6:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    return result


def _talk_intervals(events, duration):
    """Convert raw talking true/false events into published intervals."""

    intervals = []
    start = None
    for time_value, value in events:
        if value:
            if start is None:
                start = time_value
        elif start is not None:
            intervals.append((start, time_value))
            start = None
    if start is not None:
        intervals.append((start, duration))
    result = []
    for start, end in intervals:
        start = max(0.0, start)
        end = min(duration, end)
        if end > start:
            result.append((start, end))
    return result


def _build_participants(events, timeline):
    participants = {}
    joins = []
    user_map = {}
    open_intervals = {}

    for event in events:
        event_name = event.attrib.get("eventname")
        if event_name == "ParticipantJoinEvent":
            time_ms = timeline.event_time_ms(event)
            if time_ms is None:
                continue
            user_id = event.findtext("userId") or ""
            external_id = event.findtext("externalUserId") or user_id
            key = external_id or user_id
            if not key:
                continue
            participant = participants.get(key)
            if participant is None:
                participant = {
                    "key": key,
                    "name": event.findtext("name") or "Участник",
                    "role": event.findtext("role") or "VIEWER",
                    "first": 0.0,
                    "color": color_for(key),
                    "initials": "",
                    "intervals": [],
                    "user_ids": set(),
                    "raw_intervals": [],
                }
                participants[key] = participant
                joins.append(key)
            participant["name"] = event.findtext("name") or participant["name"]
            participant["role"] = event.findtext("role") or participant["role"]
            participant["initials"] = initials(participant["name"])
            if user_id:
                participant["user_ids"].add(user_id)
                user_map[user_id] = participant
                previous = open_intervals.get(user_id)
                if previous and previous["end_ms"] is None:
                    previous["end_ms"] = time_ms
                interval = {"start_ms": time_ms, "end_ms": None}
                open_intervals[user_id] = interval
            else:
                interval = {"start_ms": time_ms, "end_ms": None}
            participant["raw_intervals"].append(interval)
        elif event_name == "ParticipantLeftEvent":
            time_ms = timeline.event_time_ms(event)
            user_id = event.findtext("userId")
            if time_ms is None or not user_id:
                # Voice-layer leave events have <participant>; user-level
                # ones have <userId>. Use only the user-level event for
                # presence.
                continue
            interval = open_intervals.get(user_id)
            if interval and interval["end_ms"] is None:
                interval["end_ms"] = time_ms
                open_intervals.pop(user_id, None)

    result = {}
    result_joins = []
    result_user_map = {}
    for key in joins:
        participant = participants[key]
        published_intervals = []
        for interval in participant["raw_intervals"]:
            end_ms = interval["end_ms"]
            if end_ms is None:
                end_ms = timeline.stop_ms
            published_intervals.extend(
                timeline.clip_interval(interval["start_ms"], end_ms)
            )
        published_intervals = _merge_intervals(published_intervals)
        if not published_intervals:
            # Joined and left before recording started, or only during a
            # pause: this participant must not appear in the recording.
            continue
        participant["intervals"] = [
            {"start": start, "end": end}
            for start, end in published_intervals
        ]
        participant["first"] = published_intervals[0][0]
        participant.pop("raw_intervals", None)
        result[key] = participant
        result_joins.append(key)
        for user_id in participant["user_ids"]:
            result_user_map[user_id] = participant
    return result, result_joins, result_user_map


def _value_at(events, time_ms):
    value = None
    for event_time, event_value in events:
        if event_time > time_ms:
            break
        value = event_value
    return value


def _build_roles_and_webcam_setting(events, timeline):
    roles = defaultdict(list)
    settings = []
    for event in events:
        time_ms = timeline.event_time_ms(event)
        if time_ms is None:
            continue
        event_name = event.attrib.get("eventname")
        if event_name == "ParticipantJoinEvent":
            user_id = event.findtext("userId")
            role = event.findtext("role")
            if user_id and role:
                roles[user_id].append((time_ms, role))
        elif event_name == "ParticipantStatusChangeEvent":
            if (event.findtext("status") or "").strip() == "role":
                user_id = event.findtext("userId")
                role = (event.findtext("value") or "").strip().upper()
                if user_id and role in ("MODERATOR", "VIEWER"):
                    roles[user_id].append((time_ms, role))
        elif event_name == "MeetingConfigurationEvent":
            value = event.findtext("webcamsOnlyForModerator")
            if value and value.strip():
                settings.append((time_ms, value.strip().lower() == "true"))
        elif event_name == "WebcamsOnlyForModeratorEvent":
            value = (
                event.findtext("webcamsOnlyForModerator")
                or event.findtext("webacmsOnlyForModerator")
            )
            if value and value.strip():
                settings.append((time_ms, value.strip().lower() == "true"))
    for values in roles.values():
        values.sort(key=lambda item: item[0])
    settings.sort(key=lambda item: item[0])
    return roles, settings


def _build_role_timelines(events, timeline, user_map):
    """Role changes in published seconds, keyed by participant."""

    timelines = defaultdict(list)
    for event in events:
        event_name = event.attrib.get("eventname")
        role = None
        if event_name == "ParticipantJoinEvent":
            user_id = event.findtext("userId")
            role = (event.findtext("role") or "").strip().upper() or None
        elif event_name == "ParticipantStatusChangeEvent":
            if (event.findtext("status") or "").strip().lower() != "role":
                continue
            user_id = event.findtext("userId")
            role = (event.findtext("value") or "").strip().upper() or None
        else:
            continue
        if not user_id or role not in ("MODERATOR", "VIEWER"):
            continue
        time_value = timeline.map_event_time(event)
        participant = user_map.get(user_id)
        if time_value is None or participant is None:
            continue
        timelines[participant["key"]].append((time_value, role))
    result = {}
    for key, values in timelines.items():
        values.sort(key=lambda item: item[0])
        deduped = []
        for time_value, role in values:
            if deduped and deduped[-1][1] == role:
                continue
            deduped.append((time_value, role))
        result[key] = deduped
    return result


def _build_presenter_intervals(events, timeline, user_map, duration):
    """Intervals of BBB presenter assignments, keyed by participant."""

    changes = []
    for event in events:
        event_name = event.attrib.get("eventname")
        if event_name == "AssignPresenterEvent":
            user_id = (
                event.findtext("userid") or event.findtext("userId") or ""
            ).strip() or None
        elif event_name == "SetPresenterInPodEvent":
            pod = (event.findtext("podId") or "").strip()
            if pod and pod != "DEFAULT_PRESENTATION_POD":
                continue
            user_id = (event.findtext("nextPresenterId") or "").strip() or None
        else:
            continue
        time_value = timeline.map_event_time(event)
        if time_value is None:
            continue
        changes.append((time_value, user_id))
    changes.sort(key=lambda item: item[0])

    intervals = defaultdict(list)
    current_key = None
    start = None
    for time_value, user_id in changes:
        participant = user_map.get(user_id) if user_id else None
        key = participant["key"] if participant else None
        if key == current_key:
            continue
        if current_key is not None and start is not None and time_value > start:
            intervals[current_key].append((start, min(duration, time_value)))
        current_key = key
        start = time_value
    if current_key is not None and start is not None and duration > start:
        intervals[current_key].append((start, duration))
    return dict(intervals)


def participant_role_at(participant, t):
    events = participant.get("role_events") or []
    if not events:
        return (participant.get("role") or "VIEWER").upper()
    times = [event[0] for event in events]
    index = bisect.bisect_right(times, t) - 1
    if index < 0:
        return (participant.get("role") or "VIEWER").upper()
    return events[index][1]


def is_moderator_at(participant, t):
    return participant_role_at(participant, t) == "MODERATOR"


def is_presenter_at(participant, t):
    return any(
        start <= t < end
        for start, end in participant.get("presenter_intervals", [])
    )


def _camera_visible_intervals(start_ms, end_ms, user_id, roles, settings, timeline):
    role_events = roles.get(user_id, [])
    role_changes = [
        event for event in role_events if start_ms < event[0] < end_ms
    ]
    setting_changes = [
        event for event in settings if start_ms < event[0] < end_ms
    ]
    points = {start_ms, end_ms}
    points.update(event[0] for event in role_changes)
    points.update(event[0] for event in setting_changes)
    points = sorted(points)

    raw_visible = []
    for start, stop in zip(points, points[1:]):
        if stop <= start:
            continue
        role = _value_at(role_events, start)
        webcams_only = _value_at(settings, start)
        if not webcams_only or role == "MODERATOR":
            raw_visible.append((start, stop))
    published = []
    for start, stop in _merge_intervals(raw_visible):
        published.extend(timeline.clip_interval(start, stop))
    return _merge_intervals(published)


def _build_camera_tracks(events, timeline, raw_dir, meeting_id, user_map):
    roles, settings = _build_roles_and_webcam_setting(events, timeline)
    camera_starts = {}
    camera_stops = {}
    for event in events:
        event_name = event.attrib.get("eventname")
        if event_name not in ("StartWebRTCShareEvent", "StopWebRTCShareEvent"):
            continue
        filename = event.findtext("filename")
        user_id = event.findtext("userId")
        time_ms = timeline.event_time_ms(event)
        if not filename or time_ms is None:
            continue
        base = os.path.basename(filename)
        if event_name == "StartWebRTCShareEvent":
            if base not in camera_starts or time_ms < camera_starts[base][0]:
                camera_starts[base] = (time_ms, user_id)
        else:
            camera_stops[base] = max(time_ms, camera_stops.get(base, time_ms))

    camera_tracks = []
    camera_dir = os.path.join(raw_dir, "video", meeting_id)
    if not meeting_id or not os.path.isdir(camera_dir):
        return camera_tracks
    for path in sorted(glob.glob(os.path.join(camera_dir, "camera-*.webm"))):
        base = os.path.basename(path)
        start_info = camera_starts.get(base)
        match = re.search(r"-(\d{10,})\.webm$", base)
        file_start_epoch = int(match.group(1)) if match else None
        file_start_ms = timeline.to_clock_ms(file_start_epoch)
        if start_info:
            start_ms, user_id = start_info
        else:
            if file_start_ms is None:
                continue
            start_ms = file_start_ms
            parts = base.split("-")
            user_id = parts[1] if len(parts) > 1 else ""
        end_ms = camera_stops.get(base)
        if end_ms is None:
            end_ms = start_ms + int(probe_duration(path) * 1000)
        participant = user_map.get(user_id)
        if not participant or end_ms <= start_ms:
            continue
        visible = _camera_visible_intervals(
            start_ms, end_ms, user_id, roles, settings, timeline,
        )
        if not visible:
            continue
        camera_tracks.append({
            "path": path,
            "file": base,
            "participant": participant,
            "raw_start_ms": start_ms,
            "raw_end_ms": end_ms,
            "raw_file_start_ms": file_start_ms or start_ms,
            "visible": visible,
            "frames": [],
        })
    return camera_tracks


def _build_talking(events, timeline):
    raw_by_user = defaultdict(list)
    for event in events:
        if event.attrib.get("eventname") != "ParticipantTalkingEvent":
            continue
        user_id = event.findtext("participant")
        time_ms = timeline.event_time_ms(event)
        if not user_id or time_ms is None:
            continue
        value = (event.findtext("talking") or "").lower() == "true"
        raw_by_user[user_id].append((time_ms, value))
    if timeline.start_ms is None:
        return defaultdict(list)

    result = defaultdict(list)
    for user_id, values in raw_by_user.items():
        values.sort(key=lambda item: item[0])
        state = False
        for time_ms, value in values:
            if time_ms >= timeline.start_ms:
                break
            state = value
        if state:
            # A talker that started before the recording mark is still
            # talking when the recording begins.
            result[user_id].append((0.0, True))
        for time_ms, value in values:
            if time_ms < timeline.start_ms or time_ms > timeline.stop_ms:
                continue
            mapped = timeline.map_ms(time_ms, span_only=True)
            if mapped is not None:
                result[user_id].append((mapped, value))
        result[user_id].sort(key=lambda item: item[0])
    return result


def _build_speaking_display(talking, participants, duration):
    """Add held speaking intervals used by layout and highlighting."""

    for participant in participants.values():
        intervals = []
        starts = []
        for user_id in participant.get("user_ids", ()):
            raw = _talk_intervals(talking.get(user_id, []), duration)
            intervals.extend(raw)
            starts.extend(start for start, _end in raw)
        participant["speech_starts"] = sorted(starts)
        padded = [
            (start, min(duration, end + SPEAKING_HOLD_SECONDS))
            for start, end in intervals
        ]
        participant["speaking"] = _merge_intervals(padded)


def load_model(events_path, raw_dir, chat_xml=None):
    root = ET.parse(events_path).getroot()
    events = root.findall("event")
    meeting = root.find("meeting")
    meeting_name = meeting.attrib.get("name", "Запись") if meeting is not None else "Запись"
    meeting_id = root.attrib.get("meeting_id", "")
    timeline = RecordingTimeline(events)

    participants, joins, user_map = _build_participants(events, timeline)
    role_timelines = _build_role_timelines(events, timeline, user_map)
    presenter_intervals = _build_presenter_intervals(
        events, timeline, user_map, timeline.duration_seconds,
    )
    for key, participant in participants.items():
        participant["role_events"] = role_timelines.get(key, [])
        participant["presenter_intervals"] = presenter_intervals.get(key, [])

    chats = render_chat.load_chats(events, timeline, chat_xml=chat_xml)
    participants_by_name = {}
    for participant in participants.values():
        participants_by_name.setdefault(participant["name"], participant)
    for chat in chats:
        sender_id = chat.get("sender_id")
        participant = user_map.get(sender_id) if sender_id else None
        if participant is None:
            participant = participants_by_name.get(chat.get("sender"))
        if participant is not None:
            chat["sender"] = participant["name"]
            chat["sender_color"] = participant["color"]
            chat["sender_moderator"] = is_moderator_at(
                participant, chat["time"],
            )
            chat["sender_presenter"] = is_presenter_at(
                participant, chat["time"],
            )
        else:
            chat["sender_color"] = color_for(chat.get("sender") or "")
            chat["sender_moderator"] = False
            chat["sender_presenter"] = False

    talking = _build_talking(events, timeline)
    _build_speaking_display(
        talking, participants, timeline.duration_seconds,
    )
    camera_tracks = _build_camera_tracks(
        events, timeline, raw_dir, meeting_id, user_map,
    )
    polls = render_polls.parse_polls(events, 0, timeline=timeline)

    timestamps = []
    for event in events:
        value = event.findtext("timestampUTC")
        if value:
            try:
                timestamps.append(int(value))
            except ValueError:
                pass
    t0 = timeline.start_epoch_ms
    if t0 is None:
        t0 = min(timestamps) if timestamps else 0

    return {
        "meeting_name": meeting_name,
        "t0": t0,
        "participants": participants,
        "join_order": joins,
        "chats": chats,
        "talking": talking,
        "camera_tracks": camera_tracks,
        "polls": polls,
        "timeline": timeline,
        "duration_seconds": timeline.duration_seconds,
    }


def last_speech_start(participant, t):
    starts = participant.get("speech_starts")
    if starts is None:
        starts = [
            start for start, _end in participant.get("speaking", [])
        ]
    result = -1.0
    for start in starts:
        if start <= t and start > result:
            result = start
    return result


def participant_has_camera(model, participant, t):
    for track in model.get("camera_tracks", []):
        if track.get("participant") is not participant:
            continue
        if any(start <= t < end for start, end in track.get("visible", [])):
            return True
    return False


def recent_speakers(model, active, t):
    """Return the current speaker and the speaker immediately before them."""

    current = None
    current_index = None
    current_start = float("-inf")
    for index, participant in enumerate(active):
        if not is_talking(model, participant, t):
            continue
        start = last_speech_start(participant, t)
        if start < 0:
            continue
        if start > current_start:
            current = participant
            current_index = index
            current_start = start
    if current is None:
        return None, None

    previous = None
    previous_start = float("-inf")
    for index, participant in enumerate(active):
        if index == current_index:
            continue
        start = last_speech_start(participant, t)
        if start < 0:
            continue
        if start > previous_start:
            previous = participant
            previous_start = start
    return current, previous


def active_participants(model, t):
    result = []
    entries = []
    for index, key in enumerate(model["join_order"]):
        p = model["participants"][key]
        if any(active_at(interval, t) for interval in p["intervals"]):
            entries.append((p, index))

    current, previous = recent_speakers(
        model, [entry[0] for entry in entries], t,
    )

    def order_key(entry):
        participant, index = entry
        talking = is_talking(model, participant, t)
        camera = participant_has_camera(model, participant, t)
        special = talking or participant is current or participant is previous
        if participant is current:
            rank = 0
        elif participant is previous:
            rank = 1
        else:
            rank = 2
        # Current/previous speakers stay at the top of their speaking class.
        # Everyone else keeps join order inside the same (speaking, camera)
        # priority so equal-priority tiles do not constantly swap places.
        return (
            0 if special else 1,
            0 if camera else 1,
            rank,
            index,
        )

    entries.sort(key=order_key)
    return [participant for participant, _index in entries]


def ensure_camera_frames(camera_tracks, base_dir):
    """Extract every visible camera once into a reusable per-recording cache."""

    for index, track in enumerate(camera_tracks):
        out_dir = os.path.join(base_dir, f"cam_{index:02d}")
        marker = os.path.join(out_dir, ".done")
        if os.path.isfile(marker):
            track["frames"] = sorted(glob.glob(os.path.join(out_dir, "frame_*.jpg")))
            continue
        if os.path.isdir(out_dir):
            shutil.rmtree(out_dir, ignore_errors=True)
        os.makedirs(out_dir, exist_ok=True)
        try:
            subprocess.run([
                "ffmpeg", "-y", "-loglevel", "error",
                "-i", track["path"],
                "-vf", f"fps={RENDER_FPS}",
                "-q:v", "2",
                os.path.join(out_dir, "frame_%06d.jpg"),
            ], check=True, timeout=14400, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as error:
            print(
                f"camera {index}: {track['file']} skipped: {error}",
                flush=True,
            )
            track["frames"] = []
            open(marker, "w", encoding="utf-8").close()
            continue
        track["frames"] = sorted(glob.glob(os.path.join(out_dir, "frame_*.jpg")))
        open(marker, "w", encoding="utf-8").close()
        print(f"camera {index}: {track['file']} -> {len(track['frames'])} frames", flush=True)


def active_cameras_for(model, participant, t):
    result = []
    timeline = model["timeline"]
    raw_time = timeline.raw_time_for(t)
    if raw_time is None:
        return result
    for track in model["camera_tracks"]:
        if track["participant"] is not participant:
            continue
        if not any(start <= t < end for start, end in track["visible"]):
            continue
        frame_index = int(
            (raw_time - track["raw_file_start_ms"]) / 1000.0 * RENDER_FPS
        )
        if 0 <= frame_index < len(track["frames"]):
            result.append((track, track["frames"][frame_index]))
    result.sort(key=lambda item: item[0]["visible"][0][0])
    return result


def is_talking(model, participant, t):
    """True while talking, or within the short post-speech hold."""

    intervals = participant.get("speaking")
    if intervals is not None:
        return any(start <= t < end for start, end in intervals)
    # Compatibility for callers that build a minimal participant by hand.
    for user_id in participant["user_ids"]:
        if talk_state(model["talking"].get(user_id, []), t):
            return True
    return False


def draw_badge(draw, text, x, y, font, color, align="left"):
    """Draw a compact dark pill without covering the participant name."""

    bbox = draw.textbbox((0, 0), text, font=font)
    text_width = bbox[2] - bbox[0]
    text_height = bbox[3] - bbox[1]
    pad_x, pad_y = BADGE_PAD_X, BADGE_PAD_Y
    if align == "right":
        x -= text_width + pad_x * 2
    draw.rounded_rectangle(
        [x, y, x + text_width + pad_x * 2, y + text_height + pad_y * 2],
        radius=11, fill="#0b1220", outline=PANEL_3, width=1,
    )
    draw.text(
        (x + pad_x - bbox[0], y + pad_y - bbox[1]),
        text, font=font, fill=color,
    )


def tile_is_large(tile_width, tile_height, spotlight=False):
    return spotlight or min(tile_width, tile_height) >= ROLE_BADGE_LARGE_MIN_TILE


def role_badge_specs(moderator, presenter, large):
    specs = []
    if moderator:
        specs.append((
            MODERATOR_FULL_LABEL if large else MODERATOR_SHORT_LABEL,
            MODERATOR_COLOR,
        ))
    if presenter:
        specs.append((
            PRESENTER_FULL_LABEL if large else PRESENTER_SHORT_LABEL,
            PRESENTER_COLOR,
        ))
    return specs


def draw_role_badges(draw, moderator, presenter, x, y, badge_font, large):
    cursor = x
    for label, color in role_badge_specs(moderator, presenter, large):
        draw_badge(draw, label, cursor, y, badge_font, color)
        bbox = draw.textbbox((0, 0), label, font=badge_font)
        cursor += bbox[2] - bbox[0] + BADGE_PAD_X * 2 + ROLE_BADGE_GAP
    return cursor


def chat_block_style(chat):
    if chat.get("sender_presenter"):
        return PRESENTER_CHAT_BG, PRESENTER_COLOR, 2
    if chat.get("sender_moderator"):
        return MODERATOR_CHAT_BG, MODERATOR_COLOR, 2
    return PANEL_2, "#263244", 1


def chat_role_badge_specs(chat):
    specs = []
    if chat.get("sender_moderator"):
        specs.append((MODERATOR_SHORT_LABEL, MODERATOR_COLOR))
    if chat.get("sender_presenter"):
        specs.append((PRESENTER_SHORT_LABEL, PRESENTER_COLOR))
    return specs


def draw_chat_sender(draw, chat, name_font, badge_font, x, y,
                     max_width, badge_y):
    badges = chat_role_badge_specs(chat)
    badge_widths = []
    for label, _color in badges:
        bbox = draw.textbbox((0, 0), label, font=badge_font)
        badge_widths.append(
            bbox[2] - bbox[0] + BADGE_PAD_X * 2 + ROLE_BADGE_GAP
        )
    name_width = max(0.0, max_width - sum(badge_widths))
    name = fit_text(draw, chat["sender"], name_font, name_width)
    draw.text((x, y), name, font=name_font, fill=chat["sender_color"])
    cursor = x + draw.textlength(name, font=name_font)
    for (label, color), _width in zip(badges, badge_widths):
        cursor += ROLE_BADGE_GAP
        draw_badge(draw, label, cursor, badge_y, badge_font, color)
        cursor += draw.textlength(label, font=badge_font) + BADGE_PAD_X * 2


def layout_chat_blocks(draw, visible_chats, fonts, max_text_width,
                       max_height, base_height, line_height, gap):
    """Choose recent chat blocks without letting a long message overflow."""

    blocks = []
    used = 0.0
    for chat in reversed(visible_chats):
        lines = wrap_text(
            draw, chat["message"], fonts["chat_text"], max_text_width,
        )
        height = base_height + len(lines) * line_height
        needed = height + (gap if blocks else 0)
        if used + needed > max_height:
            remaining = max_height - used - (gap if blocks else 0)
            max_lines = int((remaining - base_height) // line_height)
            if max_lines < 1:
                break
            lines = lines[:max_lines]
            if lines:
                lines[-1] = fit_text(
                    draw, lines[-1] + " …", fonts["chat_text"], max_text_width,
                )
            height = base_height + len(lines) * line_height
            blocks.append((chat, lines, height))
            break
        blocks.append((chat, lines, height))
        used += needed
    blocks.reverse()
    return blocks


def draw_name_line(draw, participant, name_font, x0, x1, center_y,
                   left_pad=16, right_pad=12):
    """Draw a participant name on the lower label line."""

    line_left = x0 + left_pad
    line_right = x1 - right_pad
    line_width = max(0.0, line_right - line_left)
    draw.text(
        (line_left, center_y),
        fit_text(draw, participant["name"], name_font, line_width),
        font=name_font, fill=TEXT, anchor="lm",
    )


def draw_webcam_tile(image, draw, item, p, x0, y0, x1, y1, speaking,
                     spotlight=False, moderator=False, presenter=False):
    tile_w, tile_h = x1 - x0, y1 - y0
    radius = 26 if spotlight else 20
    bar_h = 72 if spotlight else 48
    border = ACCENT if speaking else PANEL_3
    large = tile_is_large(tile_w, tile_h, spotlight)

    draw.rounded_rectangle(
        [x0, y0, x1, y1], radius=radius, fill="#0f172a",
    )
    iw = max(1, int(tile_w))
    ih = max(1, int(y1 - y0 - bar_h))
    frame = Image.open(item["frame"]).convert("RGB")
    if spotlight:
        background = ImageOps.fit(
            frame, (iw, ih), method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.5),
        )
        background = background.filter(ImageFilter.GaussianBlur(22))
        background = ImageEnhance.Brightness(background).enhance(0.35)
        background_mask = Image.new("L", (iw, ih), 0)
        ImageDraw.Draw(background_mask).rounded_rectangle(
            [0, 0, iw - 1, ih - 1], radius=22, fill=255,
        )
        image.paste(background, (int(x0), int(y0)), background_mask)
        # Preserve the whole camera image, including the lower part that
        # used to be hidden by the name bar.
        fitted = ImageOps.contain(
            frame, (iw, ih), method=Image.Resampling.LANCZOS,
        )
        px = int(x0 + (tile_w - fitted.width) / 2)
        py = int(y0 + (ih - fitted.height) / 2)
    else:
        background = ImageOps.fit(
            frame, (iw, ih), method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.5),
        )
        background = background.filter(ImageFilter.GaussianBlur(20))
        background = ImageEnhance.Brightness(background).enhance(0.35)
        background_mask = Image.new("L", (iw, ih), 0)
        ImageDraw.Draw(background_mask).rounded_rectangle(
            [0, 0, iw - 1, ih - 1], radius=18, fill=255,
        )
        image.paste(background, (int(x0), int(y0)), background_mask)
        fitted = ImageOps.contain(
            frame, (iw, ih), method=Image.Resampling.LANCZOS,
        )
        px = int(x0 + (tile_w - fitted.width) / 2)
        py = int(y0 + (ih - fitted.height) / 2)
    mask = Image.new("L", fitted.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, fitted.size[0] - 1, fitted.size[1] - 1],
        radius=20 if spotlight else 16, fill=255,
    )
    image.paste(fitted, (px, py), mask)

    name_font = font(
        max(24, min(34, int(min(tile_w, tile_h) * 0.07))), bold=True,
    ) if spotlight else font(
        max(16, min(28, int(tile_h * 0.095))), bold=True,
    )
    badge_font = font(max(12, min(18, int(min(tile_w, tile_h) * 0.05))), bold=True)
    draw_name_line(
        draw, p, name_font, x0, x1, y1 - bar_h / 2,
        left_pad=16, right_pad=12,
    )
    draw_role_badges(
        draw, moderator, presenter, x0 + 12, y0 + 12, badge_font, large,
    )
    if speaking and large:
        draw_badge(draw, "● Говорит", x1 - 12, y0 + 12, badge_font, ACCENT, align="right")
    elif item["cam_count"] > 1:
        draw_badge(
            draw,
            f"камера {item['cam_index']}/{item['cam_count']}",
            x1 - 12, y0 + 12, badge_font, MUTED, align="right",
        )
    draw.rounded_rectangle(
        [x0, y0, x1, y1], radius=radius, outline=border,
        width=8 if speaking else 3,
    )


def draw_avatar_tile(draw, p, x0, y0, x1, y1, speaking,
                     moderator=False, presenter=False, spotlight=False):
    tile_w, tile_h = x1 - x0, y1 - y0
    border = ACCENT if speaking else PANEL_3
    fill = ACCENT_SOFT if speaking else PANEL_2
    large = tile_is_large(tile_w, tile_h, spotlight)
    draw.rounded_rectangle(
        [x0, y0, x1, y1], radius=20, fill=fill,
        outline=border, width=7 if speaking else 3,
    )

    radius = max(42, min(tile_w, tile_h) * 0.27)
    cx = x0 + tile_w / 2
    cy = y0 + tile_h * 0.34
    draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=p["color"])
    init_font = font(max(28, int(radius * 0.72)), bold=True)
    draw.text((cx, cy), p["initials"], font=init_font, fill="#0b1220", anchor="mm")

    name_font = font(max(24, min(40, int(tile_h * 0.075))), bold=True)
    badge_font = font(max(13, min(18, int(min(tile_w, tile_h) * 0.05))), bold=True)
    name_line_y = y1 - max(22, min(42, tile_h * 0.09))
    draw_name_line(
        draw, p, name_font, x0, x1, name_line_y,
        left_pad=16, right_pad=12,
    )
    draw_role_badges(
        draw, moderator, presenter, x0 + 12, y0 + 12, badge_font, large,
    )
    if speaking and large:
        draw_badge(draw, "● Говорит", x1 - 12, y0 + 12, badge_font, ACCENT, align="right")


def draw_overflow_tile(draw, count, x0, y0, x1, y1):
    tile_w, tile_h = x1 - x0, y1 - y0
    draw.rounded_rectangle(
        [x0, y0, x1, y1], radius=20, fill="#111827",
        outline=PANEL_3, width=3,
    )
    cx, cy = x0 + tile_w / 2, y0 + tile_h / 2
    plus_font = font(max(20, min(48, int(tile_h * 0.24))), bold=True)
    label_font = font(max(11, min(20, int(tile_h * 0.09))), bold=False)
    draw.text((cx, cy - 18), f"+{count}", font=plus_font, fill=TEXT, anchor="mm")
    draw.text((cx, cy + 28), "ещё", font=label_font, fill=MUTED, anchor="mm")


def draw_gallery_item(image, draw, item, model, t, x0, y0, x1, y1, spotlight=False):
    if item["kind"] == "overflow":
        draw_overflow_tile(draw, item["count"], x0, y0, x1, y1)
        return
    p = item["participant"]
    speaking = is_talking(model, p, t)
    moderator = is_moderator_at(p, t)
    presenter = is_presenter_at(p, t)
    if item["kind"] == "webcam":
        draw_webcam_tile(
            image, draw, item, p, x0, y0, x1, y1, speaking,
            spotlight=spotlight, moderator=moderator, presenter=presenter,
        )
    else:
        draw_avatar_tile(
            draw, p, x0, y0, x1, y1, speaking,
            moderator=moderator, presenter=presenter, spotlight=spotlight,
        )


def render_frame(model, t, frame_path, fonts, elapsed=None):
    image = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(image)

    # Top bar
    draw.rectangle([0, 0, W, TOP_H], fill=PANEL)
    draw.line([0, TOP_H - 1, W, TOP_H - 1], fill="#1f2937", width=2)
    draw.text((MARGIN, 6), "ЗАПИСЬ ВСТРЕЧИ", font=fonts["small"], fill=MUTED)
    draw.text((MARGIN, 22), fit_text(draw, model["meeting_name"], fonts["title"], W - 700), font=fonts["title"], fill=TEXT)

    start_dt = dt.datetime.fromtimestamp(model["t0"] / 1000.0)
    current_dt = start_dt + dt.timedelta(seconds=t)
    active = active_participants(model, t)
    first_chat = model["chats"][0]["time"] if model["chats"] else None
    show_chat = first_chat is not None and t >= first_chat
    poll, poll_mode = render_polls.visible_poll(
        model.get("polls", []), t,
    )
    show_poll = poll is not None
    show_sidebar = show_chat
    main_w = (
        W - MARGIN * 2 - SIDEBAR_W - GAP
        if show_sidebar else W - MARGIN * 2
    )
    sidebar_x = MARGIN + main_w + GAP
    elapsed_text = format_elapsed(t if elapsed is None else elapsed)
    date_text = current_dt.strftime("%d.%m.%Y %H:%M:%S")
    draw.text(
        (W - MARGIN, 28),
        f"{date_text} · {elapsed_text} · Участников: {len(active)}",
        font=fonts["meta"], fill=MUTED, anchor="ra",
    )

    # Main content area
    draw.rounded_rectangle(
        [MARGIN, CONTENT_Y, MARGIN + main_w, CONTENT_Y + CONTENT_H],
        radius=26, fill="#0f172a", outline="#1f2937", width=2,
    )

    items = []
    for participant in active:
        cameras = active_cameras_for(model, participant, t)
        if cameras:
            for cam_index, (track, camera_frame) in enumerate(cameras, start=1):
                items.append({
                    "kind": "webcam",
                    "participant": participant,
                    "frame": camera_frame,
                    "cam_index": cam_index,
                    "cam_count": len(cameras),
                })
        else:
            items.append({"kind": "avatar", "participant": participant})

    if items:
        inner_x = MARGIN + 20
        inner_y = CONTENT_Y + 20
        usable_w = main_w - 40 - (
            POLL_OVERLAY_WIDTH + GAP if show_poll else 0
        )
        usable_h = CONTENT_H - 40

        speaking_stage = []
        stage_keys = set()
        for item in items:
            if item["kind"] != "webcam":
                continue
            if not is_talking(model, item["participant"], t):
                continue
            key = item["participant"]["key"]
            if key in stage_keys:
                continue
            stage_keys.add(key)
            speaking_stage.append(item)
            if len(speaking_stage) >= 4:
                break

        others = [
            item for item in items
            if item["participant"]["key"] not in stage_keys
        ]
        has_stage = bool(speaking_stage) and bool(others) and (
            (len(speaking_stage) >= 2 and len(items) >= 4)
            or (len(speaking_stage) == 1 and len(items) >= 5)
        )

        if has_stage:
            gap = 20
            spot_w = int(usable_w * 0.56)
            spot_x0 = inner_x
            spot_y0 = inner_y
            spot_x1 = inner_x + spot_w
            spot_y1 = inner_y + usable_h
            stage_count = len(speaking_stage)
            stage_cols = 1 if stage_count <= 2 else 2
            stage_rows = stage_count if stage_count <= 2 else 2
            stage_gap = 14
            stage_tile_w = (spot_w - (stage_cols - 1) * stage_gap) / stage_cols
            stage_tile_h = (usable_h - (stage_rows - 1) * stage_gap) / stage_rows
            for index, item in enumerate(speaking_stage):
                row = index // stage_cols
                col = index % stage_cols
                in_row = min(stage_cols, stage_count - row * stage_cols)
                row_w = in_row * stage_tile_w + (in_row - 1) * stage_gap
                x0 = spot_x0 + (spot_w - row_w) / 2 + col * (stage_tile_w + stage_gap)
                y0 = spot_y0 + row * (stage_tile_h + stage_gap)
                draw_gallery_item(
                    image, draw, item, model, t,
                    x0, y0, x0 + stage_tile_w, y0 + stage_tile_h,
                    spotlight=True,
                )

            # active_participants() already places the current/previous
            # speakers first and keeps equal-priority participants stable.
            max_others = 16 - stage_count
            if len(others) > max_others:
                visible_others = others[:max_others - 1]
                overflow_count = len(others) - len(visible_others)
            else:
                visible_others = others
                overflow_count = 0
            right_slots = list(visible_others)
            if overflow_count:
                right_slots.append({"kind": "overflow", "count": overflow_count})

            right_x = spot_x1 + gap
            right_w = usable_w - spot_w - gap
            right_gap = 12
            right_cols = 3
            right_rows = max(1, math.ceil(len(right_slots) / right_cols))
            right_tile_w = (right_w - (right_cols - 1) * right_gap) / right_cols
            right_tile_h = min(
                (usable_h - (right_rows - 1) * right_gap) / right_rows,
                310,
            )
            right_grid_h = right_rows * right_tile_h + (right_rows - 1) * right_gap
            right_y_offset = (usable_h - right_grid_h) / 2

            for index, item in enumerate(right_slots):
                row = index // right_cols
                col = index % right_cols
                x0 = right_x + col * (right_tile_w + right_gap)
                y0 = inner_y + right_y_offset + row * (right_tile_h + right_gap)
                draw_gallery_item(
                    image, draw, item, model, t,
                    x0, y0, x0 + right_tile_w, y0 + right_tile_h,
                )
        else:
            max_regular = 16
            if len(items) > max_regular:
                display_items = items[:max_regular - 1]
                display_items.append({
                    "kind": "overflow",
                    "count": len(items) - (max_regular - 1),
                })
            else:
                display_items = items
            n = len(display_items)
            cols = math.ceil(math.sqrt(n))
            rows = math.ceil(n / cols)
            tile_gap = 20
            tile_w = (usable_w - (cols - 1) * tile_gap) / cols
            tile_h = (usable_h - (rows - 1) * tile_gap) / rows

            for index, item in enumerate(display_items):
                row = index // cols
                col = index % cols
                in_row = min(cols, n - row * cols)
                row_w = in_row * tile_w + (in_row - 1) * tile_gap
                x0 = inner_x + (usable_w - row_w) / 2 + col * (tile_w + tile_gap)
                y0 = inner_y + row * (tile_h + tile_gap)
                draw_gallery_item(
                    image, draw, item, model, t,
                    x0, y0, x0 + tile_w, y0 + tile_h,
                )
    else:
        waiting_font = font(34)
        draw.text((MARGIN + main_w / 2, CONTENT_Y + CONTENT_H / 2),
                  "Ожидание участников…", font=waiting_font, fill=MUTED, anchor="mm")

    # Chat sidebar. A recording that never used chat gets no chat panel at
    # all. If chat was used anywhere, the panel appears on the first message.
    if show_chat:
        sx = sidebar_x
        sy = CONTENT_Y
        sw = SIDEBAR_W
        sh = CONTENT_H
        draw.rounded_rectangle([sx, sy, sx + sw, sy + sh], radius=26, fill=PANEL, outline="#1f2937", width=2)
        draw.text((sx + 20, sy + 14), "Чат", font=fonts["chat_title"], fill=TEXT)
        visible_chats = [
            c for c in model["chats"]
            if c["time"] <= t and (c.get("out") is None or t < c["out"])
        ]
        draw.text((sx + sw - 20, sy + 22), str(len(visible_chats)), font=fonts["meta"], fill=MUTED, anchor="ra")
        draw.line([sx + 20, sy + 54, sx + sw - 20, sy + 54], fill="#1f2937", width=2)

        if not visible_chats:
            draw.text((sx + sw / 2, sy + 180), "Сообщений пока нет", font=fonts["chat_empty"], fill=MUTED, anchor="mm")
        else:
            chat_area_w = sw - 40
            chat_area_h = sh - 86
            # Keep the most recent messages that fit in the sidebar.
            blocks = layout_chat_blocks(
                draw, visible_chats, fonts, chat_area_w - 40,
                chat_area_h, 56, 29, 14,
            )
            y = sy + 66
            for chat, lines, height in blocks:
                fill, outline, outline_width = chat_block_style(chat)
                draw.rounded_rectangle(
                    [sx + 20, y, sx + sw - 20, y + height],
                    radius=16, fill=fill, outline=outline,
                    width=outline_width,
                )
                timestamp = dt.datetime.fromtimestamp((model["t0"] / 1000.0) + chat["time"]).strftime("%H:%M")
                timestamp_w = draw.textlength(timestamp, font=fonts["chat_time"])
                sender_w = max(40, sw - 88 - timestamp_w)
                draw_chat_sender(
                    draw, chat, fonts["chat_sender"], fonts["chat_badge"],
                    sx + 40, y + 10, sender_w, y + 10,
                )
                draw.text((sx + sw - 40, y + 14), timestamp, font=fonts["chat_time"], fill=MUTED, anchor="ra")
                yy = y + 38
                for line in lines:
                    draw.text((sx + 40, yy), line, font=fonts["chat_text"], fill=TEXT)
                    yy += 29
                y += height + 14

    if show_poll:
        poll_x1 = MARGIN + main_w - POLL_OVERLAY_MARGIN
        poll_x0 = poll_x1 - POLL_OVERLAY_WIDTH
        poll_y0 = CONTENT_Y + POLL_OVERLAY_MARGIN
        poll_h = render_polls.poll_panel_height(
            draw, poll, poll_mode, fonts, POLL_OVERLAY_WIDTH,
        )
        image = render_polls.draw_poll_overlay(
            image, poll, poll_mode,
            poll_x0, poll_y0, poll_x1,
            poll_y0 + poll_h,
            fonts, t,
        )

    image.save(frame_path, "JPEG", quality=90, optimize=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--events", required=True)
    parser.add_argument("--video", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--frames-dir", required=True)
    parser.add_argument("--start", type=float, default=0.0)
    parser.add_argument("--duration", type=float, default=0.0)
    parser.add_argument("--video-only", action="store_true")
    parser.add_argument("--elapsed-offset", type=float, default=0.0)
    parser.add_argument("--status-file")
    parser.add_argument("--status-recording", default="")
    parser.add_argument("--status-base", type=float, default=0.0)
    parser.add_argument("--status-span", type=float, default=1.0)
    parser.add_argument("--chat-xml")
    parser.add_argument("--camera-cache-dir")
    parser.add_argument("--keep-frames", action="store_true")
    args = parser.parse_args()

    raw_dir = os.path.dirname(os.path.abspath(args.events))
    model = load_model(args.events, raw_dir, chat_xml=args.chat_xml)
    full_duration = probe_duration(args.video)
    start = max(0.0, args.start)
    duration = (
        args.duration
        if args.duration > 0
        else max(0.0, full_duration - start)
    )
    frames = int(math.ceil(duration * RENDER_FPS))
    frames_dir = args.frames_dir
    if os.path.isdir(frames_dir):
        shutil.rmtree(frames_dir)
    os.makedirs(frames_dir, exist_ok=True)

    if model["camera_tracks"]:
        camera_cache = args.camera_cache_dir or os.path.join(
            os.path.dirname(os.path.abspath(frames_dir)), "camera-cache",
        )
        ensure_camera_frames(model["camera_tracks"], camera_cache)

    fonts = {
        "small": font(13, bold=True),
        "title": font(28, bold=True),
        "meta": font(17),
        "chat_title": font(26, bold=True),
        "chat_empty": font(20),
        "chat_sender": font(23, bold=True),
        "chat_badge": font(14, bold=True),
        "chat_time": font(16),
        "chat_text": font(22),
        "poll_question": font(22, bold=True),
        "poll_label": font(17),
        "poll_option": font(16),
        "poll_option_small": font(14),
        "poll_percent": font(16, bold=True),
        "poll_percent_small": font(14, bold=True),
        "poll_badge": font(14, bold=True),
        "poll_status": font(11, bold=True),
        "poll_small": font(13),
    }

    for index in range(frames):
        t = start + (index + 0.5) / RENDER_FPS
        elapsed = args.elapsed_offset + (t - start)
        render_frame(
            model, t, os.path.join(frames_dir, f"frame_{index:06d}.jpg"),
            fonts, elapsed=elapsed,
        )
        if args.status_file and (index % 10 == 0 or index == frames - 1):
            fraction = (index + 1) / max(1, frames)
            percent = 100.0 * (
                args.status_base + args.status_span * 0.75 * fraction
            )
            render_status.write_status(
                args.status_file, args.status_recording,
                "render", percent, "Рендер видео",
            )
        if index % 100 == 0:
            print(f"rendered {index}/{frames}", flush=True)

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    pattern = os.path.join(frames_dir, "frame_%06d.jpg")
    cmd = [
        "ffmpeg", "-y", "-loglevel", "warning",
        "-framerate", str(RENDER_FPS), "-i", pattern,
    ]
    if not args.video_only:
        cmd.extend([
            "-ss", str(start), "-t", str(duration), "-i", args.video,
            "-map", "0:v:0", "-map", "1:a:0",
        ])
    cmd.extend([
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-r", "24",
    ])
    if not args.video_only:
        cmd.extend([
            "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
            "-shortest",
        ])
    cmd.extend(["-movflags", "+faststart", args.out])
    print("encoding", flush=True)
    render_status.run_ffmpeg_with_progress(
        cmd, args.status_file, args.status_recording,
        args.status_base, args.status_span, duration,
    )
    print("done:", args.out, flush=True)

    if not args.keep_frames:
        shutil.rmtree(frames_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
