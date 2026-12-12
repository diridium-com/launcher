"""Tests for the decisions in scripts/dependency-ages.py that need no network: which release a
build is compared with, the early-versions file, and how its entries apply.

Run from the repo root: python3 -m unittest discover -s scripts/tests -v
"""
import datetime as dt
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("dependency_ages", os.path.join(HERE, "..", "dependency-ages.py"))
ages = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ages)


class LastRelease(unittest.TestCase):
    """A throwaway repository: A (v1.0.0), B, C (v1.1.0), D."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.old_cwd = os.getcwd()
        os.chdir(cls.tmp.name)
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")

        def git(*args):
            # No signing: a developer's global config may ask for it.
            subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
                           check=True, capture_output=True, env=env)
        git("init", "-q")
        for commit, tag in [("A", "v1.0.0"), ("B", None), ("C", "v1.1.0"), ("D", None)]:
            git("commit", "-q", "--allow-empty", "-m", commit)
            if tag:
                git("tag", tag)
        cls.sha = {c: subprocess.run(["git", "rev-parse", f"HEAD~{3 - i}"], capture_output=True, text=True,
                                     check=True).stdout.strip() for i, c in enumerate("ABCD")}

    @classmethod
    def tearDownClass(cls):
        os.chdir(cls.old_cwd)
        cls.tmp.cleanup()

    def test_a_branch_build_compares_with_the_latest_release(self):
        self.assertEqual(ages.last_release(self.sha["D"]), "v1.1.0")
        self.assertEqual(ages.last_release(self.sha["B"]), "v1.0.0")

    def test_a_tag_build_compares_with_the_release_before_it(self):
        self.assertEqual(ages.last_release("v1.1.0"), "v1.0.0")

    def test_the_first_release_falls_back_to_its_own_tag(self):
        self.assertEqual(ages.last_release("v1.0.0"), "v1.0.0")


class Early(unittest.TestCase):
    def load(self, content):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            f.write(content if isinstance(content, str) else json.dumps(content))
        try:
            return ages.load_early(f.name)
        finally:
            os.unlink(f.name)

    def test_entries_load_and_bad_ones_are_refused(self):
        good = {"crate cookie 0.18.4": {"advisory": "RUSTSEC-2026-0594", "reason": "critical, in what ships"}}
        self.assertEqual(self.load(good), good)
        self.assertEqual(self.load({}), {})
        for bad in [{"cookie 0.18.4": good["crate cookie 0.18.4"]},
                    {"crate cookie 0.18.4": {"advisory": "RUSTSEC-2026-0594"}},
                    ["crate cookie 0.18.4"],
                    "{not json"]:
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.load(bad)

    def test_an_entry_allows_its_young_version_and_a_stale_one_is_listed(self):
        when = dt.datetime(2026, 12, 11, tzinfo=dt.timezone.utc)
        young = [(when, "crate cookie 0.18.4", 0.5), (when, "crate url 2.5.10", 0.5)]
        early = {"crate cookie 0.18.4": {"advisory": "A", "reason": "r"},
                 "crate serde_json 1.0.157": {"advisory": "B", "reason": "r"}}
        left, taken, stale = ages.apply_early(young, early)
        self.assertEqual([y[1] for y in left], ["crate url 2.5.10"])
        self.assertEqual([y[1] for y in taken], ["crate cookie 0.18.4"])
        self.assertEqual(stale, ["crate serde_json 1.0.157"])


if __name__ == "__main__":
    unittest.main()
