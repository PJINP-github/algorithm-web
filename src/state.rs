use std::{
    collections::HashMap,
    path::PathBuf,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicU64, Ordering},
    },
};

use rusqlite::Connection;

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
