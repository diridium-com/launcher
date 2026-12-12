#!/usr/bin/env python3
"""Fail the build only on a Rust advisory the project still has to act on.

`cargo audit` fails on every advisory the moment it is published. The project's rule
(docs/design-notes.md, "Dependency checks") is different: a fixed version is taken once it is 14
days old, and an advisory blocks a release only when the vulnerable code handles data from someone
other than a trusted engine. This runs `cargo audit --json` and decides:

- An advisory in a crate the app ships, with no entry in src-tauri/reviewed-advisories.json, fails.
  Someone looks at it once and either records why it isn't reached by data from outside a trusted
  engine, or takes the fix.
- A reviewed advisory passes, with a warning naming the fixed version and the day it is 14 days
  old, from when the fix is due.
- A reviewed advisory that is no longer reported in a shipped crate fails, so its entry gets
  removed.
- An advisory in a crate only the build uses (reached only through build or dev dependencies) is
  listed and never fails: that code isn't in the app.
- cargo audit's own warnings (unmaintained, unsound, yanked) are listed and never fail.

"Ships" comes from `cargo metadata`: every package reachable from the launcher through normal
dependencies, on any platform. That includes proc macros and the crates they use, which run only at
compile time; the graph can't tell their generated code apart, so they get reviewed too. Build-time
crates whose output is compiled into the app count as shipped as well (SHIPPED_THROUGH_BUILD).

Run from anywhere: python3 scripts/advisories.py
Exit status: 0 nothing to act on, 1 an unreviewed shipped advisory or a stale entry, 2 a tool or
the reviewed list could not be read. A failed crates.io lookup only loses that due date.
"""
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src-tauri")
REVIEWED = os.path.join(SRC, "reviewed-advisories.json")
UA = {"User-Agent": "launcher advisories (github.com/diridium-com/launcher)"}
DAYS = 14
# Build-time crates whose output ships. openssl-src builds OpenSSL's C source into the Linux app
# (reqwest's native-tls-vendored), and RustSec files OpenSSL's CVEs against it.
SHIPPED_THROUGH_BUILD = {"openssl-src"}


# --- versions -----------------------------------------------------------------

def parse_version(text):
    """(major, minor, patch) for a release such as "1.0.157" or "300.6.1+3.6.3" (build metadata
    doesn't order versions, so it is dropped); None for a pre-release such as "0.19.0-rc.0"."""
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", text.split("+", 1)[0])
    return tuple(int(x) for x in m.groups()) if m else None


def matches(version, requirement):
    """Whether version, a (major, minor, patch) tuple, meets a Cargo requirement such as
    ">=1.0.157", ">= 0.11.3, < 0.12.0" or "^0.17.5" (comma means and; a bare version means ^)."""
    for part in requirement.split(","):
        m = re.fullmatch(r"\s*(>=|<=|>|<|=|\^|~)?\s*(\d+(?:\.\d+){0,2})\s*", part)
        if not m:
            raise ValueError(f"can't read the version requirement {requirement!r}")
        op = m.group(1) or "^"
        nums = [int(x) for x in m.group(2).split(".")]
        given = len(nums)
        base = tuple(nums + [0] * (3 - given))
        if op == ">=":
            ok = version >= base
        elif op == ">":
            ok = version > base
        elif op == "<":
            ok = version < base
        elif op == "<=":
            ok = version <= base if given == 3 else version < next_up(base, given)
        elif op == "=":
            ok = version[:given] == base[:given]
        elif op == "~":
            ok = base <= version < (next_up(base, 2) if given >= 2 else next_up(base, 1))
        else:  # "^": the leftmost non-zero part may not change
            if base[0] > 0 or given == 1:
                upper = next_up(base, 1)
            elif base[1] > 0 or given == 2:
                upper = next_up(base, 2)
            else:
                upper = next_up(base, 3)
            ok = base <= version < upper
        if not ok:
            return False
    return True


def next_up(base, place):
    """The smallest version above every version that shares base's first `place` parts."""
    major, minor, patch = base
    return {1: (major + 1, 0, 0), 2: (major, minor + 1, 0), 3: (major, minor, patch + 1)}[place]


def pick_fix(versions, current, patched):
    """The lowest published, non-yanked release above current that meets a patched requirement,
    as (version, published) from crates.io's version list, or None."""
    found = []
    for v in versions:
        t = parse_version(v["num"])
        if t is None or v.get("yanked") or t <= current:
            continue
        if any(matches(t, r) for r in patched):
            found.append((t, v["num"], v["created_at"]))
    return min(found)[1:] if found else None


def published(text):
    """crates.io's created_at as an aware datetime."""
    text = re.sub(r"\.(\d+)", lambda m: "." + (m.group(1) + "000000")[:6], text.replace("Z", "+00:00"), count=1)
    return dt.datetime.fromisoformat(text)


# --- what ships ---------------------------------------------------------------

def shipped_packages(metadata):
    """(name, version) of every package reachable from the root through normal dependencies, plus
    the packages in SHIPPED_THROUGH_BUILD."""
    nodes = {n["id"]: n for n in metadata["resolve"]["nodes"]}
    names = {p["id"]: (p["name"], p["version"]) for p in metadata["packages"]}
    root = metadata["resolve"]["root"]
    seen, todo = {root}, [root]
    while todo:
        for dep in nodes[todo.pop()]["deps"]:
            if dep["pkg"] not in seen and any(k.get("kind") is None for k in dep["dep_kinds"]):
                seen.add(dep["pkg"])
                todo.append(dep["pkg"])
    return {names[i] for i in seen if i != root} | {
        (n, v) for i, (n, v) in names.items() if n in SHIPPED_THROUGH_BUILD}


# --- the decision -------------------------------------------------------------

def decide(audit, shipped, reviewed, fix_lookup, today):
    """Report lines as (level, text), level one of FAIL, WARN, INFO; and the number of failures.
    fix_lookup(name, version_tuple, patched) gives (fixed version, published datetime) or None,
    and may raise."""
    lines, failures, reported = [], 0, set()
    for v in audit.get("vulnerabilities", {}).get("list", []):
        adv, pkg = v["advisory"], v["package"]
        aid, name, version = adv["id"], pkg["name"], pkg["version"]
        label = f"{aid} {name} {version}: {adv.get('title', '').strip()}"
        if (name, version) not in shipped:
            lines.append(("INFO", f"build-only, not in the app: {label}"))
            continue
        reported.add(aid)
        entry = reviewed.get(aid)
        if entry is None:
            failures += 1
            lines.append(("FAIL", f"{label}. Shipped and not reviewed: add it to src-tauri/reviewed-advisories.json "
                                  "with the reason it isn't reached by data from outside a trusted engine, or take "
                                  "the fix once it is 14 days old."))
            continue
        if entry.get("crate") != name:
            failures += 1
            lines.append(("FAIL", f"{label}. The reviewed entry names the crate {entry.get('crate')!r}, not {name!r}."))
            continue
        reviewed_on = f"{label}. Reviewed {entry.get('reviewed')}"
        patched = (v.get("versions") or {}).get("patched") or []
        current = parse_version(version)
        if current is None:
            lines.append(("WARN", f"{reviewed_on}; can't read the locked version {version}, so no due date."))
            continue
        if not patched:
            lines.append(("WARN", f"{reviewed_on}; the advisory lists no fixed version."))
            continue
        try:
            fix = fix_lookup(name, current, patched)
        except Exception as e:  # noqa: BLE001 - a lookup failure only loses the due date
            lines.append(("WARN", f"{reviewed_on}; could not look up the fixed version "
                                  f"({e.__class__.__name__}: {e})."))
            continue
        if fix is None:
            lines.append(("WARN", f"{reviewed_on}; no fixed version is published yet."))
            continue
        fixed, when = fix
        due = (when + dt.timedelta(days=DAYS)).date()
        state = f"due since {due}: take it" if due <= today else f"due on {due}"
        lines.append(("WARN", f"{reviewed_on}; fixed in {fixed} (published {when.date()}), {state}."))
    for aid in sorted(set(reviewed) - reported):
        failures += 1
        lines.append(("FAIL", f"{aid} is in src-tauri/reviewed-advisories.json but no longer reported in a "
                              "shipped crate: remove it."))
    for kind, items in sorted((audit.get("warnings") or {}).items()):
        for w in items:
            pkg, adv = w.get("package") or {}, w.get("advisory") or {}
            extra = f" {adv['id']}: {adv.get('title', '').strip()}" if adv.get("id") else ""
            lines.append(("INFO", f"{kind}: {pkg.get('name')} {pkg.get('version')}{extra}"))
    return lines, failures


# --- running it ---------------------------------------------------------------

def get_json(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
        return json.loads(r.read())


def crates_io_versions(name, current):
    """crates.io's versions of name, newest first, down to the page that reaches current; a page a
    second, as crates.io asks."""
    versions, url = [], f"https://crates.io/api/v1/crates/{name}/versions?per_page=100"
    while url:
        page = get_json(url)
        versions += page["versions"]
        older = [parse_version(v["num"]) for v in page["versions"]]
        nxt = (page.get("meta") or {}).get("next_page")
        if not nxt or all(t is not None and t <= current for t in older):
            break
        url = f"https://crates.io/api/v1/crates/{name}/versions{nxt}"
        time.sleep(1)
    time.sleep(1)
    return versions


def crates_io_fix_lookup():
    """A fix_lookup for decide() that fetches each crate's version list once."""
    cache = {}

    def lookup(name, current, patched):
        if (name, current) not in cache:
            cache[(name, current)] = crates_io_versions(name, current)
        fix = pick_fix(cache[(name, current)], current, patched)
        return (fix[0], published(fix[1])) if fix else None
    return lookup


def load_reviewed(path):
    """The reviewed advisories, checked: each key an advisory ID, each entry with crate, reviewed
    and reason. Raises OSError or ValueError."""
    with open(path, encoding="utf-8") as f:
        reviewed = json.load(f)
    if not isinstance(reviewed, dict):
        raise ValueError("the file must hold one JSON object")
    for aid, entry in reviewed.items():
        if not (re.fullmatch(r"[A-Z]+-\d{4}-\d{4}", aid) and isinstance(entry, dict)
                and entry.get("crate") and entry.get("reviewed") and entry.get("reason")):
            raise ValueError(f"{aid}: each entry needs an advisory ID as its key, and crate, reviewed and reason")
    return reviewed


def main():
    try:
        reviewed = load_reviewed(REVIEWED)
    except (OSError, ValueError) as e:
        print(f"::error::cannot read {REVIEWED}: {e}")
        return 2
    run = subprocess.run(["cargo", "audit", "--json"], cwd=SRC, capture_output=True, text=True)
    try:
        audit = json.loads(run.stdout)
    except ValueError:
        print(f"::error::cargo audit produced no report (exit {run.returncode}): {run.stderr.strip()[-2000:]}")
        return 2
    meta = subprocess.run(["cargo", "metadata", "--format-version", "1", "--locked"],
                          cwd=SRC, capture_output=True, text=True)
    if meta.returncode != 0:
        print(f"::error::cargo metadata failed: {meta.stderr.strip()[-2000:]}")
        return 2
    shipped = shipped_packages(json.loads(meta.stdout))
    today = dt.datetime.now(dt.timezone.utc).date()
    lines, failures = decide(audit, shipped, reviewed, crates_io_fix_lookup(), today)
    count = audit.get("vulnerabilities", {}).get("count", 0)
    print(f"cargo audit: {count} vulnerabilities in {audit.get('lockfile', {}).get('dependency-count', '?')} "
          f"crates, {len(shipped)} of them shipped; {len(reviewed)} reviewed")
    gh = os.environ.get("GITHUB_ACTIONS") == "true"
    for level, text in lines:
        if gh and level in ("FAIL", "WARN"):
            print(f"::{'error' if level == 'FAIL' else 'warning'}::{text}")
        else:
            print(f"  {level:4}  {text}")
    print(f"{failures} to act on now.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
