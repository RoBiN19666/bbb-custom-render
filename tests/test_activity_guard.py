import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree as ET


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "renderers"))
import activity_guard


def make_event(event_name, utc, **children):
    event = ET.Element("event", {
        "eventname": event_name,
        "timestamp": str(utc // 1000),
    })
    ET.SubElement(event, "timestampUTC").text = str(utc)
    for key, value in children.items():
        ET.SubElement(event, key).text = str(value)
    return event


class ActivityGuardTests(unittest.TestCase):
    def run_guard(self, events, argv):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            published_root = root / "published"
            raw_root = root / "raw"
            published = published_root / "rec-1"
            raw = raw_root / "rec-1"
            published.mkdir(parents=True)
            raw.mkdir(parents=True)
            (published / "metadata.xml").write_text(
                "<recording><playback><duration>7200000</duration>"
                "</playback></recording>",
                encoding="utf-8",
            )
            (published / "shapes.svg").write_text(
                '<svg xmlns:xlink="http://www.w3.org/1999/xlink">'
                '<image class="slide" in="0" out="7200" '
                'xlink:href="svgs/slide-1.svg" width="1600" height="900"/>'
                "</svg>",
                encoding="utf-8",
            )
            event_root = ET.Element("recording")
            event_root.extend(events)
            (raw / "events.xml").write_bytes(
                ET.tostring(event_root, encoding="utf-8")
            )
            with mock.patch.object(
                activity_guard, "PUBLISHED_ROOT", str(published_root),
            ), mock.patch.object(
                activity_guard, "RAW_ROOT", str(raw_root),
            ), \
                    mock.patch.object(
                        sys, "argv", ["activity_guard.py", "rec-1"] + argv,
                    ):
                output = io.StringIO()
                with redirect_stdout(output):
                    code = activity_guard.main()
            return code, json.loads(output.getvalue().strip().splitlines()[-1])

    def test_static_slide_does_not_force_full_trim(self):
        events = [
            make_event("ParticipantJoinEvent", 0,
                       userId="u1", name="Alice", role="MODERATOR"),
            make_event("RecordStatusEvent", 0, status="true"),
            make_event("ParticipantTalkingEvent", 100000,
                       participant="u1", talking="true"),
            make_event("ParticipantTalkingEvent", 110000,
                       participant="u1", talking="false"),
            make_event("RecordStatusEvent", 7200000, status="false"),
        ]
        code, payload = self.run_guard(events, ["--aggressive"])

        self.assertEqual(code, 2)
        self.assertTrue(payload["trim"])
        self.assertEqual(payload["reason"], "pauses")
        self.assertLess(payload["windows"][0][1] - payload["windows"][0][0], 30)

    def test_static_content_only_is_trimmed_to_transition_but_not_skipped(self):
        events = [
            make_event("ParticipantJoinEvent", 0,
                       userId="u1", name="Alice", role="MODERATOR"),
            make_event("RecordStatusEvent", 0, status="true"),
            make_event("RecordStatusEvent", 7200000, status="false"),
        ]
        code, payload = self.run_guard(events, ["--aggressive"])

        self.assertEqual(code, 2)
        self.assertTrue(payload["trim"])
        self.assertFalse(payload["skip"])
        self.assertEqual(payload["reason"], "pauses")
        self.assertEqual(payload["trim_active_seconds"], 1.0)

    def test_chat_before_recording_start_is_not_activity(self):
        events = [
            make_event("ParticipantJoinEvent", 0,
                       userId="u1", name="Alice", role="MODERATOR"),
            make_event("PublicChatEvent", 1000, messageId="pre",
                       senderId="u1", message="before"),
            make_event("RecordStatusEvent", 5000, status="true"),
            make_event("RecordStatusEvent", 7200000, status="false"),
        ]
        code, payload = self.run_guard(events, ["--aggressive"])

        self.assertEqual(code, 2)
        self.assertEqual(payload["trim_active_seconds"], 1.0)
        self.assertTrue(payload["trim"])


if __name__ == "__main__":
    unittest.main()
