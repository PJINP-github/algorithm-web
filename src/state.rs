use std::{
    collections::{HashMap, VecDeque},
    path::PathBuf,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicU64, Ordering},
    },
};

use rusqlite::Connection;
use serde::Serialize;

#[derive(Clone, Serialize)]
pub struct AiUiAction {
    pub seq: u64,
    pub action: String,
    pub args: serde_json::Value,
    pub created_at: u64,
}

#[derive(Clone)]
pub struct AppState {
    pub db: Arc<Mutex<Connection>>,
    pub sessions: Arc<Mutex<HashMap<String, crate::models::SessionUser>>>,
    pub jobs: Arc<Mutex<HashMap<String, crate::models::JobInfo>>>,
    pub job_controls: Arc<Mutex<HashMap<String, JobControl>>>,
    pub job_semaphore: Arc<tokio::sync::Semaphore>,
    pub job_concurrency: Arc<JobConcurrency>,
    pub authority: Arc<crate::authority::AuthorityConfig>,
    pub sequence: Arc<AtomicU64>,
    pub project_root: PathBuf,
    pub size_cache: Arc<SizeCache>,
    pub ai_ui_state: Arc<Mutex<serde_json::Value>>,
    pub ai_ui_actions: Arc<Mutex<Vec<AiUiAction>>>,
    pub ai_ui_action_seq: Arc<AtomicU64>,
    /// 所有模块共用的运行日志。切换模块不会清掉其他模块已经写入的记录。
    pub portal_log: Arc<Mutex<PortalLog>>,
}

#[derive(Default)]
pub struct SizeCache {
    entries: Mutex<HashMap<PathBuf, (u64, std::time::Instant)>>,
    ttl: std::time::Duration,
}

impl SizeCache {
    pub fn new(ttl: std::time::Duration) -> Self {
        Self {
            entries: Mutex::new(HashMap::new()),
            ttl,
        }
    }

    pub fn get(&self, path: &std::path::Path) -> Option<u64> {
        let map = self.entries.lock().ok()?;
        let (size, stamp) = map.get(path)?;
        if stamp.elapsed() <= self.ttl {
            Some(*size)
        } else {
            None
        }
    }

    pub fn put(&self, path: PathBuf, size: u64) {
        if let Ok(mut map) = self.entries.lock() {
            map.insert(path, (size, std::time::Instant::now()));
        }
    }
}

#[derive(Clone, Default)]
pub struct JobControl {
    cancelled: Arc<AtomicBool>,
    process_id: Arc<Mutex<Option<u32>>>,
}

impl JobControl {
    pub fn cancel(&self) {
        self.cancelled.store(true, Ordering::SeqCst);
    }

    pub fn is_cancelled(&self) -> bool {
        self.cancelled.load(Ordering::SeqCst)
    }

    pub fn process_id(&self) -> Option<u32> {
        *self.process_id.lock().unwrap()
    }

    pub fn set_process_id(&self, process_id: Option<u32>) {
        *self.process_id.lock().unwrap() = process_id;
    }
}

#[derive(Clone)]
pub struct JobConcurrency {
    pub per_user: Arc<Mutex<HashMap<i64, Arc<tokio::sync::Semaphore>>>>,
    pub per_user_max: usize,
    pub browser_global: Arc<tokio::sync::Semaphore>,
    pub browser_per_user: Arc<Mutex<HashMap<i64, Arc<tokio::sync::Semaphore>>>>,
    pub browser_per_user_by_role: Arc<HashMap<String, usize>>,
    pub trueno: Arc<tokio::sync::Semaphore>,
    pub merge: Arc<Mutex<()>>,
}

impl JobConcurrency {
    pub fn new(
        per_user_max: usize,
        _global_max: usize,
        browser_global_max: usize,
        browser_per_user_by_role: HashMap<String, usize>,
    ) -> Self {
        Self {
            per_user: Arc::new(Mutex::new(HashMap::new())),
            per_user_max: per_user_max.max(1),
            browser_global: Arc::new(tokio::sync::Semaphore::new(browser_global_max.max(1))),
            browser_per_user: Arc::new(Mutex::new(HashMap::new())),
            browser_per_user_by_role: Arc::new(browser_per_user_by_role),
            trueno: Arc::new(tokio::sync::Semaphore::new(1)),
            merge: Arc::new(Mutex::new(())),
        }
    }

    pub fn browser_user_semaphore(
        &self,
        user: &crate::models::SessionUser,
    ) -> Arc<tokio::sync::Semaphore> {
        let limit = self
            .browser_per_user_by_role
            .get(&user.role)
            .copied()
            .unwrap_or(1)
            .max(1);
        let mut map = self.browser_per_user.lock().unwrap();
        map.entry(user.id)
            .or_insert_with(|| Arc::new(tokio::sync::Semaphore::new(limit)))
            .clone()
    }

    pub fn user_semaphore(&self, user_id: i64) -> Arc<tokio::sync::Semaphore> {
        let mut map = self.per_user.lock().unwrap();
        map.entry(user_id)
            .or_insert_with(|| Arc::new(tokio::sync::Semaphore::new(self.per_user_max)))
            .clone()
    }
}

impl AppState {
    pub fn next_id(&self, prefix: &str) -> String {
        let number = self.sequence.fetch_add(1, Ordering::Relaxed);
        format!("{prefix}-{}-{number}", unix_seconds())
    }
}

fn unix_seconds() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|value| value.as_secs())
        .unwrap_or_default()
}

/// 六级日志，从低到高：trace、debug、info、warn、error、fatal。
pub const PORTAL_LOG_LEVELS: [&str; 6] = ["trace", "debug", "info", "warn", "error", "fatal"];
const PORTAL_LOG_CAPACITY: usize = 2000;
const PORTAL_LOG_LINE_CHARS: usize = 2000;

#[derive(Clone, Debug, serde::Serialize, PartialEq, Eq)]
pub struct PortalLogEntry {
    pub seq: u64,
    pub at: u64,
    pub level: String,
    pub module: String,
    pub message: String,
}

#[derive(Default)]
pub struct PortalLog {
    users: HashMap<i64, UserPortalLog>,
}

struct UserPortalLog {
    next_seq: u64,
    entries: VecDeque<PortalLogEntry>,
}

impl PortalLog {
    /// `level` 为 None 时按每行文本判断级别。
    pub fn push(&mut self, owner_id: i64, module: &str, message: &str, level: Option<&str>) {
        let module = sanitize_module(module);
        let forced = level.and_then(normalize_log_level);
        for raw in message.split('\n') {
            let line = raw.trim();
            if line.is_empty() {
                continue;
            }
            let text = truncate_chars(line, PORTAL_LOG_LINE_CHARS);
            let level = forced
                .unwrap_or_else(|| classify_log_level(&text))
                .to_owned();
            let bucket = self.users.entry(owner_id).or_insert_with(|| UserPortalLog {
                next_seq: 1,
                entries: VecDeque::new(),
            });
            let seq = bucket.next_seq;
            bucket.next_seq = bucket.next_seq.saturating_add(1);
            bucket.entries.push_back(PortalLogEntry {
                seq,
                at: unix_seconds(),
                level,
                module: module.clone(),
                message: text,
            });
            while bucket.entries.len() > PORTAL_LOG_CAPACITY {
                bucket.entries.pop_front();
            }
        }
    }

    pub fn since(&self, owner_id: i64, after: u64) -> (Vec<PortalLogEntry>, u64) {
        let Some(bucket) = self.users.get(&owner_id) else {
            return (Vec::new(), 0);
        };
        let latest = bucket.entries.back().map(|entry| entry.seq).unwrap_or(0);
        let entries = bucket
            .entries
            .iter()
            .filter(|entry| entry.seq > after)
            .cloned()
            .collect();
        (entries, latest)
    }
}

pub fn normalize_log_level(level: &str) -> Option<&'static str> {
    match level.trim().to_ascii_lowercase().as_str() {
        "trace" => Some("trace"),
        "debug" => Some("debug"),
        "info" | "ok" => Some("info"),
        "warn" | "warning" => Some("warn"),
        "error" | "err" => Some("error"),
        "fatal" | "critical" | "panic" => Some("fatal"),
        _ => None,
    }
}

pub fn log_level_rank(level: &str) -> u8 {
    let name = normalize_log_level(level).unwrap_or("info");
    PORTAL_LOG_LEVELS
        .iter()
        .position(|item| *item == name)
        .unwrap_or(2) as u8
}

pub fn classify_log_level(text: &str) -> &'static str {
    let trimmed = text.trim();
    if trimmed.is_empty() {
        return "info";
    }
    if let Some(level) = level_from_bracket(trimmed) {
        return level;
    }
    let lower = trimmed.to_ascii_lowercase();
    if lower.starts_with("traceback") || lower.starts_with("panic") {
        return "error";
    }
    if exception_line(trimmed) {
        return "error";
    }
    "info"
}

fn level_from_bracket(text: &str) -> Option<&'static str> {
    let rest = text.strip_prefix('[')?;
    let (tag, _) = rest.split_once(']')?;
    normalize_log_level(tag)
}

fn exception_line(text: &str) -> bool {
    let Some(head) = text.split(':').next() else {
        return false;
    };
    let head = head.trim();
    if head.contains(' ') || !(6..=80).contains(&head.len()) {
        return false;
    }
    let lower = head.to_ascii_lowercase();
    lower.ends_with("error") || lower.ends_with("exception")
}

fn sanitize_module(module: &str) -> String {
    let cleaned: String = module
        .chars()
        .filter(|character| character.is_ascii_alphanumeric() || *character == '_' || *character == '-')
        .take(64)
        .collect();
    if cleaned.is_empty() {
        "system".to_owned()
    } else {
        cleaned
    }
}

fn truncate_chars(text: &str, max_chars: usize) -> String {
    if text.chars().count() <= max_chars {
        return text.to_owned();
    }
    text.chars().take(max_chars).collect()
}

#[cfg(test)]
mod portal_log_tests {
    use super::*;

    #[test]
    fn six_levels_follow_prefixes() {
        assert_eq!(PORTAL_LOG_LEVELS.len(), 6);
        assert_eq!(classify_log_level("[TRACE] t"), "trace");
        assert_eq!(classify_log_level("[DEBUG] d"), "debug");
        assert_eq!(classify_log_level("[INFO] 已落位"), "info");
        assert_eq!(classify_log_level("[WARN] 读 config.yaml 失败"), "warn");
        assert_eq!(classify_log_level("[ERROR] e"), "error");
        assert_eq!(classify_log_level("[FATAL] f"), "fatal");
        assert_eq!(classify_log_level("普通输出"), "info");
        assert_eq!(
            classify_log_level("Traceback (most recent call last):"),
            "error"
        );
        assert_eq!(
            classify_log_level("ModuleNotFoundError: No module named 'yaml'"),
            "error"
        );
    }

    #[test]
    fn portal_log_keeps_every_module_for_one_user() {
        let mut log = PortalLog::default();
        log.push(1, "weekly", "[INFO] 周报一行", None);
        log.push(1, "annotation", "[ERROR] 标注失败", None);
        log.push(2, "weekly", "[INFO] 别人的日志", None);
        let (entries, latest) = log.since(1, 0);
        assert_eq!(entries.len(), 2);
        assert_eq!(entries[0].module, "weekly");
        assert_eq!(entries[0].level, "info");
        assert_eq!(entries[1].module, "annotation");
        assert_eq!(entries[1].level, "error");
        assert_eq!(latest, 2);
        let (none, latest_again) = log.since(1, 2);
        assert!(none.is_empty());
        assert_eq!(latest_again, 2);
        assert_eq!(log.since(2, 0).0.len(), 1);
    }
}
