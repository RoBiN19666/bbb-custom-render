import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
sys.path.insert(0, str(ROOT / "renderers"))
import render_status
import status_watcher


class StatusWatcherHelpersTests(unittest.TestCase):
    def test_reconcile_marks_only_abandoned_processing(self):
        statuses = [
            {"recording": "active-source", "state": "source", "updated": 0},
            {"recording": "stale-source", "state": "source", "updated": 0},
            {"recording": "active-render", "state": "render", "updated": 0},
            {"recording": "stale-encoding", "state": "encoding", "updated": 0},
            {"recording": "finished", "state": "done", "updated": 0},
        ]
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(status_watcher, "STATUS_DIR", directory), \
             mock.patch.object(render_status, "write_status") as write_status:
            changed = status_watcher.reconcile_processing(
                statuses,
                active_source="active-source",
                active_render="active-render",
                now=1000,
            )

        self.assertEqual(changed, ["stale-source", "stale-encoding"])
        self.assertEqual(write_status.call_count, 2)
        self.assertEqual(
            os.path.basename(write_status.call_args_list[0].args[0]),
            "stale-source.json",
        )

    def test_reconcile_does_not_touch_recent_state(self):
        statuses = [
            {"recording": "recent", "state": "encoding", "updated": 990},
        ]
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(status_watcher, "STATUS_DIR", directory), \
             mock.patch.object(render_status, "write_status") as write_status:
            changed = status_watcher.reconcile_processing(
                statuses, active_source=None, active_render=None, now=1000,
            )
        self.assertEqual(changed, [])
        write_status.assert_not_called()

    def test_orphan_statuses_keep_published_queued_and_requested(self):
        with tempfile.TemporaryDirectory() as directory:
            published = Path(directory) / "published"
            retry = Path(directory) / "retry"
            (published / "present").mkdir(parents=True)
            retry.mkdir()
            (retry / "retry-requested.request").write_text("1", encoding="utf-8")
            statuses = [
                {"recording": "present", "state": "done"},
                {"recording": "orphan-done", "state": "done"},
                {"recording": "orphan-skipped", "state": "skipped"},
                {"recording": "orphan-queued", "state": "queued"},
                {"recording": "retry-requested", "state": "failed"},
                {"recording": "active", "state": "done"},
            ]
            with mock.patch.object(status_watcher, "PUBLISHED_DIR", str(published)), \
                 mock.patch.object(status_watcher, "RETRY_DIR", str(retry)):
                orphans = status_watcher.orphan_status_ids(
                    statuses, active_ids=["active"],
                )
        self.assertEqual(sorted(orphans), ["orphan-done", "orphan-skipped"])

    def test_idle_candidates_skip_known_video_and_active_recordings(self):
        def recording_id(character):
            return character * 40 + "-1000000000"

        old = recording_id("a")
        statused = recording_id("b")
        active = recording_id("c")
        with_video = recording_id("d")
        done = recording_id("e")
        young = recording_id("f")
        no_metadata = recording_id("1")

        with tempfile.TemporaryDirectory() as directory:
            published = Path(directory) / "published"
            state = Path(directory) / "state"
            published.mkdir()
            state.mkdir()
            for identifier in (
                old, statused, active, with_video, done, young,
            ):
                target = published / identifier
                target.mkdir()
                metadata = target / "metadata.xml"
                metadata.write_text("<recording/>", encoding="utf-8")
                stamp = 10000 - 3600
                if identifier == young:
                    stamp = 10000 - 10
                os.utime(metadata, (stamp, stamp))
                os.utime(target, (stamp, stamp))
            (published / with_video / "video.mp4").write_bytes(b"video")
            (state / (done + ".done")).write_text("", encoding="utf-8")
            (published / no_metadata).mkdir()
            with mock.patch.object(
                status_watcher, "PUBLISHED_DIR", str(published),
            ), mock.patch.object(
                status_watcher, "STATE_DIR", str(state),
            ):
                candidates = status_watcher.idle_candidates(
                    [{"recording": statused, "state": "queued"}],
                    active_ids=[active],
                    now=10000,
                )

        self.assertEqual([item[0] for item in candidates], [old])

    def test_idle_scan_writes_skipped_status_and_marker(self):
        recording = "a" * 40 + "-1000000000"
        with tempfile.TemporaryDirectory() as directory:
            status = Path(directory) / "status"
            state = Path(directory) / "state"
            status.mkdir()
            state.mkdir()
            with mock.patch.object(
                status_watcher, "STATUS_DIR", str(status),
            ), mock.patch.object(
                status_watcher, "STATE_DIR", str(state),
            ), mock.patch.object(
                status_watcher.subprocess,
                "run",
                return_value=mock.Mock(returncode=3, stderr=""),
            ):
                changed = status_watcher.mark_idle_recordings(
                    [(recording, 123)],
                )

            payload = json.loads(
                (status / (recording + ".json")).read_text(encoding="utf-8")
            )
            self.assertEqual(changed, [recording])
            self.assertEqual(payload["state"], "skipped")
            self.assertEqual(payload["stage"], "Пропущено")
            self.assertTrue((state / (recording + ".skipped-idle")).is_file())

    def test_idle_scan_leaves_active_candidate_alone(self):
        recording = "a" * 40 + "-1000000000"
        with tempfile.TemporaryDirectory() as directory:
            status = Path(directory) / "status"
            state = Path(directory) / "state"
            status.mkdir()
            state.mkdir()
            cache = {}
            with mock.patch.object(
                status_watcher, "STATUS_DIR", str(status),
            ), mock.patch.object(
                status_watcher, "STATE_DIR", str(state),
            ), mock.patch.object(
                status_watcher.subprocess,
                "run",
                return_value=mock.Mock(returncode=2, stderr=""),
            ):
                changed = status_watcher.mark_idle_recordings(
                    [(recording, 123)], cache=cache,
                )

            self.assertEqual(changed, [])
            self.assertFalse((status / (recording + ".json")).exists())
            self.assertEqual(cache, {recording: 123})


if __name__ == "__main__":
    unittest.main()
