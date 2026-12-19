use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct DesktopConfig {
    pub close_to_tray: bool,
    pub autostart: bool,
    pub native_notifications: bool,
}

impl Default for DesktopConfig {
    fn default() -> Self {
        Self {
            close_to_tray: true,
            autostart: false,
            native_notifications: true,
        }
    }
}

pub fn app_data_root() -> PathBuf {
    if let Ok(local) = std::env::var("LOCALAPPDATA") {
        let trimmed = local.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed).join("BookmarkFlow");
        }
    }
    std::env::temp_dir().join("BookmarkFlow")
}

pub fn config_path() -> PathBuf {
    app_data_root().join("desktop-config.json")
}

pub fn load_config() -> DesktopConfig {
    let path = config_path();
    let Ok(raw) = fs::read_to_string(&path) else {
        return DesktopConfig::default();
    };
    serde_json::from_str::<DesktopConfig>(&raw).unwrap_or_default()
}

pub fn save_config(cfg: &DesktopConfig) -> Result<(), String> {
    let path = config_path();
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("无法创建配置目录: {e}"))?;
    }
    let data = serde_json::to_string_pretty(cfg).map_err(|e| format!("配置序列化失败: {e}"))?;
    write_atomic(&path, data.as_bytes())
}

fn write_atomic(path: &Path, bytes: &[u8]) -> Result<(), String> {
    let tmp = path.with_extension("json.tmp");
    fs::write(&tmp, bytes).map_err(|e| format!("写入临时配置失败: {e}"))?;
    if path.exists() {
        let _ = fs::remove_file(path);
    }
    fs::rename(&tmp, path).map_err(|e| format!("保存配置失败: {e}"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn unique_temp_dir(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let dir = std::env::temp_dir().join(format!(
            "bookmarkflow-config-test-{label}-{}-{nanos}",
            std::process::id()
        ));
        fs::create_dir_all(&dir).expect("create temp test dir");
        dir
    }

    #[test]
    fn default_config_matches_expected_contract() {
        let cfg = DesktopConfig::default();
        assert!(cfg.close_to_tray);
        assert!(!cfg.autostart);
        assert!(cfg.native_notifications);
    }

    #[test]
    fn partial_json_falls_back_to_defaults() {
        let cfg: DesktopConfig =
            serde_json::from_str(r#"{"autostart": true}"#).expect("deserialize partial config");
        assert!(cfg.close_to_tray);
        assert!(cfg.autostart);
        assert!(cfg.native_notifications);
    }

    #[test]
    fn write_atomic_creates_and_overwrites_without_leaving_temp_file() {
        let dir = unique_temp_dir("atomic");
        let path = dir.join("desktop-config.json");
        let tmp = path.with_extension("json.tmp");

        write_atomic(&path, br#"{"autostart":false}"#).expect("first write");
        assert_eq!(
            fs::read_to_string(&path).expect("read first"),
            r#"{"autostart":false}"#
        );
        assert!(!tmp.exists());

        write_atomic(&path, br#"{"autostart":true}"#).expect("overwrite");
        assert_eq!(
            fs::read_to_string(&path).expect("read second"),
            r#"{"autostart":true}"#
        );
        assert!(!tmp.exists());

        let _ = fs::remove_dir_all(&dir);
    }
}
