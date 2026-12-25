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


if __name__ == "__main__":
    unittest.main()
