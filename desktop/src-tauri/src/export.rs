use serde::Serialize;
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, Serialize)]
pub struct SavedExport {
    pub filename: String,
    pub path: String,
}

/// Keep only a safe file name: strip any directory part and Windows-reserved characters.
pub fn sanitize_filename(raw: &str) -> String {
    let base = raw.rsplit(['/', '\\']).next().unwrap_or("");
    let cleaned: String = base
        .chars()
        .map(|c| {
            if c.is_control() || matches!(c, '<' | '>' | ':' | '"' | '|' | '?' | '*') {
                '_'
            } else {
                c
            }
        })
        .collect();
    let trimmed = cleaned.trim().trim_end_matches('.').trim();
    if trimmed.is_empty() {
        "bookmarkflow-export.html".to_string()
    } else {
        trimmed.to_string()
    }
}

/// Pick a path that does not overwrite an existing export: `name (1).html`, `name (2).html`, ...
fn unique_path(dir: &Path, filename: &str) -> PathBuf {
    let first = dir.join(filename);
    if !first.exists() {
        return first;
    }
    let path = Path::new(filename);
    let stem = path
        .file_stem()
        .and_then(|s| s.to_str())
        .filter(|s| !s.is_empty())
        .unwrap_or("bookmarkflow-export");
    let extension = path.extension().and_then(|s| s.to_str());
    for index in 1..10_000 {
        let name = match extension {
            Some(ext) => format!("{stem} ({index}).{ext}"),
            None => format!("{stem} ({index})"),
        };
        let candidate = dir.join(name);
        if !candidate.exists() {
            return candidate;
        }
    }
    dir.join(format!("{stem}-{}.html", std::process::id()))
}

pub fn save_file(dir: &Path, filename: &str, bytes: &[u8]) -> Result<SavedExport, String> {
    fs::create_dir_all(dir).map_err(|e| format!("无法创建导出文件夹 {}：{e}", dir.display()))?;
    let safe_name = sanitize_filename(filename);
    let target = unique_path(dir, &safe_name);
    fs::write(&target, bytes).map_err(|e| format!("写入导出文件失败：{e}"))?;
    let saved_name = target
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or(&safe_name)
        .to_string();
    Ok(SavedExport {
        filename: saved_name,
        path: target.to_string_lossy().to_string(),
    })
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
            "bookmarkflow-export-test-{label}-{}-{nanos}",
            std::process::id()
        ));
        fs::create_dir_all(&dir).expect("create temp test dir");
        dir
    }

    #[test]
    fn sanitize_filename_strips_paths_and_reserved_characters() {
        assert_eq!(sanitize_filename("../evil/name.html"), "name.html");
        assert_eq!(sanitize_filename(r"C:\tmp\a:b*c?.html"), "a_b_c_.html");
        assert_eq!(sanitize_filename("   "), "bookmarkflow-export.html");
        assert_eq!(sanitize_filename("dir/"), "bookmarkflow-export.html");
    }

    #[test]
    fn save_file_writes_bytes_and_never_overwrites_existing_export() {
        let dir = unique_temp_dir("save");
        let first = save_file(&dir, "bookmarkflow-workspace.html", b"one").expect("first save");
        assert_eq!(first.filename, "bookmarkflow-workspace.html");
        assert_eq!(fs::read(&first.path).expect("read first"), b"one");

        let second = save_file(&dir, "bookmarkflow-workspace.html", b"two").expect("second save");
        assert_eq!(second.filename, "bookmarkflow-workspace (1).html");
        assert_eq!(fs::read(&second.path).expect("read second"), b"two");
        assert_eq!(fs::read(&first.path).expect("first intact"), b"one");

        let _ = fs::remove_dir_all(&dir);
    }
}
