from __future__ import annotations

import io
import unittest
from contextlib import ExitStack, redirect_stdout
from importlib.metadata import PackageNotFoundError
from unittest.mock import patch

from ping_relay.findmy_readiness import get_findmy_readiness


class FindMyReadinessTests(unittest.TestCase):
    def test_missing_optional_library_is_reported_without_network_or_auth(self):
        with patch("ping_relay.findmy_readiness.version", side_effect=PackageNotFoundError):
            result = get_findmy_readiness()

        self.assertEqual(result["state"], "dependency_missing")
        self.assertEqual(result["package_version"], "Not installed")
        self.assertFalse(result["network_checked"])
        self.assertFalse(result["authentication_attempted"])
        self.assertFalse(result["adapter_enabled"])

    def test_findmy_0102_is_flagged_as_known_compatibility_risk(self):
        with patch("ping_relay.findmy_readiness.version", return_value="0.10.2"):
            result = get_findmy_readiness()

        self.assertEqual(result["state"], "known_compatibility_risk")
        self.assertEqual(result["package_version"], "0.10.2")
        self.assertIn("compatibility issue", result["message"].lower())
        self.assertFalse(result["network_checked"])
        self.assertFalse(result["authentication_attempted"])

    def test_other_versions_remain_unverified_not_assumed_compatible(self):
        with patch("ping_relay.findmy_readiness.version", return_value="0.11.0"):
            result = get_findmy_readiness()

        self.assertEqual(result["state"], "unverified")
        self.assertIn("not verified", result["message"].lower())
        self.assertFalse(result["adapter_enabled"])

    def test_findmy_check_does_not_load_config_or_environment(self):
        from ping_relay.cli import _parser, _run

        args = _parser().parse_args(["findmy-check"])
        readiness = {
            "state": "known_compatibility_risk",
            "package_version": "0.10.2",
            "message": "Known compatibility risk.",
        }
        output = io.StringIO()
        with ExitStack() as stack:
            stack.enter_context(patch("ping_relay.cli.load_config", side_effect=AssertionError("config should not be loaded")))
            stack.enter_context(patch("ping_relay.cli.load_environment", side_effect=AssertionError(".env should not be loaded")))
            stack.enter_context(patch("ping_relay.findmy_readiness.get_findmy_readiness", return_value=readiness))
            stack.enter_context(redirect_stdout(output))
            result = _run(args)

        self.assertEqual(result, 0)
        rendered = output.getvalue()
        self.assertIn("0.10.2", rendered)
        self.assertIn("Network requests: none", rendered)
        self.assertIn("Apple sign-in: not attempted", rendered)
        self.assertIn("active provider unchanged", rendered)


if __name__ == "__main__":
    unittest.main()
