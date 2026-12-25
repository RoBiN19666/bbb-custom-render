import sys
import unittest
from pathlib import Path
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import admin_api


class SystemHistoryTests(unittest.TestCase):
    def test_ring_buffer_keeps_newest_samples(self):
        samples = iter([
            {"cpu_usage_percent": 10.0},
            {"cpu_usage_percent": 20.0},
            {"cpu_usage_percent": 30.0},
            {"cpu_usage_percent": 40.0},
        ])
        history = admin_api.SystemHistory(
            limit=3,
            interval=5.0,
            sampler=lambda: next(samples),
        )

        for _ in range(4):
            history.sample_now()

        self.assertEqual(
            history.snapshot(),
            [
                {"cpu_usage_percent": 20.0},
                {"cpu_usage_percent": 30.0},
                {"cpu_usage_percent": 40.0},
            ],
        )

    def test_history_sample_reports_cpu_and_memory_percent(self):
        memory = {
            "MemTotal": 100 * 1024 ** 3,
            "MemAvailable": 25 * 1024 ** 3,
        }
        with mock.patch.object(admin_api, "meminfo", return_value=memory), \
                mock.patch.object(admin_api, "cpu_sample", return_value=12.5):
            sample = admin_api.history_sample()

        self.assertEqual(sample["cpu_usage_percent"], 12.5)
        self.assertEqual(sample["memory_percent"], 75.0)
        self.assertIn("timestamp", sample)


if __name__ == "__main__":
    unittest.main()
