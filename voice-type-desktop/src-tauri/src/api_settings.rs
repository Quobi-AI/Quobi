//! Developer API settings: the daemon's [api] section of config.toml, the
//! api-state.json it writes, and its self-signed certificate. Linux only.
use crate::paths;

#[derive(serde::Serialize, Debug, PartialEq)]
pub struct ApiSettings {
    pub supported: bool,
    pub enabled: bool,
    pub tls: bool,
    pub port: u16,
    pub token: String,
    pub custom_cert: bool,
}

const DEFAULT_PORT: u16 = 7393;

fn parse_api_settings(text: &str) -> ApiSettings {
    let t: toml::Value = toml::from_str(text).unwrap_or(toml::Value::Table(Default::default()));
    let api = t.get("api");
    let b = |k: &str, d: bool| api.and_then(|a| a.get(k)).and_then(|v| v.as_bool()).unwrap_or(d);
    let st = |k: &str| {
        api.and_then(|a| a.get(k)).and_then(|v| v.as_str()).unwrap_or("").to_string()
    };
    let port = api
        .and_then(|a| a.get("port"))
        .and_then(|v| v.as_integer())
        .and_then(|p| u16::try_from(p).ok())
        .filter(|p| *p > 0)
        .unwrap_or(DEFAULT_PORT);
    ApiSettings {
        supported: cfg!(target_os = "linux"),
        enabled: b("enabled", false),
        tls: b("tls", true),
        port,
        token: st("token"),
        custom_cert: !st("cert").is_empty() && !st("key").is_empty(),
    }
}

fn edit_api(text: &str, f: impl FnOnce(&mut toml_edit::Item)) -> Result<String, String> {
    let mut doc = text
        .parse::<toml_edit::DocumentMut>()
        .map_err(|e| format!("parse config: {e}"))?;
    if doc.get("api").is_none() {
        doc["api"] = toml_edit::table();
    }
    f(&mut doc["api"]);
    Ok(doc.to_string())
}

fn apply_api_settings(text: &str, enabled: bool, tls: bool, port: u16) -> Result<String, String> {
    edit_api(text, |api| {
        api["enabled"] = toml_edit::value(enabled);
        api["tls"] = toml_edit::value(tls);
        api["port"] = toml_edit::value(i64::from(port));
    })
}

fn clear_token(text: &str) -> Result<String, String> {
    edit_api(text, |api| {
        api["token"] = toml_edit::value("");
    })
}

fn rewrite_config(f: impl FnOnce(&str) -> Result<String, String>) -> Result<(), String> {
    let path = paths::config_toml();
    let text = std::fs::read_to_string(&path).map_err(|e| format!("read config: {e}"))?;
    let out = f(&text)?;
    std::fs::write(&path, out).map_err(|e| format!("write config: {e}"))
}

#[tauri::command]
pub fn get_api_settings() -> ApiSettings {
    parse_api_settings(&std::fs::read_to_string(paths::config_toml()).unwrap_or_default())
}

#[tauri::command]
pub fn save_api_settings(enabled: bool, tls: bool, port: u16) -> Result<(), String> {
    if port < 1024 {
        return Err("Use a port from 1024 to 65535.".into());
    }
    rewrite_config(|t| apply_api_settings(t, enabled, tls, port))
}

/// Clear the token; the daemon mints a new one when it restarts.
#[tauri::command]
pub fn regenerate_api_token() -> Result<(), String> {
    rewrite_config(clear_token)
}

/// Delete Quobi's self-signed certificate; the daemon makes a new one (for the
/// machine's current addresses) when it restarts.
#[tauri::command]
pub fn regenerate_api_cert() -> Result<(), String> {
    let dir = paths::data_dir().join("api");
    for name in ["cert.pem", "key.pem", "hosts.json"] {
        match std::fs::remove_file(dir.join(name)) {
            Ok(()) => {}
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
            Err(e) => return Err(format!("remove {name}: {e}")),
        }
    }
    Ok(())
}

/// The daemon's api-state.json: {state, scheme, port, urls, error}. Never
/// contains the token.
#[tauri::command]
pub fn get_api_state() -> Result<serde_json::Value, String> {
    let data = std::fs::read(paths::state_dir().join("api-state.json")).map_err(|e| e.to_string())?;
    serde_json::from_slice(&data).map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn defaults_when_section_missing() {
        let s = parse_api_settings("[cleanup]\nenabled = true\n");
        assert_eq!(s.enabled, false);
        assert_eq!(s.tls, true);
        assert_eq!(s.port, 7393);
        assert_eq!(s.token, "");
        assert_eq!(s.custom_cert, false);
        assert_eq!(s.supported, cfg!(target_os = "linux"));
    }

    #[test]
    fn reads_values() {
        let s = parse_api_settings(
            "[api]\nenabled = true\ntls = false\nport = 8443\ntoken = \"abcd\"\ncert = \"/c.pem\"\nkey = \"/k.pem\"\n",
        );
        assert_eq!((s.enabled, s.tls, s.port, s.token.as_str(), s.custom_cert),
                   (true, false, 8443, "abcd", true));
    }

    #[test]
    fn custom_cert_needs_both_files() {
        assert!(!parse_api_settings("[api]\ncert = \"/c.pem\"\n").custom_cert);
    }

    #[test]
    fn bad_port_falls_back_to_default() {
        assert_eq!(parse_api_settings("[api]\nport = 99999\n").port, 7393);
    }

    #[test]
    fn apply_creates_section_and_keeps_comments() {
        let out = apply_api_settings("# top\n[cleanup]\nenabled = true\n", true, false, 9000).unwrap();
        assert!(out.contains("# top"));
        let s = parse_api_settings(&out);
        assert_eq!((s.enabled, s.tls, s.port), (true, false, 9000));
    }

    #[test]
    fn apply_keeps_token() {
        let out = apply_api_settings("[api]\ntoken = \"keep\"\n", true, true, 7393).unwrap();
        assert_eq!(parse_api_settings(&out).token, "keep");
    }

    #[test]
    fn clear_token_empties_it() {
        let out = clear_token("[api]\ntoken = \"abcd\"\nenabled = true\n").unwrap();
        let s = parse_api_settings(&out);
        assert_eq!(s.token, "");
        assert!(s.enabled);
    }

    #[test]
    fn rejects_unparseable_config() {
        assert!(apply_api_settings("[api\n", true, true, 7393).is_err());
    }
}
