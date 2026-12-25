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


if __name__ == "__main__":
    unittest.main()
