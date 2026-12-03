use crate::state::AppState;
use std::{
    collections::HashMap,
    path::{Path, PathBuf},
    sync::{Arc, Mutex, atomic::AtomicU64},
};

pub fn init(path: &Path, project_root: PathBuf) -> AppState {
    let conn = rusqlite::Connection::open(path).unwrap();
    conn.execute(
        "CREATE TABLE IF NOT EXISTS todos (id INTEGER PRIMARY KEY, title TEXT NOT NULL)",
        [],
    )
    .unwrap();
    conn.execute(
        "CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY,
            username TEXT NOT NULL UNIQUE,
            password TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT '普通一级'
        )",
        [],
    )
    .unwrap();
    let _ = conn.execute(
        "ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT '普通一级'",
        [],
    );
    conn.execute(
        "UPDATE users
         SET role = '管理员'
         WHERE lower(trim(username)) = 'admin'",
        [],
    )
    .unwrap();
    conn.execute(
        "CREATE TABLE IF NOT EXISTS authorization_codes (
            code TEXT PRIMARY KEY,
            role TEXT NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )",
        [],
    )
    .unwrap();
    // 授权码清理：已使用、超过 3 天、超出最新 3 条的都删除。
    let _ = conn.execute(
        "DELETE FROM authorization_codes
         WHERE used != 0
            OR created_at < datetime('now', '-3 days')",
        [],
    );
    let _ = conn.execute(
        "DELETE FROM authorization_codes
         WHERE rowid NOT IN (
             SELECT rowid FROM authorization_codes
             ORDER BY created_at DESC, rowid DESC
             LIMIT 3
         )",
        [],
    );

    if let Ok(code) = std::env::var("ADMIN_AUTH_CODE") {
        let code = code.trim().to_owned();
        if !code.is_empty() {
            let _ = conn.execute(
                "INSERT OR IGNORE INTO authorization_codes (code, role) VALUES (?1, '管理员')",
                [&code],
            );
        }
    } else {
        let admin_count = conn
            .query_row(
                "SELECT COUNT(*) FROM users WHERE role = '管理员'",
                [],
                |row| row.get::<_, i64>(0),
            )
            .unwrap_or(1);
        if admin_count == 0 {
            let _ = conn.execute(
                "INSERT OR IGNORE INTO authorization_codes (code, role) VALUES ('LOCAL-ADMIN-CHANGE-ME', '管理员')",
                [],
            );
        }
    }

    if let (Ok(username), Ok(password)) = (
        std::env::var("ADMIN_USERNAME"),
        std::env::var("ADMIN_PASSWORD"),
    ) {
        if !username.trim().is_empty() && !password.is_empty() {
            let _ = conn.execute(
                "INSERT OR IGNORE INTO users (username, password, role) VALUES (?1, ?2, '管理员')",
                rusqlite::params![username.trim(), password],
            );
        }
    }
    // 授权码清理：已使用、超过 3 天、超出最新 3 条的都删除。
    let _ = conn.execute(
        "DELETE FROM authorization_codes
         WHERE used != 0
            OR created_at < datetime('now', '-3 days')",
        [],
    );
    let _ = conn.execute(
        "DELETE FROM authorization_codes
         WHERE rowid NOT IN (
             SELECT rowid FROM authorization_codes
             ORDER BY created_at DESC, rowid DESC
             LIMIT 3
         )",
        [],
    );

    let _ = conn.pragma_update(None, "journal_mode", "WAL");
    let _ = conn.pragma_update(None, "busy_timeout", 5000);

    let authority = crate::authority::AuthorityConfig::load(&project_root);
    let per_user_max = authority.concurrency().per_user_max_tasks();
    let global_max = authority.concurrency().global_max_tasks();
    let browser_global_max = authority.browser_quota().global_max();
    let browser_per_user = authority.browser_quota().per_user_map();

    AppState {
        db: Arc::new(Mutex::new(conn)),
        sessions: Arc::new(Mutex::new(HashMap::new())),
        jobs: Arc::new(Mutex::new(HashMap::new())),
        job_controls: Arc::new(Mutex::new(HashMap::new())),
        job_semaphore: Arc::new(tokio::sync::Semaphore::new(global_max)),
        job_concurrency: Arc::new(crate::state::JobConcurrency::new(
            per_user_max,
            global_max,
            browser_global_max,
            browser_per_user,
        )),
        authority: Arc::new(authority),
        sequence: Arc::new(AtomicU64::new(1)),
        project_root,
        size_cache: Arc::new(crate::state::SizeCache::new(
            std::time::Duration::from_secs(30),
        )),
        ai_ui_state: Arc::new(Mutex::new(serde_json::json!({"phase": "idle"}))),
        ai_ui_actions: Arc::new(Mutex::new(Vec::new())),
        ai_ui_action_seq: Arc::new(AtomicU64::new(1)),
        portal_log: Arc::new(Mutex::new(crate::state::PortalLog::default())),
    }
}

pub async fn call<T: Send + 'static>(
    state: crate::state::AppState,
    f: impl FnOnce(&rusqlite::Connection) -> T + Send + 'static,
) -> T {
    tokio::task::spawn_blocking(move || f(&state.db.lock().unwrap()))
        .await
        .unwrap()
}
