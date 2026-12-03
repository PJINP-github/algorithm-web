//! Windows 爬取守护程序。
//!
//! 只跑允许列表里的脚本，用本机 Python 和 Edge 用户目录。
//! 不使用 Linux 传来的绝对路径。产物放在本次作业目录，由 Linux 拉取。
#![cfg_attr(windows, windows_subsystem = "windows")]

use std::{
    collections::{HashMap, VecDeque},
    fs,
    io::{BufRead, BufReader, Read},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{
        atomic::{AtomicBool, AtomicU32, Ordering},
        mpsc, Arc, Mutex, OnceLock,
    },
    thread,
    time::{Duration, Instant},
};

use axum::{
    body::Bytes,
    extract::{Path as UrlPath, Query, Request, State},
    http::{header, StatusCode},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::{get, post, put},
    Json, Router,
};
use serde::Deserialize;
use serde_json::json;
use sha2::{Digest, Sha256};

const MAX_BODY: usize = 100 * 1024 * 1024;
const MAX_NAME: usize = 180;
const CREATED: &str = "created";
const QUEUED: &str = "queued";
const RUNNING: &str = "running";
const SUCCEEDED: &str = "succeeded";
const FAILED: &str = "failed";
const CANCELLED: &str = "cancelled";

static LOG_HUB: OnceLock<Arc<LogHub>> = OnceLock::new();
static SHUTDOWN: AtomicBool = AtomicBool::new(false);

#[derive(Clone, Debug, Deserialize)]
struct LogConfig {
    #[serde(default = "default_terminal")]
    terminal: bool,
    #[serde(default = "default_max_lines")]
    max_lines: usize,
    #[serde(default = "default_log_file")]
    file: String,
}

fn default_terminal() -> bool {
    true
}
fn default_max_lines() -> usize {
    50
}
fn default_log_file() -> String {
    "run.log".to_owned()
}

impl Default for LogConfig {
    fn default() -> Self {
        Self {
            terminal: default_terminal(),
            max_lines: default_max_lines(),
            file: default_log_file(),
        }
    }
}

#[derive(Clone, Debug, Deserialize)]
struct Config {
    listen: String,
    token: String,
    python: String,
    models_root: String,
    jobs_root: String,
    #[serde(default)]
    edge_path: String,
    profiles: HashMap<String, String>,
    scripts: HashMap<String, Vec<String>>,
    #[serde(default)]
    model_dirs: HashMap<String, String>,
    #[serde(default)]
    log: LogConfig,
}

struct JobRecord {
    model: String,
    action: String,
    script: String,
    state: String,
    exit_code: Option<i32>,
    log: String,
    dir: PathBuf,
    cancel: bool,
    pid: Option<u32>,
}

struct App {
    config: Config,
    jobs: Mutex<HashMap<String, JobRecord>>,
    queue_tx: Mutex<mpsc::Sender<String>>,
    port_counter: AtomicU32,
    python_probe: Mutex<Option<(Instant, bool)>>,
    log: Arc<LogHub>,
}

struct LogHub {
    terminal: bool,
    max_lines: usize,
    path: PathBuf,
    lines: Mutex<VecDeque<String>>,
}

#[derive(Deserialize)]
struct CreateBody {
    job_id: String,
    model: String,
    #[serde(default)]
    action: String,
    script: String,
}

#[derive(Deserialize)]
struct LogQuery {
    #[serde(default)]
    offset: usize,
}

#[tokio::main]
async fn main() {
    let path = config_path();
    let config = match load_config(&path) {
        Ok(config) => config,
        Err(error) => {
            complain(&format!("读取配置失败：{error}"));
            std::process::exit(1);
        }
    };
    if let Err(error) = fs::create_dir_all(&config.jobs_root) {
        complain(&format!("创建作业目录失败：{error}"));
        std::process::exit(1);
    }
    let log = Arc::new(LogHub::new(&config.log));
    let _ = LOG_HUB.set(Arc::clone(&log));
    start_taskbar(&config.listen, log.terminal);
    log.push(&format!("WinAgent 监听 http://{}", config.listen));
    let (tx, rx) = mpsc::channel::<String>();
    let app = Arc::new(App {
        config: config.clone(),
        jobs: Mutex::new(HashMap::new()),
        queue_tx: Mutex::new(tx),
        port_counter: AtomicU32::new(0),
        python_probe: Mutex::new(None),
        log,
    });
    let worker = Arc::clone(&app);
    thread::Builder::new()
        .name("winagent-worker".to_owned())
        .spawn(move || worker_loop(worker, rx))
        .expect("启动作业线程失败");

    let router = Router::new()
        .route("/v1/health", get(health))
        .route("/v1/jobs", post(create_job))
        .route("/v1/jobs/{id}", get(job_status))
        .route("/v1/jobs/{id}/start", post(start_job))
        .route("/v1/jobs/{id}/cancel", post(cancel_job))
        .route("/v1/jobs/{id}/log", get(job_log))
        .route("/v1/jobs/{id}/files", get(list_files))
        .route("/v1/jobs/{id}/files/{name}", get(download_file))
        .route("/v1/jobs/{id}/inputs/{name}", put(put_input))
        .layer(axum::extract::DefaultBodyLimit::max(MAX_BODY))
        .layer(middleware::from_fn_with_state(Arc::clone(&app), require_bearer))
        .with_state(Arc::clone(&app));
    let listener = match tokio::net::TcpListener::bind(&config.listen).await {
        Ok(listener) => listener,
        Err(error) => {
            let text = format!("监听 {} 失败：{error}", config.listen);
            app.log.push(&text);
            complain(&text);
            std::process::exit(1);
        }
    };
    if let Err(error) = axum::serve(listener, router)
        .with_graceful_shutdown(shutdown_signal())
        .await
    {
        app.log.push(&format!("服务结束：{error}"));
        std::process::exit(1);
    }
}

fn config_path() -> PathBuf {
    let mut args = std::env::args().skip(1);
    if let Some(path) = args.next() {
        return PathBuf::from(path);
    }
    if let Ok(path) = std::env::var("WINAGENT_CONFIG") {
        if !path.trim().is_empty() {
            return PathBuf::from(path);
        }
    }
    PathBuf::from("agent.yaml")
}

fn load_config(path: &Path) -> Result<Config, String> {
    let text = fs::read_to_string(path).map_err(|error| format!("{}：{error}", path.display()))?;
    let config: Config = serde_yaml::from_str(&text).map_err(|error| error.to_string())?;
    if config.token.trim().is_empty() {
        return Err("token 不能为空".to_owned());
    }
    if config.python.trim().is_empty() {
        return Err("python 不能为空".to_owned());
    }
    if config.listen.trim().is_empty() {
        return Err("listen 不能为空".to_owned());
    }
    Ok(config)
}

async fn shutdown_signal() {
    let ctrl_c = async {
        let _ = tokio::signal::ctrl_c().await;
    };
    #[cfg(unix)]
    let terminate = async {
        if let Ok(mut signal) =
            tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
        {
            signal.recv().await;
        }
    };
    #[cfg(not(unix))]
    let terminate = std::future::pending::<()>();
    let window_closed = async {
        while !SHUTDOWN.load(Ordering::Relaxed) {
            tokio::time::sleep(Duration::from_millis(200)).await;
        }
    };
    tokio::select! {
        _ = ctrl_c => {}
        _ = terminate => {}
        _ = window_closed => {}
    }
}

async fn require_bearer(State(app): State<Arc<App>>, request: Request, next: Next) -> Response {
    let presented = request
        .headers()
        .get(header::AUTHORIZATION)
        .and_then(|value| value.to_str().ok())
        .and_then(|value| value.strip_prefix("Bearer "))
        .unwrap_or("");
    if !token_matches(app.config.token.trim(), presented.trim()) {
        return fail(StatusCode::UNAUTHORIZED, "未授权");
    }
    next.run(request).await
}

fn token_matches(expected: &str, given: &str) -> bool {
    let left = expected.as_bytes();
    let right = given.as_bytes();
    if left.len() != right.len() {
        return false;
    }
    let mut diff = 0u8;
    for (a, b) in left.iter().zip(right.iter()) {
        diff |= a ^ b;
    }
    diff == 0
}

async fn health(State(app): State<Arc<App>>) -> Response {
    let python_ok = python_available(&app);
    let edge = edge_available(&app.config);
    let ok = python_ok && (app.config.edge_path.trim().is_empty() || edge);
    let busy = app
        .jobs
        .lock()
        .expect("jobs")
        .values()
        .any(|job| matches!(job.state.as_str(), RUNNING | QUEUED));
    Json(json!({
        "ok": ok,
        "edge": edge,
        "python": app.config.python,
        "busy": busy,
    }))
    .into_response()
}

async fn create_job(State(app): State<Arc<App>>, Json(body): Json<CreateBody>) -> Response {
    let job_id = body.job_id.trim().to_owned();
    let model = body.model.trim().to_owned();
    let script = body.script.trim().to_owned();
    let action = body.action.trim().to_owned();
    if !valid_job_id(&job_id) {
        return fail(StatusCode::BAD_REQUEST, "job_id 无效");
    }
    if let Err(error) = check_script(&app.config, &model, &script) {
        return fail(StatusCode::BAD_REQUEST, error);
    }
    let dir = PathBuf::from(&app.config.jobs_root).join(&job_id);
    {
        let jobs = app.jobs.lock().expect("jobs");
        if jobs.contains_key(&job_id) {
            return fail(StatusCode::CONFLICT, "作业已存在");
        }
    }
    if let Err(error) = fs::create_dir(&dir) {
        if error.kind() == std::io::ErrorKind::AlreadyExists {
            return fail(StatusCode::CONFLICT, "作业已存在");
        }
        return fail(
            StatusCode::INTERNAL_SERVER_ERROR,
            format!("创建作业目录失败：{error}"),
        );
    }
    app.log
        .push(&format!("创建作业 {job_id} {model}/{action} {script}"));
    app.jobs.lock().expect("jobs").insert(
        job_id.clone(),
        JobRecord {
            model,
            action,
            script,
            state: CREATED.to_owned(),
            exit_code: None,
            log: String::new(),
            dir,
            cancel: false,
            pid: None,
        },
    );
    (
        StatusCode::ACCEPTED,
        Json(json!({"job_id": job_id, "state": CREATED})),
    )
        .into_response()
}

async fn put_input(
    State(app): State<Arc<App>>,
    UrlPath((id, name)): UrlPath<(String, String)>,
    body: Bytes,
) -> Response {
    if !valid_job_id(&id) || !safe_file_name(&name) {
        return fail(StatusCode::BAD_REQUEST, "文件名无效");
    }
    if body.len() > MAX_BODY {
        return fail(StatusCode::PAYLOAD_TOO_LARGE, "文件超过 100MB");
    }
    let path = {
        let jobs = app.jobs.lock().expect("jobs");
        let Some(job) = jobs.get(&id) else {
            return fail(StatusCode::NOT_FOUND, "作业不存在");
        };
        if job.state != CREATED {
            return fail(StatusCode::CONFLICT, "作业已启动，不能再上传");
        }
        job.dir.join(&name)
    };
    if let Err(error) = fs::write(&path, &body) {
        return fail(
            StatusCode::INTERNAL_SERVER_ERROR,
            format!("保存上传文件失败：{error}"),
        );
    }
    let still_open = app
        .jobs
        .lock()
        .expect("jobs")
        .get(&id)
        .map(|job| job.state == CREATED)
        .unwrap_or(false);
    if !still_open {
        let _ = fs::remove_file(&path);
        return fail(StatusCode::CONFLICT, "作业已启动，不能再上传");
    }
    Json(json!({"ok": true})).into_response()
}

async fn start_job(State(app): State<Arc<App>>, UrlPath(id): UrlPath<String>) -> Response {
    if !valid_job_id(&id) {
        return fail(StatusCode::BAD_REQUEST, "job_id 无效");
    }
    let (model, script) = {
        let jobs = app.jobs.lock().expect("jobs");
        let Some(job) = jobs.get(&id) else {
            return fail(StatusCode::NOT_FOUND, "作业不存在");
        };
        if job.state != CREATED {
            return fail(StatusCode::CONFLICT, "作业已启动");
        }
        (job.model.clone(), job.script.clone())
    };
    if let Err(error) = prepare_launch(&app.config, &model, &script) {
        return fail(StatusCode::BAD_REQUEST, error);
    }
    {
        let mut jobs = app.jobs.lock().expect("jobs");
        let Some(job) = jobs.get_mut(&id) else {
            return fail(StatusCode::NOT_FOUND, "作业不存在");
        };
        if job.state != CREATED {
            return fail(StatusCode::CONFLICT, "作业已启动");
        }
        job.state = QUEUED.to_owned();
        append_log(
            job,
            &format!("排队：{model} {} {script}", job.action),
        );
    }
    if app.queue_tx.lock().expect("queue").send(id.clone()).is_err() {
        mark_finished(&app, &id, FAILED, Some(1), "作业线程已退出");
        return fail(StatusCode::INTERNAL_SERVER_ERROR, "作业线程已退出");
    }
    app.log.push(&format!("启动作业 {id} {model} {script}"));
    (
        StatusCode::ACCEPTED,
        Json(json!({"job_id": id, "state": QUEUED})),
    )
        .into_response()
}

async fn job_status(State(app): State<Arc<App>>, UrlPath(id): UrlPath<String>) -> Response {
    let jobs = app.jobs.lock().expect("jobs");
    let Some(job) = jobs.get(&id) else {
        return fail(StatusCode::NOT_FOUND, "作业不存在");
    };
    Json(json!({
        "state": job.state,
        "exit_code": job.exit_code,
        "log_offset": job.log.len(),
    }))
    .into_response()
}

async fn job_log(
    State(app): State<Arc<App>>,
    UrlPath(id): UrlPath<String>,
    Query(query): Query<LogQuery>,
) -> Response {
    let jobs = app.jobs.lock().expect("jobs");
    let Some(job) = jobs.get(&id) else {
        return fail(StatusCode::NOT_FOUND, "作业不存在");
    };
    let start = floor_char_boundary(&job.log, query.offset);
    Json(json!({
        "text": &job.log[start..],
        "next_offset": job.log.len(),
    }))
    .into_response()
}

async fn list_files(State(app): State<Arc<App>>, UrlPath(id): UrlPath<String>) -> Response {
    let dir = {
        let jobs = app.jobs.lock().expect("jobs");
        let Some(job) = jobs.get(&id) else {
            return fail(StatusCode::NOT_FOUND, "作业不存在");
        };
        job.dir.clone()
    };
    match list_output_files(&dir) {
        Ok(files) => Json(json!({"files": files})).into_response(),
        Err(error) => fail(StatusCode::INTERNAL_SERVER_ERROR, error),
    }
}

async fn download_file(
    State(app): State<Arc<App>>,
    UrlPath((id, name)): UrlPath<(String, String)>,
) -> Response {
    if !safe_file_name(&name) {
        return fail(StatusCode::BAD_REQUEST, "文件名无效");
    }
    let path = {
        let jobs = app.jobs.lock().expect("jobs");
        let Some(job) = jobs.get(&id) else {
            return fail(StatusCode::NOT_FOUND, "作业不存在");
        };
        job.dir.join(&name)
    };
    if !path.is_file() {
        return fail(StatusCode::NOT_FOUND, "文件不存在");
    }
    match fs::metadata(&path) {
        Ok(metadata) if metadata.len() > MAX_BODY as u64 => {
            return fail(StatusCode::PAYLOAD_TOO_LARGE, "文件超过 100MB");
        }
        Ok(_) => {}
        Err(error) => {
            return fail(StatusCode::INTERNAL_SERVER_ERROR, format!("读取文件失败：{error}"));
        }
    }
    match fs::read(&path) {
        Ok(bytes) => ([(header::CONTENT_TYPE, "application/octet-stream")], bytes).into_response(),
        Err(error) => fail(
            StatusCode::INTERNAL_SERVER_ERROR,
            format!("读取文件失败：{error}"),
        ),
    }
}

async fn cancel_job(State(app): State<Arc<App>>, UrlPath(id): UrlPath<String>) -> Response {
    let pid = {
        let mut jobs = app.jobs.lock().expect("jobs");
        let Some(job) = jobs.get_mut(&id) else {
            return fail(StatusCode::NOT_FOUND, "作业不存在");
        };
        if matches!(job.state.as_str(), SUCCEEDED | FAILED | CANCELLED) {
            return Json(json!({"state": job.state})).into_response();
        }
        job.cancel = true;
        if job.state == CREATED {
            job.state = CANCELLED.to_owned();
            append_log(job, "任务已终止");
        }
        job.pid
    };
    app.log.push(&format!("取消作业 {id}"));
    if let Some(pid) = pid {
        terminate_tree(pid);
    }
    let state = app
        .jobs
        .lock()
        .expect("jobs")
        .get(&id)
        .map(|job| job.state.clone())
        .unwrap_or_else(|| CANCELLED.to_owned());
    Json(json!({"state": state})).into_response()
}

fn worker_loop(app: Arc<App>, rx: mpsc::Receiver<String>) {
    while let Ok(id) = rx.recv() {
        execute_job(&app, &id);
    }
}

fn execute_job(app: &App, id: &str) {
    let launch = {
        let mut jobs = app.jobs.lock().expect("jobs");
        let Some(job) = jobs.get_mut(id) else {
            return;
        };
        if job.cancel || job.state == CANCELLED {
            job.state = CANCELLED.to_owned();
            job.exit_code = Some(130);
            append_log(job, "任务已终止");
            return;
        }
        job.state = RUNNING.to_owned();
        (job.model.clone(), job.script.clone(), job.dir.clone(), job.action.clone())
    };
    let (model, script, dir, action) = launch;
    let prepared = match prepare_launch(&app.config, &model, &script) {
        Ok(prepared) => prepared,
        Err(error) => {
            mark_finished(app, id, FAILED, Some(1), &error);
            return;
        }
    };
    let port = 19000 + (app.port_counter.fetch_add(1, Ordering::Relaxed) % 500);
    let mut command = Command::new(&app.config.python);
    command
        .current_dir(&prepared.model_root)
        .arg(&script)
        .env("PYTHONUNBUFFERED", "1")
        .env("PYTHONUTF8", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .env("RUST_PORTAL_AUTOMATED", "1")
        .env("RUST_PORTAL_HEADLESS", "0")
        .env("RUST_PORTAL_NO_LAN", "1")
        .env("RUST_PORTAL_DATA_DIR", &dir)
        .env("RUST_PORTAL_WORK_DIR", &dir)
        .env("RUST_PORTAL_USER_DATA_DIR", &prepared.profile)
        .env("RUST_PORTAL_DEBUG_PORT", port.to_string())
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    if let Some(edge) = prepared.edge {
        command.env("RUST_PORTAL_CHROME_PATH", edge);
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000);
    }
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        command.process_group(0);
    }
    append_log_id(
        app,
        id,
        &format!(
            "调用 Python：{} {script}（{model}/{action}）",
            app.config.python
        ),
    );
    let mut child = match command.spawn() {
        Ok(child) => child,
        Err(error) => {
            mark_finished(app, id, FAILED, Some(1), &format!("启动 Python 失败：{error}"));
            return;
        }
    };
    let pid = child.id();
    {
        let mut jobs = app.jobs.lock().expect("jobs");
        if let Some(job) = jobs.get_mut(id) {
            if job.cancel {
                drop(jobs);
                stop_child(&mut child);
                mark_finished(app, id, CANCELLED, Some(130), "任务已终止");
                return;
            }
            job.pid = Some(pid);
        }
    }
    pipe_child(app, id, &mut child);
}

fn pipe_child(app: &App, id: &str, child: &mut Child) {
    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    let (tx, rx) = mpsc::channel::<String>();
    if let Some(stdout) = stdout {
        spawn_reader(stdout, tx.clone());
    }
    if let Some(stderr) = stderr {
        spawn_reader(stderr, tx.clone());
    }
    drop(tx);
    let exit_code = loop {
        while let Ok(line) = rx.try_recv() {
            append_log_id(app, id, &line);
        }
        let cancel = app
            .jobs
            .lock()
            .expect("jobs")
            .get(id)
            .map(|job| job.cancel)
            .unwrap_or(true);
        if cancel {
            stop_child(child);
            while let Ok(line) = rx.try_recv() {
                append_log_id(app, id, &line);
            }
            mark_finished(app, id, CANCELLED, Some(130), "任务已终止");
            return;
        }
        match child.try_wait() {
            Ok(Some(status)) => break status.code().unwrap_or(1),
            Ok(None) => thread::sleep(Duration::from_millis(100)),
            Err(error) => {
                mark_finished(app, id, FAILED, Some(1), &format!("等待 Python 结束失败：{error}"));
                return;
            }
        }
    };
    let deadline = Instant::now() + Duration::from_secs(2);
    while Instant::now() < deadline {
        match rx.recv_timeout(Duration::from_millis(50)) {
            Ok(line) => append_log_id(app, id, &line),
            Err(mpsc::RecvTimeoutError::Timeout) => {}
            Err(mpsc::RecvTimeoutError::Disconnected) => break,
        }
    }
    while let Ok(line) = rx.try_recv() {
        append_log_id(app, id, &line);
    }
    {
        let mut jobs = app.jobs.lock().expect("jobs");
        if let Some(job) = jobs.get_mut(id) {
            job.pid = None;
        }
    }
    if exit_code == 0 {
        mark_finished(app, id, SUCCEEDED, Some(0), "");
    } else {
        mark_finished(
            app,
            id,
            FAILED,
            Some(exit_code),
            &format!("Python 子流程结束，退出码 {exit_code}"),
        );
    }
}

fn spawn_reader<R>(reader: R, tx: mpsc::Sender<String>)
where
    R: Read + Send + 'static,
{
    thread::spawn(move || {
        let mut lines = BufReader::new(reader);
        let mut line = String::new();
        loop {
            line.clear();
            match lines.read_line(&mut line) {
                Ok(0) => break,
                Ok(_) => {
                    let text = line.trim_end_matches(['\r', '\n']).to_owned();
                    if tx.send(text).is_err() {
                        break;
                    }
                }
                Err(_) => break,
            }
        }
    });
}

struct Launch {
    model_root: PathBuf,
    profile: PathBuf,
    edge: Option<PathBuf>,
}

fn prepare_launch(config: &Config, model: &str, script: &str) -> Result<Launch, String> {
    check_script(config, model, script)?;
    let model_root = model_root(config, model)?;
    let script_path = model_root.join(script);
    if !script_path.is_file() {
        return Err(format!("脚本不存在：{script}"));
    }
    let root = model_root
        .canonicalize()
        .map_err(|error| format!("模型目录不可用：{error}"))?;
    let full = script_path
        .canonicalize()
        .map_err(|error| format!("脚本不可用：{error}"))?;
    if !full.starts_with(&root) {
        return Err("脚本路径越界".to_owned());
    }
    let profile = config
        .profiles
        .get(model)
        .map(|value| value.trim())
        .filter(|value| !value.is_empty())
        .ok_or_else(|| format!("未配置 {model} 的浏览器目录"))?;
    let profile = PathBuf::from(profile);
    fs::create_dir_all(&profile).map_err(|error| format!("创建浏览器目录失败：{error}"))?;
    let edge = {
        let text = config.edge_path.trim();
        if text.is_empty() {
            None
        } else {
            let path = PathBuf::from(text);
            if !path.is_file() {
                return Err(format!("Edge 不存在：{text}"));
            }
            Some(path)
        }
    };
    Ok(Launch {
        model_root,
        profile,
        edge,
    })
}

fn check_script(config: &Config, model: &str, script: &str) -> Result<(), String> {
    if model.is_empty() || script.is_empty() {
        return Err("模型或脚本为空".to_owned());
    }
    if Path::new(script).is_absolute()
        || script.split(['/', '\\']).any(|part| part.is_empty() || part == "..")
    {
        return Err("脚本路径无效".to_owned());
    }
    let allowed = config
        .scripts
        .get(model)
        .map(|items| items.iter().any(|item| item == script))
        .unwrap_or(false);
    if !allowed {
        return Err("脚本不在允许列表".to_owned());
    }
    model_root(config, model).map(|_| ())
}

fn model_root(config: &Config, model: &str) -> Result<PathBuf, String> {
    let name = if let Some(value) = config.model_dirs.get(model) {
        value.clone()
    } else {
        match model {
            "weekly" => "Weekly-Report-Print-tag-0.0.8+python".to_owned(),
            "annotation" => "Model-Annotation-tag-0.1.1+python".to_owned(),
            _ => return Err(format!("未知模型：{model}")),
        }
    };
    if name.is_empty() || name.contains("..") || name.contains('/') || name.contains('\\') {
        return Err("模型目录名无效".to_owned());
    }
    Ok(PathBuf::from(&config.models_root).join(name))
}

fn list_output_files(dir: &Path) -> Result<Vec<serde_json::Value>, String> {
    let entries = fs::read_dir(dir).map_err(|error| format!("列出产物失败：{error}"))?;
    let mut files = Vec::new();
    for entry in entries.flatten() {
        let path = entry.path();
        if !path.is_file() {
            continue;
        }
        let Some(name) = path.file_name().and_then(|value| value.to_str()) else {
            continue;
        };
        if !safe_file_name(name) {
            continue;
        }
        let metadata = entry.metadata().map_err(|error| format!("读取 {name} 失败：{error}"))?;
        if metadata.len() > MAX_BODY as u64 {
            continue;
        }
        let bytes = fs::read(&path).map_err(|error| format!("读取 {name} 失败：{error}"))?;
        files.push(json!({
            "name": name,
            "size": metadata.len(),
            "sha256": sha256_bytes(&bytes),
        }));
    }
    files.sort_by(|left, right| {
        left.get("name")
            .and_then(|value| value.as_str())
            .unwrap_or("")
            .cmp(right.get("name").and_then(|value| value.as_str()).unwrap_or(""))
    });
    Ok(files)
}

fn mark_finished(app: &App, id: &str, state: &str, exit_code: Option<i32>, line: &str) {
    let mut jobs = app.jobs.lock().expect("jobs");
    let Some(job) = jobs.get_mut(id) else {
        return;
    };
    if !line.is_empty() {
        append_log(job, line);
    }
    job.pid = None;
    job.exit_code = exit_code;
    job.state = state.to_owned();
    drop(jobs);
    let code = exit_code
        .map(|value| value.to_string())
        .unwrap_or_else(|| "-".to_owned());
    if line.is_empty() {
        app.log.push(&format!("作业 {id} {state} 退出码 {code}"));
    } else {
        app.log.push(&format!("作业 {id} {state} 退出码 {code}：{line}"));
    }
}

fn append_log_id(app: &App, id: &str, line: &str) {
    let line = line.trim_end_matches(['\r', '\n']);
    if line.is_empty() {
        return;
    }
    let mut jobs = app.jobs.lock().expect("jobs");
    if let Some(job) = jobs.get_mut(id) {
        append_log(job, line);
    }
    drop(jobs);
    app.log.push(&format!("{id} {line}"));
}

fn append_log(job: &mut JobRecord, line: &str) {
    let line = line.trim_end_matches(['\r', '\n']);
    if line.is_empty() {
        return;
    }
    job.log.push_str(line);
    job.log.push('\n');
}

fn stop_child(child: &mut Child) {
    let pid = child.id();
    terminate_tree(pid);
    let _ = child.kill();
    let _ = child.wait();
}

fn terminate_tree(pid: u32) {
    #[cfg(windows)]
    {
        let _ = Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
    #[cfg(unix)]
    {
        let _ = Command::new("kill")
            .args(["-TERM", &format!("-{pid}")])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
}

fn python_available(app: &App) -> bool {
    let mut cache = app.python_probe.lock().expect("python");
    if let Some((at, ok)) = *cache {
        if at.elapsed() < Duration::from_secs(30) {
            return ok;
        }
    }
    let ok = Command::new(&app.config.python)
        .arg("-c")
        .arg("import encodings")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|status| status.success())
        .unwrap_or(false);
    *cache = Some((Instant::now(), ok));
    ok
}

fn edge_available(config: &Config) -> bool {
    let configured = config.edge_path.trim();
    if !configured.is_empty() {
        return Path::new(configured).is_file();
    }
    if cfg!(windows) {
        return [
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        ]
        .iter()
        .any(|path| Path::new(path).is_file());
    }
    true
}

fn fail(status: StatusCode, message: impl Into<String>) -> Response {
    (status, Json(json!({"error": message.into()}))).into_response()
}

fn valid_job_id(id: &str) -> bool {
    let bytes = id.as_bytes();
    (1..=80).contains(&bytes.len())
        && bytes
            .iter()
            .all(|byte| matches!(byte, b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_'))
}

fn safe_file_name(name: &str) -> bool {
    if name.is_empty() || name.len() > MAX_NAME || name == "." || name == ".." {
        return false;
    }
    !name.contains('/')
        && !name.contains('\\')
        && !name.contains('\0')
        && !name.contains(':')
}

fn floor_char_boundary(text: &str, mut index: usize) -> usize {
    if index > text.len() {
        return text.len();
    }
    while index > 0 && !text.is_char_boundary(index) {
        index -= 1;
    }
    index
}

fn sha256_bytes(bytes: &[u8]) -> String {
    let digest = Sha256::digest(bytes);
    digest.iter().map(|byte| format!("{byte:02x}")).collect()
}

impl LogHub {
    fn new(config: &LogConfig) -> Self {
        let max_lines = config.max_lines.clamp(1, 500);
        let name = Path::new(&config.file)
            .file_name()
            .and_then(|value| value.to_str())
            .filter(|value| safe_file_name(value))
            .unwrap_or("run.log");
        let path = exe_dir().join(name);
        let _ = fs::write(&path, "");
        Self {
            terminal: config.terminal,
            max_lines,
            path,
            lines: Mutex::new(VecDeque::new()),
        }
    }

    fn push(&self, text: &str) {
        let text = text.replace(['\r', '\n'], " ");
        let text = text.trim();
        if text.is_empty() {
            return;
        }
        let line = format!("{} {text}", stamp());
        let body = {
            let mut lines = self.lines.lock().expect("log");
            lines.push_back(line);
            while lines.len() > self.max_lines {
                lines.pop_front();
            }
            lines.iter().cloned().collect::<Vec<_>>().join("\r\n")
        };
        let _ = fs::write(&self.path, body + "\r\n");
    }

    #[cfg(windows)]
    fn snapshot(&self) -> String {
        self.lines
            .lock()
            .expect("log")
            .iter()
            .cloned()
            .collect::<Vec<_>>()
            .join("\r\n")
    }
}

fn exe_dir() -> PathBuf {
    std::env::current_exe()
        .ok()
        .and_then(|path| path.parent().map(Path::to_path_buf))
        .unwrap_or_else(|| PathBuf::from("."))
}

fn stamp() -> String {
    #[cfg(windows)]
    {
        unsafe {
            let mut time = std::mem::zeroed();
            windows_sys::Win32::System::SystemInformation::GetLocalTime(&mut time);
            return format!(
                "{:02}:{:02}:{:02}",
                time.wHour, time.wMinute, time.wSecond
            );
        }
    }
    #[cfg(not(windows))]
    {
        let secs = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|value| value.as_secs() % 86_400)
            .unwrap_or(0);
        format!("{:02}:{:02}:{:02}", secs / 3600, (secs / 60) % 60, secs % 60)
    }
}

fn complain(text: &str) {
    eprintln!("{text}");
    #[cfg(windows)]
    unsafe {
        windows_sys::Win32::UI::WindowsAndMessaging::MessageBoxW(
            std::ptr::null_mut(),
            wide(text).as_ptr(),
            wide("WinAgent").as_ptr(),
            windows_sys::Win32::UI::WindowsAndMessaging::MB_OK
                | windows_sys::Win32::UI::WindowsAndMessaging::MB_ICONERROR,
        );
    }
}

fn start_taskbar(listen: &str, terminal: bool) {
    #[cfg(windows)]
    {
        SHOW_LOG.store(terminal, Ordering::Relaxed);
        *LISTEN_TEXT.lock().expect("listen") = listen.to_owned();
        thread::Builder::new()
            .name("winagent-window".to_owned())
            .spawn(taskbar_thread)
            .expect("启动任务栏窗口失败");
    }
    #[cfg(not(windows))]
    {
        let _ = (listen, terminal);
    }
}

#[cfg(windows)]
static SHOW_LOG: AtomicBool = AtomicBool::new(false);
#[cfg(windows)]
static LISTEN_TEXT: Mutex<String> = Mutex::new(String::new());
#[cfg(windows)]
static EDIT_HWND: std::sync::atomic::AtomicPtr<std::ffi::c_void> =
    std::sync::atomic::AtomicPtr::new(std::ptr::null_mut());

#[cfg(windows)]
fn taskbar_thread() {
    use windows_sys::Win32::Foundation::{HWND, LPARAM, LRESULT, RECT, WPARAM};
    use windows_sys::Win32::Graphics::Gdi::{GetStockObject, DEFAULT_GUI_FONT};
    use windows_sys::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows_sys::Win32::UI::WindowsAndMessaging::*;

    unsafe extern "system" fn wnd_proc(
        hwnd: HWND,
        msg: u32,
        wparam: WPARAM,
        lparam: LPARAM,
    ) -> LRESULT {
        match msg {
            WM_CREATE => {
                let instance = GetModuleHandleW(std::ptr::null());
                let label = CreateWindowExW(
                    0,
                    wide("STATIC").as_ptr(),
                    wide("WinAgent 正在运行。关闭此窗口即退出。").as_ptr(),
                    WS_CHILD | WS_VISIBLE,
                    12,
                    10,
                    440,
                    22,
                    hwnd,
                    std::ptr::null_mut(),
                    instance,
                    std::ptr::null(),
                );
                let font = GetStockObject(DEFAULT_GUI_FONT);
                if !label.is_null() {
                    SendMessageW(label, WM_SETFONT, font as usize, 1);
                }
                if SHOW_LOG.load(Ordering::Relaxed) {
                    let edit = CreateWindowExW(
                        WS_EX_CLIENTEDGE,
                        wide("EDIT").as_ptr(),
                        wide("").as_ptr(),
                        WS_CHILD
                            | WS_VISIBLE
                            | WS_VSCROLL
                            | ES_MULTILINE as u32
                            | ES_AUTOVSCROLL as u32
                            | ES_READONLY as u32,
                        12,
                        36,
                        430,
                        200,
                        hwnd,
                        std::ptr::null_mut(),
                        instance,
                        std::ptr::null(),
                    );
                    if !edit.is_null() {
                        SendMessageW(edit, WM_SETFONT, font as usize, 1);
                        EDIT_HWND.store(edit as *mut std::ffi::c_void, Ordering::Relaxed);
                    }
                }
                SetTimer(hwnd, 1, 400, None);
                0
            }
            WM_TIMER => {
                refresh_log_view();
                0
            }
            WM_SIZE => {
                let packed = lparam as u32;
                let width = (packed & 0xFFFF) as i32;
                let height = ((packed >> 16) & 0xFFFF) as i32;
                let edit = EDIT_HWND.load(Ordering::Relaxed) as HWND;
                if !edit.is_null() && width > 24 && height > 48 {
                    MoveWindow(edit, 12, 36, width - 24, height - 48, 1);
                }
                0
            }
            WM_CLOSE => {
                SHUTDOWN.store(true, Ordering::Relaxed);
                DestroyWindow(hwnd);
                0
            }
            WM_DESTROY => {
                SHUTDOWN.store(true, Ordering::Relaxed);
                PostQuitMessage(0);
                0
            }
            _ => DefWindowProcW(hwnd, msg, wparam, lparam),
        }
    }

    unsafe {
        let instance = GetModuleHandleW(std::ptr::null());
        let class_name = wide("WinAgentWindow");
        let icon = LoadIconW(std::ptr::null_mut(), IDI_APPLICATION);
        let window_class = WNDCLASSEXW {
            cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
            style: CS_HREDRAW | CS_VREDRAW,
            lpfnWndProc: Some(wnd_proc),
            cbClsExtra: 0,
            cbWndExtra: 0,
            hInstance: instance,
            hIcon: icon,
            hCursor: LoadCursorW(std::ptr::null_mut(), IDC_ARROW),
            hbrBackground: 16 as _,
            lpszMenuName: std::ptr::null(),
            lpszClassName: class_name.as_ptr(),
            hIconSm: icon,
        };
        if RegisterClassExW(&window_class) == 0 {
            return;
        }
        let show_log = SHOW_LOG.load(Ordering::Relaxed);
        let width = 460;
        let height = if show_log { 280 } else { 120 };
        let mut work: RECT = std::mem::zeroed();
        let (x, y) = if SystemParametersInfoW(
            SPI_GETWORKAREA,
            0,
            &mut work as *mut RECT as *mut _,
            0,
        ) != 0
        {
            (work.right - width - 16, work.bottom - height - 16)
        } else {
            (CW_USEDEFAULT, CW_USEDEFAULT)
        };
        let listen = LISTEN_TEXT.lock().expect("listen").clone();
        let title = wide(&format!("WinAgent  {listen}"));
        let hwnd = CreateWindowExW(
            WS_EX_APPWINDOW,
            class_name.as_ptr(),
            title.as_ptr(),
            WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX,
            x,
            y,
            width,
            height,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            instance,
            std::ptr::null(),
        );
        if hwnd.is_null() {
            return;
        }
        ShowWindow(hwnd, SW_SHOW);
        let mut message = std::mem::zeroed();
        while GetMessageW(&mut message, std::ptr::null_mut(), 0, 0) > 0 {
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
    }
}

#[cfg(windows)]
fn refresh_log_view() {
    use windows_sys::Win32::Foundation::HWND;
    use windows_sys::Win32::UI::WindowsAndMessaging::SetWindowTextW;

    if !SHOW_LOG.load(Ordering::Relaxed) {
        return;
    }
    let edit = EDIT_HWND.load(Ordering::Relaxed) as HWND;
    if edit.is_null() {
        return;
    }
    let Some(hub) = LOG_HUB.get() else {
        return;
    };
    let text = hub.snapshot();
    let mut last = LAST_VIEW.lock().expect("view");
    if *last == text {
        return;
    }
    *last = text.clone();
    unsafe {
        SetWindowTextW(edit, wide(&text).as_ptr());
    }
}

#[cfg(windows)]
static LAST_VIEW: Mutex<String> = Mutex::new(String::new());

#[cfg(windows)]
fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain(std::iter::once(0)).collect()
}
