"""Poll event parsing and sidebar panel rendering for custom recordings.

The native BBB recording package only exports published poll results in
``polls.json``.  The raw ``events.xml`` also contains poll start, individual
votes, poll stop and publication events, so the custom renderer can show a
temporary voting card while votes are actually arriving.
"""

import html
import json
import re
from xml.etree import ElementTree as ET

from PIL import Image, ImageDraw


ACTIVE_GRACE_SECONDS = 15.0
FINAL_DISPLAY_SECONDS = 12.0

ACCENT = "#38bdf8"
GOOD = "#22c55e"
MUTED = "#94a3b8"
TEXT = "#f8fafc"
PANEL = "#111827"
PANEL_3 = "#334155"
TRACK = "#1e293b"


def _event_time(event, t0, timeline=None):
    if timeline is not None:
        return timeline.map_event_time(event, span_only=True)
    value = event.findtext("timestampUTC")
    if value:
        try:
            return (int(value) - t0) / 1000.0
        except ValueError:
            pass
    value = event.attrib.get("timestamp")
    if value:
        try:
            return int(value) / 1000.0
        except ValueError:
            pass
    return None


def _clean_label(value):
    if value is None:
        return ""
    text = html.unescape(str(value))
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_options(value):
    if not value:
        return []
    try:
        data = json.loads(value)
    except (TypeError, ValueError):
        return []
    if isinstance(data, dict):
        data = data.get("answers") or data.get("options") or []
    if not isinstance(data, list):
        return []
    options = []
    for index, option in enumerate(data):
        if isinstance(option, dict):
            label = (
                option.get("key")
                or option.get("label")
                or option.get("text")
                or option.get("answer")
                or ""
            )
            option_id = option.get("id", index)
            votes = option.get("numVotes", option.get("num_votes", 0))
            correct = option.get(
                "isCorrectAnswer",
                option.get("is_correct_answer", False),
            )
        else:
            label = option
            option_id = index
            votes = 0
            correct = False
        if isinstance(correct, str):
            correct = correct.strip().lower() == "true"
        options.append({
            "id": option_id,
            "label": _clean_label(label),
            "votes": max(0, int(votes or 0)),
            "correct": bool(correct),
        })
    return options


def parse_polls(events, t0, timeline=None):
    """Build a time-ordered poll list from raw BBB events."""
    polls = {}
    order = []

    for event in events:
        name = event.attrib.get("eventname", "")
        if name not in (
            "PollStartedRecordEvent",
            "UserRespondedToPollRecordEvent",
            "PollPublishedRecordEvent",
            "PollStoppedRecordEvent",
        ):
            continue
        timestamp = _event_time(event, t0, timeline)
        if timestamp is None:
            continue
        poll_id = event.findtext("pollId") or ""
        if not poll_id:
            continue
        poll = polls.get(poll_id)
        if poll is None:
            poll = {
                "id": poll_id,
                "question": "",
                "type": "",
                "options": [],
                "start": timestamp,
                "votes": [],
                "voters": set(),
                "published": None,
                "stopped": None,
                "results": [],
                "num_respondents": None,
                "num_responders": None,
                "is_quiz": False,
                "show_correct_answer": False,
            }
            polls[poll_id] = poll
            order.append(poll_id)

        if name == "PollStartedRecordEvent":
            poll["start"] = timestamp
            poll["question"] = _clean_label(event.findtext("question"))
            poll["type"] = (event.findtext("type") or "").strip()
            poll["options"] = _parse_options(event.findtext("answers"))
        elif name == "UserRespondedToPollRecordEvent":
            user_id = event.findtext("userId") or ""
            answer_id = event.findtext("answerId")
            try:
                answer_id = int(answer_id) if answer_id is not None else None
            except ValueError:
                answer_id = None
            poll["votes"].append({
                "time": timestamp,
                "user_id": user_id,
                "answer_id": answer_id,
                "answer": _clean_label(event.findtext("answer")),
            })
            if user_id:
                poll["voters"].add(user_id)
        elif name == "PollPublishedRecordEvent":
            poll["published"] = timestamp
            question = _clean_label(event.findtext("question"))
            if question:
                poll["question"] = question
            published_answers = _parse_options(event.findtext("answers"))
            if published_answers:
                poll["results"] = published_answers
            poll["num_respondents"] = _int_or_none(
                event.findtext("numRespondents")
            )
            poll["num_responders"] = _int_or_none(
                event.findtext("numResponders")
            )
            poll["is_quiz"] = (
                (event.findtext("isQuiz") or "").lower() == "true"
            )
            poll["show_correct_answer"] = (
                (event.findtext("showCorrectAnswer") or "").lower() == "true"
            )
        elif name == "PollStoppedRecordEvent":
            poll["stopped"] = timestamp

    result = []
    for poll_id in order:
        poll = polls[poll_id]
        _finalize_poll(poll)
        result.append(poll)
    result.sort(key=lambda item: item["start"])
    return result


def _int_or_none(value):
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _finalize_poll(poll):
    if not poll["results"] and poll["options"]:
        # Some BBB versions publish only vote keys; fill percentages from
        # the recorded response events.
        counts = {}
        for vote in poll["votes"]:
            answer_id = vote.get("answer_id")
            if answer_id is not None:
                counts[answer_id] = counts.get(answer_id, 0) + 1
        poll["results"] = [
            {
                "id": option["id"],
                "label": option["label"],
                "votes": counts.get(option["id"], 0),
                "correct": False,
            }
            for option in poll["options"]
        ]

    if poll["results"]:
        # If published data has only labels, use start-event labels as a
        # fallback for ids that are still known.
        start_labels = {
            option["id"]: option["label"] for option in poll["options"]
        }
        for option in poll["results"]:
            if not option["label"]:
                option["label"] = start_labels.get(option["id"], "")
        poll["total_votes"] = sum(option["votes"] for option in poll["results"])
    else:
        poll["total_votes"] = len(poll["votes"])

    poll["respondents"] = (
        poll["num_respondents"]
        if poll["num_respondents"] is not None
        else len(poll["voters"])
    )
    if poll["respondents"] == 0 and poll["votes"]:
        poll["respondents"] = len(poll["voters"]) or len(poll["votes"])
    poll["active_respondents"] = (
        len(poll["voters"]) if poll["voters"] else len(poll["votes"])
    )
    if not poll["results"] and not poll["total_votes"]:
        poll["total_votes"] = (
            poll.get("num_responders")
            or poll.get("respondents")
            or 0
        )
    poll["last_vote"] = (
        max(vote["time"] for vote in poll["votes"])
        if poll["votes"] else None
    )
    poll["has_votes"] = bool(
        poll["total_votes"] > 0
        or poll["respondents"] > 0
        or poll["votes"]
    )


def visible_poll(polls, t):
    """Return ``(poll, mode)`` for the card visible at time ``t``."""
    candidates = []
    for poll in polls:
        if not poll.get("has_votes"):
            continue
        published = poll.get("published")
        if (
            published is not None
            and published <= t <= published + FINAL_DISPLAY_SECONDS
        ):
            candidates.append((published, 1, "final", poll))

        recent_votes = [
            vote["time"] for vote in poll.get("votes", [])
            if vote["time"] <= t
        ]
        if not recent_votes:
            continue
        last_active_vote = max(recent_votes)
        if t > last_active_vote + ACTIVE_GRACE_SECONDS:
            continue
        active_end = published if published is not None else poll.get("stopped")
        if active_end is not None and t >= active_end:
            continue
        candidates.append((last_active_vote, 0, "active", poll))

    if not candidates:
        return None, None
    _, _, mode, poll = max(candidates, key=lambda item: (item[0], item[1]))
    return poll, mode


def activity_intervals(polls, duration):
    """Preserve only the portions where a poll card can be visible."""
    intervals = []
    for poll in polls:
        if not poll.get("has_votes"):
            continue
        for vote in poll.get("votes", []):
            start = vote["time"]
            end = min(duration, start + ACTIVE_GRACE_SECONDS)
            if end > start:
                intervals.append((start, end))
        published = poll.get("published")
        if published is not None:
            end = min(duration, published + FINAL_DISPLAY_SECONDS)
            if end > published:
                intervals.append((published, end))
    return intervals


def _fit_text(draw, text, font, max_width):
    if draw.textlength(text, font=font) <= max_width:
        return text
    ellipsis = "…"
    while text and draw.textlength(text + ellipsis, font=font) > max_width:
        text = text[:-1]
    return (text.rstrip() + ellipsis) if text else ellipsis


def _wrap_text(draw, text, font, max_width, max_lines=None):
    text = " ".join(text.split())
    words = text.split()
    lines = []
    current = ""
    for word in words:
        test = (current + " " + word).strip()
        if draw.textlength(test, font=font) <= max_width:
            current = test
            continue
        if current:
            lines.append(current)
        current = word
        if max_lines is not None and len(lines) == max_lines:
            break
    if current and (max_lines is None or len(lines) < max_lines):
        lines.append(current)
    if not lines:
        return [""]
    consumed = " ".join(lines)
    if len(consumed) < len(text):
        lines[-1] = _fit_text(draw, lines[-1] + " …", font, max_width)
    return lines


def _active_respondents(poll, at_time=None):
    votes = poll.get("votes", [])
    if at_time is not None:
        votes = [vote for vote in votes if vote["time"] <= at_time]
    voters = {vote["user_id"] for vote in votes if vote.get("user_id")}
    return len(voters) if voters else len(votes)


def _poll_options(poll, mode):
    options = poll.get("results") if mode == "final" else poll.get("options")
    return options or []


def _poll_row_height(mode, option_count):
    if mode == "active":
        return 30.0 if option_count >= 5 else 34.0
    return 46.0 if option_count >= 5 else 52.0


def poll_panel_height(draw, poll, mode, fonts, width):
    inner_w = width - 40
    lines = _wrap_text(
        draw, poll.get("question") or "Опрос",
        fonts["poll_question"], inner_w,
    )
    options = _poll_options(poll, mode)
    body_h = (
        len(options) * _poll_row_height(mode, len(options))
        if options else 40.0
    )
    return 66.0 + len(lines) * 27.0 + 7.0 + body_h + 52.0


def _footer(draw, poll, mode, x0, y0, x1, y1, fonts, at_time=None):
    draw.line([x0 + 20, y1 - 40, x1 - 20, y1 - 40], fill=PANEL_3, width=1)
    small = fonts["poll_small"]
    if mode == "active":
        text = f"Уже ответили: {_active_respondents(poll, at_time)}"
    else:
        text = f"Ответов: {poll['total_votes']}"
    draw.text((x0 + 20, y1 - 26), text, font=small, fill=MUTED)
    if mode == "final" and poll.get("respondents") != poll.get("total_votes"):
        draw.text(
        (x1 - 20, y1 - 26),
            f"Участников: {poll.get('respondents', 0)}",
            font=small, fill=MUTED, anchor="ra",
        )


def draw_poll_panel(draw, poll, mode, x0, y0, x1, y1, fonts, at_time=None,
                    panel_fill=PANEL, panel_outline="#1f2937"):
    """Draw a poll card using the same outer geometry as sidebar panels."""
    draw.rounded_rectangle(
        [x0, y0, x1, y1],
        radius=26,
        fill=panel_fill,
        outline=panel_outline,
        width=2,
    )
    draw.rounded_rectangle(
        [x0 + 20, y0 + 18, x0 + 122, y0 + 51],
        radius=16,
        fill=ACCENT,
    )
    draw.text(
        (x0 + 71, y0 + 34),
        "ОПРОС",
        font=fonts["poll_badge"],
        fill="#081322",
        anchor="mm",
    )
    draw.text(
        (x1 - 20, y0 + 35),
        "ИДЁТ ГОЛОСОВАНИЕ" if mode == "active" else "РЕЗУЛЬТАТЫ",
        font=fonts["poll_status"],
        fill=MUTED,
        anchor="rm",
    )

    inner_w = x1 - x0 - 40
    question_font = fonts["poll_question"]
    question_lines = _wrap_text(
        draw, poll.get("question") or "Опрос", question_font, inner_w,
    )
    q_y = y0 + 66
    for line in question_lines:
        draw.text((x0 + 20, q_y), line, font=question_font, fill=TEXT)
        q_y += 27
    body_y = q_y + 7
    body_bottom = y1 - 52
    body_h = max(20, body_bottom - body_y)

    visible = _poll_options(poll, mode)

    if not visible:
        draw.text(
            (x0 + 20, body_y + 18),
            "Открытый ответ" if poll.get("type") == "R-" else "Нет вариантов",
            font=fonts["poll_label"],
            fill=MUTED,
        )
        _footer(draw, poll, mode, x0, y0, x1, y1, fonts, at_time)
        return

    row_h = body_h / len(visible)
    if mode == "active":
        label_font = (
            fonts["poll_option_small"] if len(visible) >= 5
            else fonts["poll_option"]
        )
        label_h = max(13, min(22, int(row_h - 4)))
        for index, option in enumerate(visible):
            row_y = body_y + index * row_h
            label = _fit_text(
                draw, f"•  {option['label']}", label_font, inner_w,
            )
            draw.text((x0 + 20, row_y), label, font=label_font, fill=TEXT)
    else:
        total = poll.get("total_votes", 0) or 0
        if len(visible) >= 5:
            label_font = fonts["poll_option_small"]
            percent_font = fonts["poll_percent_small"]
            bar_h = 6
        else:
            label_font = fonts["poll_option"]
            percent_font = fonts["poll_percent"]
            bar_h = 9
        for index, option in enumerate(visible):
            row_y = body_y + index * row_h
            votes = option.get("votes")
            correct = (
                poll.get("is_quiz")
                and poll.get("show_correct_answer")
                and option.get("correct")
            )
            label_text = ("✓ " if correct else "") + option["label"]
            label = _fit_text(draw, label_text, label_font, inner_w - 92)
            draw.text((x0 + 20, row_y), label, font=label_font, fill=TEXT)
            if votes is not None and total:
                percent = round(votes * 100 / total)
                draw.text(
            (x1 - 20, row_y),
                    f"{votes} · {percent}%",
                    font=percent_font,
                    fill=TEXT,
                    anchor="ra",
                )
            if votes is not None:
                bar_y = min(
                    row_y + label_font.size + 1,
                    row_y + max(15, row_h - 7),
                )
                draw.rounded_rectangle(
                    [x0 + 20, bar_y, x1 - 20, bar_y + bar_h],
                    radius=bar_h // 2,
                    fill=TRACK,
                )
                fill_w = int((inner_w) * (votes / total)) if total else 0
                if fill_w > 0:
                    draw.rounded_rectangle(
                        [x0 + 20, bar_y, x0 + 20 + max(bar_h, fill_w), bar_y + bar_h],
                        radius=bar_h // 2,
                        fill=GOOD if correct else ACCENT,
                    )

    _footer(draw, poll, mode, x0, y0, x1, y1, fonts, at_time)


def draw_poll_overlay(image, poll, mode, x0, y0, x1, y1, fonts,
                      at_time=None):
    """Draw a translucent floating poll over the main content."""

    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    layer_draw = ImageDraw.Draw(layer)
    draw_poll_panel(
        layer_draw, poll, mode, x0, y0, x1, y1, fonts, at_time,
        panel_fill=(17, 24, 39, 205),
        panel_outline=(71, 85, 105, 225),
    )
    return Image.alpha_composite(
        image.convert("RGBA"), layer,
    ).convert("RGB")
