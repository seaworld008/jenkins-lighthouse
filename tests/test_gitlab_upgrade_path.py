#!/usr/bin/env python3
"""Tests for plan_upgrade_path.py (loaded by import, PATH-independent).

Run from the repository root:  python -m unittest discover -s tests -v
"""
import contextlib
import importlib.util
import io
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SCRIPT = os.path.join(REPO, "skills", "gitlab-ce-upgrade", "scripts", "plan_upgrade_path.py")


def load_module():
    spec = importlib.util.spec_from_file_location("plan_upgrade_path", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["plan_upgrade_path"] = mod
    spec.loader.exec_module(mod)
    return mod


MOD = load_module()


def run_main(argv):
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = MOD.main(argv)
    return rc, out.getvalue(), err.getvalue()


class GitLabUpgradePathTests(unittest.TestCase):
    def test_17_6_2_to_19_6_2_matches_nine_hops(self):
        rc, text, _ = run_main(["--from", "17.6.2-ce.0", "--to", "19.6.2-ce.0", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(text)
        expected = [
            "17.8.7-ce.0",
            "17.11.7-ce.0",
            "18.2.8-ce.0",
            "18.5.7-ce.0",
            "18.8.11-ce.0",
            "18.11.15-ce.0",
            "19.2.11-ce.0",
            "19.5.9-ce.0",
            "19.6.2-ce.0",
        ]
        self.assertEqual(data["hop_count"], 9)
        self.assertEqual([h["tag"] for h in data["hops"]], expected)
        pg_steps = {h["tag"]: h["pg_target"] for h in data["hops"] if h["pg_target"]}
        self.assertEqual(
            pg_steps,
            {
                "17.11.7-ce.0": 16,
                "18.11.15-ce.0": 17,
                "19.6.2-ce.0": 18,
            },
        )

    def test_16_7_10_to_19_6_2_starts_with_16_11_10(self):
        rc, text, _ = run_main(["--from", "16.7.10", "--tags-only"])
        self.assertEqual(rc, 0)
        tags = text.strip().split()
        self.assertEqual(tags[0], "16.11.10-ce.0")
        self.assertEqual(tags[-1], "19.6.2-ce.0")
        self.assertIn("17.5.5-ce.0", tags)
        self.assertIn("19.5.9-ce.0", tags)

    def test_18_5_7_to_19_6_2_includes_18_8_18_11_19_2_19_5(self):
        rc, text, _ = run_main(["--from", "18.5.7-ce.0", "--tags-only"])
        self.assertEqual(rc, 0)
        self.assertEqual(
            text.strip().split(),
            ["18.8.11-ce.0", "18.11.15-ce.0", "19.2.11-ce.0", "19.5.9-ce.0", "19.6.2-ce.0"],
        )

    def test_already_at_target_returns_zero_hops(self):
        rc, text, _ = run_main(["--from", "19.6.2-ce.0", "--to", "19.6.2-ce.0", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(text)
        self.assertEqual(data["hop_count"], 0)
        self.assertEqual(data["hops"], [])

    def test_downgrade_or_invalid_version_fails(self):
        rc_down, _, err_down = run_main(["--from", "19.6.2-ce.0", "--to", "19.5.9-ce.0"])
        self.assertEqual(rc_down, 2)
        self.assertIn("Downgrade", err_down)

        rc_bad, _, err_bad = run_main(["--from", "not-a-version"])
        self.assertEqual(rc_bad, 2)
        self.assertIn("Invalid", err_bad)

    def test_human_table_output(self):
        rc, text, _ = run_main(["--from", "18.11.15-ce.0"])
        self.assertEqual(rc, 0)
        self.assertIn("19.2.11-ce.0", text)
        self.assertIn("19.5.9-ce.0", text)
        self.assertIn("19.6.2-ce.0", text)


if __name__ == "__main__":
    unittest.main()
