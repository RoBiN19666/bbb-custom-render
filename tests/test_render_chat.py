import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "renderers"))
import render_chat
import render_timeline


def make_event(event_name, utc, **children):
    event = ET.Element("event", {
        "eventname": event_name,
        "timestamp": str(utc // 1000),
    })
    ET.SubElement(event, "timestampUTC").text = str(utc)
    for key, value in children.items():
        ET.SubElement(event, key).text = str(value)
    return event


class ChatParsingTests(unittest.TestCase):
    def setUp(self):
        self.events = [
            make_event("ParticipantJoinEvent", 500,
                       userId="u1", name="Alice", role="MODERATOR"),
            make_event("ParticipantJoinEvent", 600,
                       userId="u2", name="Bob", role="VIEWER"),
            make_event("PublicChatEvent", 1000, messageId="pre",
                       senderId="u1", message="before recording"),
            make_event("RecordStatusEvent", 2000, status="true"),
            make_event("PublicChatEvent", 3000, messageId="a",
                       senderId="u1", message="first"),
            make_event("PublicChatEvent", 4000, messageId="b",
                       senderId="u2", message="second"),
            make_event("PublicChatEvent", 4500, messageId="d",
                       senderId="u1", message="reply",
                       replyToMessageId="a"),
            make_event("EditPublicChatMessageRecordEvent", 5000,
                       messageId="b", message="second & edited"),
            make_event("DeletePublicChatMessageRecordEvent", 6000,
                       messageId="a"),
            make_event("ClearPublicChatEvent", 7000),
            make_event("PublicChatEvent", 8000, messageId="c",
                       senderId="u2", message="after clear"),
            make_event("RecordStatusEvent", 10000, status="false"),
            make_event("PublicChatEvent", 11000, messageId="post",
                       senderId="u1", message="after recording"),
        ]
        self.timeline = render_timeline.RecordingTimeline(self.events)

    def test_raw_chat_applies_delete_edit_clear_and_record_marks(self):
        chats = render_chat.parse_raw_chat(self.events, self.timeline)

        self.assertEqual([chat["id"] for chat in chats], ["b", "c"])
        self.assertEqual(chats[0]["message"], "second & edited")
        self.assertEqual(chats[0]["time"], 2.0)
        self.assertEqual(chats[0]["out"], 5.0)
        self.assertEqual(chats[0]["sender"], "Bob")
        self.assertEqual(chats[1]["time"], 6.0)
        self.assertIsNone(chats[1]["out"])
        self.assertFalse(
            render_chat.visible_at(chats[0], 5.0),
        )
        self.assertTrue(render_chat.visible_at(chats[1], 6.0))
        self.assertTrue(render_chat.visible_at(chats[1], 7.0))

    def test_poll_messages_are_skipped(self):
        events = self.events + [
            make_event("RecordStatusEvent", 2000, status="true"),
            make_event("PublicChatEvent", 3300, messageId="poll",
                       senderId="u1", message="[poll]",
                       messageType="POLL"),
        ]
        timeline = render_timeline.RecordingTimeline(events)
        chats = render_chat.parse_raw_chat(events, timeline)
        self.assertNotIn("poll", [chat["id"] for chat in chats])

    def test_published_chat_is_preferred_and_filters_poll_ids(self):
        xml = """<?xml version="1.0"?>
<popcorn>
  <chattimeline in="1.5" name="Alice" message="Hello &amp; welcome"
                id="m1" />
  <chattimeline in="3" out="5" name="Bob" message="visible then cleared"
                id="m2" />
  <chattimeline in="4" name="Alice" message="poll" id="poll" />
</popcorn>
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "slides_new.xml"
            path.write_text(xml, encoding="utf-8")
            events = [
                make_event("PublicChatEvent", 4200, messageId="poll",
                           messageType="POLL"),
            ]
            chats = render_chat.load_chats(
                events, render_timeline.RecordingTimeline(events), path,
            )

        self.assertEqual([chat["id"] for chat in chats], ["m1", "m2"])
        self.assertEqual(chats[0]["message"], "Hello & welcome")
        self.assertEqual(chats[1]["out"], 5.0)
        self.assertFalse(render_chat.visible_at(chats[1], 5.0))

    def test_missing_published_chat_falls_back_to_raw_events(self):
        chats = render_chat.load_chats(
            self.events, self.timeline,
            chat_xml="/nonexistent/slides_new.xml",
        )
        self.assertEqual([chat["id"] for chat in chats], ["b", "c"])


if __name__ == "__main__":
    unittest.main()
