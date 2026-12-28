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


class LabelLayoutTests(unittest.TestCase):
    def test_role_badge_specs_use_full_words_only_on_large_tiles(self):
        self.assertEqual(
            render_pilot.role_badge_specs(False, False, False), [],
        )
        self.assertEqual(
            render_pilot.role_badge_specs(True, False, False),
            [("М", render_pilot.MODERATOR_COLOR)],
        )
        self.assertEqual(
            render_pilot.role_badge_specs(True, False, True),
            [("Модератор", render_pilot.MODERATOR_COLOR)],
        )
        self.assertEqual(
            render_pilot.role_badge_specs(False, True, False),
            [("В", render_pilot.PRESENTER_COLOR)],
        )
        self.assertEqual(
            render_pilot.role_badge_specs(True, True, True),
            [
                ("Модератор", render_pilot.MODERATOR_COLOR),
                ("Ведущий", render_pilot.PRESENTER_COLOR),
            ],
        )

    def test_large_tile_threshold(self):
        self.assertTrue(render_pilot.tile_is_large(900, 450))
        self.assertFalse(render_pilot.tile_is_large(300, 220))
        self.assertTrue(
            render_pilot.tile_is_large(100, 100, spotlight=True),
        )

    def test_chat_block_style_and_badges(self):
        moderator_only = {
            "sender_moderator": True, "sender_presenter": False,
        }
        presenter_only = {
            "sender_moderator": False, "sender_presenter": True,
        }
        both = {"sender_moderator": True, "sender_presenter": True}
        neutral = {"sender_moderator": False, "sender_presenter": False}

        self.assertEqual(
            render_pilot.chat_block_style(moderator_only),
            (
                render_pilot.MODERATOR_CHAT_BG,
                render_pilot.MODERATOR_COLOR,
                2,
            ),
        )
        self.assertEqual(
            render_pilot.chat_block_style(presenter_only)[0],
            render_pilot.PRESENTER_CHAT_BG,
        )
        self.assertEqual(
            render_pilot.chat_block_style(presenter_only)[1],
            render_pilot.PRESENTER_COLOR,
        )
        self.assertEqual(
            render_pilot.chat_block_style(both)[0],
            render_pilot.PRESENTER_CHAT_BG,
        )
        self.assertEqual(render_pilot.chat_role_badge_specs(both), [
            ("М", render_pilot.MODERATOR_COLOR),
            ("В", render_pilot.PRESENTER_COLOR),
        ])
        self.assertEqual(render_pilot.chat_block_style(neutral)[2], 1)
        self.assertEqual(render_pilot.chat_role_badge_specs(neutral), [])


class SpeakerOrderingTests(unittest.TestCase):
    def _load(self, events):
        root = ET.Element("recording", {"meeting_id": "speaker-order"})
        ET.SubElement(root, "meeting", {
            "name": "Speaker Order", "id": "speaker-order",
        })
        root.extend(events)
        with tempfile.TemporaryDirectory() as directory:
            events_path = Path(directory) / "events.xml"
            events_path.write_bytes(ET.tostring(root, encoding="utf-8"))
            return render_pilot.load_model(
                str(events_path), str(Path(directory) / "raw"),
            )

    def _participants(self, **kwargs):
        events = [
            make_event("ParticipantJoinEvent", 0,
                       userId="u1", externalUserId="e1",
                       name="A", role="VIEWER"),
            make_event("ParticipantJoinEvent", 1000,
                       userId="u2", externalUserId="e2",
                       name="B", role="VIEWER"),
            make_event("ParticipantJoinEvent", 2000,
                       userId="u3", externalUserId="e3",
                       name="C", role="VIEWER"),
            make_event("ParticipantJoinEvent", 3000,
                       userId="u4", externalUserId="e4",
                       name="D", role="VIEWER"),
            make_event("RecordStatusEvent", 4000, status="true"),
            make_event("RecordStatusEvent", 40000, status="false"),
        ]
        events.extend(kwargs.get("events", []))
        events.sort(
            key=lambda event: int(event.findtext("timestampUTC") or 0),
        )
        return self._load(events)

    def test_previous_speaker_stays_second_after_hold(self):
        model = self._participants(events=[
            make_event("ParticipantTalkingEvent", 5000,
                       participant="u3", talking="true"),
            make_event("ParticipantTalkingEvent", 6000,
                       participant="u3", talking="false"),
            make_event("ParticipantTalkingEvent", 15000,
                       participant="u4", talking="true"),
            make_event("ParticipantTalkingEvent", 16000,
                       participant="u4", talking="false"),
        ])
        self.assertEqual(
            [p["name"] for p in render_pilot.active_participants(model, 13.0)],
            ["D", "C", "A", "B"],
        )

    def test_equal_priority_speakers_keep_stable_order(self):
        model = self._participants(events=[
            make_event("ParticipantTalkingEvent", 5000,
                       participant="u1", talking="true"),
            make_event("ParticipantTalkingEvent", 5500,
                       participant="u1", talking="false"),
            make_event("ParticipantTalkingEvent", 6000,
                       participant="u2", talking="true"),
            make_event("ParticipantTalkingEvent", 6500,
                       participant="u2", talking="false"),
            make_event("ParticipantTalkingEvent", 7000,
                       participant="u3", talking="true"),
            make_event("ParticipantTalkingEvent", 7500,
                       participant="u3", talking="false"),
            make_event("ParticipantTalkingEvent", 8000,
                       participant="u4", talking="true"),
            make_event("ParticipantTalkingEvent", 8500,
                       participant="u4", talking="false"),
        ])
        self.assertEqual(
            [p["name"] for p in render_pilot.active_participants(model, 8.0)],
            ["D", "C", "A", "B"],
        )

    def test_webcam_priority_inside_speaking_and_silent_groups(self):
        model = self._participants(events=[
            make_event("ParticipantTalkingEvent", 5000,
                       participant="u3", talking="true"),
            make_event("ParticipantTalkingEvent", 6000,
                       participant="u3", talking="false"),
            make_event("ParticipantTalkingEvent", 15000,
                       participant="u4", talking="true"),
            make_event("ParticipantTalkingEvent", 16000,
                       participant="u4", talking="false"),
        ])
        model["camera_tracks"].append({
            "participant": model["participants"]["e1"],
            "visible": [(0.0, model["duration_seconds"])],
        })
        self.assertEqual(
            [p["name"] for p in render_pilot.active_participants(model, 13.0)],
            ["D", "C", "A", "B"],
        )

        model = self._participants(events=[
            make_event("ParticipantTalkingEvent", 5000,
                       participant="u3", talking="true"),
            make_event("ParticipantTalkingEvent", 6000,
                       participant="u3", talking="false"),
            make_event("ParticipantTalkingEvent", 15000,
                       participant="u4", talking="true"),
            make_event("ParticipantTalkingEvent", 16000,
                       participant="u4", talking="false"),
        ])
        model["camera_tracks"].append({
            "participant": model["participants"]["e3"],
            "visible": [(0.0, model["duration_seconds"])],
        })
        model["camera_tracks"].append({
            "participant": model["participants"]["e1"],
            "visible": [(0.0, model["duration_seconds"])],
        })
        self.assertEqual(
            [p["name"] for p in render_pilot.active_participants(model, 13.0)],
            ["C", "D", "A", "B"],
        )

        model = self._participants()
        for key in ("e1", "e3"):
            model["camera_tracks"].append({
                "participant": model["participants"][key],
                "visible": [(0.0, model["duration_seconds"])],
            })
        self.assertEqual(
            [p["name"] for p in render_pilot.active_participants(model, 20.0)],
            ["A", "C", "B", "D"],
        )


class RoleTimelineTests(unittest.TestCase):
    def test_role_and_presenter_change_timelines(self):
        events = [
            make_event("ParticipantJoinEvent", 0,
                       userId="u1", externalUserId="e1",
                       name="Алиса", role="VIEWER"),
            make_event("ParticipantJoinEvent", 1000,
                       userId="u2", externalUserId="e2",
                       name="Борис", role="MODERATOR"),
            make_event("RecordStatusEvent", 2000, status="true"),
            make_event("AssignPresenterEvent", 3000,
                       userid="u1", name="Алиса"),
            make_event("SetPresenterInPodEvent", 3000,
                       nextPresenterId="u1",
                       podId="DEFAULT_PRESENTATION_POD"),
            make_event("PublicChatEvent", 3500, messageId="m1",
                       senderId="u1", message="presenter only"),
            make_event("ParticipantStatusChangeEvent", 4000,
                       userId="u1", status="role", value="MODERATOR"),
            make_event("PublicChatEvent", 5000, messageId="m2",
                       senderId="u1", message="both"),
            make_event("AssignPresenterEvent", 6000,
                       userid="u2", name="Борис"),
            make_event("SetPresenterInPodEvent", 6000,
                       nextPresenterId="u2",
                       podId="DEFAULT_PRESENTATION_POD"),
            make_event("PublicChatEvent", 6500, messageId="m3",
                       senderId="u2", message="both after switch"),
            make_event("ParticipantStatusChangeEvent", 7000,
                       userId="u2", status="role", value="VIEWER"),
            make_event("PublicChatEvent", 7000, messageId="m4",
                       senderId="u1", message="moderator only"),
            make_event("PublicChatEvent", 7500, messageId="m5",
                       senderId="u2", message="presenter only after demotion"),
            make_event("RecordStatusEvent", 10000, status="false"),
        ]
        root = ET.Element("recording", {"meeting_id": "role-test"})
        ET.SubElement(root, "meeting", {"name": "Role Room", "id": "role-test"})
        root.extend(events)

        with tempfile.TemporaryDirectory() as directory:
            events_path = Path(directory) / "events.xml"
            events_path.write_bytes(ET.tostring(root, encoding="utf-8"))
            model = render_pilot.load_model(
                str(events_path), str(Path(directory) / "raw"),
            )

        alice = model["participants"]["e1"]
        boris = model["participants"]["e2"]
        self.assertFalse(render_pilot.is_moderator_at(alice, 1.5))
        self.assertTrue(render_pilot.is_presenter_at(alice, 1.5))
        self.assertTrue(render_pilot.is_moderator_at(alice, 2.5))
        self.assertTrue(render_pilot.is_moderator_at(alice, 5.5))
        self.assertFalse(render_pilot.is_presenter_at(alice, 4.0))
        self.assertTrue(render_pilot.is_moderator_at(boris, 4.5))
        self.assertTrue(render_pilot.is_presenter_at(boris, 4.5))
        self.assertFalse(render_pilot.is_moderator_at(boris, 5.5))
        self.assertTrue(render_pilot.is_presenter_at(boris, 5.5))

        chats = {chat["message"]: chat for chat in model["chats"]}
        self.assertFalse(chats["presenter only"]["sender_moderator"])
        self.assertTrue(chats["presenter only"]["sender_presenter"])
        self.assertTrue(chats["both"]["sender_moderator"])
        self.assertTrue(chats["both after switch"]["sender_moderator"])
        self.assertTrue(chats["both after switch"]["sender_presenter"])
        self.assertFalse(chats["moderator only"]["sender_presenter"])
        self.assertTrue(chats["moderator only"]["sender_moderator"])
        self.assertFalse(
            chats["presenter only after demotion"]["sender_moderator"],
        )
        self.assertTrue(
            chats["presenter only after demotion"]["sender_presenter"],
        )


class _TextMeasureDraw:
    def textlength(self, text, font=None):
        return len(text) * 10


class ChatLayoutTests(unittest.TestCase):
    def test_long_chat_message_is_truncated_to_available_height(self):
        draw = _TextMeasureDraw()
        chats = [{
            "sender": "Алиса",
            "sender_color": "#fff",
            "sender_moderator": False,
            "sender_presenter": False,
            "message": "очень длинное сообщение " * 80,
        }]
        blocks = render_pilot.layout_chat_blocks(
            draw, chats, {"chat_text": None},
            max_text_width=200, max_height=150,
            base_height=44, line_height=23, gap=10,
        )
        self.assertEqual(len(blocks), 1)
        lines = blocks[0][1]
        self.assertLessEqual(blocks[0][2], 150)
        self.assertTrue(lines[-1].endswith("…"))

    def test_recent_messages_fill_chat_without_overflow(self):
        draw = _TextMeasureDraw()
        chats = [
            {"sender": f"U{i}", "sender_color": "#fff",
             "sender_moderator": False, "sender_presenter": False,
             "message": "короткое сообщение"}
            for i in range(5)
        ]
        blocks = render_pilot.layout_chat_blocks(
            draw, chats, {"chat_text": None},
            max_text_width=200, max_height=150,
            base_height=44, line_height=23, gap=10,
        )
        self.assertLessEqual(sum(block[2] for block in blocks), 150)
        self.assertGreaterEqual(len(blocks), 1)


if __name__ == "__main__":
    unittest.main()
