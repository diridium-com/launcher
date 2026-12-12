"""Tests for scripts/advisories.py, on fixed inputs: no cargo, no network.

Run from the repo root: python3 -m unittest discover -s scripts/tests -v
"""
import datetime as dt
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import advisories as a  # noqa: E402

UTC = dt.timezone.utc


class Requirements(unittest.TestCase):
    def test_cargo_requirements(self):
        cases = [
            ((1, 0, 157), ">=1.0.157", True), ((1, 0, 156), ">= 1.0.157", False),
            ((0, 11, 5), ">= 0.11.3, < 0.12.0", True), ((0, 12, 0), ">= 0.11.3, < 0.12.0", False),
            ((0, 17, 9), "^0.17.5", True), ((0, 18, 0), "^0.17.5", False),
            ((1, 9, 0), "^1.2", True), ((2, 0, 0), "^1.2", False), ((0, 0, 4), "^0.0.3", False),
            ((1, 2, 9), "~1.2", True), ((1, 3, 0), "~1.2", False), ((1, 2, 3), "=1.2.3", True),
            ((1, 2, 4), "<=1.2", True), ((1, 3, 0), "<=1.2", False), ((1, 2, 3), "1.2.3", True),
        ]
        for version, requirement, expected in cases:
            self.assertEqual(a.matches(version, requirement), expected, (version, requirement))

    def test_unreadable_requirement_raises(self):
        with self.assertRaises(ValueError):
            a.matches((1, 0, 0), ">= one")

    def test_versions(self):
        self.assertEqual(a.parse_version("300.6.1+3.6.3"), (300, 6, 1))
        self.assertIsNone(a.parse_version("0.19.0-rc.0"))


class PickFix(unittest.TestCase):
    def test_lowest_published_fix_above_current(self):
        versions = [
            {"num": "1.0.158", "created_at": "2026-12-09T00:00:00Z"},
            {"num": "1.0.157", "created_at": "2026-12-07T00:00:00Z"},
            {"num": "1.0.156", "created_at": "2026-12-06T00:00:00Z", "yanked": True},
            {"num": "1.1.0-rc.1", "created_at": "2026-12-01T00:00:00Z"},
            {"num": "1.0.154", "created_at": "2026-10-11T00:00:00Z"},
        ]
        self.assertEqual(a.pick_fix(versions, (1, 0, 154), [">=1.0.156"]), ("1.0.157", "2026-12-07T00:00:00Z"))
        self.assertIsNone(a.pick_fix(versions, (1, 0, 154), [">=2.0.0"]))


def metadata():
    """root -> app (normal) -> lib (normal); root -> builder (build) -> helper (normal);
    root -> tester (dev); builder -> openssl-src (normal, but only under a build edge)."""
    pkgs = ["root", "app", "lib", "builder", "helper", "tester", "openssl-src"]
    def dep(pkg, kind):
        return {"pkg": pkg, "dep_kinds": [{"kind": kind, "target": None}]}
    return {
        "packages": [{"id": p, "name": p, "version": "300.6.1+3.6.3" if p == "openssl-src" else "1.0.0"}
                     for p in pkgs],
        "resolve": {"root": "root", "nodes": [
            {"id": "root", "deps": [dep("app", None), dep("builder", "build"), dep("tester", "dev")]},
            {"id": "app", "deps": [dep("lib", None)]},
            {"id": "lib", "deps": []},
            {"id": "builder", "deps": [dep("helper", None), dep("openssl-src", None)]},
            {"id": "helper", "deps": []},
            {"id": "tester", "deps": []},
            {"id": "openssl-src", "deps": []},
        ]},
    }


class Shipped(unittest.TestCase):
    def test_normal_edges_ship_build_and_dev_edges_do_not(self):
        self.assertEqual(a.shipped_packages(metadata()),
                         {("app", "1.0.0"), ("lib", "1.0.0"), ("openssl-src", "300.6.1+3.6.3")})


def vuln(aid, name, version, patched):
    return {"advisory": {"id": aid, "title": f"title of {aid}"},
            "package": {"name": name, "version": version},
            "versions": {"patched": patched}}


class Decide(unittest.TestCase):
    today = dt.date(2026, 12, 11)

    def fix(self, name, current, patched):
        if name == "broken":
            raise OSError("crates.io unreachable")
        if name == "nofix":
            return None
        return ("1.0.157", dt.datetime(2026, 12, 7, tzinfo=UTC))

    def run_decide(self, vulns, shipped, reviewed, warnings=None, today=None):
        audit = {"vulnerabilities": {"list": vulns}, "warnings": warnings or {}}
        return a.decide(audit, shipped, reviewed, self.fix, today or self.today)

    def entry(self, crate):
        return {"crate": crate, "reviewed": "2026-12-11", "reason": "not reached"}

    def test_shipped_and_not_reviewed_fails(self):
        lines, failures = self.run_decide([vuln("RUSTSEC-1", "app", "1.0.0", [">=1.0.1"])], {("app", "1.0.0")}, {})
        self.assertEqual(failures, 1)
        self.assertEqual(lines[0][0], "FAIL")

    def test_reviewed_passes_with_the_due_date(self):
        lines, failures = self.run_decide([vuln("RUSTSEC-1", "app", "1.0.154", [">=1.0.157"])],
                                          {("app", "1.0.154")}, {"RUSTSEC-1": self.entry("app")})
        self.assertEqual(failures, 0)
        self.assertEqual(lines[0][0], "WARN")
        self.assertIn("fixed in 1.0.157 (published 2026-12-07), due on 2026-12-21", lines[0][1])

    def test_a_reviewed_fix_past_its_date_still_only_warns(self):
        lines, failures = self.run_decide([vuln("RUSTSEC-1", "app", "1.0.154", [">=1.0.157"])],
                                          {("app", "1.0.154")}, {"RUSTSEC-1": self.entry("app")},
                                          today=dt.date(2026, 12, 22))
        self.assertEqual(failures, 0)
        self.assertIn("due since 2026-12-21: take it", lines[0][1])

    def test_build_only_never_fails(self):
        lines, failures = self.run_decide([vuln("RUSTSEC-1", "helper", "1.0.0", [">=1.0.1"])], {("app", "1.0.0")}, {})
        self.assertEqual(failures, 0)
        self.assertEqual(lines[0][0], "INFO")
        self.assertIn("build-only", lines[0][1])

    def test_stale_entry_fails(self):
        lines, failures = self.run_decide([], set(), {"RUSTSEC-9": self.entry("app")})
        self.assertEqual(failures, 1)
        self.assertIn("no longer reported in a shipped crate: remove it", lines[0][1])

    def test_entry_kept_alive_only_by_a_build_only_crate_is_stale(self):
        lines, failures = self.run_decide([vuln("RUSTSEC-1", "helper", "1.0.0", [">=1.0.1"])],
                                          {("app", "1.0.0")}, {"RUSTSEC-1": self.entry("helper")})
        self.assertEqual(failures, 1)
        self.assertEqual([lvl for lvl, _ in lines], ["INFO", "FAIL"])

    def test_entry_for_another_crate_fails(self):
        lines, failures = self.run_decide([vuln("RUSTSEC-1", "app", "1.0.0", [">=1.0.1"])],
                                          {("app", "1.0.0")}, {"RUSTSEC-1": self.entry("lib")})
        self.assertEqual(failures, 1)

    def test_missing_due_dates_only_warn_and_say_why(self):
        lines, failures = self.run_decide(
            [vuln("RUSTSEC-1", "broken", "1.0.0", [">=1.0.1"]),
             vuln("RUSTSEC-2", "nofix", "1.0.0", [">=1.0.1"]),
             vuln("RUSTSEC-3", "app", "1.0.0", []),
             vuln("RUSTSEC-4", "lib", "2.0.0-rc.1", [">=2.0.0"])],
            {("broken", "1.0.0"), ("nofix", "1.0.0"), ("app", "1.0.0"), ("lib", "2.0.0-rc.1")},
            {"RUSTSEC-1": self.entry("broken"), "RUSTSEC-2": self.entry("nofix"),
             "RUSTSEC-3": self.entry("app"), "RUSTSEC-4": self.entry("lib")})
        self.assertEqual(failures, 0)
        self.assertEqual([lvl for lvl, _ in lines], ["WARN"] * 4)
        self.assertIn("could not look up", lines[0][1])
        self.assertIn("no fixed version is published yet", lines[1][1])
        self.assertIn("the advisory lists no fixed version", lines[2][1])
        self.assertIn("can't read the locked version 2.0.0-rc.1", lines[3][1])

    def test_cargo_audit_warnings_are_listed_and_never_fail(self):
        warnings = {"yanked": [{"package": {"name": "serde", "version": "1.0.229"}, "advisory": None}],
                    "unsound": [{"package": {"name": "glib", "version": "0.18.5"},
                                 "advisory": {"id": "RUSTSEC-2024-0429", "title": "Unsoundness"}}]}
        lines, failures = self.run_decide([], set(), {}, warnings)
        self.assertEqual(failures, 0)
        self.assertEqual(lines, [("INFO", "unsound: glib 0.18.5 RUSTSEC-2024-0429: Unsoundness"),
                                 ("INFO", "yanked: serde 1.0.229")])


class FixLookupCache(unittest.TestCase):
    def test_each_crate_is_fetched_once(self):
        calls = []
        real = a.crates_io_versions

        def fake(name, current):
            calls.append(name)
            return [{"num": "1.0.157", "created_at": "2026-12-07T00:00:00Z"}]
        a.crates_io_versions = fake
        try:
            lookup = a.crates_io_fix_lookup()
            first = lookup("serde_json", (1, 0, 154), [">=1.0.156"])
            second = lookup("serde_json", (1, 0, 154), [">=1.0.157"])
        finally:
            a.crates_io_versions = real
        self.assertEqual(calls, ["serde_json"])
        self.assertEqual(first, ("1.0.157", dt.datetime(2026, 12, 7, tzinfo=UTC)))
        self.assertEqual(second, first)


class LoadReviewed(unittest.TestCase):
    def load(self, content):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            f.write(content if isinstance(content, str) else json.dumps(content))
        try:
            return a.load_reviewed(f.name)
        finally:
            os.unlink(f.name)

    def test_a_complete_entry_loads(self):
        good = {"RUSTSEC-2026-0650": {"crate": "serde_json", "reviewed": "2026-12-11", "reason": "why"}}
        self.assertEqual(self.load(good), good)

    def test_bad_entries_are_refused(self):
        entry = {"crate": "serde_json", "reviewed": "2026-12-11", "reason": "why"}
        for bad in [{"serde_json": entry},
                    {"RUSTSEC-2026-0650": {"crate": "serde_json", "reviewed": "2026-12-11"}},
                    {"RUSTSEC-2026-0650": "reviewed"},
                    ["RUSTSEC-2026-0650"],
                    "{not json"]:
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.load(bad)


if __name__ == "__main__":
    unittest.main()
