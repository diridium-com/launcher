//! Launcher's own log, written only when Launcher is started with `--debug`.
//!
//! The `log` macros elsewhere in Launcher go nowhere unless a logger is installed.
//! Without `--debug` none is, as before, and no file is created. With it, Launcher's
//! own messages at every level from debug up, and other crates' warnings and errors,
//! go to `logs/launcher.log` in the launcher folder, beside the administrator's
//! per-connection logs. A log over 1 MB at startup becomes `launcher.log.1`,
//! replacing the one before.

use std::ffi::OsString;
use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

use log::{Level, LevelFilter, Log, Metadata, Record};

/// The command-line switch that turns the log on.
pub const SWITCH: &str = "--debug";

/// A log over this size at startup is set aside as `launcher.log.1`.
const ROLL_OVER_BYTES: u64 = 1_000_000;

struct FileLogger {
    file: Mutex<File>,
}

impl Log for FileLogger {
    fn enabled(&self, metadata: &Metadata) -> bool {
        let limit = if is_launchers(metadata.target()) { Level::Debug } else { Level::Warn };
        metadata.level() <= limit
    }

    fn log(&self, record: &Record) {
        if !self.enabled(record.metadata()) {
            return;
        }
        let line = format!(
            "{} {:<5} {}: {}\n",
            utc_timestamp(SystemTime::now()),
            record.level(),
            record.target(),
            record.args()
        );
        let mut file = self.file.lock().expect("log file lock poisoned");
        let _ = file.write_all(line.as_bytes());
    }

    fn flush(&self) {
        let _ = self.file.lock().expect("log file lock poisoned").flush();
    }
}

/// Whether a log target is Launcher's own code: the crate is `launcher`, so its
/// targets are `launcher` and `launcher::<module>`.
fn is_launchers(target: &str) -> bool {
    target == "launcher" || target.starts_with("launcher::")
}

/// Install the file logger when `args` include [`SWITCH`], and return the log's
/// path. Without the switch nothing is installed and no file is made. The arguments
/// are OS strings (`std::env::args_os`): `std::env::args` panics on one that isn't
/// valid Unicode, which crashed Launcher at startup in a test build.
pub fn init(args: impl IntoIterator<Item = OsString>, launcher_dir: &Path) -> Option<PathBuf> {
    if !args.into_iter().any(|a| a == SWITCH) {
        return None;
    }
    let dir = launcher_dir.join("logs");
    let path = dir.join("launcher.log");
    let opened = fs::create_dir_all(&dir)
        .and_then(|_| roll_over(&path))
        .and_then(|_| OpenOptions::new().create(true).append(true).open(&path));
    match opened {
        Ok(file) => {
            // Leaked on purpose: the logger lives as long as the process.
            log::set_logger(Box::leak(Box::new(FileLogger { file: Mutex::new(file) }))).ok()?;
            log::set_max_level(LevelFilter::Debug);
            Some(path)
        }
        Err(e) => {
            eprintln!("could not open {}: {}", path.display(), e);
            None
        }
    }
}

/// Set a log over [`ROLL_OVER_BYTES`] aside as `<name>.1`, replacing the one before.
fn roll_over(path: &Path) -> std::io::Result<()> {
    match fs::metadata(path) {
        Ok(m) if m.len() > ROLL_OVER_BYTES => {
            let mut old = path.as_os_str().to_owned();
            old.push(".1");
            // Windows won't rename onto an existing file.
            match fs::remove_file(&old) {
                Err(e) if e.kind() != std::io::ErrorKind::NotFound => return Err(e),
                _ => {}
            }
            fs::rename(path, old)
        }
        _ => Ok(()),
    }
}

/// `t` in UTC, as `2026-12-14T19:01:02Z`.
fn utc_timestamp(t: SystemTime) -> String {
    let secs = t.duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    let (y, m, d) = civil_from_days((secs / 86_400) as i64);
    let s = secs % 86_400;
    format!("{:04}-{:02}-{:02}T{:02}:{:02}:{:02}Z", y, m, d, s / 3_600, s % 3_600 / 60, s % 60)
}

/// The date `days` after 1970-01-01, by Howard Hinnant's `civil_from_days`.
fn civil_from_days(days: i64) -> (i64, u32, u32) {
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let month = (if mp < 10 { mp + 3 } else { mp - 9 }) as u32;
    let year = yoe + era * 400 + i64::from(month <= 2);
    (year, month, day)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    #[test]
    fn formats_utc_timestamps() {
        // Expected values from Python's datetime.fromtimestamp(s, timezone.utc).
        let cases = [
            (0, "1970-01-01T00:00:00Z"),
            (68_169_600, "1972-02-29T00:00:00Z"),
            (951_782_400, "2000-02-29T00:00:00Z"),
            (1_797_300_000, "2026-12-15T02:00:00Z"),
            (4_102_444_799, "2099-12-31T23:59:59Z"),
        ];
        for (secs, expected) in cases {
            assert_eq!(utc_timestamp(UNIX_EPOCH + Duration::from_secs(secs)), expected, "{secs}");
        }
    }

    #[test]
    fn keeps_launchers_debug_messages_and_only_warnings_from_others() {
        let dir = std::env::temp_dir().join(format!("launcher-log-test-{}", uuid::Uuid::new_v4()));
        fs::create_dir(&dir).unwrap();
        let path = dir.join("launcher.log");
        let logger = FileLogger { file: Mutex::new(File::create(&path).unwrap()) };
        let entry = |level, target: &str, text: &str| {
            logger.log(&Record::builder().level(level).target(target).args(format_args!("{text}")).build());
        };
        entry(Level::Debug, "launcher::webstart", "ours at debug");
        entry(Level::Trace, "launcher::webstart", "ours at trace");
        entry(Level::Info, "launcher", "main at info");
        entry(Level::Warn, "reqwest::connect", "theirs at warn");
        entry(Level::Info, "reqwest::connect", "theirs at info");
        entry(Level::Info, "launcherish", "a look-alike crate at info");
        let text = fs::read_to_string(&path).unwrap();
        for kept in ["ours at debug", "main at info", "theirs at warn"] {
            assert!(text.contains(kept), "{kept:?} missing from:\n{text}");
        }
        for dropped in ["ours at trace", "theirs at info", "a look-alike crate at info"] {
            assert!(!text.contains(dropped), "{dropped:?} logged:\n{text}");
        }
        let line = text.lines().find(|l| l.contains("theirs at warn")).unwrap();
        assert!(line.ends_with(" WARN  reqwest::connect: theirs at warn"), "{line:?}");
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn sets_a_large_log_aside_and_keeps_a_small_one() {
        let dir = std::env::temp_dir().join(format!("launcher-log-test-{}", uuid::Uuid::new_v4()));
        fs::create_dir(&dir).unwrap();
        let path = dir.join("launcher.log");
        let old = dir.join("launcher.log.1");
        fs::write(&path, b"small").unwrap();
        roll_over(&path).unwrap();
        assert!(path.exists() && !old.exists(), "a small log stays");
        fs::write(&old, b"older").unwrap();
        fs::write(&path, vec![b'x'; ROLL_OVER_BYTES as usize + 1]).unwrap();
        roll_over(&path).unwrap();
        assert!(!path.exists(), "a large log is set aside");
        assert_eq!(fs::metadata(&old).unwrap().len(), ROLL_OVER_BYTES + 1, "and replaces the older one");
        fs::remove_dir_all(&dir).unwrap();
    }

    /// The only test that installs the logger: the log crate allows one per process.
    #[test]
    fn writes_nothing_without_the_switch_and_a_warning_with_it() {
        let dir = std::env::temp_dir().join(format!("launcher-log-test-{}", uuid::Uuid::new_v4()));
        fs::create_dir(&dir).unwrap();
        assert_eq!(init([OsString::from("launcher")], &dir), None);
        assert!(!dir.join("logs").exists(), "no switch, no folder and no file");
        let path = init([OsString::from("launcher"), OsString::from(SWITCH)], &dir).expect("the logger is installed");
        assert_eq!(path, dir.join("logs").join("launcher.log"));
        log::warn!("a warning from the test {}", 7);
        log::logger().flush();
        let text = fs::read_to_string(&path).unwrap();
        assert!(text.contains("WARN  launcher::logging::tests: a warning from the test 7"), "{text}");
        fs::remove_dir_all(&dir).unwrap();
    }
}
