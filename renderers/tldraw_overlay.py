#!/usr/bin/env python3
"""Overlay BigBlueButton tldraw annotations on custom-rendered slide frames.

BBB 3.x records slide annotations in tldraw.json.  bbb-dl does not download
that file, so the normal custom renderer only sees the slide image.  This
module reconstructs which tldraw shapes are visible at a recording timestamp,
renders them with the same shape classes used by bbb-export-annotations, and
places the transparent overlay back on the slide.
"""

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from collections import OrderedDict
from xml.etree import ElementTree as ET

import cairosvg
from PIL import Image


ANNOTATIONS_DIR = os.environ.get(
    "BBB_ANNOTATIONS_DIR",
    "/usr/local/bigbluebutton/bbb-export-annotations",
)
NODE_BIN = os.environ.get("BBB_NODE_BIN") or shutil.which("node") or "/usr/bin/node"
NODE_RENDERER = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "render_annotations.mjs",
)

MAX_PAGE_WIDTH = 1440.0
MAX_PAGE_HEIGHT = 1080.0
OVERLAY_SCALE = 2.0
MEMORY_CACHE_ENTRIES = 16


def _digits(value):
    match = re.search(r"(\d+)$", value or "")
    return match.group(1) if match else None


def parse_panzooms(path):
    """Return (timestamp, (x, y, width, height)) entries from panzooms.xml."""

    if not path or not os.path.isfile(path):
        return []
    result = []
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return []
    for event in root.findall("event"):
        value = event.findtext("viewBox")
        if not value:
            continue
        try:
            parts = [float(part) for part in value.split()]
        except ValueError:
            continue
        if len(parts) != 4 or parts[2] <= 0 or parts[3] <= 0:
            continue
        try:
            timestamp = float(event.attrib["timestamp"])
        except (KeyError, ValueError):
            continue
        result.append((timestamp, tuple(parts)))
    result.sort(key=lambda item: item[0])
    return result


def _find_ts(entries, time_value):
    """Find the last entry whose timestamp is <= time_value."""

    found = None
    for entry in entries:
        if entry[0] > time_value:
            break
        found = entry
    return found


class TldrawOverlay:
    def __init__(self, tldraw_json, panzooms_xml, cache_dir):
        self.path = tldraw_json
        self.panzooms = parse_panzooms(panzooms_xml)
        self.cache_dir = cache_dir
        self._tldraw = None
        self._memory_cache = OrderedDict()
        self._consecutive_failures = 0
        self._disabled = False
        if cache_dir:
            os.makedirs(cache_dir, exist_ok=True)

    def _cache_get(self, key):
        value = self._memory_cache.get(key)
        if value is not None:
            self._memory_cache.move_to_end(key)
        return value

    def _cache_put(self, key, value):
        self._memory_cache[key] = value
        self._memory_cache.move_to_end(key)
        while len(self._memory_cache) > MEMORY_CACHE_ENTRIES:
            self._memory_cache.popitem(last=False)

    def _load(self):
        if self._tldraw is not None:
            return self._tldraw
        if not self.path or not os.path.isfile(self.path):
            self._tldraw = {}
            return self._tldraw
        try:
            data = json.load(open(self.path, encoding="utf-8"))
        except (OSError, ValueError) as error:
            print(f"tldraw overlay: cannot read {self.path}: {error}", flush=True)
            data = {}
        self._tldraw = data if isinstance(data, dict) else {}
        return self._tldraw

    def _slide_data(self, image_id):
        data = self._load()
        for key in (str(image_id), image_id):
            slide = data.get(key)
            if isinstance(slide, dict):
                return slide
        return None

    @staticmethod
    def _active_shapes(slide, time_value):
        active = {}
        for entry in slide.get("shapes", []):
            try:
                timestamp = float(entry["timestamp"])
            except (KeyError, TypeError, ValueError):
                continue
            try:
                undo = float(entry.get("undo", -1))
            except (TypeError, ValueError):
                undo = -1.0
            if timestamp > time_value:
                continue
            if undo != -1 and undo <= time_value:
                continue
            shape = entry.get("shape_data")
            if not isinstance(shape, dict) or not shape.get("type"):
                continue
            key = shape.get("id") or entry.get("id")
            active[key] = shape
        return sorted(
            active.values(),
            key=lambda shape: (str(shape.get("index", "")), str(shape.get("id", ""))),
        )

    @staticmethod
    def _state_hash(shapes, slide_width, slide_height):
        payload = json.dumps(
            [slide_width, slide_height, shapes],
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]

    def _page_overlay(self, shapes, slide_width, slide_height):
        if self._disabled:
            raise RuntimeError("tldraw overlay disabled after repeated failures")
        state_hash = self._state_hash(shapes, slide_width, slide_height)
        memory_key = ("page", state_hash)
        cached = self._cache_get(memory_key)
        if cached is not None:
            return cached, state_hash

        scale = min(
            MAX_PAGE_WIDTH / slide_width,
            MAX_PAGE_HEIGHT / slide_height,
        )
        page_width = slide_width * scale
        page_height = slide_height * scale
        png_path = os.path.join(self.cache_dir or tempfile.gettempdir(), f"tldraw-{state_hash}.png")
        try:
            if not os.path.isfile(png_path):
                with tempfile.TemporaryDirectory(prefix="bbb-tldraw-") as temp_dir:
                    input_path = os.path.join(temp_dir, "shapes.json")
                    svg_path = os.path.join(temp_dir, "shapes.svg")
                    with open(input_path, "w", encoding="utf-8") as input_file:
                        json.dump(
                            {
                                "width": page_width,
                                "height": page_height,
                                "scale": OVERLAY_SCALE,
                                "shapes": shapes,
                            },
                            input_file,
                        )
                    environment = os.environ.copy()
                    environment["BBB_ANNOTATIONS_DIR"] = ANNOTATIONS_DIR
                    if shutil.which(NODE_BIN):
                        subprocess.run(
                            [NODE_BIN, NODE_RENDERER, input_path, svg_path],
                            cwd=ANNOTATIONS_DIR,
                            env=environment,
                            check=True,
                            stdout=subprocess.DEVNULL,
                            timeout=300,
                            stdin=subprocess.DEVNULL,
                        )
                    else:
                        raise RuntimeError(f"node is not installed: {NODE_BIN}")
                    temporary_png = png_path + f".{os.getpid()}.tmp"
                    cairosvg.svg2png(
                        url=svg_path,
                        write_to=temporary_png,
                    )
                    os.replace(temporary_png, png_path)
            image = Image.open(png_path).convert("RGBA")
        except Exception:
            self._consecutive_failures += 1
            if self._consecutive_failures >= 3:
                self._disabled = True
            raise
        self._consecutive_failures = 0
        self._cache_put(memory_key, image)
        return image, state_hash

    def _current_viewbox(self, time_value, slide_width, slide_height):
        found = _find_ts(self.panzooms, time_value)
        if not found:
            return (0.0, 0.0, slide_width, slide_height)
        return found[1]

    @staticmethod
    def _element_rect(viewbox, frame_width, frame_height):
        aspect = viewbox[2] / viewbox[3]
        element_width = frame_width
        element_height = int(math.trunc(element_width / aspect / 2) * 2)
        if element_height > frame_height:
            element_height = frame_height
            element_width = int(math.trunc(element_height * aspect / 2) * 2)
        left = int((frame_width - element_width) / 2)
        top = int((frame_height - element_height) / 2)
        return left, top, element_width, element_height

    def overlay_frame(self, time_value, image_id, slide_width, slide_height, frame_size):
        """Return a transparent frame-sized overlay, or None."""

        if self._disabled:
            return None
        slide = self._slide_data(image_id)
        if not slide:
            return None
        shapes = self._active_shapes(slide, time_value)
        if not shapes:
            return None

        page_overlay, state_hash = self._page_overlay(
            shapes,
            slide_width,
            slide_height,
        )
        viewbox = self._current_viewbox(
            time_value,
            slide_width,
            slide_height,
        )
        frame_width, frame_height = frame_size
        cache_key = (
            "frame",
            state_hash,
            round(viewbox[0], 3),
            round(viewbox[1], 3),
            round(viewbox[2], 3),
            round(viewbox[3], 3),
            frame_width,
            frame_height,
        )
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached

        frame_key = hashlib.sha256(
            repr(cache_key).encode("utf-8")
        ).hexdigest()[:20]
        final_path = os.path.join(self.cache_dir or tempfile.gettempdir(), f"tldraw-frame-{frame_key}.png")
        if os.path.isfile(final_path):
            result = Image.open(final_path).convert("RGBA")
            self._cache_put(cache_key, result)
            return result

        left, top, element_width, element_height = self._element_rect(
            viewbox,
            frame_width,
            frame_height,
        )
        page_scale = min(
            MAX_PAGE_WIDTH / slide_width,
            MAX_PAGE_HEIGHT / slide_height,
        )
        overlay_scale = page_overlay.width / (slide_width * page_scale)

        # Map destination frame pixels back to the full-page overlay.
        a = (viewbox[2] / element_width) * page_scale * overlay_scale
        c = (
            viewbox[0] - left * viewbox[2] / element_width
        ) * page_scale * overlay_scale
        e = (viewbox[3] / element_height) * page_scale * overlay_scale
        f = (
            viewbox[1] - top * viewbox[3] / element_height
        ) * page_scale * overlay_scale
        mapped = page_overlay.transform(
            (frame_width, frame_height),
            Image.Transform.AFFINE,
            (a, 0.0, c, 0.0, e, f),
            resample=Image.Resampling.BICUBIC,
            fillcolor=(0, 0, 0, 0),
        )
        result = Image.new("RGBA", (frame_width, frame_height), (0, 0, 0, 0))
        result.alpha_composite(
            mapped.crop((left, top, left + element_width, top + element_height)),
            (left, top),
        )
        if self.cache_dir:
            result.save(final_path, "PNG")
        self._cache_put(cache_key, result)
        return result
