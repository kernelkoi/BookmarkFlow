use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct DesktopConfig {
    pub close_to_tray: bool,
    pub autostart: bool,
    pub native_notifications: bool,
    pub fetch_proxy_url: String,
    pub export_dir: String,
}

impl Default for DesktopConfig {
    fn default() -> Self {
        Self {
            close_to_tray: true,
            autostart: false,
            native_notifications: true,
            fetch_proxy_url: String::new(),
            export_dir: String::new(),
        }
    }
}

fn check_export_dir(raw: &str, create: bool) -> Result<String, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Ok(String::new());
    }
    let path = Path::new(trimmed);
    if !path.is_absolute() {
        return Err("导出默认文件夹必须是绝对路径".to_string());
    }
    if create {
        fs::create_dir_all(path).map_err(|e| format!("无法创建导出默认文件夹：{e}"))?;
    }
    let meta = fs::metadata(path).map_err(|e| format!("无法访问导出默认文件夹：{e}"))?;
    if !meta.is_dir() {
        return Err("导出默认路径不是文件夹".to_string());
    }
    Ok(trimmed.to_string())
}

pub fn validate_export_dir(raw: &str) -> Result<String, String> {
    check_export_dir(raw, true)
}

pub fn validate_local_proxy_url(raw: &str) -> Result<String, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Ok(String::new());
    }
    let rest = if trimmed
        .get(..7)
        .is_some_and(|prefix| prefix.eq_ignore_ascii_case("http://"))
    {
        &trimmed[7..]
    } else {
        return Err("抓取代理仅支持本机 HTTP 代理（如 http://127.0.0.1:7897）".to_string());
    };
    if rest.contains('@') || rest.contains('?') || rest.contains('#') {
        return Err("抓取代理不能包含用户名、密码、查询参数或锚点".to_string());
    }
    let authority = rest.strip_suffix('/').unwrap_or(rest);
    if authority.contains('/') {
        return Err("抓取代理地址不能包含路径".to_string());
    }
    let (host, port_str) = if let Some(after_bracket) = authority.strip_prefix('[') {
        let (h, p) = after_bracket
            .split_once("]:")
            .ok_or_else(|| "抓取代理必须指定端口（如 http://[::1]:7897）".to_string())?;
        (h.to_ascii_lowercase(), p)
    } else {
        let (h, p) = authority
            .rsplit_once(':')
            .ok_or_else(|| "抓取代理必须指定端口（如 http://127.0.0.1:7897）".to_string())?;
        if h.contains(':') {
            return Err("IPv6 代理地址必须使用方括号（如 http://[::1]:7897）".to_string());
        }
        (h.to_ascii_lowercase(), p)
    };
    if !matches!(host.as_str(), "127.0.0.1" | "localhost" | "::1") {
        return Err("抓取代理仅允许本机回环地址（127.0.0.1 / localhost / ::1）".to_string());
    }
    if port_str.is_empty() || !port_str.bytes().all(|b| b.is_ascii_digit()) {
        return Err("抓取代理端口必须在 1–65535 之间".to_string());
    }
    let port: u16 = port_str
        .parse()
        .ok()
        .filter(|&p| p >= 1)
        .ok_or_else(|| "抓取代理端口必须在 1–65535 之间".to_string())?;
    if host == "::1" {
        Ok(format!("http://[::1]:{port}"))
    } else {
        Ok(format!("http://{host}:{port}"))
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
    let mut cfg = serde_json::from_str::<DesktopConfig>(&raw).unwrap_or_default();
    cfg.fetch_proxy_url = validate_local_proxy_url(&cfg.fetch_proxy_url).unwrap_or_default();
    // A folder that was deleted or made inaccessible falls back to the system Downloads folder.
    cfg.export_dir = check_export_dir(&cfg.export_dir, false).unwrap_or_default();
    cfg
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
        assert!(cfg.fetch_proxy_url.is_empty());
        assert!(cfg.export_dir.is_empty());
    }

    #[test]
    fn partial_json_falls_back_to_defaults() {
        let cfg: DesktopConfig =
            serde_json::from_str(r#"{"autostart": true}"#).expect("deserialize partial config");
        assert!(cfg.close_to_tray);
        assert!(cfg.autostart);
        assert!(cfg.native_notifications);
        assert!(cfg.fetch_proxy_url.is_empty());
        assert!(cfg.export_dir.is_empty());
    }

    #[test]
    fn export_dir_requires_absolute_existing_directory() {
        assert_eq!(validate_export_dir("").unwrap(), "");
        assert_eq!(validate_export_dir("   ").unwrap(), "");

        let dir = unique_temp_dir("export");
        let expected = dir.to_string_lossy().to_string();
        assert_eq!(validate_export_dir(&expected).unwrap(), expected);
        assert!(validate_export_dir("relative/folder").is_err());

        let file = dir.join("not-a-dir.txt");
        fs::write(&file, b"x").expect("write sentinel");
        assert!(validate_export_dir(&file.to_string_lossy()).is_err());
        assert!(check_export_dir(&dir.join("missing").to_string_lossy(), false).is_err());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn validate_local_proxy_url_accepts_only_loopback_http() {
        assert_eq!(validate_local_proxy_url("").unwrap(), "");
        assert_eq!(validate_local_proxy_url("  ").unwrap(), "");
        assert_eq!(
            validate_local_proxy_url("http://127.0.0.1:7897").unwrap(),
            "http://127.0.0.1:7897"
        );
        assert_eq!(
            validate_local_proxy_url("HTTP://localhost:7897/").unwrap(),
            "http://localhost:7897"
        );
        assert_eq!(
            validate_local_proxy_url("http://[::1]:7897").unwrap(),
            "http://[::1]:7897"
        );

        for bad in [
            "https://127.0.0.1:7897",
            "socks5://127.0.0.1:7897",
            "http://192.168.1.1:7897",
            "http://proxy.example.com:7897",
            "http://user:pass@127.0.0.1:7897",
            "http://127.0.0.1",
            "http://127.0.0.1:0",
            "http://127.0.0.1:7897/path",
            "http://127.0.0.1:7897?a=1",
        ] {
            assert!(
                validate_local_proxy_url(bad).is_err(),
                "expected proxy URL to be rejected: {bad}"
            );
        }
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
