#!/usr/bin/env python3
"""Launch the real administrator through Launcher against a running engine, and check it.

Usage: real-launch.py <Launcher binary> <engine URL> <admin password> <new run folder>

Needs JAVA_HOME (a JavaFX-enabled JDK, used by the administrator), and tauri-driver,
WebKitWebDriver, Xvfb and dbus-run-session on PATH. Start the engine first
(scripts/e2e/start-engine.sh). Standard library only.

1. Starts a private display and tauri-driver (start-display.sh) with a fresh HOME in which
   ~/.launcher/launcher-data.json holds one connection to the engine, never launched before:
   no pinned certificate, nothing downloaded.
2. Clicks its Launch button and logs every status-bar message. The certificate prompt must
   appear and is answered with "Trust certificate".
3. After that answer the status bar must show the launch moving on ("Fetching server
   configuration" or "Downloading"). Before Launcher 2.4.1 it stayed on "Connecting..."
   for the whole download, because the progress channel didn't survive the retry after the
   prompt.
4. The launch must end without an error, and the engine's event log must then show a new
   successful Login by admin: the administrator started and logged in.
   While it runs, the administrator's command line (/proc/<pid>/cmdline, which any local user
   can read) must be `java @/dev/stdin` without the password: Launcher hands the arguments
   over in a Java argument file (src-tauri/src/admin_args.rs).
5. Before the launch, the connection's row must show the engine's version (the list's status
   check reads it), matching the `version` attribute of the engine's webstart.jnlp read here
   directly. After the launch, the row must say "just now".

Writes status.log, events.json, screenshots (when the driver takes them) and the drivers' logs
into the run folder, stops the display, the app and the administrator, and exits 0 only when
every check passed.
"""
import http.client
import json
import os
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from wd import Client, WebDriverError  # noqa: E402

NAME = "e2e engine"
CONN_ID = "e2e00000-0000-4000-8000-000000000001"
POLL = """
const bar = [...document.querySelectorAll('div.border-t.bg-surface-1 p.truncate')].map(p => p.textContent.trim());
const err = [...document.querySelectorAll('p.text-danger.truncate')].map(p => p.textContent.trim());
const buttons = [...document.querySelectorAll('button')].map(b => b.textContent.trim());
return {bar, err, trust: buttons.includes('Trust certificate'), cont: buttons.includes('Continue')};
"""
MOVED_ON = ("Fetching server configuration", "Downloading")


class Engine:
    """The engine's REST API, with the session cookie and the header it requires."""

    def __init__(self, url, password):
        self.base = url.rstrip("/") + "/api"
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # a test engine on 127.0.0.1 with its own self-signed certificate
        self.opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx),
                                                  urllib.request.HTTPCookieProcessor())
        self.call("POST", "/users/_login", urllib.parse.urlencode({"username": "admin", "password": password}).encode(),
                  "application/x-www-form-urlencoded")

    def call(self, method, path, body=None, content_type=None):
        headers = {"X-Requested-With": "OpenAPI", "Accept": "application/json"}
        if content_type:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(self.base + path, data=body, method=method, headers=headers)
        with self.opener.open(req, timeout=60) as r:
            text = r.read().decode()
        return json.loads(text) if text.strip().startswith(("{", "[")) else text

    def events(self, min_id):
        data = self.call("GET", f"/events?minEventId={min_id}&limit=100")
        found = ((data or {}).get("list") or {}).get("event") or []
        return found if isinstance(found, list) else [found]


def jnlp_version(url):
    """The version attribute of the engine's own webstart.jnlp, to compare with the row."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # the same test engine as Engine above
    with urllib.request.urlopen(url.rstrip("/") + "/webstart.jnlp", context=ctx, timeout=60) as r:
        return ET.fromstring(r.read()).get("version")


# The text of a whole row (name, last-connected time, address, versions), or None.
ROW_TEXT = ("const p = [...document.querySelectorAll('p')].find(e => e.textContent.trim() === arguments[0]);"
            " const row = p && p.closest('.group');"
            " return row ? row.textContent.replace(/\\s+/g, ' ').trim() : null;")


def row_shows(c, text, timeout=15):
    """Wait until the row's text contains text; return (found, last row text)."""
    row, until = None, time.time() + timeout
    while time.time() < until:
        row = c.exec(ROW_TEXT, [NAME])
        if row and text in row:
            return True, row
        time.sleep(0.5)
    return False, row


def admin_logins(events):
    out = []
    for e in events:
        attrs = json.dumps(e.get("attributes", {}))
        if e.get("name") == "Login" and e.get("outcome") == "SUCCESS" and '"admin"' in attrs:
            out.append(e)
    return out


def running_processes(app):
    """How many of each of the test's processes run now: Launcher (the binary `app`),
    tauri-driver, WebKitWebDriver and the administrator (a java started with @/dev/stdin).
    A zombie counts as gone."""
    app = os.path.realpath(app)
    counts = {"Launcher": 0, "tauri-driver": 0, "WebKitWebDriver": 0, "administrator": 0}
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
                if f.read().rsplit(")", 1)[1].split()[0] == "Z":
                    continue
            exe = os.path.realpath(f"/proc/{pid}/exe")
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                args = f.read().split(b"\0")
        except OSError:
            continue  # gone, or not ours to read
        name = os.path.basename(exe)
        if exe == app:
            counts["Launcher"] += 1
        elif name in ("tauri-driver", "WebKitWebDriver"):
            counts[name] += 1
        elif name == "java" and b"@/dev/stdin" in args:
            counts["administrator"] += 1
    return counts


def describe(counts):
    return ", ".join(f"{k} {v}" for k, v in counts.items())


def admin_command_lines(app, java_home):
    """The command lines of the java processes Launcher (the binary `app`) started."""
    java = os.path.realpath(os.path.join(java_home, "bin", "java"))
    app = os.path.realpath(app)
    found = {}
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            if os.path.realpath(f"/proc/{pid}/exe") != java:
                continue
            with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
                ppid = f.read().rsplit(")", 1)[1].split()[1]
            if os.path.realpath(f"/proc/{ppid}/exe") != app:
                continue
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                found[int(pid)] = f.read()
        except OSError:
            continue  # gone, or not ours to read
    return found


def seed(home, url, password, java_home):
    data = os.path.join(home, ".launcher")
    os.makedirs(data, mode=0o700)
    conn = {CONN_ID: {
        # The keys the app writes (src-tauri/src/connection.rs, serde renames).
        "id": CONN_ID, "name": NAME, "address": url, "heapSize": "512m",
        "javaHome": java_home, "javaArgs": "", "username": "admin", "password": password,
        "group": "Default", "notes": "", "donotcache": False, "lastConnected": None,
        "showConsole": False, "suppressPortMismatch": False,
    }}
    path = os.path.join(data, "launcher-data.json")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(conn, f)


def main():
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    app, url, password, run = sys.argv[1:]
    app = os.path.abspath(app)
    java_home = os.environ.get("JAVA_HOME") or sys.exit("JAVA_HOME is not set")
    os.makedirs(run)
    run = os.path.abspath(run)
    home = os.path.join(run, "home")
    os.makedirs(home)
    seed(home, url, password, java_home)
    log = open(os.path.join(run, "status.log"), "w", encoding="utf-8")

    def say(msg):
        print(msg, flush=True)
        log.write(msg + "\n")
        log.flush()

    def evidence_shot(name):
        # A screenshot is evidence for a person, not a check, so a failed one is a
        # warning. The WebDriver has dropped the screenshot request on CI twice
        # (2026-11-09, 2026-12-12). If the driver died, the next real step fails anyway.
        try:
            c.shot(os.path.join(run, name))
        except (OSError, http.client.HTTPException, WebDriverError) as e:
            say(f"warning: no screenshot {name}: {e!r}")

    problems = []
    dropped = False  # the WebDriver connection dropped after the launch
    display = os.path.join(run, "display")
    # The test's own API login is a Login by admin too. Take the baseline only once that
    # event is in the log, so it can't be mistaken for the administrator's later.
    before_login = time.time() * 1000 - 2000
    engine = Engine(url, password)
    own = []
    for _ in range(30):
        own = [e for e in admin_logins(engine.events(0)) if e.get("dateTime", 0) >= before_login]
        if own:
            break
        time.sleep(1)
    if not own:
        say("FAIL the test's own login never appeared in the engine's event log")
        return 1
    baseline = max(int(e["id"]) for e in engine.events(0))
    say(f"engine {url}: the test's own login is event {own[0]['id']}; event log at id {baseline}")
    c = Client(os.path.join(run, "wd-state.json"))
    try:
        subprocess.run(["bash", os.path.join(HERE, "start-display.sh"), display, home], check=True)
        with open(os.path.join(display, "wd-url.txt"), encoding="utf-8") as f:
            c.new(f.read().strip(), app)
        c.wait(f"//button[@aria-label='Launch {NAME}']", 60)
        expected = jnlp_version(url)
        found, row = row_shows(c, expected) if expected else (False, None)
        if not expected:
            problems.append("the engine's webstart.jnlp has no version attribute to compare with")
        elif found:
            say(f"before the launch the row shows the engine version {expected}: {row!r}")
        else:
            problems.append(f"before the launch the row did not show the engine version {expected} (row text: {row!r})")
        evidence_shot("01-before-launch.png")
        c.click(f"//button[@aria-label='Launch {NAME}']")
        t0 = time.time()
        last, seen_bar, answered_at, after_trust, outcome = None, False, None, [], None
        while outcome is None:
            t = time.time() - t0
            s = c.exec(POLL)
            key = (tuple(s["bar"]), tuple(s["err"]))
            if key != last:
                say(f"{t:7.2f}  bar={s['bar']} err={s['err']}")
                last = key
                if answered_at is not None:
                    after_trust += s["bar"]
            seen_bar = seen_bar or bool(s["bar"])
            if s["trust"] and answered_at is None:
                say(f"{t:7.2f}  certificate prompt shown; clicking Trust certificate")
                evidence_shot("02-trust-prompt.png")
                c.click("//button[normalize-space()='Trust certificate']")
                answered_at = t
            if s["cont"]:
                say(f"{t:7.2f}  port-mismatch prompt shown; clicking Continue")
                c.click("//button[normalize-space()='Continue']")
            if s["err"]:
                outcome = "error"
            elif seen_bar and not s["bar"]:
                outcome = "finished"
            elif t > 600:
                outcome = "timeout"
            time.sleep(0.05)
        evidence_shot("03-after-launch.png")
        say(f"launch {outcome} after {time.time() - t0:.1f} s")
        if answered_at is None:
            problems.append("the certificate prompt never appeared for a connection launched for the first time")
        elif not any(m.startswith(MOVED_ON) for m in after_trust):
            problems.append("after the certificate was trusted the status bar never showed the launch moving on "
                            f"(saw {sorted(set(after_trust))})")
        if outcome != "finished":
            problems.append(f"the launch did not finish cleanly: {outcome}")
        else:
            try:
                found, row = row_shows(c, "just now")
            except (OSError, http.client.HTTPException) as e:
                # The WebDriver has dropped here, right after the administrator starts (CI run
                # 49184042865, and locally). A dropped WebKitWebDriver is the test's tool, not
                # Launcher, so this is a warning unless Launcher is gone too. The checks below
                # don't need the driver.
                dropped = True
                running = running_processes(app)
                say(f"warning: the WebDriver connection dropped after the launch ({e!r}), so the row "
                    f"wasn't read; running: {describe(running)}")
                if not running["Launcher"]:
                    problems.append("Launcher was not running after the launch")
            else:
                if found:
                    say(f"after the launch the row says just now: {row!r}")
                else:
                    problems.append(f"after the launch the row did not say \"just now\" (row text: {row!r})")
            end = time.time() + 180
            logins = []
            while not logins and time.time() < end:
                time.sleep(3)
                logins = admin_logins(engine.events(baseline + 1))
            with open(os.path.join(run, "events.json"), "w", encoding="utf-8") as f:
                json.dump(engine.events(baseline + 1), f, indent=1)
            if logins:
                say(f"engine event {logins[0]['id']}: Login by admin, {logins[0]['outcome']}, from {logins[0].get('ipAddress')}")
            else:
                problems.append("no new successful Login by admin in the engine's event log within 3 minutes")
            admins = admin_command_lines(app, java_home)
            if not admins:
                problems.append("no java process started by Launcher was found to check its command line")
            for pid, raw in admins.items():
                shown = raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()
                if password.encode("utf-8") in raw:
                    problems.append(f"the password is on the administrator's command line (pid {pid})")
                elif b"@/dev/stdin" not in raw.split(b"\0"):
                    problems.append(f"the administrator's command line has no @/dev/stdin (pid {pid}): {shown!r}")
                else:
                    say(f"administrator pid {pid} command line, no password: {shown!r}")
            if dropped:
                running = running_processes(app)
                say(f"running after the login checks: {describe(running)}")
                if not running["Launcher"] and "Launcher was not running after the launch" not in problems:
                    problems.append("Launcher was not running after the login checks")
            # The whole screen, administrator included, when ImageMagick is there (optional evidence).
            try:
                with open(os.path.join(display, "display.txt"), encoding="utf-8") as f:
                    shown = f":{f.read().strip()}"
                subprocess.run(["import", "-display", shown, "-window", "root", os.path.join(run, "04-screen.png")], check=False)
            except FileNotFoundError:
                say("no screen capture: ImageMagick's import is not installed")
    except WebDriverError as e:
        problems.append(f"WebDriver: {e}")
    finally:
        try:
            c.quit()
        except Exception:  # noqa: BLE001 - the display is stopped either way
            pass
        subprocess.run(["bash", os.path.join(HERE, "stop.sh"),
                        os.path.join(display, "driver.pid"), os.path.join(display, "xvfb.pid")], check=False)
    for p in problems:
        say(f"FAIL {p}")
    if problems:
        return 1
    row_after = "the WebDriver dropped after the launch, row not read" if dropped else "row shows the launch"
    say("PASS: trusted on first use, progress after the prompt, admin logged in to the engine, password not on its "
        f"command line, row shows the version, {row_after}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
