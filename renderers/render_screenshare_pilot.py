#!/usr/bin/env python3
"""Screen-sharing layout pilot for a BBB recording.

It renders a short excerpt with the shared screen as the main content, a
participant strip/grid with webcam or avatar tiles, and the chat panel.
"""

import argparse
import datetime as dt
import glob
import math
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import render_pilot as pilot
import render_polls
import render_status
from tldraw_overlay import TldrawOverlay


W, H = pilot.W, pilot.H
RENDER_FPS = pilot.RENDER_FPS
MARGIN = pilot.MARGIN
TOP_H = pilot.TOP_H
CONTENT_Y = pilot.CONTENT_Y
CONTENT_H = pilot.CONTENT_H
MAIN_X = 40
MAIN_W = 1400
SIDEBAR_X = 1450
SIDEBAR_W = 430

BG = pilot.BG
PANEL = pilot.PANEL
PANEL_2 = pilot.PANEL_2
PANEL_3 = pilot.PANEL_3
TEXT = pilot.TEXT
MUTED = pilot.MUTED
ACCENT = pilot.ACCENT
ACCENT_SOFT = pilot.ACCENT_SOFT


def parse_deskshare_xml(path):
    root = ET.parse(path).getroot()
    events = []
    for event in root.findall("event"):
        try:
            start = float(event.attrib["start_timestamp"])
            stop = float(event.attrib["stop_timestamp"])
        except (KeyError, ValueError):
            continue
        if stop > start:
            events.append({"start": start, "stop": stop})
    return sorted(events, key=lambda event: event["start"])


def parse_slide_intervals(path):
    root = ET.parse(path).getroot()
    intervals = []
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
            stop = float(element.attrib["out"])
        except (KeyError, ValueError):
            continue
        if stop <= start:
            continue
        image_id = element.attrib.get("id", "")
        match = re.search(r"(\d+)$", image_id)
        image_id = match.group(1) if match else None
        if not image_id:
            continue
        try:
            width = float(element.attrib.get("width", 0))
            height = float(element.attrib.get("height", 0))
        except ValueError:
            continue
        if width <= 0 or height <= 0:
            continue
        intervals.append({
            "start": start,
            "stop": stop,
            "image_id": image_id,
            "width": width,
            "height": height,
            "href": href,
        })
    return sorted(intervals, key=lambda interval: interval["start"])


def parse_presenter_starts(events_path, t0):
    root = ET.parse(events_path).getroot()
    starts = []
    for event in root.findall("event"):
        if event.attrib.get("eventname") != "StartWebRTCDesktopShareEvent":
            continue
        value = event.findtext("timestampUTC")
        user_id = event.findtext("userId")
        if value and user_id:
            starts.append(((int(value) - t0) / 1000.0, user_id))
    starts.sort()
    return starts


def participant_for_user(model, user_id):
    for participant in model["participants"].values():
        if user_id in participant["user_ids"]:
            return participant
    return None


def presenter_at(model, starts, t_abs):
    current = None
    for start, user_id in starts:
        if start <= t_abs:
            current = user_id
        else:
            break
    participant = participant_for_user(model, current) if current else None
    return participant["name"] if participant else "Участник"


def current_event(events, t_abs):
    for event in events:
        if event["start"] <= t_abs < event["stop"]:
            return event
    return None


def screen_active(deskshare_events, t_abs):
    return current_event(deskshare_events, t_abs) is not None


def extract_screen_frames(video_path, start, duration, base_dir):
    os.makedirs(base_dir, exist_ok=True)
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error",
        "-ss", str(start), "-t", str(duration),
        "-i", video_path,
        "-an", "-vf", f"fps={RENDER_FPS}", "-q:v", "2",
        os.path.join(base_dir, "screen_%06d.jpg"),
    ], check=True)
    return sorted(glob.glob(os.path.join(base_dir, "screen_*.jpg")))


def extract_camera_frames_excerpt(tracks, base_dir, start, end):
    for index, track in enumerate(tracks):
        overlap_start = max(track["start"], start)
        overlap_end = min(track["end"], end)
        if overlap_end <= overlap_start:
            track["start"] = track["end"] = 0
            track["frames"] = []
            continue
        out_dir = os.path.join(base_dir, f"cam_{index:02d}")
        os.makedirs(out_dir, exist_ok=True)
        subprocess.run([
            "ffmpeg", "-y", "-loglevel", "error",
            "-ss", str(overlap_start - track["start"]),
            "-t", str(overlap_end - overlap_start),
            "-i", track["path"],
            "-an", "-vf", f"fps={RENDER_FPS}", "-q:v", "2",
            os.path.join(out_dir, "frame_%06d.jpg"),
        ], check=True)
        track["start"] = overlap_start
        track["end"] = overlap_end
        track["frames"] = sorted(glob.glob(os.path.join(out_dir, "frame_*.jpg")))
        print(f"camera {index}: {track['file']} -> {len(track['frames'])} frames", flush=True)


def draw_participant_tile(image, draw, item, x0, y0, x1, y1, speaking, fonts):
    p = item["participant"]
    border = ACCENT if speaking else PANEL_3
    if item["kind"] == "webcam":
        width_i, height_i = max(1, int(x1 - x0)), max(1, int(y1 - y0))
        bar_h = 34
        image_h = max(1, height_i - bar_h)
        frame = Image.open(item["frame"]).convert("RGB")
        background = ImageOps.fit(
            frame, (width_i, image_h),
            method=Image.Resampling.LANCZOS, centering=(0.5, 0.5),
        )
        background = background.filter(ImageFilter.GaussianBlur(18))
        background = ImageEnhance.Brightness(background).enhance(0.35)
        mask = Image.new("L", background.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [0, 0, background.size[0] - 1, background.size[1] - 1], radius=18, fill=255,
        )
        image.paste(background, (int(x0), int(y0)), mask)
        fitted = ImageOps.contain(
            frame, (width_i, image_h), method=Image.Resampling.LANCZOS,
        )
        fitted_mask = Image.new("L", fitted.size, 0)
        ImageDraw.Draw(fitted_mask).rounded_rectangle(
            [0, 0, fitted.size[0] - 1, fitted.size[1] - 1], radius=16, fill=255,
        )
        image.paste(
            fitted,
            (
                int(x0 + (width_i - fitted.width) / 2),
                int(y0 + (image_h - fitted.height) / 2),
            ),
            fitted_mask,
        )
        bar = Image.new("RGBA", (width_i, bar_h), (15, 23, 42, 215))
        bar_mask = Image.new("L", bar.size, 0)
        ImageDraw.Draw(bar_mask).rounded_rectangle(
            [0, 0, bar.size[0] - 1, bar.size[1] - 1], radius=14, fill=255,
        )
        image.paste(bar, (int(x0), int(y1 - bar_h)), bar_mask)
        draw.rounded_rectangle(
            [x0, y0, x1, y1], radius=18, outline=border,
            width=5 if speaking else 2,
        )
        draw.text(
            (x0 + 10, y1 - bar_h + 7),
            pilot.fit_text(draw, p["name"], fonts["tile_name"], width_i - 20),
            font=fonts["tile_name"], fill=TEXT,
        )
    else:
        fill = ACCENT_SOFT if speaking else PANEL_2
        draw.rounded_rectangle(
            [x0, y0, x1, y1], radius=18, fill=fill,
            outline=border, width=5 if speaking else 2,
        )
        radius = max(32, min(x1 - x0, y1 - y0) * 0.25)
        cx = x0 + (x1 - x0) / 2
        cy = y0 + (y1 - y0) * 0.40
        draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=p["color"])
        init_font = pilot.font(max(22, int(radius * 0.72)), bold=True)
        draw.text((cx, cy), p["initials"], font=init_font, fill="#0b1220", anchor="mm")
        draw.text(
            (cx, y0 + (y1 - y0) * 0.80),
            pilot.fit_text(draw, p["name"], fonts["tile_name"], x1 - x0 - 16),
            font=fonts["tile_name"], fill=TEXT, anchor="mm",
        )


def render_frame(model, desk_events, presenter_starts, screen_frames,
                 t_abs, start, duration, frame_path, fonts,
                 content_heading="ДЕМОНСТРАЦИЯ ЭКРАНА", content_label=None,
                 tldraw=None, elapsed=None):
    image = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(image)

    draw.rectangle([0, 0, W, TOP_H], fill=PANEL)
    draw.line([0, TOP_H - 1, W, TOP_H - 1], fill="#1f2937", width=2)
    draw.text((MARGIN, 10), "ЗАПИСЬ ВСТРЕЧИ", font=fonts["small"], fill=MUTED)
    draw.text(
        (MARGIN, 27),
        pilot.fit_text(draw, model["meeting_name"], fonts["title"], W - 700),
        font=fonts["title"], fill=TEXT,
    )
    start_dt = dt.datetime.fromtimestamp(model["t0"] / 1000.0)
    current_dt = start_dt + dt.timedelta(seconds=t_abs)
    elapsed_text = pilot.format_elapsed(
        (t_abs - start) if elapsed is None else elapsed
    )
    active = pilot.active_participants(model, t_abs)
    first_chat = model["chats"][0]["time"] if model["chats"] else None
    show_chat = first_chat is not None and t_abs >= first_chat
    poll, poll_mode = render_polls.visible_poll(
        model.get("polls", []), t_abs,
    )
    show_poll = poll is not None
    draw.text(
        (W - MARGIN, 32),
        f"{current_dt.strftime('%d.%m.%Y %H:%M:%S')} · {elapsed_text} · Участников: {len(active)}",
        font=fonts["meta"], fill=MUTED, anchor="ra",
    )

    # Main screen-share area
    draw.rounded_rectangle(
        [MAIN_X, CONTENT_Y, MAIN_X + MAIN_W, CONTENT_Y + CONTENT_H],
        radius=26, fill="#070d18", outline="#1f2937", width=2,
    )
    screen_header_h = 48
    screen_presenter = presenter_at(model, presenter_starts, t_abs)
    draw.rectangle(
        [MAIN_X + 2, CONTENT_Y + 2, MAIN_X + MAIN_W - 2, CONTENT_Y + screen_header_h],
        fill="#0f172a",
    )
    draw.text(
        (MAIN_X + 24, CONTENT_Y + 13),
        content_heading,
        font=fonts["small"], fill=MUTED,
    )
    label = content_label if content_label is not None else f"Экран: {screen_presenter}"
    if label:
        draw.text(
            (MAIN_X + MAIN_W - 24, CONTENT_Y + 13),
            pilot.fit_text(draw, label, fonts["screen_name"], MAIN_W - 380),
            font=fonts["screen_name"], fill=TEXT, anchor="ra",
        )

    active_content = current_event(desk_events, t_abs)
    if active_content:
        index = int((t_abs - start) * RENDER_FPS)
        if 0 <= index < len(screen_frames):
            screen = Image.open(screen_frames[index]).convert("RGB")
            if tldraw and active_content.get("image_id"):
                try:
                    overlay = tldraw.overlay_frame(
                        t_abs,
                        active_content["image_id"],
                        active_content["width"],
                        active_content["height"],
                        screen.size,
                    )
                except Exception as error:
                    print(
                        f"tldraw overlay failed at {t_abs:.3f}s: {error}",
                        flush=True,
                    )
                    overlay = None
                if overlay is not None:
                    screen = Image.alpha_composite(
                        screen.convert("RGBA"),
                        overlay,
                    ).convert("RGB")
            max_w = MAIN_W - 32
            max_h = CONTENT_H - screen_header_h - 32
            screen = ImageOps.contain(
                screen, (max_w, max_h), method=Image.Resampling.LANCZOS,
            )
            x = MAIN_X + (MAIN_W - screen.width) / 2
            y = CONTENT_Y + screen_header_h + (max_h - screen.height) / 2
            image.paste(screen, (int(x), int(y)))
    else:
        draw.text(
            (MAIN_X + MAIN_W / 2, CONTENT_Y + CONTENT_H / 2),
            "Экран не демонстрируется",
            font=fonts["meta"], fill=MUTED, anchor="mm",
        )
    draw.rounded_rectangle(
        [MAIN_X, CONTENT_Y, MAIN_X + MAIN_W, CONTENT_Y + CONTENT_H],
        radius=26, outline=PANEL_3, width=2,
    )

    # Participant panel
    participants_y = CONTENT_Y
    if show_poll:
        if show_chat:
            participants_h = 380
        else:
            participants_h = CONTENT_H - render_polls.POLL_PANEL_HEIGHT - 16
    else:
        participants_h = 500 if show_chat else CONTENT_H
    draw.rounded_rectangle(
        [SIDEBAR_X, participants_y, SIDEBAR_X + SIDEBAR_W, participants_y + participants_h],
        radius=26, fill=PANEL, outline="#1f2937", width=2,
    )
    draw.text((SIDEBAR_X + 22, participants_y + 20), "Участники", font=fonts["section"], fill=TEXT)
    draw.text(
        (SIDEBAR_X + SIDEBAR_W - 22, participants_y + 30),
        str(len(active)), font=fonts["meta"], fill=MUTED, anchor="ra",
    )

    items = []
    for participant in active:
        cameras = pilot.active_cameras_for(model, participant, t_abs)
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

    total_items = len(items)
    items.sort(
        key=lambda item: 0 if pilot.is_talking(model, item["participant"], t_abs) else 1
    )
    if total_items > 8:
        items = items[:7]
        items.append({"kind": "overflow", "count": total_items - 7})
    else:
        items = items[:8]
    gap = 10
    tile_top = participants_y + 64
    tile_bottom = participants_y + participants_h - 12
    cols = 1 if len(items) <= 2 else 2
    tile_w = (SIDEBAR_W - 40 - (cols - 1) * gap) / cols
    rows = max(1, math.ceil(len(items) / cols)) if items else 1
    available_h = tile_bottom - tile_top
    tile_h = min(
        (available_h - (rows - 1) * gap) / rows,
        tile_w * 0.75,
    )
    for index, item in enumerate(items):
        row = index // cols
        col = index % cols
        x0 = SIDEBAR_X + 20 + col * (tile_w + gap)
        y0 = tile_top + row * (tile_h + gap)
        if item["kind"] == "overflow":
            pilot.draw_overflow_tile(draw, item["count"], x0, y0, x0 + tile_w, y0 + tile_h)
            continue
        speaking = pilot.is_talking(model, item["participant"], t_abs)
        draw_participant_tile(
            image, draw, item, x0, y0, x0 + tile_w, y0 + tile_h,
            speaking, fonts,
        )

    if show_poll:
        poll_y = participants_y + participants_h + 16
        render_polls.draw_poll_panel(
            draw,
            poll,
            poll_mode,
            SIDEBAR_X,
            poll_y,
            SIDEBAR_X + SIDEBAR_W,
            poll_y + render_polls.POLL_PANEL_HEIGHT,
            fonts,
            t_abs,
        )

    # Chat panel: hidden if chat was never used, otherwise it appears with
    # the first message. Before that, the participant panel uses full height.
    if show_chat:
        chat_y = participants_y + participants_h + 16
        if show_poll:
            chat_y += render_polls.POLL_PANEL_HEIGHT + 16
        chat_h = CONTENT_Y + CONTENT_H - chat_y
        draw.rounded_rectangle(
            [SIDEBAR_X, chat_y, SIDEBAR_X + SIDEBAR_W, chat_y + chat_h],
            radius=26, fill=PANEL, outline="#1f2937", width=2,
        )
        visible_chats = [chat for chat in model["chats"] if chat["time"] <= t_abs]
        draw.text((SIDEBAR_X + 22, chat_y + 18), "Чат", font=fonts["section"], fill=TEXT)
        draw.text(
            (SIDEBAR_X + SIDEBAR_W - 22, chat_y + 28),
            str(len(visible_chats)), font=fonts["meta"], fill=MUTED, anchor="ra",
        )
        draw.line(
            [SIDEBAR_X + 22, chat_y + 62, SIDEBAR_X + SIDEBAR_W - 22, chat_y + 62],
            fill="#1f2937", width=2,
        )
        if not visible_chats:
            draw.text(
                (SIDEBAR_X + SIDEBAR_W / 2, chat_y + 180),
                "Сообщений пока нет", font=fonts["chat_empty"], fill=MUTED, anchor="mm",
            )
        else:
            chat_area_h = chat_h - 80
            chat_area_w = SIDEBAR_W - 48
            blocks = []
            total_h = 0
            for chat in reversed(visible_chats):
                lines = pilot.wrap_text(draw, chat["message"], fonts["chat_text"], chat_area_w - 28)
                height = 28 + len(lines) * 23 + 16
                if total_h + height > chat_area_h and blocks:
                    break
                blocks.append((chat, lines, height))
                total_h += height + 10
            blocks.reverse()
            y = chat_y + 78
            for chat, lines, height in blocks:
                draw.rounded_rectangle(
                    [SIDEBAR_X + 20, y, SIDEBAR_X + SIDEBAR_W - 20, y + height],
                    radius=14, fill=PANEL_2, outline="#263244", width=1,
                )
                timestamp = dt.datetime.fromtimestamp(
                    (model["t0"] / 1000.0) + chat["time"]
                ).strftime("%H:%M")
                timestamp_w = draw.textlength(timestamp, font=fonts["chat_time"])
                sender_w = max(36, SIDEBAR_W - 76 - timestamp_w)
                draw.text(
                    (SIDEBAR_X + 34, y + 9),
                    pilot.fit_text(draw, chat["sender"], fonts["chat_sender"], sender_w),
                    font=fonts["chat_sender"], fill=chat["sender_color"],
                )
                draw.text(
                    (SIDEBAR_X + SIDEBAR_W - 34, y + 12), timestamp,
                    font=fonts["chat_time"], fill=MUTED, anchor="ra",
                )
                yy = y + 32
                for line in lines:
                    draw.text((SIDEBAR_X + 34, yy), line, font=fonts["chat_text"], fill=TEXT)
                    yy += 23
                y += height + 10

    image.save(frame_path, "JPEG", quality=90, optimize=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--events", required=True)
    parser.add_argument("--video", required=True)
    parser.add_argument("--deskshare-video")
    parser.add_argument("--deskshare-xml")
    parser.add_argument("--slides-svg")
    parser.add_argument("--slides-video")
    parser.add_argument("--tldraw-json")
    parser.add_argument("--panzooms")
    parser.add_argument("--video-only", action="store_true")
    parser.add_argument("--elapsed-offset", type=float, default=0.0)
    parser.add_argument("--status-file")
    parser.add_argument("--status-recording", default="")
    parser.add_argument("--status-base", type=float, default=0.0)
    parser.add_argument("--status-span", type=float, default=1.0)
    parser.add_argument("--out", required=True)
    parser.add_argument("--frames-dir", required=True)
    parser.add_argument("--start", type=float, default=0.0)
    parser.add_argument("--duration", type=float, default=0.0)
    parser.add_argument("--fallback-gallery", action="store_true")
    parser.add_argument("--keep-frames", action="store_true")
    args = parser.parse_args()

    raw_dir = os.path.dirname(os.path.abspath(args.events))
    model = pilot.load_model(args.events, raw_dir)
    tldraw = None
    if args.slides_svg:
        desk_events = parse_slide_intervals(args.slides_svg)
        content_video = args.slides_video or args.video
        if args.tldraw_json and os.path.isfile(args.tldraw_json):
            panzooms = args.panzooms or os.path.join(
                os.path.dirname(os.path.abspath(args.slides_svg)),
                "panzooms.xml",
            )
            cache_dir = os.path.join(
                os.path.dirname(os.path.abspath(args.frames_dir)),
                "tldraw-cache",
            )
            tldraw = TldrawOverlay(args.tldraw_json, panzooms, cache_dir)
        presenter_starts = []
        content_heading = "ПРЕЗЕНТАЦИЯ"
        content_label = ""
    else:
        if not args.deskshare_video or not args.deskshare_xml:
            parser.error("provide either --slides-svg or --deskshare-video with --deskshare-xml")
        desk_events = parse_deskshare_xml(args.deskshare_xml)
        content_video = args.deskshare_video
        presenter_starts = parse_presenter_starts(args.events, model["t0"])
        content_heading = "ДЕМОНСТРАЦИЯ ЭКРАНА"
        content_label = None
    if args.duration <= 0:
        args.duration = max(0.0, pilot.probe_duration(args.video) - args.start)

    frames_dir = args.frames_dir
    if os.path.isdir(frames_dir):
        shutil.rmtree(frames_dir)
    os.makedirs(frames_dir, exist_ok=True)

    segment_end = args.start + args.duration
    extract_camera_frames_excerpt(
        model["camera_tracks"], os.path.join(frames_dir, "camera"),
        args.start, segment_end,
    )
    screen_frames = extract_screen_frames(
        content_video, args.start, args.duration,
        os.path.join(frames_dir, "screen"),
    )
    print(f"screen frames: {len(screen_frames)}", flush=True)

    fonts = {
        "small": pilot.font(13, bold=True),
        "title": pilot.font(28, bold=True),
        "meta": pilot.font(17),
        "section": pilot.font(24, bold=True),
        "screen_name": pilot.font(18),
        "tile_name": pilot.font(17, bold=True),
        "chat_empty": pilot.font(20),
        "chat_sender": pilot.font(18, bold=True),
        "chat_time": pilot.font(14),
        "chat_text": pilot.font(18),
        "poll_question": pilot.font(22, bold=True),
        "poll_label": pilot.font(17),
        "poll_option": pilot.font(16),
        "poll_option_small": pilot.font(14),
        "poll_percent": pilot.font(16, bold=True),
        "poll_percent_small": pilot.font(14, bold=True),
        "poll_badge": pilot.font(14, bold=True),
        "poll_status": pilot.font(11, bold=True),
        "poll_small": pilot.font(13),
    }
    gallery_fonts = {
        "small": pilot.font(13, bold=True),
        "title": pilot.font(28, bold=True),
        "meta": pilot.font(17),
        "chat_title": pilot.font(26, bold=True),
        "chat_empty": pilot.font(20),
        "chat_sender": pilot.font(23, bold=True),
        "chat_time": pilot.font(16),
        "chat_text": pilot.font(22),
        "poll_question": pilot.font(22, bold=True),
        "poll_label": pilot.font(17),
        "poll_option": pilot.font(16),
        "poll_option_small": pilot.font(14),
        "poll_percent": pilot.font(16, bold=True),
        "poll_percent_small": pilot.font(14, bold=True),
        "poll_badge": pilot.font(14, bold=True),
        "poll_status": pilot.font(11, bold=True),
        "poll_small": pilot.font(13),
    }

    frames = int(math.ceil(args.duration * RENDER_FPS))
    for index in range(frames):
        t_abs = args.start + (index + 0.5) / RENDER_FPS
        frame_path = os.path.join(frames_dir, f"frame_{index:06d}.jpg")
        if args.fallback_gallery and not screen_active(desk_events, t_abs):
            elapsed = args.elapsed_offset + (t_abs - args.start)
            pilot.render_frame(
                model, t_abs, frame_path, gallery_fonts, elapsed=elapsed,
            )
        else:
            elapsed = args.elapsed_offset + (t_abs - args.start)
            render_frame(
                model, desk_events, presenter_starts, screen_frames,
                t_abs, args.start, args.duration,
                frame_path, fonts,
                content_heading=content_heading,
                content_label=content_label,
                tldraw=tldraw,
                elapsed=elapsed,
            )
        if args.status_file and (index % 10 == 0 or index == frames - 1):
            fraction = (index + 1) / max(1, frames)
            percent = 100.0 * (
                args.status_base + args.status_span * fraction
            )
            render_status.write_status(
                args.status_file, args.status_recording,
                "render", percent, "Рендер видео",
            )
        if index % 50 == 0:
            print(f"rendered {index}/{frames}", flush=True)

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    pattern = os.path.join(frames_dir, "frame_%06d.jpg")
    cmd = [
        "ffmpeg", "-y", "-loglevel", "warning",
        "-framerate", str(RENDER_FPS), "-i", pattern,
    ]
    if not args.video_only:
        cmd.extend([
            "-ss", str(args.start), "-t", str(args.duration), "-i", args.video,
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
    if args.status_file:
        render_status.write_status(
            args.status_file,
            args.status_recording,
            "encoding",
            100.0 * (args.status_base + args.status_span * 0.98),
            "Кодирование видео",
        )
    subprocess.run(cmd, check=True)
    print("done:", args.out, flush=True)

    if not args.keep_frames:
        shutil.rmtree(frames_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
