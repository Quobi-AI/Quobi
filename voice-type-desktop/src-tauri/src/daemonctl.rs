//! Cross-platform daemon process control.
//!
//! Linux/macOS behavior is preserved EXACTLY (`#[cfg(not(windows))]` — pgrep /
//! pkill / ~/.local/bin, unchanged). Windows (`#[cfg(windows)]`) launches the
//! daemon bundled in the Tauri resource dir, seeds an offline config on first
//! launch, and uses tasklist/taskkill.
use std::process::Command;

/// A `Command` that never flashes a console window on Windows
/// (CREATE_NO_WINDOW). No-op on Linux/macOS, so callers stay cross-platform.
/// Use this for EVERY Windows-reachable spawn — a status poll fires every few
/// seconds, so an unsuppressed console program spams a flashing window.
pub(crate) fn hidden_command<S: AsRef<std::ffi::OsStr>>(program: S) -> Command {
    #[allow(unused_mut)]
    let mut c = Command::new(program);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        c.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    c
}

/// Resolve the daemon executable for a one-shot subcommand (e.g. a model
/// download) — a dev install on `~/.local/bin`, else the copy bundled in the
/// Tauri resource dir. NOT for the systemd-managed daemon launch (that's
/// `spawn`). `None` if neither exists.
pub fn daemon_binary(app: &tauri::AppHandle) -> Option<std::path::PathBuf> {
    #[cfg(windows)]
    let name = "voice-type.exe";
    #[cfg(not(windows))]
    let name = "voice-type";

    let local = dirs::home_dir()
        .unwrap_or_default()
        .join(".local")
        .join("bin")
        .join(name);
    if local.exists() {
        return Some(local);
    }
    use tauri::Manager;
    let res = app.path().resource_dir().ok()?;
    let bundled = res.join("daemon").join(name);
    bundled.exists().then_some(bundled)
}

/// Is the dictation daemon currently running?
pub fn is_running() -> bool {
    #[cfg(windows)]
    {
        // hidden_command: this runs on the GUI's ~4s status poll — a bare
        // Command::new would flash a console window every few seconds.
        hidden_command("tasklist")
            .args(["/FI", "IMAGENAME eq voice-type.exe", "/NH"])
            .output()
            .map(|o| String::from_utf8_lossy(&o.stdout).to_lowercase().contains("voice-type.exe"))
            .unwrap_or(false)
    }
    #[cfg(not(windows))]
    {
        Command::new("pgrep")
            .args(["-x", "voice-type"])
            .output()
            .map(|o| o.status.success())
            .unwrap_or(false)
    }
}

/// When the longest-running daemon process started, as a Unix timestamp. `None`
/// if no daemon runs, or on Windows (not needed there: see readiness.rs).
pub fn started_at() -> Option<i64> {
    #[cfg(windows)]
    {
        None
    }
    #[cfg(not(windows))]
    {
        // Same process-name match as is_running (`pgrep -x voice-type`).
        let out = Command::new("ps")
            .args(["-C", "voice-type", "-o", "etimes="])
            .output()
            .ok()?;
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .ok()?
            .as_secs() as i64;
        oldest_start(now, &String::from_utf8_lossy(&out.stdout))
    }
}

/// Start time of the oldest process in `ps -o etimes=` output (elapsed seconds,
/// one process per line), given the current Unix time.
#[cfg_attr(windows, allow(dead_code))]
fn oldest_start(now: i64, etimes: &str) -> Option<i64> {
    etimes
        .lines()
        .filter_map(|l| l.trim().parse::<i64>().ok())
        .max()
        .map(|elapsed| now - elapsed)
}

/// The systemd user unit (generated from the autostart .desktop) — the single
/// source of truth for the daemon under a systemd login session. Derived from
/// the autostart file `quobi-daemon.desktop` (each '-' is systemd-escaped \x2d).
#[cfg(not(windows))]
const DAEMON_UNIT: &str = "app-quobi\\x2ddaemon@autostart.service";

/// Stop the running daemon (best-effort).
pub fn kill() {
    #[cfg(windows)]
    {
        // Kill the daemon AND its cleanup sidecar. On Windows a child is not
        // reaped with its parent, so killing only voice-type.exe orphans
        // llama-server (it keeps holding its port). /T kills the whole tree.
        // (STT/Parakeet runs in-process in the daemon, so there's no STT sidecar.)
        for img in ["voice-type.exe", "llama-server.exe"] {
            let _ = hidden_command("taskkill").args(["/F", "/T", "/IM", img]).status();
        }
    }
    #[cfg(not(windows))]
    {
        // Prefer the systemd service so state stays consistent; fall back to pkill.
        let ok = Command::new("systemctl")
            .args(["--user", "stop", DAEMON_UNIT])
            .status()
            .map(|s| s.success())
            .unwrap_or(false);
        if !ok {
            let _ = Command::new("pkill").args(["-x", "voice-type"]).status();
        }
    }
}

/// Emergency unstick. A stuck key comes from the daemon's evdev GRAB, so just
/// sending key-ups isn't enough — the grab itself has to be released. So we:
///   1. stop the daemon (release the exclusive keyboard grab),
///   2. send key-up for every keycode via ydotool (clear the compositor),
///   3. re-grab by respawning the daemon if it had been running (keys are now
///      released, so the fresh grab is clean).
/// No-op on Windows (no evdev grab there).
#[tauri::command]
pub fn reset_keyboard(app: tauri::AppHandle) -> Result<(), String> {
    #[cfg(windows)]
    {
        let _ = app;
        Ok(())
    }
    #[cfg(not(windows))]
    {
        use std::time::Duration;
        let was_running = is_running();
        kill(); // release the exclusive evdev grab
        std::thread::sleep(Duration::from_millis(400));

        let runtime =
            std::env::var("XDG_RUNTIME_DIR").unwrap_or_else(|_| "/run/user/1000".to_string());
        let sock = format!("{runtime}/.ydotool_socket");
        if !std::path::Path::new(&sock).exists() {
            let _ = Command::new("ydotoold").spawn();
            std::thread::sleep(Duration::from_millis(1500));
        }
        let mut args: Vec<String> = vec!["key".to_string()];
        for code in 1..=127 {
            args.push(format!("{code}:0")); // key-up (releasing an un-pressed key is a no-op)
        }
        let _ = Command::new("ydotool")
            .env("YDOTOOL_SOCKET", &sock)
            .args(&args)
            .status();

        if was_running {
            std::thread::sleep(Duration::from_millis(300));
            let _ = spawn(&app); // re-grab cleanly now that keys are released
        }
        Ok(())
    }
}

// ---- First-run install: stabilize binaries + autostart --------------------

/// Copy `src` to `dst` if dst is missing or different (so a newer app bundle
/// refreshes it). Returns whether dst was replaced. The copy goes to a temp file
/// that is renamed into place: Linux refuses to write into a running program
/// ("Text file busy"), and the daemon usually is running when the app updates.
/// std::fs::copy preserves the source's +x bit on Unix.
fn copy_file_if_changed(src: &std::path::Path, dst: &std::path::Path) -> bool {
    if !src.exists() || same_contents(src, dst) {
        return false;
    }
    if let Some(p) = dst.parent() {
        let _ = std::fs::create_dir_all(p);
    }
    let mut tmp = dst.as_os_str().to_owned();
    tmp.push(".new");
    let tmp = std::path::PathBuf::from(tmp);
    match std::fs::copy(src, &tmp).and_then(|_| std::fs::rename(&tmp, dst)) {
        Ok(()) => true,
        Err(e) => {
            let _ = std::fs::remove_file(&tmp);
            eprintln!("could not update {}: {e}", dst.display());
            false
        }
    }
}

/// Sizes first: they settle almost every case without reading the files.
fn same_contents(a: &std::path::Path, b: &std::path::Path) -> bool {
    match (std::fs::metadata(a), std::fs::metadata(b)) {
        (Ok(x), Ok(y)) if x.len() == y.len() => {
            matches!((std::fs::read(a), std::fs::read(b)), (Ok(x), Ok(y)) if x == y)
        }
        _ => false,
    }
}

/// Copy every file from the bundled llama dir into the stable dir, once (the
/// server binary's presence is the "already done" sentinel).
fn copy_llama_if_missing(src: &std::path::Path, dst: &std::path::Path) {
    #[cfg(windows)]
    let server = "llama-server.exe";
    #[cfg(not(windows))]
    let server = "llama-server";
    if dst.join(server).exists() || !src.exists() {
        return;
    }
    let _ = std::fs::create_dir_all(dst);
    if let Ok(rd) = std::fs::read_dir(src) {
        for e in rd.flatten() {
            let p = e.path();
            if p.is_file() {
                let _ = std::fs::copy(&p, dst.join(e.file_name()));
            }
        }
    }
}

/// Where the "start on login" entry lives: an XDG autostart .desktop on Linux
/// (systemd turns it into `app-quobi\x2ddaemon@autostart.service`), a hidden-
/// launch .vbs in the Startup folder on Windows.
#[cfg(not(windows))]
fn autostart_entry() -> std::path::PathBuf {
    crate::paths::config_dir()
        .parent()
        .map(|p| p.to_path_buf())
        .unwrap_or_default()
        .join("autostart")
        .join("quobi-daemon.desktop")
}
#[cfg(windows)]
fn autostart_entry() -> std::path::PathBuf {
    let appdata = std::env::var("APPDATA").unwrap_or_default();
    std::path::PathBuf::from(appdata)
        .join("Microsoft").join("Windows").join("Start Menu")
        .join("Programs").join("Startup").join("quobi-daemon.vbs")
}

/// Is "start the daemon on login" currently enabled?
pub fn get_autostart() -> bool {
    autostart_entry().exists()
}

/// Enable/disable "start on login" by writing or removing the autostart entry.
/// The entry points at the STABLE daemon copy, so it survives reboots (the
/// AppImage's own mount path does not).
pub fn set_autostart(enabled: bool) -> Result<(), String> {
    let f = autostart_entry();
    if !enabled {
        let _ = std::fs::remove_file(&f);
        #[cfg(not(windows))]
        {
            let _ = Command::new("systemctl").args(["--user", "daemon-reload"]).status();
            let _ = Command::new("systemctl").args(["--user", "stop", DAEMON_UNIT]).status();
        }
        return Ok(());
    }
    if let Some(p) = f.parent() {
        std::fs::create_dir_all(p).map_err(|e| e.to_string())?;
    }
    let exec = crate::paths::daemon_bin();
    #[cfg(not(windows))]
    let content = format!(
        "[Desktop Entry]\nType=Application\nName=Quobi Dictation Service\n\
         Comment=Quobi on-device dictation engine (Parakeet STT + local cleanup)\n\
         Exec={} --daemon\nIcon=quobi\nTerminal=false\n\
         Categories=Utility;Accessibility;\nNoDisplay=true\nStartupNotify=false\n\
         X-GNOME-Autostart-enabled=true\nX-KDE-autostart-after=panel\n",
        exec.display()
    );
    #[cfg(windows)]
    let content = format!(
        "CreateObject(\"WScript.Shell\").Run \"\"\"{}\"\" --daemon\", 0, False\r\n",
        exec.display()
    );
    std::fs::write(&f, content).map_err(|e| e.to_string())?;
    #[cfg(not(windows))]
    {
        // Make the generated unit available this session, not just next login.
        let _ = Command::new("systemctl").args(["--user", "daemon-reload"]).status();
    }
    Ok(())
}

/// Install or update the bundled files when the app opens. If that replaced the
/// daemon while the old one was running, restart it so the update takes effect.
pub fn ensure_install(app: &tauri::AppHandle) {
    if install_files(app) && is_running() {
        kill();
        for _ in 0..50 {
            if !is_running() {
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(100));
        }
        if let Err(e) = spawn(app) {
            eprintln!("could not restart the updated daemon: {e}");
        }
    }
}

/// First-run install. The app bundle is read-only and, for an AppImage, mounted
/// at a per-launch `/tmp/.mount_Quobi-XXXX` path that changes every boot — so we
/// copy the daemon + llama-server out to STABLE user dirs, seed the config to
/// point at those. Autostart is NOT enabled here; it stays off until the user
/// turns on "Start dictation on login" in Settings. Idempotent: the copies are
/// skipped once present. Returns whether the daemon binary was replaced.
fn install_files(app: &tauri::AppHandle) -> bool {
    use tauri::Manager;
    // Serialize: the setup-hook thread and a Start click can both call this on
    // first launch; without the lock their file copies could interleave.
    static INSTALL_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());
    let _guard = INSTALL_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let Ok(res) = app.path().resource_dir() else { return false };
    #[cfg(windows)]
    let (dname, lname) = ("voice-type.exe", "llama-server.exe");
    #[cfg(not(windows))]
    let (dname, lname) = ("voice-type", "llama-server");

    let updated = copy_file_if_changed(&res.join("daemon").join(dname), &crate::paths::daemon_bin());
    copy_llama_if_missing(&res.join("llama"), &crate::paths::bundled_llama_dir());
    seed_offline_config(&crate::paths::bundled_llama_dir().join(lname));
    // The privileged setup helper (Linux only) — copied to a stable path so the
    // readiness panel can pkexec it. std::fs::copy preserves the +x bit.
    #[cfg(not(windows))]
    copy_file_if_changed(&res.join("quobi-setup"), &crate::paths::setup_helper());

    // First run records the marker but does NOT turn on "start on login": installing
    // Quobi must not make it launch itself at every login. The user opts in from
    // Settings (set_autostart), and that choice is what get_autostart() reports.
    let marker = crate::paths::data_dir().join(".autostart-initialized");
    if !marker.exists() {
        if let Some(p) = marker.parent() {
            let _ = std::fs::create_dir_all(p);
        }
        let _ = std::fs::write(&marker, "1");
    }
    updated
}

/// Start the daemon. Ensures the stable install first (copies + seed + first-run
/// autostart), then prefers the systemd user service, falling back to the stable
/// binary, then the in-bundle copy.
#[cfg(not(windows))]
pub fn spawn(app: &tauri::AppHandle) -> Result<(), String> {
    install_files(app);
    // The user manager can retain DISPLAY from an old login or an SSH session.
    // Its service inherits that environment instead of Quobi's, so dictation
    // works but the tray and recording overlay silently fail to open. Import
    // only desktop connection variables from the app's current session.
    let desktop_vars: Vec<&str> = [
        "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_SESSION_TYPE",
        "XDG_CURRENT_DESKTOP", "DBUS_SESSION_BUS_ADDRESS",
    ]
    .into_iter()
    .filter(|key| std::env::var_os(key).is_some())
    .collect();
    if !desktop_vars.is_empty() {
        let _ = Command::new("systemctl")
            .args(["--user", "import-environment"])
            .args(&desktop_vars)
            .status();
    }
    // 1. systemd user service (now present after ensure_install enabled autostart).
    let ok = Command::new("systemctl")
        .args(["--user", "start", DAEMON_UNIT])
        .status()
        .map(|s| s.success())
        .unwrap_or(false);
    if ok {
        return Ok(());
    }
    // 2. The stable daemon copy.
    let local = crate::paths::daemon_bin();
    if local.exists() {
        return Command::new(local)
            .arg("--daemon")
            .spawn()
            .map(|_| ())
            .map_err(|e| format!("could not start daemon: {e}"));
    }
    // 3. Last resort: the daemon bundled in the read-only resource dir.
    use tauri::Manager;
    let res = app.path().resource_dir().map_err(|e| format!("resource dir: {e}"))?;
    let daemon = res.join("daemon").join("voice-type");
    Command::new(&daemon)
        .arg("--daemon")
        .spawn()
        .map(|_| ())
        .map_err(|e| format!("could not start daemon at {}: {e}", daemon.display()))
}

/// Write an OFFLINE config pointing cleanup at the (stable) llama-server and STT
/// at the downloaded Parakeet bundle. The models are NOT bundled — they download
/// to the writable models dir on first run. Never clobbers an existing config.
#[cfg(not(windows))]
fn seed_offline_config(llama_bin: &std::path::Path) {
    let cfg = crate::paths::config_toml();
    if cfg.exists() {
        return;
    }
    if let Some(parent) = cfg.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let bin = llama_bin.to_string_lossy().to_string();
    let model = crate::paths::models_dir()
        .join("quill-2b-Q4_K_M.gguf")
        .to_string_lossy()
        .to_string();
    // STT runs NVIDIA Parakeet in-process via sherpa-onnx on the CPU. Default to
    // the English model (v2); the GUI can switch to multilingual (v3) and repoint
    // parakeet_dir. Models download to the writable models dir on first run.
    let pdir = crate::paths::models_dir()
        .join("parakeet")
        .join("english")
        .to_string_lossy()
        .to_string();
    let content = format!(
        "[transcribe]\nparakeet_dir = \"{pdir}\"\n\n\
         [cleanup]\nenabled = true\n\
         local_bin = \"{bin}\"\nlocal_model = \"{model}\"\nlocal_accel = \"auto\"\n\n\
         [hotkey]\nkey = \"f9\"\nbackend = \"auto\"\nmode = \"hold\"\n\n\
         [output]\nmode = \"paste\"\nbackend = \"auto\"\n"
    );
    let _ = std::fs::write(&cfg, content);
}

#[cfg(windows)]
pub fn spawn(app: &tauri::AppHandle) -> Result<(), String> {
    use std::os::windows::process::CommandExt;
    install_files(app);
    // Don't start a second daemon if one is already up (the Startup-folder entry
    // also launches it on login). A double-start gives two daemons and two
    // llama-servers fighting over the same port.
    if is_running() {
        return Ok(());
    }
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    let daemon = crate::paths::daemon_bin();
    let daemon = if daemon.exists() {
        daemon
    } else {
        use tauri::Manager;
        let res = app.path().resource_dir().map_err(|e| format!("resource dir: {e}"))?;
        res.join("daemon").join("voice-type.exe")
    };
    Command::new(&daemon)
        .arg("--daemon")
        .creation_flags(CREATE_NO_WINDOW)
        .spawn()
        .map(|_| ())
        .map_err(|e| format!("could not start daemon at {}: {e}", daemon.display()))
}

/// Write an OFFLINE config pointing cleanup at the (stable) llama-server and STT
/// at the downloaded Parakeet bundle. Models download on first run. Never
/// clobbers an existing config.
#[cfg(windows)]
fn seed_offline_config(llama_bin: &std::path::Path) {
    let cfg = crate::paths::config_toml();
    if cfg.exists() {
        return;
    }
    if let Some(parent) = cfg.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let bin = llama_bin.to_string_lossy().replace('\\', "/");
    let model = crate::paths::models_dir()
        .join("quill-2b-Q4_K_M.gguf")
        .to_string_lossy()
        .replace('\\', "/");
    let pdir = crate::paths::models_dir()
        .join("parakeet")
        .join("english")
        .to_string_lossy()
        .replace('\\', "/");
    let content = format!(
        "[transcribe]\nparakeet_dir = \"{pdir}\"\n\n\
         [cleanup]\nenabled = true\n\
         local_bin = \"{bin}\"\nlocal_model = \"{model}\"\nlocal_accel = \"auto\"\n\n\
         [hotkey]\nkey = \"f9\"\nbackend = \"auto\"\nmode = \"hold\"\n\n\
         [output]\nmode = \"paste\"\nbackend = \"auto\"\n"
    );
    let _ = std::fs::write(&cfg, content);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(unix)]
    #[test]
    fn update_replaces_a_running_program() {
        let dir = std::env::temp_dir().join(format!("quobi-update-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let (src, dst) = (dir.join("new"), dir.join("installed"));
        std::fs::copy("/bin/sleep", &dst).unwrap();
        std::fs::write(&src, "new version").unwrap();
        let mut old = Command::new(&dst).arg("30").spawn().unwrap();

        let replaced = copy_file_if_changed(&src, &dst);
        let again = copy_file_if_changed(&src, &dst);
        let _ = old.kill();
        let _ = old.wait();
        let now = std::fs::read(&dst).unwrap();
        // Same size, different contents: still an update.
        std::fs::write(&src, "NEW VERSION").unwrap();
        let same_size = copy_file_if_changed(&src, &dst);
        let _ = std::fs::remove_dir_all(&dir);

        assert!(replaced);
        assert_eq!(now, b"new version");
        assert!(!again, "unchanged files are left alone");
        assert!(same_size);
    }

    #[test]
    fn oldest_start_picks_the_longest_running_process() {
        // `ps -o etimes=` output: elapsed seconds, right-aligned, one per line.
        let out = "  86400\n  86399\n";
        assert_eq!(oldest_start(100_000, out), Some(100_000 - 86_400));
    }

    #[test]
    fn oldest_start_is_none_without_processes() {
        assert_eq!(oldest_start(100_000, ""), None);
    }

    #[test]
    fn oldest_start_skips_unparseable_lines() {
        assert_eq!(oldest_start(1_000, "garbage\n  40\n"), Some(960));
    }
}
