# Design notes

This file explains why parts of Launcher work the way they do, for anyone reading or changing
the code. It was written for 2.4.1 on 2026-11-09. Later changes add to it.

## Certificate pinning

The first time a connection reaches an engine, Launcher shows the SHA-256 of the engine's TLS
certificate and asks whether to trust it. On later launches a different certificate stops the
launch until the operator accepts the new one. The JNLP and every jar then come from that
pinned server.

Launcher doesn't check jar signatures. A signature check would only matter if the engine
server were compromised, and an attacker with the engine already has its messages, channels
and connector credentials. Refusing to launch would not undo any of that. A prompt asking
whether to trust a new signer would be one the operator can't judge, and it would appear on
every rebuild and certificate change. A signature check needs a signer known in advance to be
trusted, and the engines Launcher works with (OIE and the engines derived from the same code)
don't share one.

A freshly downloaded jar isn't compared with the hash in the JNLP. Launcher writes the
download to a temporary file and renames it into place. On the next launch the hash decides
whether the cached jar is current, so a damaged download is replaced then. Comparing at
download time would add no security, because whoever can change the jars can also change the
hashes in the JNLP that lists them.

## Addresses and the JNLP

Launcher fetches the engine's JNLP from the address in the connection, and fetches every jar
from that same address. It ignores the JNLP's `codebase` attribute: the connection's address
is the one Launcher has just fetched the JNLP from, while `codebase` is the address the engine
advertises. On OIE 4.6.0 behind a port mapping, `codebase` followed the address actually used;
the comment above the jar loop in `src-tauri/src/webstart.rs` has the details.

The administrator logs in to the server URL in the JNLP's arguments, passed on as the engine
wrote it. An engine behind a port mapping can advertise a port the operator can't reach: OIE
4.6.0 behind a Docker mapping of 8444 to 8443 put 8443 in its JNLP, and only 8444 worked. When
the two ports differ, Launcher stops and asks before going on. It compares only ports. Host
names often differ in setups that work, such as SSH tunnels and port forwards.

The engine version on each server's row comes from the engine's `/api/server/version`, which the
list's status check asks (added 2026-12-02). Measured on OIE 4.7.0: it answers without a login
and sets no session cookie. The check asked `/api/system/info` before, which answered 401 and
set a session cookie on every check. A response that isn't a version number shows nothing.

## The web admin button

Added 2026-12-01.

When the server list opens, and on Refresh, Launcher asks each engine for
`<address>/oie-webadmin/webadmin/config.json`. The address is resolved the same way as for the
JNLP, so a context path or an address that names the JNLP file works. `/oie-webadmin/` is where
the Web Support plugin installs the web administrator inside the engine, and the web client's
own server code says its login screen loads that file before sign-in. A 200 whose JSON has a
`version` shows the button, and the version with a globe on the server's row. Redirects
aren't followed, because the engine's landing page at `/` answers 200 either way. A web
administrator run with Node or Docker on its own port can't be found from the engine's address,
so it isn't looked for.

Measured on OIE 4.7.0: with Web Support 1.3.0 the file answered 200 with `"version": "1.3.0"`,
without it 404, and neither set a session cookie. The page itself sets one, so asking the file
rather than the page keeps the check from opening an anonymous session on the engine at every
refresh.

Certificate errors are ignored, as they are for the status dot. The check only decides whether
to show a button and a version. The browser that opens the page checks the certificate itself,
and Launcher's pin doesn't carry over to it.

## Opening links

The help button and the web admin button open a URL in the default browser through the shell
plugin's `open` command. Its permission in `src-tauri/capabilities/default.json` carries no URL
list. The shell plugin's permissions list programs it may run, and a URL list there was ignored:
its generated permission schema has no URL field. What limits `open` is the plugin's own check,
by default `^((mailto:\w+)|(tel:\w+)|(https?://\w+)).+` (plugin-shell 2.5.0's documentation).
The web admin button's URL is built on the Rust side from the saved address, http or https only.

## The jar cache

Connections to the same engine type and version share one jar cache. A connection set not to
cache gets its own folder instead, emptied at the start of each launch. Every launch fetches
the JNLP again and checks each cached jar against the hash the JNLP lists. A core jar that
differs belongs to another engine claiming the same version, so Launcher asks before
replacing it. An extension jar that differs was upgraded on the server and is downloaded again
without asking.

Launcher keeps no parsed JNLP results between launches, so every launch runs the jar check.
Version 2.3.0 removed an in-memory cache that skipped the check for two minutes after each
launch. Launching again that soon usually follows an engine upgrade or an extension install,
which is when the check matters most. The cache saved a few seconds per repeat launch.

## Saved passwords

A connection's username and password are optional. When given, they are stored in plain text
in `~/.launcher/launcher-data.json`. On macOS and Linux, Launcher creates that file readable by
its owner only and tightens its permissions again on every start. The connection form says so
next to the password field.

The administrator accepts a username and password only as arguments. On Linux any local user can
read a process's arguments: `/proc/<pid>/cmdline` is readable by everyone. On Windows only the
process's owner and administrators can; a separate standard user was refused even a limited
query of the process (measured on Windows 11, 2026-12-13). But Windows can record every
program's command line: with process-creation auditing and its command-line option on, event
4688 in the Security log held a test command line verbatim (measured the same day), and that log
is readable by Administrators and Event Log Readers and can be forwarded. Sysmon and endpoint
security tools record command lines too. With Java 9 and later, Launcher puts every argument
after `java` in a Java argument file instead (`src-tauri/src/admin_args.rs`), so the process list
and those logs show only `java @<file>`:

- On macOS and Linux the file is the administrator's standard input (`java @/dev/stdin`), fed
  through a pipe. Nothing is written to disk.
- Windows has no `/dev/stdin`, so the arguments go in `admin-args-<random>.args` in
  `.launcher`, the folder that already holds the saved password. `java.exe` reads the file in
  the Windows code page, as it reads its command line, so Launcher writes it in that code page.
  Written as UTF-8, "é" arrived as "Ã©" on code page 1252. A character outside the code page
  reaches Java as "?", which is also what the command line gave it.
- Java reads an argument file byte by byte (JDK 17 and 21, `libjli/args.c`), and inside quotes
  a backslash byte escapes the next one. In the Japanese and Chinese code pages some characters
  end in that byte (表 is 95 5C in Shift-JIS), so `C:\Users\表\.launcher` would arrive as
  `C:\Users\表.launcher` (shown on Linux with a Shift-JIS file). When the converted text has
  such a character, the arguments go on the command line instead, as before 2.5.0.
- The Windows file is deleted as soon as Java has loaded its runtime, `jvm.dll`, which
  `java.exe` loads only after reading its argument files (JDK 17 launcher source: `main` calls
  `JLI_CmdToArgs`, which expands them, before `JLI_Launch` calls `LoadJavaVM`). Launcher checks
  once a second, so the file normally lasts a second or two. If that check never succeeds, the
  administrator's exit or 30 seconds after the launch deletes it. When Launcher is closed before
  the deletion, its process stays until it's done; the window is gone at once. A file left by a
  launcher that was killed is removed at the next start, once it is two minutes old.
- Java expands an `@file` only from its command line, not from inside another argument file.
  So when a connection's JVM Arguments include the user's own `@file`, that option and every
  JVM option before it stay on the command line, in the same order. They are the heap size and
  the user's JVM arguments, never the username or password.
- Java 8 has no argument files, so with Java 8 the password is still on the command line, and
  the form says that, as it does for the Windows case above. Launcher reads the version from
  the `java -version` it already runs before each launch. When that output has no version, the
  arguments go on the command line.

## Launcher's log

Launcher writes its own log only when started with `--debug` (`src-tauri/src/logging.rs`), so a
normal start creates no new file. Without the switch its log messages go nowhere, as before.
With it, Launcher's messages from debug up, and other libraries' warnings and errors, go to
`.launcher/logs/launcher.log`, beside the administrator's per-connection logs; a log over 1 MB at
startup becomes `launcher.log.1`. No message includes the saved password or the administrator's
arguments. One can quote part of `launcher-data.json`: the parse error when that file is damaged.
The log sits in the same folder as that file, readable only by its owner on macOS and Linux. The
logger is a few lines on the `log` crate Launcher already used, so it adds no dependency.

## Windows and WebView2

Launcher's window is a Tauri webview, which on Windows is Microsoft Edge WebView2. The
installers download WebView2 when it is missing, and the README explains how to install it
first on a machine without internet access. Bundling WebView2 would add about 127 MB to every
Windows download, though only a minority of machines lack it. A fixed-version runtime, a pinned
copy of WebView2 shipped with the app, would add more, and the project would then have to keep
that browser engine up to date. The MSIX package
can't install WebView2, which the README also says.

## Release builds and signing

GitHub Actions builds every release file from the release tag. The Windows files are signed
afterwards with a hardware key that never enters CI, and only files whose SHA-256 matches the
CI run's log are signed. Tauri writes the installer type into `Launcher.exe` while building
each installer, so the exe has to be signed before the installers are built around it. A
release therefore takes two CI runs and two signing steps. RELEASING.md has the steps and the
details, including how the NSIS uninstaller gets signed.

## Dependency checks

CI's `dependencies` job runs two checks. `ci-success` and the release job both wait for it.

`scripts/dependency-ages.py` fails on any npm package, Rust crate, pinned action or toolchain
that is new since the last release and less than 14 days old. The risk is a new release from a
hijacked maintainer account, and waiting lets others find it first. A fix for a critical or high
advisory in what ships may be taken early. It then goes in `scripts/early-versions.json` with the
advisory and the reason, and the release notes say so. An entry that is no longer needed fails
the check, so it gets removed. On a tag build the script compares with the release before the
tag. It used to compare the tag with itself and pass without checking anything.

Dependabot's security PRs propose a version as soon as it is published, and GitHub's `cooldown`
setting doesn't apply to security updates, so the age check fails such a PR until its version is
14 days old. On 2026-12-11, four of the six open Dependabot PRs had opened with a version younger
than that. The check prints the date from which everything is old enough. After that date, re-run
the PR's checks or comment `@dependabot rebase`.

`scripts/advisories.py` reads `cargo audit` and fails only on what needs acting on now: an
advisory in a crate the app ships that nobody has reviewed. A review is an entry in
`src-tauri/reviewed-advisories.json` that says why the vulnerable code isn't reached by data from
outside a trusted engine, or that the owner accepted it. A trusted engine already runs its own
jars on the user's machine, so a bug only that engine can trigger gives it nothing new. Data from
anyone else counts: a server reached before its certificate is trusted, or a connection that
skips the pin. A reviewed advisory passes with a warning that names the fixed version and the day
it turns 14 days old, and RELEASING.md step 3 takes every fix that is due. An advisory in a crate
only the build uses never fails. The check counts as shipped everything reachable from the
launcher through normal dependencies, plus `openssl-src`, whose OpenSSL is compiled into the
Linux app. That also counts proc macros and the crates they use, which only run at compile time.
The dependency graph doesn't separate them, and counting them can only ask for a review that
wasn't needed.

Plain `cargo audit` failed the Linux build on every advisory the day it was published, while the
fixed version was still too young to take, so the build stayed red for about two weeks each
time. The npm audit step in the build job is unchanged: it fails on high and critical advisories
that aren't on its allow list.

## Linux builds

The Linux packages are built on GitHub's `ubuntu-latest` runner (Ubuntu 26.04 at the time of
writing) and its `ubuntu-24.04-arm` runner. They need a C library at least as new as the one
they were built with. Measured on 2026-11-09: the x64 `.deb` binary needs glibc 2.39, the x64
AppImage needs 2.43 for the libraries it bundles, and the ARM64 AppImage needs 2.39. None of
them start on Ubuntu 22.04, which has glibc 2.35, while a build made on 22.04 runs there.

## Frontend build

Since 2.5.0 the frontend is plain Vite with Vue and vue-router (`vite.config.ts`, `app/main.ts`,
`app/router.ts`). It was Nuxt before. Nuxt's server-side tooling, which a Tauri app never runs,
brought in 48 of the 50 open Dependabot alerts (2026-12-03); without it the lockfile went from
748 entries to 179.

- The build finds the icons the app uses by scanning `app/` for `ph:` names and bundles only
  those. A name the Phosphor set doesn't have fails the build. Restart the dev server after
  naming a new icon. The icon picker still loads the whole set, and only when it opens.
- Tailwind stays: it runs only at build time, adds about ten packages per machine, and the
  design is built on it.

## Expected warnings

- `vite build` warns that a chunk is larger than 500 kB. It is the whole Phosphor icon set
  (about 4.5 MB), which the connection icon picker loads only when it opens
  (`AdminIconPicker.vue`). The Nuxt build produced the same chunk, byte for byte, without
  saying so.
- The upgrade job's two switching cases (a 2.4.0 MSI upgraded with setup.exe, and the
  reverse) report warnings when both versions stay installed. Tauri's installers behave that
  way, and the release notes tell users to upgrade with the installer type they used.
- `scripts/dependency-ages.py` warns that `dtolnay/rust-toolchain` has no GitHub release for
  its `stable` pin, and dates it by its commit instead.
- On a Linux VM without hardware OpenGL, Launcher prints
  `libEGL warning: DRI2: failed to authenticate` at start. The app still works.
- The `dependencies` job prints a warning for each reviewed Rust advisory, with the day its fix
  is due, and lists cargo audit's unmaintained, unsound and yanked crates. None of these fail it.

Clippy runs with warnings as errors on every runner, tests included, and `oxlint` fails the
build on any frontend warning, so neither should print warnings. `npm run typecheck` (vue-tsc,
since 2.5.0) fails it on any type error in `app/` or `vite.config.ts`. The address field's
placeholder in `app/pages/connections/[id].vue` is a script constant only because vue-tsc
3.3.14 misread the rest of that template after a `//` in it.

## What the tests don't cover

- There are no frontend unit tests. The real launch in CI (`scripts/e2e/real-launch.py`)
  covers one path through the frontend: a first launch with the certificate prompt.
- The real launch runs on Linux x64 against OIE 4.7.0 only. Windows and macOS launches, and
  other engine versions, are checked by hand. It also checks that the administrator's command
  line holds no password. On all five CI runners, a unit test starts a small Java program
  through the same argument-file code and checks the process list and the arguments received.
- The double-byte fallback on Windows has unit tests with code page 932's tables, and Java's
  side of it was shown on Linux with a Shift-JIS file. No launch has been run on a Japanese or
  Chinese Windows.
- No automated test closes Launcher right after a launch on Windows. The wait at exit has unit
  tests; closing Launcher while the argument file was still waiting was checked by hand on
  Windows 11.
- No automated test drives the certificate-changed, port-mismatch or cache-mismatch prompts.
- No automated test runs the web admin button against a real engine. The check has unit tests
  against a local HTTPS server, and the button was checked by hand against OIE 4.7.0 with and
  without Web Support 1.3.0.
- The Windows installers are installed and started on GitHub's runners only while a release
  is being prepared (`test-windows-installers.yml`). Every build runs the upgrade test from
  the latest published release.
- The Linux packages are not installed on other distributions.
- `scripts/tests/`, run by the `dependencies` job, covers the decisions in
  `scripts/advisories.py` and `scripts/dependency-ages.py` without the network: version
  requirements, what ships, each outcome of the advisory check, the early-versions list, and
  which release a tag build is compared with. The crates.io, npm and GitHub lookups themselves
  have no tests; the job runs them on every push.
