import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "renderers"))
import render_pilot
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


class ModelIntegrationTests(unittest.TestCase):
    def test_participants_and_chat_use_recording_marks(self):
        events = [
            make_event("ParticipantJoinEvent", 1000,
                       userId="u1", externalUserId="e1",
                       name="Before", role="MODERATOR"),
            make_event("ParticipantLeftEvent", 1500, userId="u1"),
            make_event("ParticipantJoinEvent", 1600,
                       userId="u2", externalUserId="e2",
                       name="Bob", role="VIEWER"),
            make_event("PublicChatEvent", 1800, messageId="pre",
                       senderId="u2", message="before"),
            make_event("RecordStatusEvent", 2000, status="true"),
            make_event("ParticipantJoinEvent", 3000,
                       userId="u3", externalUserId="e3",
                       name="Carol", role="VIEWER"),
            make_event("PublicChatEvent", 3500, messageId="inside",
                       senderId="u3", message="inside"),
            make_event("ParticipantLeftEvent", 4000, userId="u3"),
            make_event("ParticipantJoinEvent", 5000,
                       userId="u4", externalUserId="e4",
                       name="Dave", role="VIEWER"),
            make_event("ParticipantLeftEvent", 6000, userId="u4"),
            make_event("RecordStatusEvent", 10000, status="false"),
            make_event("PublicChatEvent", 11000, messageId="post",
                       senderId="u2", message="after"),
        ]
        root = ET.Element("recording", {
            "meeting_id": "recording-1",
        })
        ET.SubElement(root, "meeting", {"name": "Test Room", "id": "recording-1"})
        root.extend(events)

        with tempfile.TemporaryDirectory() as directory:
            events_path = Path(directory) / "events.xml"
            events_path.write_bytes(ET.tostring(root, encoding="utf-8"))
            model = render_pilot.load_model(
                str(events_path), str(Path(directory) / "raw"),
            )

        self.assertEqual(model["t0"], 2000)
        self.assertEqual(model["duration_seconds"], 8.0)
        self.assertNotIn("e1", model["participants"])
        self.assertEqual(
            model["participants"]["e2"]["intervals"],
            [{"start": 0.0, "end": 8.0}],
        )
        self.assertEqual(
            model["participants"]["e3"]["intervals"],
            [{"start": 1.0, "end": 2.0}],
        )
        self.assertEqual(
            model["participants"]["e4"]["intervals"],
            [{"start": 3.0, "end": 4.0}],
        )
        self.assertEqual([chat["message"] for chat in model["chats"]], ["inside"])
        self.assertEqual(model["chats"][0]["time"], 1.5)
        self.assertEqual(model["chats"][0]["sender"], "Carol")

    def test_recent_speaker_hold_and_order(self):
        events = [
            make_event("ParticipantJoinEvent", 0,
                       userId="u1", externalUserId="e1",
                       name="Alice", role="VIEWER"),
            make_event("ParticipantJoinEvent", 1000,
                       userId="u2", externalUserId="e2",
                       name="Bob", role="VIEWER"),
            make_event("ParticipantJoinEvent", 2000,
                       userId="u3", externalUserId="e3",
                       name="Carol", role="VIEWER"),
            make_event("RecordStatusEvent", 3000, status="true"),
            # Carol talks for 1 s, pauses for 3 s, then talks again.
            make_event("ParticipantTalkingEvent", 4000,
                       participant="u3", talking="true"),
            make_event("ParticipantTalkingEvent", 5000,
                       participant="u3", talking="false"),
            make_event("ParticipantTalkingEvent", 8000,
                       participant="u3", talking="true"),
            make_event("ParticipantTalkingEvent", 9000,
                       participant="u3", talking="false"),
            make_event("RecordStatusEvent", 23000, status="false"),
        ]
        root = ET.Element("recording", {"meeting_id": "recording-2"})
        ET.SubElement(root, "meeting", {"name": "Test Room", "id": "recording-2"})
        root.extend(events)

        with tempfile.TemporaryDirectory() as directory:
            events_path = Path(directory) / "events.xml"
            events_path.write_bytes(ET.tostring(root, encoding="utf-8"))
            model = render_pilot.load_model(
                str(events_path), str(Path(directory) / "raw"),
            )

        # Talk intervals 1-2 s and 5-6 s are bridged and extended by
        # SPEAKING_HOLD_SECONDS, producing one held interval 1-16 s.
        self.assertEqual(
            model["participants"]["e3"]["speaking"],
            [(1.0, 16.0)],
        )
        self.assertTrue(
            render_pilot.is_talking(model, model["participants"]["e3"], 10.5)
        )
        self.assertFalse(
            render_pilot.is_talking(model, model["participants"]["e3"], 16.0)
        )
        self.assertEqual(
            [p["name"] for p in render_pilot.active_participants(model, 10.5)],
            ["Carol", "Alice", "Bob"],
        )
        self.assertEqual(
            [p["name"] for p in render_pilot.active_participants(model, 16.0)],
            ["Alice", "Bob", "Carol"],
        )
    def test_viewer_webcams_are_hidden_when_webcams_only_for_moderator(self):
        events = [
            make_event("ParticipantJoinEvent", 1000,
                       userId="v1", name="Viewer", role="VIEWER"),
            make_event("ParticipantJoinEvent", 1100,
                       userId="m1", name="Moderator", role="MODERATOR"),
            make_event("RecordStatusEvent", 2000, status="true"),
            make_event("WebcamsOnlyForModeratorEvent", 2500,
                       webcamsOnlyForModerator="true"),
            make_event("RecordStatusEvent", 10000, status="false"),
        ]
        timeline = render_timeline.RecordingTimeline(events)
        roles, settings = render_pilot._build_roles_and_webcam_setting(
            events, timeline,
        )

        self.assertEqual(
            render_pilot._camera_visible_intervals(
                2000, 8000, "v1", roles, settings, timeline,
            ),
            [(0.0, 0.5)],
        )
        self.assertEqual(
            render_pilot._camera_visible_intervals(
                2000, 8000, "m1", roles, settings, timeline,
            ),
            [(0.0, 6.0)],
        )


class _MeasureDraw:
    def textlength(self, text, font=None):
        return len(text) * 12


class _NameLineDraw(_MeasureDraw):
    def __init__(self):
        self.texts = []

    def textbbox(self, xy, text, font=None):
        return (0, 0, len(text) * 12, 12)

    def rounded_rectangle(self, *args, **kwargs):
        pass

    def text(self, xy, text, **kwargs):
        self.texts.append(text)


class LabelLayoutTests(unittest.TestCase):
    def test_moderator_label_uses_full_text_or_short_marker(self):
        draw = _MeasureDraw()
        moderator = {"role": "MODERATOR"}

        self.assertEqual(
            render_pilot.moderator_label(draw, moderator, None, 372, 400),
            ("Модератор", 128),
        )
        self.assertEqual(
            render_pilot.moderator_label(draw, moderator, None, 162, 190),
            ("М", 32),
        )
        self.assertEqual(
            render_pilot.moderator_label(draw, moderator, None, 212, 240),
            ("М", 32),
        )
        self.assertIsNone(
            render_pilot.moderator_label(
                draw, {"role": "VIEWER"}, None, 372, 400,
            )
        )

    def test_name_line_can_omit_role_for_spotlight(self):
        draw = _NameLineDraw()
        moderator = {"name": "Длинное имя модератора", "role": "MODERATOR"}

        render_pilot.draw_name_line(
            draw, moderator, None, None, 0, 400, 100,
            include_role=False,
        )
        self.assertNotIn("Модератор", draw.texts)
        self.assertNotIn("М", draw.texts)

        render_pilot.draw_name_line(
            draw, moderator, None, None, 0, 400, 100,
        )
        self.assertIn("Модератор", draw.texts)


if __name__ == "__main__":
    unittest.main()
