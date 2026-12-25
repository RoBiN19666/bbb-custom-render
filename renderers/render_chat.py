"""Chat parsing shared by the custom renderer and the activity guard.

BBB's published ``slides_new.xml`` already has message edits, deletions,
clears and recording marks applied.  Reading that file is the primary path;
the raw-event parser below is a fallback for recordings where the published
file is missing or unreadable.
"""

import html
import re
from xml.etree import ElementTree as ET


def clean_message(value):
    text = html.unescape(str(value or ""))
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _local_name(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _as_float(value):
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def poll_message_ids(events):
    """Return IDs of special poll messages that the renderer hides."""

    ids = set()
    for event in events:
        if event.attrib.get("eventname") != "PublicChatEvent":
            continue
        message_type = (event.findtext("messageType") or "").upper()
        metadata = event.findtext("messageMetadata") or ""
        if message_type == "POLL" or '"questionType"' in metadata:
            message_id = event.findtext("messageId")
            if message_id:
                ids.add(message_id)
    return ids


def _user_name_map(events):
    names = {}
    for event in events:
        if event.attrib.get("eventname") != "ParticipantJoinEvent":
            continue
        user_id = event.findtext("userId")
        name = event.findtext("name")
        if user_id and name:
            names[user_id] = name
    return names


def _published_path(chat_xml):
    if not chat_xml:
        return None
    return chat_xml


def parse_published_chat(chat_xml, poll_ids=None):
    """Parse the chat timeline from BBB's published ``slides_new.xml``."""

    path = _published_path(chat_xml)
    if not path:
        return None
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None

    chats = []
    for element in root.iter():
        if _local_name(element.tag) != "chattimeline":
            continue
        time_value = _as_float(element.attrib.get("in"))
        if time_value is None:
            continue
        out_value = _as_float(element.attrib.get("out"))
        if out_value is not None and out_value <= time_value:
            continue
        message_id = element.attrib.get("id") or ""
        if poll_ids and message_id in poll_ids:
            continue
        message = clean_message(element.attrib.get("message"))
        if not message:
            continue
        chats.append({
            "id": message_id,
            "time": time_value,
            "out": out_value,
            "sender": element.attrib.get("name") or "Участник",
            "sender_id": None,
            "message": message,
            "reply_to": element.attrib.get("replyToMessageId") or "",
        })
    chats.sort(key=lambda item: item["time"])
    return chats


def parse_raw_chat(events, timeline, skip_poll=True):
    """Reconstruct chat from raw events, applying clear/delete/edit events."""

    names = _user_name_map(events)
    poll_ids = poll_message_ids(events) if skip_poll else set()
    chats = []

    for event in events:
        name = event.attrib.get("eventname")
        if name not in (
            "PublicChatEvent",
            "ClearPublicChatEvent",
            "DeletePublicChatMessageRecordEvent",
            "EditPublicChatMessageRecordEvent",
        ):
            continue

        if name == "PublicChatEvent":
            time_value = timeline.map_event_time(event, inside_only=True)
            if time_value is None:
                continue
            message_id = event.findtext("messageId") or ""
            if message_id and message_id in poll_ids:
                continue
            sender_id = event.findtext("senderId") or ""
            sender = names.get(sender_id) or event.findtext("sender") or "Участник"
            message = clean_message(event.findtext("message"))
            if not message:
                continue
            chats.append({
                "id": message_id,
                "time": time_value,
                "out": None,
                "sender": sender,
                "sender_id": sender_id or None,
                "message": message,
                "reply_to": event.findtext("replyToMessageId") or "",
            })
            continue

        time_value = timeline.map_event_time(event, span_only=True)
        if time_value is None:
            continue
        if name == "ClearPublicChatEvent":
            for chat in chats:
                if chat["out"] is None:
                    chat["out"] = time_value
            continue

        message_id = event.findtext("messageId") or ""
        if not message_id:
            continue
        if name == "DeletePublicChatMessageRecordEvent":
            chats = [
                chat for chat in chats
                if chat.get("id") != message_id
                and chat.get("reply_to") != message_id
            ]
        elif name == "EditPublicChatMessageRecordEvent":
            message = clean_message(event.findtext("message"))
            if not message:
                continue
            for chat in chats:
                if chat.get("id") == message_id:
                    chat["message"] = message

    chats.sort(key=lambda item: item["time"])
    return chats


def load_chats(events, timeline, chat_xml=None, skip_poll=True):
    """Prefer the processed published chat; fall back to raw events."""

    poll_ids = poll_message_ids(events) if skip_poll else set()
    published = parse_published_chat(chat_xml, poll_ids=poll_ids)
    if published is not None:
        return published
    return parse_raw_chat(events, timeline, skip_poll=skip_poll)


def visible_at(chat, time_value):
    return (
        chat["time"] <= time_value
        and (chat.get("out") is None or time_value < chat["out"])
    )
