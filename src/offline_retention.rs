//! 离线包导入文件只短期保留。
//! 算法点位记录、站点信息更新、上周站点信息留下；
//! 其余文件若 15 分钟内没有被下载，就移动到 /tmp/algorithmweb-offline。

use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};

pub const DOWNLOAD_WAIT: Duration = Duration::from_secs(15 * 60);
pub const TMP_ROOT: &str = "/tmp/algorithmweb-offline";

static LEDGER_LOCK: Mutex<()> = Mutex::new(());

#[derive(Default, Serialize, Deserialize)]
struct Ledger {
    #[serde(default)]
    downloaded: HashMap<String, u64>,
}

pub fn kept_import_file_name(name: &str) -> bool {
    let file_name = Path::new(name)
        .file_name()
        .and_then(|value| value.to_str())
        .unwrap_or(name);
    let lower = file_name.to_lowercase();
    if lower == "result-2.xlsx" || lower == "old.xlsx" {
        return true;
    }
    file_name.contains("算法点位")
        || file_name.contains("站点信息更新")
        || file_name.contains("上周站点信息")
}

pub fn sweep_once(
    project_root: &Path,
    import_root_rel: &str,
    active_users: &HashSet<i64>,
) -> Vec<PathBuf> {
    let offline_root = import_root(project_root, import_root_rel).join("offline");
    if !offline_root.is_dir() {
        return Vec::new();
    }
    let _guard = LEDGER_LOCK.lock().unwrap_or_else(|error| error.into_inner());
    let ledger_path = ledger_path(&offline_root);
    let ledger = load_ledger(&ledger_path);
    let downloaded: HashSet<String> = ledger.downloaded.keys().cloned().collect();
    let moved = sweep_tree(
        &offline_root,
        Path::new(TMP_ROOT),
        SystemTime::now(),
        DOWNLOAD_WAIT,
        &downloaded,
        active_users,
    );
    if !moved.is_empty() {
        eprintln!(
            "离线包导入文件超过 15 分钟未下载，已移动 {} 个到 {}",
            moved.len(),
            TMP_ROOT
        );
    }
    moved
}

pub fn note_offline_import_download(project_root: &Path, import_root_rel: &str, path: &Path) {
    let offline_root = import_root(project_root, import_root_rel).join("offline");
    let Ok(relative) = path.strip_prefix(&offline_root) else {
        return;
    };
    let Some(name) = path.file_name().and_then(|value| value.to_str()) else {
        return;
    };
    if kept_import_file_name(name) || relative.as_os_str().is_empty() {
        return;
    }
    let key = relative.to_string_lossy().replace('\\', "/");
    let _guard = LEDGER_LOCK.lock().unwrap_or_else(|error| error.into_inner());
    let ledger_path = ledger_path(&offline_root);
    let mut ledger = load_ledger(&ledger_path);
    ledger.downloaded.insert(key, unix_now());
    let _ = save_ledger(&ledger_path, &ledger);
}

pub fn active_offline_users(
    jobs: &std::collections::HashMap<String, crate::models::JobInfo>,
) -> HashSet<i64> {
    jobs.values()
        .filter(|job| {
            job.model == "offline"
                && matches!(job.status.as_str(), "queued" | "running" | "cancelling")
        })
        .map(|job| job.owner_id)
        .collect()
}

fn import_root(project_root: &Path, import_root_rel: &str) -> PathBuf {
    let value = import_root_rel.trim().replace('\\', "/");
    let path = PathBuf::from(if value.is_empty() {
        "sources/leaded".to_owned()
    } else {
        value
    });
    if path.is_absolute() {
        path
    } else {
        project_root.join(path)
    }
}

fn ledger_path(offline_root: &Path) -> PathBuf {
    offline_root.join(".download_ledger.json")
}

fn load_ledger(path: &Path) -> Ledger {
    let Ok(text) = fs::read_to_string(path) else {
        return Ledger::default();
    };
    serde_json::from_str(&text).unwrap_or_default()
}

fn save_ledger(path: &Path, ledger: &Ledger) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let mut file = fs::File::create(path)?;
    let body = serde_json::to_vec_pretty(ledger).unwrap_or_else(|_| b"{}".to_vec());
    file.write_all(&body)?;
    file.write_all(b"\n")?;
    Ok(())
}

pub fn sweep_tree(
    offline_root: &Path,
    tmp_root: &Path,
    now: SystemTime,
    max_age: Duration,
    downloaded: &HashSet<String>,
    active_users: &HashSet<i64>,
) -> Vec<PathBuf> {
    let mut files = Vec::new();
    collect_files(offline_root, &mut files);
    let mut moved = Vec::new();
    for path in files {
        let Some(name) = path.file_name().and_then(|value| value.to_str()) else {
            continue;
        };
        if name == ".download_ledger.json" || kept_import_file_name(name) {
            continue;
        }
        let Ok(relative) = path.strip_prefix(offline_root) else {
            continue;
        };
        let key = relative.to_string_lossy().replace('\\', "/");
        if downloaded.contains(&key) {
            continue;
        }
        if user_is_active(relative, active_users) {
            continue;
        }
        let Ok(metadata) = fs::metadata(&path) else {
            continue;
        };
        if !metadata.is_file() {
            continue;
        }
        let Ok(modified) = metadata.modified() else {
            continue;
        };
        if now.duration_since(modified).unwrap_or_default() < max_age {
            continue;
        }
        match move_file(&path, offline_root, tmp_root, relative) {
            Ok(target) => moved.push(target),
            Err(error) => eprintln!("移动导入文件失败 {}：{error}", path.display()),
        }
    }
    remove_empty_dirs(offline_root);
    moved
}

fn user_is_active(relative: &Path, active_users: &HashSet<i64>) -> bool {
    let Some(folder) = relative.components().next() else {
        return false;
    };
    let Some(name) = folder.as_os_str().to_str() else {
        return false;
    };
    let Some(rest) = name.strip_prefix('u') else {
        return false;
    };
    let Some((id, _)) = rest.split_once('_') else {
        return false;
    };
    id.parse::<i64>()
        .map(|id| active_users.contains(&id))
        .unwrap_or(false)
}

fn collect_files(dir: &Path, output: &mut Vec<PathBuf>) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        let Ok(metadata) = fs::symlink_metadata(&path) else {
            continue;
        };
        if metadata.file_type().is_symlink() {
            continue;
        }
        if metadata.is_dir() {
            collect_files(&path, output);
        } else if metadata.is_file() {
            output.push(path);
        }
    }
}

fn move_file(
    source: &Path,
    offline_root: &Path,
    tmp_root: &Path,
    relative: &Path,
) -> Result<PathBuf, String> {
    let _ = offline_root;
    let mut target = tmp_root.join(relative);
    if let Some(parent) = target.parent() {
        fs::create_dir_all(parent).map_err(|error| format!("创建临时目录失败：{error}"))?;
    }
    target = unique_path(target);
    match fs::rename(source, &target) {
        Ok(()) => Ok(target),
        Err(_) => {
            fs::copy(source, &target).map_err(|error| format!("复制到临时目录失败：{error}"))?;
            fs::remove_file(source).map_err(|error| format!("删除原导入文件失败：{error}"))?;
            Ok(target)
        }
    }
}

fn unique_path(path: PathBuf) -> PathBuf {
    if !path.exists() {
        return path;
    }
    let stem = path
        .file_stem()
        .and_then(|value| value.to_str())
        .unwrap_or("file");
    let suffix = path
        .extension()
        .and_then(|value| value.to_str())
        .map(|value| format!(".{value}"))
        .unwrap_or_default();
    let parent = path.parent().unwrap_or(Path::new("."));
    for index in 2..10_000 {
        let candidate = parent.join(format!("{stem}-{index}{suffix}"));
        if !candidate.exists() {
            return candidate;
        }
    }
    path
}

fn remove_empty_dirs(root: &Path) {
    let Ok(entries) = fs::read_dir(root) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            remove_empty_dirs(&path);
            let _ = fs::remove_dir(&path);
        }
    }
}

fn unix_now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|value| value.as_secs())
        .unwrap_or(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn touch(path: &Path) {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).unwrap();
        }
        fs::write(path, b"zip").unwrap();
    }

    #[test]
    fn keeps_the_three_record_names() {
        assert!(kept_import_file_name("算法点位数量记录文件.xlsx"));
        assert!(kept_import_file_name("站点信息更新文件.xlsx"));
        assert!(kept_import_file_name("上周站点信息文件.xlsx"));
        assert!(kept_import_file_name("result-2.xlsx"));
        assert!(kept_import_file_name("old.xlsx"));
        assert!(!kept_import_file_name("package.zip"));
        assert!(!kept_import_file_name("upload-2.xlsx"));
    }

    #[test]
    fn moves_only_old_undownloaded_imports() {
        let root = std::env::temp_dir().join(format!(
            "aw-import-test-{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&root);
        let offline = root.join("offline");
        let tmp = root.join("tmp");
        let old_zip = offline.join("u8_pan/upload/pack.zip");
        let young_zip = offline.join("u8_pan/upload/fresh.zip");
        let kept = offline.join("u8_pan/upload/result-2.xlsx");
        let downloaded = offline.join("u9_pan/upload/got.zip");
        let busy = offline.join("u3_pan/upload/busy.zip");
        touch(&old_zip);
        touch(&young_zip);
        touch(&kept);
        touch(&downloaded);
        touch(&busy);
        std::process::Command::new("touch")
            .args(["-d", "2000-01-01"])
            .arg(&old_zip)
            .arg(&kept)
            .arg(&downloaded)
            .arg(&busy)
            .status()
            .unwrap();
        let mut downloaded_keys = HashSet::new();
        downloaded_keys.insert("u9_pan/upload/got.zip".to_owned());
        let active = HashSet::from([3]);
        let moved = sweep_tree(
            &offline,
            &tmp,
            SystemTime::now(),
            DOWNLOAD_WAIT,
            &downloaded_keys,
            &active,
        );
        assert_eq!(moved.len(), 1, "{moved:?}");
        assert!(!old_zip.exists());
        assert!(tmp.join("u8_pan/upload/pack.zip").is_file());
        assert!(kept.is_file());
        assert!(downloaded.is_file());
        assert!(busy.is_file());
        assert!(young_zip.is_file());
        let _ = fs::remove_dir_all(&root);
    }
}
