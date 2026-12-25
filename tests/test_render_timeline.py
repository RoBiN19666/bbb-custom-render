import sys
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "renderers"))
import render_timeline


def make_event(name, utc=None, mono=None, **children):
    attrib = {"eventname": name}
    if mono is not None:
        attrib["timestamp"] = str(mono)
    event = ET.Element("event", attrib)
    if utc is not None:
        ET.SubElement(event, "timestampUTC").text = str(utc)
    for key, value in children.items():
        ET.SubElement(event, key).text = str(value)
    return event


class RecordingTimelineTests(unittest.TestCase):
    def test_pre_and_post_recording_events_are_rejected(self):
        events = [
            make_event("PublicChatEvent", utc=1000, message="before"),
            make_event("RecordStatusEvent", utc=2000, status="true"),
            make_event("PublicChatEvent", utc=5000, message="inside"),
            make_event("RecordStatusEvent", utc=10000, status="false"),
            make_event("PublicChatEvent", utc=12000, message="after"),
        ]
        timeline = render_timeline.RecordingTimeline(events)

        self.assertEqual(timeline.duration_seconds, 8.0)
        self.assertEqual(timeline.start_epoch_ms, 2000)
        self.assertIsNone(timeline.map_event_time(events[0], inside_only=True))
        self.assertEqual(
            timeline.map_event_time(events[2], inside_only=True), 3.0,
        )
        self.assertIsNone(timeline.map_event_time(events[4], inside_only=True))
        self.assertEqual(timeline.map_event_time(events[0]), 0.0)
        self.assertEqual(timeline.map_event_time(events[4]), 8.0)
        self.assertEqual(timeline.clip_interval(1000, 5000), [(0.0, 3.0)])
        self.assertEqual(timeline.raw_time_for(3.0), 5000)

    def test_pauses_are_compressed(self):
        events = [
            make_event("RecordStatusEvent", utc=1000, status="true"),
            make_event("RecordStatusEvent", utc=2000, status="false"),
            make_event("RecordStatusEvent", utc=5000, status="true"),
            make_event("RecordStatusEvent", utc=7000, status="false"),
            make_event("PublicChatEvent", utc=3000),
            make_event("PublicChatEvent", utc=6000),
        ]
        timeline = render_timeline.RecordingTimeline(events)

        self.assertEqual(timeline.duration_seconds, 3.0)
        self.assertEqual(timeline.map_event_time(events[4]), 1.0)
        self.assertEqual(timeline.map_event_time(events[5]), 2.0)
        self.assertIsNone(
            timeline.map_event_time(events[4], inside_only=True),
        )
        self.assertEqual(
            timeline.map_event_time(events[4], span_only=True), 1.0,
        )
        # An interval that continues through a pause becomes one interval
        # in the published timeline.
        self.assertEqual(
            timeline.clip_interval(1500, 6500), [(0.5, 2.5)],
        )
        self.assertEqual(timeline.raw_time_for(2.0), 6000)

    def test_files_without_record_marks_use_the_whole_span(self):
        events = [
            make_event("ParticipantJoinEvent", utc=1000),
            make_event("PublicChatEvent", utc=3000),
            make_event("ParticipantLeftEvent", utc=5000),
        ]
        timeline = render_timeline.RecordingTimeline(events)

        self.assertFalse(timeline.has_marks)
        self.assertEqual(timeline.duration_seconds, 4.0)
        self.assertEqual(timeline.map_event_time(events[1]), 2.0)
        self.assertEqual(
            timeline.map_event_time(events[1], inside_only=True), 2.0,
        )

    def test_unmatched_final_record_mark_uses_last_event(self):
        events = [
            make_event("RecordStatusEvent", utc=2000, status="true"),
            make_event("PublicChatEvent", utc=6000),
        ]
        timeline = render_timeline.RecordingTimeline(events)

        self.assertEqual(timeline.duration_seconds, 4.0)
        self.assertEqual(timeline.map_event_time(events[1]), 4.0)

    def test_monotonic_clock_fallback(self):
        events = [
            make_event("RecordStatusEvent", mono=100, status="true"),
            make_event("PublicChatEvent", mono=500),
            make_event("RecordStatusEvent", mono=900, status="false"),
        ]
        timeline = render_timeline.RecordingTimeline(events)

        self.assertEqual(timeline.clock, "mono")
        self.assertEqual(timeline.start_epoch_ms, None)
        self.assertEqual(timeline.duration_seconds, 0.8)
        self.assertEqual(timeline.map_event_time(events[1]), 0.4)

    def test_missing_timestamp_uses_known_utc_offset(self):
        events = [
            make_event("ParticipantJoinEvent", utc=1000000, mono=10000),
            make_event("RecordStatusEvent", utc=1001000, mono=11000,
                       status="true"),
            make_event("PublicChatEvent", mono=14000),
            make_event("RecordStatusEvent", utc=1006000, mono=16000,
                       status="false"),
        ]
        timeline = render_timeline.RecordingTimeline(events)

        self.assertEqual(timeline.clock, "utc")
        self.assertEqual(timeline.duration_seconds, 5.0)
        self.assertEqual(timeline.map_event_time(events[2]), 3.0)


if __name__ == "__main__":
    unittest.main()
