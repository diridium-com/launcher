//! Hands the administrator its arguments without putting them on its command line.
//!
//! The administrator takes a saved username and password only as positional
//! arguments (the engine's `CommandLineOptions`), and other local users can read a
//! process's command line: `/proc/<pid>/cmdline` is world-readable on Linux, and
//! Windows shows it through WMI. Java 9 and later read arguments from an argument
//! file named as `@<file>`, so the launcher passes everything after the java binary
//! that way:
//!
//! - macOS and Linux: `java @/dev/stdin`, with the argument text written to a pipe
//!   on the child's standard input. Nothing is written to disk, and the
//!   administrator never reads its standard input.
//! - Windows has no `/dev/stdin`, so the text goes into
//!   `<launcher folder>/admin-args-<uuid>.args`, the folder whose launcher-data.json
//!   already holds the saved password. java.exe reads that file in the Windows ANSI
//!   code page, as it reads its command line, so the text is written in that code
//!   page: written as UTF-8, "é" arrived as "Ã©" on code page 1252. A character
//!   outside the code page reaches Java as "?", which is also what the command line
//!   gave it. The file is deleted when the administrator exits or
//!   [`FILE_LIFETIME`] after the launch, whichever comes first; Java reads it within
//!   milliseconds of starting. A file left behind by a launcher that was killed in
//!   those seconds is removed at the next start ([`remove_leftovers`]).
//! - Java 8 has no argument files: `java @file` fails with "Could not find or load
//!   main class @file". When `java -version` prints no version, the launcher can't
//!   tell, so in both cases the arguments stay on the command line.
//! - Java expands an `@file` only from its command line, not from inside another
//!   argument file. A user's own `@file` in the connection's JVM Arguments therefore
//!   stays on the command line, with every JVM option before it so the order is
//!   unchanged ([`command_line_prefix_len`]). Those are the heap size and the user's
//!   own JVM arguments, never the username or password.

use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Child, Command};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::time::{Duration, Instant};

use anyhow::Error;
use log::{info, warn};

/// Name prefix and suffix of the Windows argument file. The prefix is distinct
/// from every other file in the launcher folder (launcher-data.json starts with
/// "launch"), so [`remove_leftovers`] can't match one of them.
const FILE_PREFIX: &str = "admin-args-";
const FILE_SUFFIX: &str = ".args";

/// How long the Windows argument file may live when the administrator keeps
/// running. Java opened and closed it 50 ms after spawn on Linux; the margin is for
/// a slow machine or an antivirus scan of java.exe before it starts.
const FILE_LIFETIME: Duration = Duration::from_secs(30);

/// A leftover argument file is removed at startup only when it is at least this
/// old, so a second launcher starting just as the first one launches can't delete a
/// file Java is about to read.
const LEFTOVER_AGE: Duration = Duration::from_secs(120);

/// The major version in `java -version` output: 8 for `"1.8.0_502"`, 17 for
/// `"17.0.17"`, 25 for `"25-ea"`. None when the output has no `version "..."`.
pub fn java_major_version(output: &str) -> Option<u32> {
    let start = output.find("version \"")? + "version \"".len();
    let rest = &output[start..];
    let version = &rest[..rest.find('"')?];
    let mut parts = version.split(|c: char| !c.is_ascii_digit());
    let first: u32 = parts.next()?.parse().ok()?;
    if first == 1 {
        parts.next()?.parse().ok()
    } else {
        Some(first)
    }
}

/// Whether a Java of this major version reads argument files (Java 9 and later).
fn supports_argument_files(java_major: Option<u32>) -> bool {
    matches!(java_major, Some(v) if v >= 9)
}

/// How many of the leading JVM options must stay on the command line: all of them
/// up to and including the last one that names an `@file`, because Java does not
/// expand an `@file` found inside another argument file ("Could not find or load
/// main class @opts.txt", measured on Java 17). Zero when there is none.
pub fn command_line_prefix_len(jvm_options: &[String]) -> usize {
    jvm_options.iter().rposition(|o| o.starts_with('@')).map_or(0, |i| i + 1)
}

/// One argument in Java's argument-file syntax: in double quotes, with backslash,
/// double quote and the control characters Java knows escaped. Inside the quotes,
/// spaces, single quotes and `#` are ordinary characters.
fn quote(arg: &str) -> String {
    let mut out = String::with_capacity(arg.len() + 2);
    out.push('"');
    for c in arg.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '"' => out.push_str("\\\""),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{000C}' => out.push_str("\\f"),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

/// The argument file's text: one quoted argument per line, in order.
fn argument_file_text(args: &[String]) -> String {
    let mut text = String::new();
    for arg in args {
        text.push_str(&quote(arg));
        text.push('\n');
    }
    text
}

/// How the arguments reach the administrator. Returned by [`prepare`] and handed
/// to [`after_spawn`] once the process is running.
pub enum Delivery {
    /// On the command line, as before (Java 8, or a version that couldn't be read).
    CommandLine,
    /// Through the child's standard input (`java @/dev/stdin`).
    #[cfg_attr(windows, allow(dead_code))]
    Stdin(String),
    /// Through a file in the launcher folder (Windows).
    #[cfg_attr(not(windows), allow(dead_code))]
    File(PathBuf),
}

/// Add `args` to `cmd` the way this platform and Java version allow. `args` is
/// everything after the java binary except the leading JVM options
/// [`command_line_prefix_len`] says stay on the command line; the caller adds those
/// to `cmd` first. `file_dir` is the launcher folder, used on Windows only.
pub fn prepare(
    cmd: &mut Command,
    args: Vec<String>,
    java_major: Option<u32>,
    file_dir: &Path,
) -> Result<Delivery, Error> {
    if !supports_argument_files(java_major) {
        match java_major {
            Some(v) => info!("Java {} has no argument files; the administrator's arguments go on its command line", v),
            None => warn!("could not read the Java version; the administrator's arguments go on its command line"),
        }
        cmd.args(args);
        return Ok(Delivery::CommandLine);
    }
    let text = argument_file_text(&args);

    #[cfg(not(windows))]
    {
        let _ = file_dir;
        cmd.arg("@/dev/stdin");
        cmd.stdin(std::process::Stdio::piped());
        Ok(Delivery::Stdin(text))
    }

    #[cfg(windows)]
    {
        let (bytes, replaced) = to_ansi_code_page(&text)?;
        if replaced {
            warn!("an administrator argument has characters outside this computer's code page; Java receives '?' for them, as it did on the command line");
        }
        let path = file_dir.join(format!("{}{}{}", FILE_PREFIX, uuid::Uuid::new_v4(), FILE_SUFFIX));
        let mut file = std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&path)
            .map_err(|e| Error::msg(format!("could not create {}: {}", path.display(), e)))?;
        if let Err(e) = file.write_all(&bytes) {
            drop(file);
            let _ = std::fs::remove_file(&path);
            return Err(Error::msg(format!("could not write {}: {}", path.display(), e)));
        }
        drop(file);
        let mut at_file = std::ffi::OsString::from("@");
        at_file.push(&path);
        cmd.arg(at_file);
        Ok(Delivery::File(path))
    }
}

/// Undo [`prepare`] when the process could not be started.
pub fn discard(delivery: &Delivery) {
    if let Delivery::File(path) = delivery {
        let _ = std::fs::remove_file(path);
    }
}

/// Tells the Windows file cleanup that the administrator has exited.
pub struct ExitNotice(mpsc::Sender<()>);

impl ExitNotice {
    pub fn exited(self) {
        let _ = self.0.send(());
    }
}

/// Finish the delivery once the process runs: write the arguments to its standard
/// input, or schedule the argument file's deletion. When this returns an
/// [`ExitNotice`], call [`ExitNotice::exited`] after the process exits so the file
/// goes at once; without that call it goes after [`FILE_LIFETIME`].
pub fn after_spawn(delivery: Delivery, child: &mut Child) -> Option<ExitNotice> {
    match delivery {
        Delivery::CommandLine => None,
        Delivery::Stdin(text) => {
            if let Some(mut stdin) = child.stdin.take() {
                // A thread, because the text can be larger than the pipe's buffer and
                // the write then waits until Java reads it.
                std::thread::spawn(move || {
                    if let Err(e) = stdin.write_all(text.as_bytes()) {
                        // Java exited before reading its arguments; the launch
                        // reports that through the process's own output.
                        warn!("could not hand the administrator its arguments: {}", e);
                    }
                    // Dropping stdin closes the pipe, which ends the argument file.
                });
            }
            None
        }
        Delivery::File(path) => {
            let (tx, rx) = mpsc::channel();
            std::thread::spawn(move || {
                let started = Instant::now();
                if let Err(RecvTimeoutError::Disconnected) = rx.recv_timeout(FILE_LIFETIME) {
                    // Nobody will report the exit; wait out the full time.
                    if let Some(rest) = FILE_LIFETIME.checked_sub(started.elapsed()) {
                        std::thread::sleep(rest);
                    }
                }
                remove_with_retries(&path);
            });
            Some(ExitNotice(tx))
        }
    }
}

fn remove_with_retries(path: &Path) {
    for attempt in 1..=5 {
        match std::fs::remove_file(path) {
            Ok(()) => return,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return,
            Err(e) if attempt == 5 => {
                warn!("could not delete {} ({}); it is removed at the next start", path.display(), e);
            }
            Err(_) => std::thread::sleep(Duration::from_secs(1)),
        }
    }
}

/// Remove argument files a killed launcher left in `dir`. Only files at least
/// [`LEFTOVER_AGE`] old, see there.
pub fn remove_leftovers(dir: &Path) {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let name = entry.file_name();
        let Some(name) = name.to_str() else { continue };
        if !(name.starts_with(FILE_PREFIX) && name.ends_with(FILE_SUFFIX)) {
            continue;
        }
        let old_enough = entry
            .metadata()
            .and_then(|m| m.modified())
            .ok()
            .and_then(|t| t.elapsed().ok())
            .is_some_and(|age| age >= LEFTOVER_AGE);
        if old_enough {
            match std::fs::remove_file(entry.path()) {
                Ok(()) => info!("removed a leftover administrator argument file: {}", name),
                Err(e) => warn!("could not remove leftover {}: {}", name, e),
            }
        }
    }
}

/// `text` in the Windows ANSI code page, which java.exe uses to read argument
/// files. The flag is true when a character had no equivalent and became the code
/// page's default character ("?"). Best-fit mapping is off, so "Ω" doesn't quietly
/// turn into "O".
#[cfg(windows)]
fn to_ansi_code_page(text: &str) -> Result<(Vec<u8>, bool), Error> {
    use windows_sys::Win32::Globalization::{GetACP, WideCharToMultiByte, CP_UTF8, WC_NO_BEST_FIT_CHARS};

    let wide: Vec<u16> = text.encode_utf16().collect();
    if wide.is_empty() {
        return Ok((Vec::new(), false));
    }
    let wide_len = i32::try_from(wide.len()).map_err(|_| Error::msg("administrator arguments are too long"))?;
    // SAFETY: GetACP takes no arguments and only reads the system setting.
    let acp = unsafe { GetACP() };
    // A UTF-8 code page (the "beta: Use Unicode UTF-8" setting) takes neither the
    // best-fit flag nor the default-character report.
    let utf8 = acp == CP_UTF8;
    let flags = if utf8 { 0 } else { WC_NO_BEST_FIT_CHARS };
    // SAFETY: `wide` holds `wide_len` UTF-16 units; a null output buffer with size
    // 0 asks only for the needed length.
    let needed = unsafe {
        WideCharToMultiByte(acp, flags, wide.as_ptr(), wide_len, std::ptr::null_mut(), 0, std::ptr::null(), std::ptr::null_mut())
    };
    if needed <= 0 {
        return Err(Error::msg(format!(
            "could not convert the administrator's arguments to code page {}: {}",
            acp,
            std::io::Error::last_os_error()
        )));
    }
    let mut out = vec![0u8; needed as usize];
    let mut used_default = 0;
    let used_default_ptr: *mut _ = if utf8 { std::ptr::null_mut() } else { &mut used_default };
    // SAFETY: `out` has room for `needed` bytes, the length the first call reported.
    let written = unsafe {
        WideCharToMultiByte(acp, flags, wide.as_ptr(), wide_len, out.as_mut_ptr(), needed, std::ptr::null(), used_default_ptr)
    };
    if written != needed {
        return Err(Error::msg(format!(
            "could not convert the administrator's arguments to code page {}: {}",
            acp,
            std::io::Error::last_os_error()
        )));
    }
    Ok((out, used_default != 0))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::process::Stdio;

    #[test]
    fn reads_the_major_version_from_java_version_output() {
        let cases = [
            ("openjdk version \"1.8.0_502\"\nOpenJDK Runtime Environment (Zulu 8)", Some(8)),
            ("java version \"1.8.0_202\"", Some(8)),
            ("openjdk version \"17.0.17\" 2025-10-21 LTS", Some(17)),
            ("Picked up JAVA_TOOL_OPTIONS: -Dx=1\nopenjdk version \"21\" 2023-09-19", Some(21)),
            ("openjdk version \"25-ea\" 2025-09-16", Some(25)),
            ("openjdk version \"9-internal\"", Some(9)),
            ("Error: could not find java.dll", None),
            ("openjdk version \"\"", None),
        ];
        for (output, expected) in cases {
            assert_eq!(java_major_version(output), expected, "{output:?}");
        }
    }

    #[test]
    fn only_java_9_and_later_read_argument_files() {
        assert!(!supports_argument_files(None));
        assert!(!supports_argument_files(Some(8)));
        assert!(supports_argument_files(Some(9)));
        assert!(supports_argument_files(Some(17)));
    }

    #[test]
    fn argument_file_text_quotes_each_argument_on_its_own_line() {
        let args = vec![
            "-cp".to_string(),
            r"C:\Users\a b\.launcher\x.jar;C:\y.jar".to_string(),
            "Pw a\"b'c#d\\e\u{e9}\tz".to_string(),
            "".to_string(),
        ];
        assert_eq!(
            argument_file_text(&args),
            "\"-cp\"\n\"C:\\\\Users\\\\a b\\\\.launcher\\\\x.jar;C:\\\\y.jar\"\n\"Pw a\\\"b'c#d\\\\e\u{e9}\\tz\"\n\"\"\n"
        );
    }

    #[test]
    fn leftover_sweep_removes_only_old_argument_files() {
        let dir = std::env::temp_dir().join(format!("launcher-leftover-test-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir(&dir).unwrap();
        let old_args = dir.join(format!("{FILE_PREFIX}old{FILE_SUFFIX}"));
        let new_args = dir.join(format!("{FILE_PREFIX}new{FILE_SUFFIX}"));
        let old_other = dir.join("launcher-data.json");
        for p in [&old_args, &new_args, &old_other] {
            std::fs::write(p, b"x").unwrap();
        }
        let long_ago = std::time::SystemTime::now() - Duration::from_secs(3600);
        for p in [&old_args, &old_other] {
            std::fs::File::options().write(true).open(p).unwrap().set_modified(long_ago).unwrap();
        }
        remove_leftovers(&dir);
        assert!(!old_args.exists(), "an old argument file is removed");
        assert!(new_args.exists(), "a recent argument file is kept");
        assert!(old_other.exists(), "other files are never touched");
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn only_options_up_to_the_last_at_file_stay_on_the_command_line() {
        let opts = |v: &[&str]| v.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        assert_eq!(command_line_prefix_len(&opts(&[])), 0);
        assert_eq!(command_line_prefix_len(&opts(&["-Xmx512m", "-Dx=1"])), 0);
        assert_eq!(command_line_prefix_len(&opts(&["-Xmx512m", "@a.txt", "-Dx=1"])), 2);
        assert_eq!(command_line_prefix_len(&opts(&["@a.txt", "-Dx=1", "@b.txt", "-Dy=2"])), 3);
    }

    /// The conversion java.exe's argument files need. GitHub's Windows runners use
    /// code page 1252; other code pages get only the ASCII check.
    #[cfg(windows)]
    #[test]
    fn writes_the_windows_code_page_and_reports_characters_outside_it() {
        use windows_sys::Win32::Globalization::{GetACP, CP_UTF8};
        let (bytes, replaced) = to_ansi_code_page("\"-cp\" C:\\x.jar\n").unwrap();
        assert_eq!(bytes, b"\"-cp\" C:\\x.jar\n");
        assert!(!replaced);
        // SAFETY: GetACP takes no arguments and only reads the system setting.
        let acp = unsafe { GetACP() };
        if acp == 1252 {
            assert_eq!(to_ansi_code_page("\u{e9}").unwrap(), (vec![0xE9], false));
            assert_eq!(to_ansi_code_page("\u{3a9}").unwrap(), (b"?".to_vec(), true));
        } else if acp == CP_UTF8 {
            assert_eq!(to_ansi_code_page("\u{e9}\u{3a9}").unwrap(), ("\u{e9}\u{3a9}".as_bytes().to_vec(), false));
        } else {
            println!("code page {acp}: only the ASCII conversion is checked");
        }
    }

    /// Starts a small Java program through [`prepare`] and [`after_spawn`], exactly
    /// as the launcher starts the administrator, and checks that it receives every
    /// argument intact while the process list shows none of them. Each case first
    /// runs as a command-line control, which must show the password, to prove the
    /// process-list check can see one. One case also passes a user `@file` among the
    /// JVM options, which must still take effect. Needs JAVA_HOME pointing at a JDK 9
    /// or later (CI installs one on every runner).
    #[test]
    fn hands_java_its_arguments_without_showing_them_in_the_process_list() {
        let java_home = std::env::var("JAVA_HOME")
            .expect("set JAVA_HOME to a JDK 9 or later: this test starts Java");
        let bin = Path::new(&java_home).join("bin");
        let java = bin.join(if cfg!(windows) { "java.exe" } else { "java" });
        let javac = bin.join(if cfg!(windows) { "javac.exe" } else { "javac" });

        let dir = std::env::temp_dir().join(format!("launcher-admin-args-test-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir(&dir).unwrap();
        // Writes the property "foo" and its arguments (control characters made
        // visible) to the file "out", then stays alive until the file "release"
        // exists, so the process list can be read while it runs.
        std::fs::write(
            dir.join("PrintArgs.java"),
            "import java.nio.file.*;\n\
             public class PrintArgs {\n\
                 public static void main(String[] a) throws Exception {\n\
                     StringBuilder sb = new StringBuilder(\"foo=\" + System.getProperty(\"foo\") + \"\\n\");\n\
                     for (String s : a) sb.append(s.replace(\"\\t\", \"<TAB>\").replace(\"\\n\", \"<LF>\")\n\
                         .replace(\"\\r\", \"<CR>\").replace(\"\\f\", \"<FF>\")).append('\\n');\n\
                     Path out = Paths.get(System.getProperty(\"out\"));\n\
                     Path tmp = Paths.get(System.getProperty(\"out\") + \".tmp\");\n\
                     Files.write(tmp, sb.toString().getBytes(\"UTF-8\"));\n\
                     Files.move(tmp, out, StandardCopyOption.ATOMIC_MOVE);\n\
                     Path release = Paths.get(System.getProperty(\"release\"));\n\
                     long end = System.currentTimeMillis() + 120000;\n\
                     while (!Files.exists(release) && System.currentTimeMillis() < end) Thread.sleep(50);\n\
                 }\n\
             }\n",
        )
        .unwrap();
        let status = Command::new(&javac).arg("-d").arg(&dir).arg(dir.join("PrintArgs.java")).status().unwrap();
        assert!(status.success(), "javac failed");
        let user_file = dir.join("user-opts.txt");
        std::fs::write(&user_file, "-Dfoo=from-user-file\n").unwrap();

        let version = Command::new(&java).arg("-version").output().unwrap();
        let major = java_major_version(&String::from_utf8_lossy(&version.stderr));
        assert!(supports_argument_files(major), "JAVA_HOME is Java {major:?}; this test needs 9 or later");

        // Every password carries "7f3c9", which the process-list check looks for:
        // Windows shows a quote inside an argument escaped, so the raw password
        // isn't a substring of its command line.
        let cases = [
            ("Pw-7f3c9 a\"b'c#d\\e\u{e9}\tz\n\r\u{c}!".to_string(), true),
            ("@Pw-7f3c9-starts-with-at".to_string(), false),
        ];
        for (i, (password, with_user_file)) in cases.iter().enumerate() {
            for control in [true, false] {
                let out = dir.join(format!("received-{i}-{control}.txt"));
                let release = dir.join(format!("release-{i}-{control}"));
                let app = ["https://127.0.0.1:8443", "4.7.0", "admin", password.as_str()];
                let mut jvm_options = vec![format!("-Dout={}", out.display()), format!("-Drelease={}", release.display())];
                if *with_user_file {
                    jvm_options.push(format!("@{}", user_file.display()));
                }
                let mut rest = jvm_options.split_off(command_line_prefix_len(&jvm_options));
                rest.extend(["-cp".to_string(), dir.display().to_string(), "PrintArgs".to_string()]);
                rest.extend(app.iter().map(|s| s.to_string()));

                let mut cmd = Command::new(&java);
                cmd.args(&jvm_options).stdout(Stdio::null()).stderr(Stdio::piped());
                let java_major = if control { None } else { major };
                let delivery = prepare(&mut cmd, rest, java_major, &dir).unwrap();
                let file = match &delivery {
                    Delivery::CommandLine => {
                        assert!(control);
                        None
                    }
                    Delivery::Stdin(_) => {
                        assert!(!control && !cfg!(windows));
                        None
                    }
                    Delivery::File(p) => {
                        assert!(!control && cfg!(windows));
                        Some(p.clone())
                    }
                };
                let mut child = cmd.spawn().unwrap();
                let notice = after_spawn(delivery, &mut child);
                let deadline = Instant::now() + Duration::from_secs(60);
                while !out.exists() && Instant::now() < deadline && child.try_wait().unwrap().is_none() {
                    std::thread::sleep(Duration::from_millis(50));
                }
                assert!(out.exists(), "password {i}, control {control}: Java never wrote its arguments");
                let shown = process_command_line(child.id());
                std::fs::write(&release, b"").unwrap();
                assert_eq!(
                    shown.contains("7f3c9"),
                    control,
                    "password {i}, control {control}: process list shows {shown:?}"
                );
                let result = child.wait_with_output().unwrap();
                assert!(result.status.success(), "java failed: {}", String::from_utf8_lossy(&result.stderr));
                if let Some(n) = notice {
                    n.exited();
                }
                // The arguments must arrive intact through the argument file. The control
                // only proves the process-list check works; how each system passes control
                // characters on a command line is not under test.
                if !control {
                    let got = std::fs::read_to_string(&out).unwrap();
                    let foo = if *with_user_file { "from-user-file" } else { "null" };
                    let mut expected = format!("foo={foo}\n");
                    for s in app {
                        let visible = s.replace('\t', "<TAB>").replace('\n', "<LF>").replace('\r', "<CR>").replace('\u{c}', "<FF>");
                        expected.push_str(&format!("{visible}\n"));
                    }
                    assert_eq!(got, expected, "password {i}: arguments received through the argument file");
                }
                if let Some(path) = file {
                    let deadline = Instant::now() + Duration::from_secs(10);
                    while path.exists() && Instant::now() < deadline {
                        std::thread::sleep(Duration::from_millis(100));
                    }
                    assert!(!path.exists(), "the argument file is deleted once Java exits");
                }
            }
        }
        std::fs::remove_dir_all(&dir).unwrap();
    }

    /// What other processes see as `pid`'s command line.
    fn process_command_line(pid: u32) -> String {
        #[cfg(target_os = "linux")]
        {
            let raw = std::fs::read(format!("/proc/{pid}/cmdline")).unwrap();
            String::from_utf8_lossy(&raw).replace('\0', " ")
        }
        #[cfg(target_os = "macos")]
        {
            let out = Command::new("ps").args(["-ww", "-o", "args=", "-p", &pid.to_string()]).output().unwrap();
            String::from_utf8_lossy(&out.stdout).into_owned()
        }
        #[cfg(windows)]
        {
            let script = format!("(Get-CimInstance Win32_Process -Filter \"ProcessId={pid}\").CommandLine");
            let out = Command::new("powershell")
                .args(["-NoProfile", "-NonInteractive", "-Command", &script])
                .output()
                .unwrap();
            String::from_utf8_lossy(&out.stdout).into_owned()
        }
    }
}
