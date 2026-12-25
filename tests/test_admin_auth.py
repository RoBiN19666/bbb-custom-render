import sys
import tempfile
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import admin_auth


class AdminAuthHelperTests(unittest.TestCase):
    def test_config_is_parsed_without_shell_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "render.conf"
            path.write_text(
                'BBB_BASE_URL="https://bbb.example/'
                'playback/presentation/2.3"\n'
                "BBB_API_CA_BUNDLE='/etc/ssl/test-ca.pem'\n"
                "IGNORED=value\n",
                encoding="utf-8",
            )
            values = admin_auth.read_config(str(path))

        self.assertEqual(
            values["BBB_BASE_URL"],
            "https://bbb.example/playback/presentation/2.3",
        )
        self.assertEqual(values["BBB_API_CA_BUNDLE"], "/etc/ssl/test-ca.pem")
        self.assertNotIn("IGNORED", values)

    def test_session_candidates_use_internal_bridge_then_public_https(self):
        config = {"BBB_BASE_URL": "https://bbb.example/playback/presentation/2.3"}
        candidates = admin_auth.session_candidates(config)

        self.assertEqual(candidates[0], (
            admin_auth.INTERNAL_SESSION_URL, "bbb.example",
        ))
        self.assertEqual(
            candidates[1],
            ("https://bbb.example/api/v1/sessions.json", None),
        )

    def test_session_check_url_and_host_can_be_overridden(self):
        config = {
            "BBB_BASE_URL": "https://bbb.example/playback/presentation/2.3",
            "BBB_SESSION_CHECK_URL": "http://127.0.0.1:8080/session",
            "BBB_SESSION_CHECK_HOST": "bbb.example",
        }
        self.assertEqual(
            admin_auth.session_candidates(config),
            [("http://127.0.0.1:8080/session", "bbb.example")],
        )

    def test_permission_parsing_accepts_boolean_and_string_forms(self):
        base = {"data": {"signed_in": True, "permissions": {}}}
        self.assertFalse(
            admin_auth.permission_allowed(base, "ManageSiteSettings"),
        )
        base["data"]["permissions"]["ManageSiteSettings"] = "true"
        self.assertTrue(
            admin_auth.permission_allowed(base, "ManageSiteSettings"),
        )
        base["data"]["permissions"]["ManageSiteSettings"] = True
        self.assertTrue(
            admin_auth.permission_allowed(base, "ManageSiteSettings"),
        )
        self.assertFalse(
            admin_auth.permission_allowed({"data": {"signed_in": False}}, "x"),
        )
        self.assertTrue(
            admin_auth.permission_allowed(
                {"data": {"signed_in": True, "super_admin": True}}, "x",
            ),
        )


if __name__ == "__main__":
    unittest.main()
