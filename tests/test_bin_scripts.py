import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class BBBdlSkipLogicTests(unittest.TestCase):
    def test_only_rc3_is_treated_as_an_idle_skip(self):
        script = (ROOT / "bin" / "run-bbb-dl.sh").read_text(encoding="utf-8")
        self.assertIn('if [ "$guard_rc" -eq 3 ]; then', script)
        self.assertNotIn(
            'if [ "$guard_rc" -eq 2 ] || [ "$guard_rc" -eq 3 ]; then',
            script,
        )


if __name__ == "__main__":
    unittest.main()
