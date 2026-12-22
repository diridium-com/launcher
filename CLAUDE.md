# Launcher

Tauri v2 desktop app for launching and managing integration engine administrator instances. Rust backend + Vue 3 frontend built with Vite. Originally forked from [kayyagari/ballista](https://github.com/kayyagari/ballista).

## Build

```bash
npm ci --ignore-scripts  # frontend dependencies, as CI installs them; npm install can rewrite the lockfile
npm run typecheck    # vue-tsc over app/ and vite.config.ts (CI runs it next to npm run lint)
npm run tauri build  # full build (frontend + Rust + .app/.dmg bundle)
```

Rust-only check/test (run from `src-tauri/`; there is no root `Cargo.toml`):
```bash
cd src-tauri
cargo check
cargo test
```
`cargo test` needs `JAVA_HOME` set to a JDK 9 or later: one test starts a small Java program through the admin argument-file code.

## Project Structure

- `src-tauri/src/` — Rust backend (Tauri commands, TLS cert pinning, webstart/JNLP handling)
  - `main.rs` — Tauri command handlers and app setup
  - `connection.rs` — ConnectionStore, connection persistence, per-connection cert pin storage
  - `webstart.rs` — JNLP parsing, jar downloading, Java process launching
  - `admin_args.rs` — hands the administrator its arguments (saved password included) in a Java argument file instead of on its command line: stdin on macOS/Linux, a short-lived code-page file in `.launcher` on Windows, the command line for Java 8 or a Java version it can't read, and for a double-byte character ending in a backslash byte (Japanese and Chinese Windows)
  - `tls.rs` — per-connection TLS certificate pinning (trust-on-first-use) and the pinned reqwest client
  - `console.rs` — native console subsystem (streams the admin process stdout/stderr to a Tauri window)
  - `webadmin.rs` — finds the web administrator an engine serves itself, for the server list's web admin button
  - `logging.rs` — Launcher's own log, written to `.launcher/logs/launcher.log` only when started with `--debug`
- `app/` — Vue 3 frontend (pages, components, composables, types; routes in `router.ts`, icons in `icons.ts`, built by `vite.config.ts`)

## Conventions

- Tauri commands use `rename_all = "snake_case"` — JS side must use snake_case parameter names
- Self-signed certs are expected; the trust boundary is **per-connection TLS certificate pinning** (trust-on-first-use). First connect prompts the operator to trust the server's leaf-cert SHA-256; later connects reject a changed cert. There is no JAR signature verification (the old `verify.rs` was removed). `native-tls` is kept only for the http plugin's connectivity probe; the launch path uses a pinned rustls client.
- The admin console is a native Tauri webview window fed by Rust over a Channel (no bundled Java console jar)
- The administrator is a JavaFX app, so the Java used to launch it (the connection's Java Home, or `java` on PATH) must be a JavaFX-enabled JDK. `launch` fails fast with a clear message if Java can't be found; the launcher does not auto-detect a JDK (uses `JAVA_HOME`/PATH only).
- Rust error handling: prefer `?` operator and `ok_or_else` over `.unwrap()` — return errors to frontend, don't panic
- Mutex locks: use `.expect("descriptive message")` since poisoning is unrecoverable
- Frontend uses Tailwind CSS v4 with `@theme` design tokens in `app/assets/css/main.css`
- Icons: Phosphor Icons via `ph:` prefix

## Remotes

- `origin` — `diridium-com/launcher` (this project's own repo; transferred from `pacmano1/launcher` on 2026-08-17; separated from upstream `kayyagari/ballista`)
