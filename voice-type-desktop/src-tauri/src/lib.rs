//! voice-type desktop GUI — Tauri core.
//!
//! All privileged work (file access, config, daemon control) lives here in
//! Rust. The React/TS frontend can only call the commands registered below — it
//! never touches the filesystem. Everything runs on-device; there is no API key
//! and no network in the dictation path.
mod paths;
mod status;
mod history;
mod api_settings;
mod settings;
mod daemonctl;
mod readiness;

/// Headless readiness report as JSON, for `quobi --readiness` (support/debug).
pub fn readiness_report() -> String {
    readiness::readiness_report_json()
}

/// Headless "start ydotoold now", for `quobi --start-ydotoold` (support/debug).
/// Mirrors the readiness panel's one-click fix.
pub fn start_ydotoold_cli() -> Result<(), String> {
    readiness::start_ydotoold()
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_clipboard_manager::init())
        .invoke_handler(tauri::generate_handler![
            status::get_status,
            status::start_daemon,
            history::get_history,
            settings::save_hotkey,
            settings::get_personalize,
            settings::save_personalize,
            settings::download_progress,
            settings::is_cleanup_downloaded,
            settings::start_cleanup_download,
            settings::is_parakeet_downloaded,
            settings::start_parakeet_download,
            settings::get_parakeet_variant,
            settings::set_parakeet_variant,
            settings::get_cleanup_settings,
            settings::get_cleanup_state,
            settings::set_cleanup_enabled,
            settings::save_cleanup_settings,
            settings::discover_local_models,
            settings::restart_daemon,
            api_settings::get_api_settings,
            api_settings::save_api_settings,
            api_settings::regenerate_api_token,
            api_settings::regenerate_api_cert,
            api_settings::get_api_state,
            settings::get_autostart,
            settings::set_autostart,
            daemonctl::reset_keyboard,
            readiness::get_readiness,
            readiness::fix_input_group,
            readiness::start_ydotoold,
            readiness::install_packages,
        ])
        .setup(|app| {
            // First-run install (copy daemon + llama to stable paths, seed config,
            // enable autostart) runs off-thread so it never blocks window paint.
            let handle = app.handle().clone();
            std::thread::spawn(move || daemonctl::ensure_install(&handle));
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
