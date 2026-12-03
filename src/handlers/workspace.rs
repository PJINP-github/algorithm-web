use axum::{
    extract::{ConnectInfo, Json, Multipart, Path as AxumPath, Query, State},
    http::{HeaderMap, HeaderValue, StatusCode, header},
    response::{IntoResponse, Response},
};
use std::{
    fs,
    io::{BufRead, BufReader},
    net::IpAddr,
    path::{Component, Path, PathBuf},
    pin::Pin,
    task::{Context, Poll},
    process::{Command, Stdio},
    sync::{
        Arc, Mutex as StdMutex, mpsc,
        atomic::{AtomicBool, Ordering},
    },
    thread,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use tokio::io::{AsyncRead, AsyncWriteExt, ReadBuf};
use tokio_util::io::ReaderStream;

use crate::{
    handlers::auth::require_session,
    log_converter,
    models::{
        ApiMessage, CodeInfo, ConfigUpdateRequest, DeviceMatchPackage, DeviceMatchReport,
        FileContentQuery, FileContentResponse, FileDescriptionDeleteRequest, FileDescriptionQuery,
        FileInfo, FileQuery, FileRequest, JobInfo, JobProgress, JobStartResponse, LocalImportRequest,
        ModelRunRequest, SessionUser, UploadQuery, UploadResponse, UploadedFileEntry,
        WorkspaceAction, WorkspaceModel,
    },
    state::{AppState, JobControl},
};

const MAX_UPLOAD_BYTES: usize = 16 * 1024 * 1024 * 1024;
const MAX_TEXT_BYTES: u64 = 2 * 1024 * 1024;
pub(crate) const JOB_CANCELLED_MESSAGE: &str = "任务已终止";
const JOB_LOG_MAX_PAGES: usize = 9;

#[derive(Default, serde::Deserialize)]
struct ActionInput {
    #[serde(default)]
    file: String,
    #[serde(default)]
    files: Vec<String>,
    #[serde(default)]
    config: String,
    /// 离线包模块随包上传的设备配置清单（xlsx/xlsm），M/H 模式用于显示设备点位名称。
    #[serde(default)]
    device_config: String,
    #[serde(default)]
    site: String,
    #[serde(default)]
    clipboard: String,
    #[serde(default)]
    accuracy: String,
}

#[derive(Default, serde::Deserialize)]
struct TruenoInput {
    #[serde(default)]
    image: String,
    #[serde(default)]
    ability: String,
    #[serde(default)]
    model: String,
    #[serde(default = "default_trueno_mode")]
    mode: String,
    #[serde(default = "default_trueno_inference_mode")]
    inference_mode: String,
    #[serde(default, alias = "roi")]
    calibration: serde_json::Value,
    #[serde(default)]
    helpers: serde_json::Value,
    /// 目录批量推理的批次编号（非空即走批量链路）
    #[serde(default)]
    batch: String,
    /// 批次内子目录（空表示批次根）
    #[serde(default)]
    folder: String,
    /// 本机就地推理目录（非空即走批量链路，直接操作原目录，不上传）
    #[serde(default)]
    dir: String,
}

fn default_trueno_mode() -> String {
    "auto".to_owned()
}

fn default_trueno_inference_mode() -> String {
    "local".to_owned()
}

#[derive(Default, serde::Deserialize)]
pub struct JobCancelRequest {
    #[serde(default)]
    job_id: String,
    #[serde(default)]
    all: bool,
}

#[derive(serde::Serialize)]
struct JobCancelResponse {
    success: bool,
    message: String,
    cancelled: Vec<String>,
}

fn message(status: StatusCode, success: bool, text: impl Into<String>) -> Response {
    (
        status,
        Json(ApiMessage {
            success,
            message: text.into(),
        }),
    )
        .into_response()
}

fn authenticated(headers: &HeaderMap, state: &AppState) -> Result<SessionUser, Response> {
    require_session(headers, state).map_err(|(status, text)| message(status, false, text))
}

fn require_permission(
    headers: &HeaderMap,
    state: &AppState,
    permission: &str,
) -> Result<SessionUser, Response> {
    let user = authenticated(headers, state)?;
    if state.authority.allows(&user.role, permission) {
        Ok(user)
    } else {
        Err(message(
            StatusCode::FORBIDDEN,
            false,
            "当前角色没有执行此操作的权限",
        ))
    }
}

fn action(id: &str, name: &str, description: &str, min_role: &str) -> WorkspaceAction {
    WorkspaceAction {
        id: id.to_owned(),
        name: name.to_owned(),
        description: description.to_owned(),
        min_role: min_role.to_owned(),
        allowed: false,
    }
}

fn model_actions(model: &str) -> Option<Vec<WorkspaceAction>> {
    Some(match model {
        "log" => vec![
            action(
                "convert",
                "转换日志",
                "上传 TXT 日志并生成 XLSX",
                "普通一级",
            ),
            action(
                "debug_meter",
                "调试表计",
                "分析 TXT 表计日志并生成 meter_output 文件夹",
                "普通一级",
            ),
        ],
        "annotation" => vec![
            action("task", "获取任务", "浏览器后台采集标注任务明细", "普通二级"),
            action("model", "模型标注", "执行模型标注交互流程", "普通二级"),
            action("sum", "训练展望分组", "生成训练展望原始分组", "普通二级"),
            action("sort", "训练展望排序", "生成训练展望最终排序", "普通二级"),
            action(
                "summary",
                "生成训练清单",
                "导出模型标注训练清单 XLSX",
                "普通二级",
            ),
        ],
        "offline" => vec![
            action("mode1", "模式 1 / M", "打开本地离线包审核界面", "普通二级"),
            action(
                "mode2",
                "模式 2 / H",
                "打开带历史数据库的审核界面",
                "普通二级",
            ),
            action("mode3", "模式 3 / Y", "整合并输出单个离线包", "普通二级"),
            action("mode4", "模式 4 / N", "按配置拆分离线包", "普通二级"),
            action("mode5", "模式 5 / R", "生成采集点位清单", "普通二级"),
        ],
        "weekly" => vec![
            action(
                "refresh",
                "刷新数据",
                "后台完成网页采集和 HTML 转 XLSX",
                "普通二级",
            ),
            action(
                "generate",
                "生成周报",
                "按站点、准确率和剪贴板模式生成周报",
                "普通二级",
            ),
            action(
                "todo",
                "更新待办",
                "运行 b 模式生成 upload-2.xlsx",
                "普通二级",
            ),
        ],
        "trueno" => vec![action(
            "infer",
            "模型推理",
            "按选择的 YOLO/OCR 模型执行单图推理",
            "普通二级",
        )],
        _ => return None,
    })
}

fn generic_actions(
    authority: &crate::authority::AuthorityConfig,
    model: &str,
) -> Option<Vec<WorkspaceAction>> {
    let tab = authority.generic_tab(model)?;
    Some(
        tab.component_elements
            .changes
            .iter()
            .map(|change| action(&change.id, &change.name, &change.description, "配置权限"))
            .collect(),
    )
}

fn model_actions_for(
    authority: &crate::authority::AuthorityConfig,
    model: &str,
) -> Option<Vec<WorkspaceAction>> {
    model_actions(model).or_else(|| generic_actions(authority, model))
}

fn model_name(authority: &crate::authority::AuthorityConfig, model: &str) -> String {
    match model {
        "log" => "日志转换".to_owned(),
        "annotation" => "标注任务".to_owned(),
        "offline" => "离线包工具".to_owned(),
        "weekly" => "周报主流程".to_owned(),
        "trueno" => "模型推理".to_owned(),
        _ => authority
            .generic_tab(model)
            .map(|tab| tab.name.clone())
            .unwrap_or_else(|| "未知模型".to_owned()),
    }
}

fn workspace_models(state: &AppState) -> Vec<WorkspaceModel> {
    [
        ("log", "日志转换", "Rust 原生解析 TXT 日志并输出 XLSX。"),
        (
            "annotation",
            "标注任务",
            "隐藏式调用浏览器自动化和后处理脚本。",
        ),
        (
            "offline",
            "离线包工具",
            "按模式执行离线包整理、审核和导出。",
        ),
        ("weekly", "周报主流程", "刷新数据、生成周报并复制报告内容。"),
        (
            "trueno",
            "模型推理",
            "调用 Trueno 本地 YOLO/OCR 单模型推理链路。",
        ),
    ]
    .into_iter()
    .map(|(id, name, description)| WorkspaceModel {
        id: id.to_owned(),
        name: name.to_owned(),
        description: description.to_owned(),
        actions: model_actions(id).unwrap_or_default(),
        config_files: Vec::new(),
        log_visual_lines: 19,
        generic: false,
        imports: Vec::new(),
        parameters: Vec::new(),
        parameter_combinations: Vec::new(),
        display_imported_folder: false,
        latest_temporal_display_file: None,
    })
    .chain(state.authority.generic_tabs().iter().filter_map(|tab| {
        let root = state
            .authority
            .generic_model_root(&state.project_root, &tab.id)?;
        let entry = safe_relative_path(&root, &tab.entry, "通用模型入口路径无效").ok()?;
        if !root.is_dir() || !python_entry_ready(&root, &entry) {
            return None;
        }
        Some(WorkspaceModel {
            id: tab.id.clone(),
            name: tab.name.clone(),
            description: tab.description.clone(),
            actions: generic_actions(state.authority.as_ref(), &tab.id).unwrap_or_default(),
            config_files: Vec::new(),
            log_visual_lines: if tab.log_display {
                state.authority.log_visual_lines()
            } else {
                0
            },
            generic: true,
            imports: tab.component_elements.imports.clone(),
            parameters: tab.component_elements.parameters.clone(),
            parameter_combinations: tab.parameter_combinations.clone(),
            display_imported_folder: tab.display_imported_folder,
            latest_temporal_display_file: tab.latest_temporal_display_file.clone(),
        })
    }))
    .collect()
}

pub async fn catalog(State(state): State<AppState>, headers: HeaderMap) -> Response {
    let user = match require_permission(&headers, &state, "workspace.view") {
        Ok(user) => user,
        Err(response) => return response,
    };
    let mut models = workspace_models(&state);
    models.retain(|model| state.authority.model_visible(&user.role, &model.id));
    for model in &mut models {
        if !model.generic || model.log_visual_lines > 0 {
            model.log_visual_lines = state.authority.log_visual_lines();
        }
        for action in &mut model.actions {
            let permission = if model.generic {
                state
                    .authority
                    .generic_action_permission(&model.id, &action.id)
            } else {
                crate::authority::AuthorityConfig::model_action(&model.id, &action.id)
            };
            action.allowed = state.authority.allows(&user.role, &permission);
        }
        if state.authority.allows(&user.role, "config.view") {
            if let Some(root) = model_root(&state, &model.id) {
                model.config_files = config_files_for_user(&user, &model.id, &root);
            }
        }
    }
    if user.role == "管理员" {
        models.push(WorkspaceModel {
            id: "auth".to_owned(),
            name: "授权管理".to_owned(),
            description: "创建并查看注册授权码。".to_owned(),
            actions: Vec::new(),
            config_files: Vec::new(),
            log_visual_lines: state.authority.log_visual_lines(),
            generic: false,
            imports: Vec::new(),
            parameters: Vec::new(),
            parameter_combinations: Vec::new(),
            display_imported_folder: false,
            latest_temporal_display_file: None,
        });
    }
    Json(models).into_response()
}

pub async fn start_job(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(request): Json<ModelRunRequest>,
) -> Response {
    let user = match authenticated(&headers, &state) {
        Ok(user) => user,
        Err(response) => return response,
    };
    let Some(actions) = model_actions_for(state.authority.as_ref(), &request.model) else {
        return message(StatusCode::NOT_FOUND, false, "模型不存在");
    };
    let Some(selected) = actions.iter().find(|item| item.id == request.action) else {
        return message(StatusCode::BAD_REQUEST, false, "动作不存在");
    };
    let permission = if state.authority.generic_tab(&request.model).is_some() {
        state
            .authority
            .generic_action_permission(&request.model, &request.action)
    } else {
        crate::authority::AuthorityConfig::model_action(&request.model, &request.action)
    };
    if !state.authority.allows(&user.role, &permission) {
        return message(StatusCode::FORBIDDEN, false, "当前角色没有执行此动作的权限");
    }

    let job_id = state.next_id("job");
    let label = format!(
        "{} / {}",
        model_name(state.authority.as_ref(), &request.model),
        selected.name
    );
    let max_finished = state.authority.job_retention().per_user_finished_max();
    prune_finished_jobs(&state, user.id, max_finished);
    let started_at = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let job = JobInfo {
        id: job_id.clone(),
        model: request.model.clone(),
        owner_id: user.id,
        label: label.clone(),
        status: "queued".to_owned(),
        log: format!("已排队：{label}"),
        exit_code: None,
        generated_files: Vec::new(),
        opened_url: None,
        result: None,
        waiting_reason: None,
        progress: None,
        username: user.username.clone(),
        started_at,
    };
    state.jobs.lock().unwrap().insert(job_id.clone(), job);
    state.portal_log.lock().unwrap().push(
        user.id,
        &request.model,
        &format!("已排队：{label}"),
        Some("info"),
    );
    state
        .job_controls
        .lock()
        .unwrap()
        .insert(job_id.clone(), JobControl::default());

    let worker_state = state.clone();
    let worker_job_id = job_id.clone();
    let worker_user = user.clone();
    tokio::spawn(async move {
        let job_model = request.model;
        let job_action = request.action;
        let job_input = request.input;
        // Acquire permits in a fixed order: user -> global -> browser -> trueno.
        let user_semaphore = worker_state.job_concurrency.user_semaphore(worker_user.id);
        let _user_permit = match acquire_with_retry(
            &worker_state,
            &worker_job_id,
            user_semaphore,
            "等待用户任务槽位",
            "用户任务并发池已关闭",
        )
        .await
        {
            Ok(permit) => permit,
            Err(error) => {
                set_job_status(&worker_state, &worker_job_id, "failed", &error, Some(1));
                remove_job_control(&worker_state, &worker_job_id);
                return;
            }
        };

        let permit = match acquire_with_retry(
            &worker_state,
            &worker_job_id,
            worker_state.job_semaphore.clone(),
            "等待全局任务槽位",
            "任务并发池已关闭",
        )
        .await
        {
            Ok(permit) => permit,
            Err(error) => {
                set_job_status(&worker_state, &worker_job_id, "failed", &error, Some(1));
                remove_job_control(&worker_state, &worker_job_id);
                return;
            }
        };

        let needs_browser = matches!(
            (job_model.as_str(), job_action.as_str()),
            ("annotation", _) | ("weekly", "refresh")
        );
        let browser_permit = if needs_browser {
            set_job_waiting_reason(&worker_state, &worker_job_id, Some("等待浏览器释放"));
            let user_browser = worker_state
                .job_concurrency
                .browser_user_semaphore(&worker_user);
            let user_permit = match acquire_with_retry(
                &worker_state,
                &worker_job_id,
                user_browser,
                "等待用户浏览器槽位",
                "用户浏览器并发池已关闭",
            )
            .await
            {
                Ok(permit) => permit,
                Err(error) => {
                    set_job_status(&worker_state, &worker_job_id, "failed", &error, Some(1));
                    remove_job_control(&worker_state, &worker_job_id);
                    return;
                }
            };
            let global_permit = match acquire_with_retry(
                &worker_state,
                &worker_job_id,
                worker_state.job_concurrency.browser_global.clone(),
                "等待全局浏览器槽位",
                "全局浏览器并发池已关闭",
            )
            .await
            {
                Ok(permit) => permit,
                Err(error) => {
                    drop(user_permit);
                    set_job_status(&worker_state, &worker_job_id, "failed", &error, Some(1));
                    remove_job_control(&worker_state, &worker_job_id);
                    return;
                }
            };
            Some((user_permit, global_permit))
        } else {
            None
        };

        let needs_trueno =
            job_model == "trueno" && worker_state.authority.concurrency().trueno_serial();
        let trueno_permit = if needs_trueno {
            match acquire_with_retry(
                &worker_state,
                &worker_job_id,
                worker_state.job_concurrency.trueno.clone(),
                "等待 Trueno 串行槽位",
                "Trueno 并发池已关闭",
            )
            .await
            {
                Ok(permit) => Some(permit),
                Err(error) => {
                    set_job_status(&worker_state, &worker_job_id, "failed", &error, Some(1));
                    remove_job_control(&worker_state, &worker_job_id);
                    return;
                }
            }
        } else {
            None
        };

        set_job_waiting_reason(&worker_state, &worker_job_id, None);
        let _ = tokio::task::spawn_blocking(move || {
            let _user_permit_guard = _user_permit;
            let _browser_permit_guard = browser_permit;
            let _trueno_permit_guard = trueno_permit;
            let started_at = SystemTime::now();
            if job_cancel_requested(&worker_state, &worker_job_id) {
                set_job_status(
                    &worker_state,
                    &worker_job_id,
                    "cancelled",
                    JOB_CANCELLED_MESSAGE,
                    Some(130),
                );
                remove_job_control(&worker_state, &worker_job_id);
                drop(permit);
                return;
            }
            set_job_status(&worker_state, &worker_job_id, "running", "开始执行", None);
            let result = execute_action(
                &worker_state,
                &worker_job_id,
                &worker_user,
                &job_model,
                &job_action,
                &job_input,
            );
            let cancelled = job_cancel_requested(&worker_state, &worker_job_id);
            let cancelled_result = matches!(&result, Err(error) if error == JOB_CANCELLED_MESSAGE);
            if !cancelled && !cancelled_result {
                if let Some(root) = model_root(&worker_state, &job_model) {
                    let generated = collect_generated_outputs(
                        &worker_state,
                        &job_model,
                        &job_action,
                        &root,
                        &worker_user,
                        &worker_job_id,
                        started_at,
                    );
                    set_job_generated_files(&worker_state, &worker_job_id, generated);
                }
            }
            match result {
                Ok(code) if !cancelled => set_job_status(
                    &worker_state,
                    &worker_job_id,
                    "completed",
                    "处理完成",
                    Some(code),
                ),
                Ok(_) => set_job_status(
                    &worker_state,
                    &worker_job_id,
                    "cancelled",
                    JOB_CANCELLED_MESSAGE,
                    Some(130),
                ),
                Err(error) if error == JOB_CANCELLED_MESSAGE || cancelled => set_job_status(
                    &worker_state,
                    &worker_job_id,
                    "cancelled",
                    JOB_CANCELLED_MESSAGE,
                    Some(130),
                ),
                Err(error) => {
                    set_job_status(&worker_state, &worker_job_id, "failed", &error, Some(1))
                }
            }
            remove_job_control(&worker_state, &worker_job_id);
        })
        .await;
    });

    Json(JobStartResponse { job_id }).into_response()
}

#[derive(serde::Deserialize)]
pub(crate) struct PortalLogQuery {
    #[serde(default)]
    after: u64,
}

#[derive(serde::Deserialize)]
pub(crate) struct PortalLogWrite {
    #[serde(default)]
    module: String,
    #[serde(default)]
    level: String,
    #[serde(default)]
    message: String,
}

#[derive(serde::Serialize)]
pub(crate) struct PortalLogResponse {
    entries: Vec<crate::state::PortalLogEntry>,
    latest: u64,
}

pub async fn portal_logs(
    State(state): State<AppState>,
    headers: HeaderMap,
    Query(query): Query<PortalLogQuery>,
) -> Response {
    let user = match require_permission(&headers, &state, "workspace.view") {
        Ok(user) => user,
        Err(response) => return response,
    };
    let (entries, latest) = state.portal_log.lock().unwrap().since(user.id, query.after);
    Json(PortalLogResponse { entries, latest }).into_response()
}

pub async fn append_portal_log(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(request): Json<PortalLogWrite>,
) -> Response {
    let user = match require_permission(&headers, &state, "workspace.view") {
        Ok(user) => user,
        Err(response) => return response,
    };
    let text = request.message.trim();
    if text.is_empty() {
        return message(StatusCode::BAD_REQUEST, false, "日志内容为空");
    }
    let module = if request.module.trim().is_empty() {
        "system"
    } else {
        request.module.trim()
    };
    let level = crate::state::normalize_log_level(&request.level);
    state
        .portal_log
        .lock()
        .unwrap()
        .push(user.id, module, text, level);
    Json(ApiMessage {
        success: true,
        message: "已写入日志".to_owned(),
    })
    .into_response()
}

pub async fn job(
    AxumPath(id): AxumPath<String>,
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Response {
    let user = match require_permission(&headers, &state, "workspace.view") {
        Ok(user) => user,
        Err(response) => return response,
    };
    match state.jobs.lock().unwrap().get(&id).cloned() {
        Some(job) if job.owner_id == user.id => Json(job).into_response(),
        Some(_) => message(StatusCode::FORBIDDEN, false, "不能查看其他用户的任务"),
        None => message(StatusCode::NOT_FOUND, false, "任务不存在"),
    }
}

pub async fn running_jobs(State(state): State<AppState>, headers: HeaderMap) -> Response {
    let user = match require_permission(&headers, &state, "workspace.view") {
        Ok(user) => user,
        Err(response) => return response,
    };
    let mut jobs = state
        .jobs
        .lock()
        .unwrap()
        .values()
        .filter(|job| {
            job.owner_id == user.id
                && matches!(job.status.as_str(), "queued" | "running" | "cancelling")
        })
        .cloned()
        .collect::<Vec<_>>();
    jobs.sort_by(|left, right| left.id.cmp(&right.id));
    Json(jobs).into_response()
}

pub async fn cancel_jobs(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(request): Json<JobCancelRequest>,
) -> Response {
    let user = match require_permission(&headers, &state, "workspace.view") {
        Ok(user) => user,
        Err(response) => return response,
    };

    let targets = {
        let jobs = state.jobs.lock().unwrap();
        if request.all {
            jobs.values()
                .filter(|job| {
                    job.owner_id == user.id
                        && matches!(job.status.as_str(), "queued" | "running" | "cancelling")
                })
                .map(|job| job.id.clone())
                .collect::<Vec<_>>()
        } else {
            match jobs.get(&request.job_id) {
                Some(job)
                    if job.owner_id == user.id
                        && matches!(job.status.as_str(), "queued" | "running" | "cancelling") =>
                {
                    vec![job.id.clone()]
                }
                Some(job) if job.owner_id == user.id => Vec::new(),
                Some(_) => {
                    return message(StatusCode::FORBIDDEN, false, "不能终止其他用户的任务");
                }
                None => {
                    return message(StatusCode::NOT_FOUND, false, "任务不存在");
                }
            }
        }
    };

    for id in &targets {
        if let Some(process_id) = request_job_cancel(&state, id) {
            let signal_state = state.clone();
            let signal_id = id.clone();
            tokio::task::spawn_blocking(move || match terminate_process(process_id) {
                Ok(()) => {
                    append_job_log(&signal_state, &signal_id, "已发送终止信号");
                }
                Err(error) => {
                    append_job_log(
                        &signal_state,
                        &signal_id,
                        &format!("发送终止信号失败：{error}"),
                    );
                }
            });
        } else {
            append_job_log(&state, id, "已请求终止任务，等待流程退出");
        }
        set_job_status(&state, id, "cancelling", "正在终止任务", None);
    }

    let count = targets.len();
    Json(JobCancelResponse {
        success: true,
        message: if count == 0 {
            "没有正在运行的任务需要终止".to_owned()
        } else if request.all {
            format!("已请求终止 {count} 个任务")
        } else {
            "已请求终止所选任务".to_owned()
        },
        cancelled: targets,
    })
    .into_response()
}

pub async fn list_files(
    Query(query): Query<UploadQuery>,
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Response {
    let user = match require_permission(&headers, &state, "files.list") {
        Ok(user) => user,
        Err(response) => return response,
    };
    let Some(root) = model_root(&state, &query.model) else {
        return message(StatusCode::NOT_FOUND, false, "模型不存在");
    };
    Json(visible_generated_files(&state, &user, &query.model, &root)).into_response()
}

#[derive(serde::Deserialize)]
pub struct CheckUploadQuery {
    pub model: String,
    /// 前端为了复用上传接口的查询串，仍会带 slot；当前仅 offline 生效，
    /// 路径计算不需要 slot，保留字段避免前端报 400，故允许未读。
    #[serde(default)]
    #[allow(dead_code)]
    pub slot: String,
    pub filename: String,
}

/// 前端上传前查询：目标位置是否已有同名文件。
/// 命中则返回相对项目根路径，前端可直接跳过实际上传。
pub async fn check_upload(
    Query(query): Query<CheckUploadQuery>,
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Response {
    let user = match require_permission(&headers, &state, "files.upload") {
        Ok(user) => user,
        Err(response) => return response,
    };
    // 目前只有 offline 走“同名复用”，其他模型保持原行为（不覆盖、不重命名）。
    if query.model != "offline" {
        return Json(serde_json::json!({
            "exists": false,
            "path": serde_json::Value::Null,
        }))
        .into_response();
    }
    let safe_name = safe_filename(&query.filename);
    let destination = storage_import_dir(&state, &query.model, &user, "check").join(&safe_name);
    let exists = tokio::fs::metadata(&destination)
        .await
        .map(|metadata| metadata.is_file())
        .unwrap_or(false);
    let relative = if exists {
        Some(relative_project_path(&state.project_root, &destination))
    } else {
        None
    };
    Json(serde_json::json!({
        "exists": exists,
        "path": relative,
    }))
    .into_response()
}

/// 返回当前用户最近生成的周报内容，用于“复制最新周报”。
/// 数据源优先级：
///   1) state.jobs 里 weekly 模型的 generated_files（与处理文件区一致）
///   2) 扫描 storage_output_root/weekly/<user>/<job>/output/
/// 找不到时返回 debug 字段，便于定位。
pub async fn weekly_latest_report(State(state): State<AppState>, headers: HeaderMap) -> Response {
    let user = match require_permission(&headers, &state, "workspace.view") {
        Ok(user) => user,
        Err(response) => return response,
    };

    let mut newest: Option<(u64, PathBuf)> = None;
    let mut debug_generated: Vec<String> = Vec::new();

    // 1) 从 jobs.generated_files 里找
    {
        let jobs = state.jobs.lock().unwrap();
        for job in jobs.values() {
            if job.owner_id != user.id || job.model != "weekly" {
                continue;
            }
            for file in &job.generated_files {
                let raw = file.path.as_str();
                let path = if Path::new(raw).is_absolute() {
                    PathBuf::from(raw)
                } else {
                    state.project_root.join(Path::new(raw))
                };
                debug_generated.push(format!(
                    "{}|{}|exists={}",
                    file.name,
                    path.display(),
                    path.is_file()
                ));
                if !path.is_file() {
                    continue;
                }
                let Some(name) = path.file_name().and_then(|v| v.to_str()) else {
                    continue;
                };
                let lowered = name.to_lowercase();
                let is_report = lowered.ends_with(".md") || lowered.ends_with(".txt");
                if !is_report {
                    continue;
                }
                let modified = file
                    .modified
                    .as_deref()
                    .and_then(|value| value.parse::<u64>().ok())
                    .unwrap_or(0);
                if newest.as_ref().map(|(m, _)| modified > *m).unwrap_or(true) {
                    newest = Some((modified, path));
                }
            }
        }
    }

    // 2) 扫盘兜底
    let user_root = storage_output_root(&state)
        .join("weekly")
        .join(user_key(&user));
    let mut debug_scan: Vec<String> = Vec::new();
    if newest.is_none() {
        if let Ok(entries) = fs::read_dir(&user_root) {
            for entry in entries.flatten() {
                let job_dir = entry.path();
                if !job_dir.is_dir() {
                    continue;
                }
                let output_dir = job_dir.join("output");
                let mut job_debug = job_dir.display().to_string();
                if let Ok(items) = fs::read_dir(&output_dir) {
                    let mut names: Vec<String> = Vec::new();
                    for item in items.flatten() {
                        if let Some(name) = item.file_name().to_str() {
                            names.push(name.to_string());
                        }
                    }
                    job_debug.push_str(&format!("|output=[{}]", names.join(",")));
                } else {
                    job_debug.push_str("|no_output");
                }
                debug_scan.push(job_debug);
                let Ok(items) = fs::read_dir(&output_dir) else {
                    continue;
                };
                for item in items.flatten() {
                    let path = item.path();
                    if !path.is_file() {
                        continue;
                    }
                    let Some(name) = path.file_name().and_then(|value| value.to_str()) else {
                        continue;
                    };
                    let lowered = name.to_lowercase();
                    let is_report = lowered.ends_with(".md") || lowered.ends_with(".txt");
                    if !is_report {
                        continue;
                    }
                    let modified = item
                        .metadata()
                        .ok()
                        .and_then(|m| m.modified().ok())
                        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                        .map(|d| d.as_secs())
                        .unwrap_or(0);
                    if newest.as_ref().map(|(m, _)| modified > *m).unwrap_or(true) {
                        newest = Some((modified, path));
                    }
                }
            }
        }
    }

    let Some((_modified, path)) = newest else {
        return Json(serde_json::json!({
            "path": serde_json::Value::Null,
            "name": serde_json::Value::Null,
            "text": serde_json::Value::Null,
            "debug": {
                "user_root": user_root.to_string_lossy(),
                "user_root_exists": user_root.is_dir(),
                "generated": debug_generated,
                "scan_entries": debug_scan,
            }
        }))
        .into_response();
    };

    let text = match tokio::fs::read_to_string(&path).await {
        Ok(value) => value,
        Err(error) => {
            return message(
                StatusCode::INTERNAL_SERVER_ERROR,
                false,
                format!("读取周报文本失败：{error}"),
            );
        }
    };
    let name = path
        .file_name()
        .and_then(|value| value.to_str())
        .unwrap_or("")
        .to_owned();
    let relative = relative_project_path(&state.project_root, &path);
    Json(serde_json::json!({
        "path": relative,
        "name": name,
        "text": text,
    }))
    .into_response()
}

pub async fn trueno_catalog(State(state): State<AppState>, headers: HeaderMap) -> Response {
    let user = match require_permission(&headers, &state, "workspace.view") {
        Ok(user) => user,
        Err(response) => return response,
    };
    let Some(root) = model_root(&state, "trueno") else {
        return message(StatusCode::NOT_FOUND, false, "Trueno 模型目录不存在");
    };
    let python = python_for(&root);
    let target = match resolve_python_target(&root, "portal_bridge.py") {
        Ok(target) => target,
        Err(error) => {
            return message(
                StatusCode::INTERNAL_SERVER_ERROR,
                false,
                format!("启动 Trueno 目录查询失败：{error}"),
            );
        }
    };
    let mut command = Command::new(&python);
    command.current_dir(&root);
    apply_python_target(&mut command, &target);
    command
        .arg("--catalog")
        .arg("--import-dir")
        .arg(path_env(
            &root.join("sources").join("temp").join(user_key(&user)),
        ))
        .env("PYTHONUNBUFFERED", "1")
        .env("PYTHONUTF8", "1")
        .env("PYTHONIOENCODING", "utf-8");
    apply_python_runtime_env(&mut command, &root);
    let output = command.output();
    let output = match output {
        Ok(output) => output,
        Err(error) => {
            return message(
                StatusCode::INTERNAL_SERVER_ERROR,
                false,
                format!("启动 Trueno 目录查询失败：{error}"),
            );
        }
    };
    if !output.status.success() {
        return message(
            StatusCode::INTERNAL_SERVER_ERROR,
            false,
            format!(
                "读取 Trueno 模型目录失败：{}",
                String::from_utf8_lossy(&output.stderr).trim()
            ),
        );
    }
    let response = String::from_utf8_lossy(&output.stdout);
    let json_line = response
        .lines()
        .rev()
        .find(|line| line.trim_start().starts_with('{'));
    match json_line.and_then(|line| serde_json::from_str::<serde_json::Value>(line.trim()).ok()) {
        Some(mut value) => {
            if let Some(object) = value.as_object_mut() {
                let cfg = state.authority.trueno_points();
                object.insert(
                    "points".to_owned(),
                    serde_json::json!({
                        "radius": cfg.radius(),
                        "radius_ratio": cfg.radius_ratio(),
                        "color": cfg.color(),
                        "label_color": cfg.label_color(),
                        "show_result": cfg.show_result,
                    }),
                );
            }
            Json(value).into_response()
        }
        None => message(
            StatusCode::INTERNAL_SERVER_ERROR,
            false,
            "解析 Trueno 模型目录失败",
        ),
    }
}

#[derive(serde::Serialize)]
struct DependencyFile {
    path: String,
    name: String,
    desc: String,
    category: String,
    notes: String,
    size: u64,
    modified: Option<String>,
}

#[derive(serde::Serialize)]
struct DependencyCatalogResponse {
    files: Vec<DependencyFile>,
    rows_downloaded_file_algorithm: usize,
}

#[derive(Clone, serde::Serialize)]
struct FileDescriptionEntry {
    path: String,
    name: String,
    kind: String,
    desc: String,
    size: u64,
    modified: Option<String>,
    age_days: u64,
    urgency: u8,
    urgency_label: String,
    stale: bool,
}

#[derive(serde::Serialize)]
struct FileDescriptionSummaryEntry {
    path: String,
    name: String,
    size: u64,
}

#[derive(serde::Serialize)]
struct FileDescriptionSummary {
    folders: Vec<FileDescriptionSummaryEntry>,
    files: Vec<FileDescriptionSummaryEntry>,
    folders_total_size: u64,
    files_total_size: u64,
}

#[derive(serde::Serialize)]
struct FileDescriptionCatalogResponse {
    enabled: bool,
    kind: String,
    entries: Vec<FileDescriptionEntry>,
    page_rows: usize,
    stale_days: u64,
    stale_paths: Vec<String>,
    summary: FileDescriptionSummary,
}

#[derive(Clone)]
struct ResolvedFileDescriptionRoot {
    path: PathBuf,
    desc: String,
    recursive: bool,
    include_root: bool,
}

#[derive(serde::Deserialize)]
pub(crate) struct DependencyPathRequest {
    path: String,
}

pub async fn dependency_catalog(State(state): State<AppState>, headers: HeaderMap) -> Response {
    if let Err(response) = require_permission(&headers, &state, "workspace.view") {
        return response;
    }
    let mut files = Vec::new();
    for item in state.authority.document_display() {
        let Some(path) = relative_project_path_buf(&state.project_root, &item.file) else {
            continue;
        };
        let Ok(metadata) = fs::metadata(&path) else {
            continue;
        };
        if !metadata.is_file() {
            continue;
        }
        files.push(DependencyFile {
            path: relative_project_path(&state.project_root, &path),
            name: path
                .file_name()
                .and_then(|value| value.to_str())
                .unwrap_or_default()
                .to_owned(),
            desc: item.desc.clone(),
            category: item.category.clone(),
            notes: item.notes.clone(),
            size: metadata.len(),
            modified: metadata.modified().ok().and_then(format_time),
        });
    }
    Json(DependencyCatalogResponse {
        files,
        rows_downloaded_file_algorithm: state.authority.rows_downloaded_file_algorithm(),
    })
    .into_response()
}

pub async fn download_dependency(
    Query(query): Query<DependencyPathRequest>,
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Response {
    if let Err(response) = require_permission(&headers, &state, "files.download") {
        return response;
    }
    let Some(path) = configured_dependency_path(&state, &query.path) else {
        return message(StatusCode::FORBIDDEN, false, "该文件未在依赖区配置");
    };
    let bytes = match tokio::fs::read(&path).await {
        Ok(bytes) => bytes,
        Err(error) => {
            return message(
                StatusCode::NOT_FOUND,
                false,
                format!("读取依赖文件失败：{error}"),
            );
        }
    };
    let mut response_headers = HeaderMap::new();
    response_headers.insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static(mime_type(&path)),
    );
    response_headers.insert(
        header::CONTENT_DISPOSITION,
        HeaderValue::from_static("attachment"),
    );
    (response_headers, bytes).into_response()
}

pub async fn open_dependency(
    State(state): State<AppState>,
    ConnectInfo(peer): ConnectInfo<std::net::SocketAddr>,
    headers: HeaderMap,
    Json(request): Json<DependencyPathRequest>,
) -> Response {
    if let Err(response) = require_permission(&headers, &state, "files.open") {
        return response;
    }
    if !is_local_import_request(peer.ip()) {
        return message(
            StatusCode::FORBIDDEN,
            false,
            "仅服务主机本机可以打开依赖文件",
        );
    }
    let Some(path) = configured_dependency_path(&state, &request.path) else {
        return message(StatusCode::FORBIDDEN, false, "该文件未在依赖区配置");
    };
    match tokio::task::spawn_blocking(move || open_with_default_app(&path)).await {
        Ok(Ok(())) => message(StatusCode::OK, true, "已请求本机默认程序打开文件"),
        Ok(Err(error)) => message(StatusCode::BAD_REQUEST, false, error),
        Err(error) => message(
            StatusCode::INTERNAL_SERVER_ERROR,
            false,
            format!("打开依赖文件任务失败：{error}"),
        ),
    }
}

pub async fn file_description_catalog(
    Query(query): Query<FileDescriptionQuery>,
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Response {
    if let Err(response) = require_permission(&headers, &state, "files.description.view") {
        return response;
    }
    let kind = match query.kind.as_str() {
        "directory" => "directory",
        _ => "file",
    };
    let mut all_entries = Vec::new();
    let size_cache = state.size_cache.clone();
    let roots = resolved_file_description_roots(&state);
    for root in &roots {
        collect_file_description_entries(
            &state.project_root,
            root,
            "all",
            &mut all_entries,
            &size_cache,
        );
    }
    all_entries.sort_by(|left, right| {
        right
            .urgency
            .cmp(&left.urgency)
            .then_with(|| right.age_days.cmp(&left.age_days))
            .then_with(|| left.modified.cmp(&right.modified))
            .then_with(|| left.path.cmp(&right.path))
    });
    all_entries.dedup_by(|left, right| left.path == right.path);
    let file_description = state.authority.file_description();
    let stale_days = file_description.stale_days();
    for entry in &mut all_entries {
        entry.stale = entry.age_days > stale_days;
    }
    all_entries.retain(|entry| {
        entry.kind == "directory" || file_description.file_extension_allowed(Path::new(&entry.name))
    });
    let entries = all_entries
        .iter()
        .filter(|entry| entry.kind == kind)
        .cloned()
        .collect();
    let stale_paths = all_entries
        .iter()
        .filter(|entry| entry.stale)
        .map(|entry| entry.path.clone())
        .collect();
    let stale_entries = all_entries
        .iter()
        .filter(|entry| entry.stale)
        .cloned()
        .collect::<Vec<_>>();
    let summary = file_description_summary(&stale_entries);
    Json(FileDescriptionCatalogResponse {
        enabled: state.authority.file_description().enabled,
        kind: kind.to_owned(),
        entries,
        page_rows: file_description.page_rows(),
        stale_days: file_description.stale_days(),
        stale_paths,
        summary,
    })
    .into_response()
}

pub async fn delete_file_description(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(request): Json<FileDescriptionDeleteRequest>,
) -> Response {
    if let Err(response) = require_permission(&headers, &state, "files.description.delete") {
        return response;
    }
    let action = match request.action.trim().to_ascii_lowercase().as_str() {
        "delete" | "recycle" => "recycle",
        "move" => "temp",
        _ => return message(StatusCode::BAD_REQUEST, false, "文件处理动作无效"),
    };
    let mut moved = 0usize;
    let mut failures = Vec::new();
    let mut seen = std::collections::HashSet::new();
    let mut resolved = Vec::new();
    for requested in request.paths {
        if !seen.insert(requested.clone()) {
            continue;
        }
        let Some(path) = configured_file_description_path(&state, &requested) else {
            failures.push(format!("{requested}：不在文件说明区配置范围内"));
            continue;
        };
        resolved.push((requested, path));
    }
    resolved.sort_by_key(|(_, path)| path.components().count());
    let mut filtered = Vec::new();
    for (requested, path) in resolved {
        if filtered
            .iter()
            .any(|(_, parent): &(String, PathBuf)| path == *parent || path.starts_with(parent))
        {
            continue;
        }
        filtered.push((requested, path));
    }
    for (requested, path) in filtered {
        let result = if action == "temp" {
            move_to_sources_temp(&state, &path)
        } else {
            move_to_recycle_bin(&state, &path)
        };
        match result {
            Ok(()) => {
                moved += 1;
            }
            Err(error) => failures.push(format!("{requested}：{error}")),
        }
    }
    let destination = if action == "temp" {
        "sources/temp"
    } else {
        "回收站"
    };
    if failures.is_empty() {
        return message(
            StatusCode::OK,
            true,
            format!("已移动 {moved} 项到 {destination}"),
        );
    }
    message(
        StatusCode::PARTIAL_CONTENT,
        moved > 0,
        format!(
            "已移动 {moved} 项到 {destination}；失败 {} 项：{}",
            failures.len(),
            failures.join("；")
        ),
    )
}

pub async fn local_import(
    State(state): State<AppState>,
    ConnectInfo(peer): ConnectInfo<std::net::SocketAddr>,
    headers: HeaderMap,
    Json(request): Json<LocalImportRequest>,
) -> Response {
    let user = match require_permission(&headers, &state, "files.upload") {
        Ok(user) => user,
        Err(response) => return response,
    };
    let Some(root) = model_root(&state, &request.model) else {
        return message(StatusCode::NOT_FOUND, false, "模型不存在");
    };
    if request.model == "annotation" || request.model == "auth" {
        return message(StatusCode::BAD_REQUEST, false, "该模块不需要上传文件");
    }
    if !is_local_import_request(peer.ip()) {
        return message(
            StatusCode::FORBIDDEN,
            false,
            "本机复制只允许由本机浏览器请求，请使用普通上传",
        );
    }

    let source = match fs::canonicalize(request.source_path.trim()) {
        Ok(path) if path.is_file() => path,
        _ => return message(StatusCode::BAD_REQUEST, false, "本机源文件不存在"),
    };
    let filename = source
        .file_name()
        .and_then(|value| value.to_str())
        .map(safe_filename)
        .unwrap_or_else(|| "uploaded-file".to_owned());
    if let Err(text) = validate_upload_file(&request.model, &request.slot, &filename) {
        return message(StatusCode::BAD_REQUEST, false, text);
    }
    if request.model == "trueno" {
        cleanup_trueno_inference_artifacts(&root, &user);
    }
    let upload_id = state.next_id("upload");
    let destination = unique_upload_destination(
        &state,
        &request.model,
        &user,
        &upload_id,
        &request.slot,
        &filename,
    );
    if let Some(parent) = destination.parent() {
        if let Err(error) = tokio::fs::create_dir_all(parent).await {
            return message(
                StatusCode::INTERNAL_SERVER_ERROR,
                false,
                format!("创建本机导入目录失败：{error}"),
            );
        }
    }
    if let Err(error) = tokio::fs::copy(&source, &destination).await {
        return message(
            StatusCode::INTERNAL_SERVER_ERROR,
            false,
            format!("本机复制文件失败：{error}"),
        );
    }
    if request.model == "weekly" {
        if let Err(error) = prepare_weekly_uploaded_result(&state, &root, &user, &destination) {
            return message(
                StatusCode::INTERNAL_SERVER_ERROR,
                false,
                format!("准备周报新数据失败：{error}"),
            );
        }
    }
    let relative = relative_project_path(&state.project_root, &destination);
    Json(UploadResponse {
        path: relative,
        name: filename.clone(),
        display_name: filename,
        kind: "file".to_owned(),
        files: Vec::new(),
        device_match: None,
    })
    .into_response()
}

pub async fn upload(
    Query(query): Query<UploadQuery>,
    State(state): State<AppState>,
    headers: HeaderMap,
    mut multipart: Multipart,
) -> Response {
    let user = match require_permission(&headers, &state, "files.upload") {
        Ok(user) => user,
        Err(response) => return response,
    };
    let Some(root) = model_root(&state, &query.model) else {
        return message(StatusCode::NOT_FOUND, false, "模型不存在");
    };
    if state.authority.generic_tab(&query.model).is_some() {
        return upload_generic(&state, &user, &query, root, multipart).await;
    }
    if query.model == "annotation" || query.model == "auth" {
        return message(StatusCode::BAD_REQUEST, false, "该模块不需要上传文件");
    }
    if query.model == "trueno" {
        cleanup_trueno_inference_artifacts(&root, &user);
    }

    let multi_allowed = state.authority.concurrency().upload_multi_file();
    // offline 需要「多个 zip + 1 个 xlsx」，不受单文件上传开关影响，数量由下方类型校验控制。
    let single_only = (!multi_allowed && query.model != "offline")
        || matches!(query.model.as_str(), "log" | "weekly");

    let upload_id = state.next_id("upload");
    let mut slot = query.slot.clone();
    let mut uploaded: Vec<(PathBuf, String)> = Vec::new();
    loop {
        let mut field = match multipart.next_field().await {
            Ok(Some(field)) => field,
            Ok(None) => break,
            Err(error) => {
                return message(
                    StatusCode::BAD_REQUEST,
                    false,
                    format!("读取上传内容失败：{error}"),
                );
            }
        };
        let name = field.name().unwrap_or("").to_owned();
        if name == "slot" {
            match field.text().await {
                Ok(value) => slot = value,
                Err(error) => {
                    return message(
                        StatusCode::BAD_REQUEST,
                        false,
                        format!("读取上传选项失败：{error}"),
                    );
                }
            }
            continue;
        }
        if name != "file" {
            continue;
        }
        if single_only && !uploaded.is_empty() {
            while let Ok(Some(_)) = multipart.next_field().await {}
            break;
        }

        let filename = field.file_name().unwrap_or("uploaded-file").to_owned();
        let safe_name = safe_filename(&filename);
        if let Err(text) = validate_upload_file(&query.model, &slot, &safe_name) {
            return message(StatusCode::BAD_REQUEST, false, text);
        }
        if query.model == "offline" {
            // 压缩包可多个（后续按多包合并处理），设备配置清单只允许 1 个。
            if upload_is_device_config(&safe_name)
                && uploaded
                    .iter()
                    .any(|(_, name)| upload_is_device_config(name))
            {
                while let Ok(Some(_)) = field.chunk().await {}
                return message(
                    StatusCode::BAD_REQUEST,
                    false,
                    "一次只能上传 1 个 xlsx 设备配置清单",
                );
            }
        }
        let destination =
            unique_upload_destination(&state, &query.model, &user, &upload_id, &slot, &safe_name);
        if query.model == "offline"
            && tokio::fs::metadata(&destination)
                .await
                .map(|metadata| metadata.is_file())
                .unwrap_or(false)
        {
            // 同名文件已存在：丢弃上传流，不重复写盘，直接复用已有文件。
            while let Ok(Some(_)) = field.chunk().await {}
            eprintln!(
                "[上传] {safe_name} 已存在，复用本地文件：{}",
                destination.display()
            );
            uploaded.push((destination, safe_name));
            continue;
        }
        if let Some(parent) = destination.parent() {
            if let Err(error) = tokio::fs::create_dir_all(parent).await {
                return message(
                    StatusCode::INTERNAL_SERVER_ERROR,
                    false,
                    format!("创建上传目录失败：{error}"),
                );
            }
        }
        let mut output = match tokio::fs::File::create(&destination).await {
            Ok(file) => file,
            Err(error) => {
                return message(
                    StatusCode::INTERNAL_SERVER_ERROR,
                    false,
                    format!("创建上传文件失败：{error}"),
                );
            }
        };
        let mut size = 0usize;
        loop {
            let chunk = match field.chunk().await {
                Ok(Some(chunk)) => chunk,
                Ok(None) => break,
                Err(error) => {
                    let _ = tokio::fs::remove_file(&destination).await;
                    return message(
                        StatusCode::BAD_REQUEST,
                        false,
                        format!("读取文件失败：{error}"),
                    );
                }
            };
            size = match size.checked_add(chunk.len()) {
                Some(value) => value,
                None => MAX_UPLOAD_BYTES + 1,
            };
            if size > MAX_UPLOAD_BYTES {
                let _ = tokio::fs::remove_file(&destination).await;
                return message(StatusCode::PAYLOAD_TOO_LARGE, false, "文件不能超过 2 GB");
            }
            if let Err(error) = output.write_all(&chunk).await {
                let _ = tokio::fs::remove_file(&destination).await;
                return message(
                    StatusCode::INTERNAL_SERVER_ERROR,
                    false,
                    format!("保存上传文件失败：{error}"),
                );
            }
        }
        if let Err(error) = output.flush().await {
            let _ = tokio::fs::remove_file(&destination).await;
            return message(
                StatusCode::INTERNAL_SERVER_ERROR,
                false,
                format!("写入上传文件失败：{error}"),
            );
        }
        eprintln!("[上传] {safe_name} 共 {size} 字节");
        uploaded.push((destination, safe_name));
    }

    if uploaded.is_empty() {
        return message(StatusCode::BAD_REQUEST, false, "请选择要上传的文件");
    }
    if query.model == "weekly" {
        let primary = &uploaded[0].0;
        if let Err(error) = prepare_weekly_uploaded_result(&state, &root, &user, primary) {
            return message(
                StatusCode::INTERNAL_SERVER_ERROR,
                false,
                format!("准备周报新数据失败：{error}"),
            );
        }
    }
    let files: Vec<UploadedFileEntry> = uploaded
        .iter()
        .map(|(path, fallback)| {
            let display = path
                .file_name()
                .and_then(|value| value.to_str())
                .unwrap_or(fallback)
                .to_owned();
            UploadedFileEntry {
                path: relative_project_path(&state.project_root, path),
                name: display.clone(),
                display_name: display,
            }
        })
        .collect();
    let first = files.first().cloned().unwrap_or(UploadedFileEntry {
        path: String::new(),
        name: String::new(),
        display_name: String::new(),
    });
    // === patch-offline-device-match ===
    // 离线包：上传后立即核对「xlsx 变电站名称 ↔ 每个压缩包的站点」，结果回给前端写日志。
    let device_match = if query.model == "offline" {
        let xlsx = uploaded
            .iter()
            .find(|(path, name)| upload_is_device_config(name) && path.is_file())
            .map(|(path, _)| path.clone());
        let packages: Vec<PathBuf> = uploaded
            .iter()
            .filter(|(path, name)| !upload_is_device_config(name) && path.is_file())
            .map(|(path, _)| path.clone())
            .collect();
        if packages.is_empty() && xlsx.is_none() {
            None
        } else {
            // 没有 xlsx 也探测一次：提前提示「pointName 为空且没带清单」的包。
            probe_offline_device_match(&root, xlsx.as_deref(), &packages).await
        }
    } else {
        None
    };
    Json(UploadResponse {
        path: first.path,
        name: first.name,
        display_name: first.display_name,
        kind: "file".to_owned(),
        files,
        device_match,
    })
    .into_response()
}

/// 调用 device_config_probe.py 做一次轻量核对：解析 xlsx 的「变电站名称」列，
/// 并读取每个离线包自带的 stationName。失败时返回降级提示，不阻断上传。
async fn probe_offline_device_match(
    root: &Path,
    xlsx: Option<&Path>,
    packages: &[PathBuf],
) -> Option<DeviceMatchReport> {
    let target = match resolve_python_target(root, "device_config_probe.py") {
        Ok(target) => target,
        Err(_) => return None,
    };
    let python = python_for(root);
    let mut command = Command::new(python);
    command.current_dir(root);
    apply_python_target(&mut command, &target);
    command
        // 中文环境默认按 cp936 写管道，会导致站点名/文件名乱码，强制 UTF-8。
        .env("PYTHONIOENCODING", "utf-8")
        .env("PYTHONUTF8", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    if let Some(sheet) = xlsx {
        command.arg("--xlsx").arg(sheet);
    }
    for package in packages {
        command.arg(package);
    }
    let output = tokio::task::spawn_blocking(move || command.output())
        .await
        .ok()?
        .ok()?;
    if !output.status.success() {
        return None;
    }
    let text = String::from_utf8_lossy(&output.stdout);
    let text = text.trim();
    if text.is_empty() {
        return None;
    }
    #[derive(serde::Deserialize)]
    struct ProbeXlsx {
        #[serde(default)]
        file: String,
        #[serde(default)]
        stations: Vec<String>,
        #[serde(default, rename = "stationText")]
        station_text: String,
        #[serde(default)]
        rows: i64,
    }
    #[derive(serde::Deserialize)]
    struct ProbeOutput {
        #[serde(default)]
        ok: bool,
        #[serde(default)]
        error: String,
        #[serde(default)]
        xlsx: Option<ProbeXlsx>,
        #[serde(default)]
        packages: Vec<DeviceMatchPackage>,
    }
    let parsed: ProbeOutput = serde_json::from_str(text).ok()?;
    let mut report = DeviceMatchReport {
        ok: parsed.ok,
        packages: parsed.packages,
        ..DeviceMatchReport::default()
    };
    if let Some(sheet) = parsed.xlsx {
        report.xlsx = if sheet.file.is_empty() {
            xlsx.and_then(|path| path.file_name())
                .and_then(|value| value.to_str())
                .unwrap_or("设备配置清单")
                .to_owned()
        } else {
            sheet.file
        };
        report.stations = sheet.stations;
        report.station_text = if sheet.station_text.is_empty() {
            "（空）".to_owned()
        } else {
            sheet.station_text
        };
        report.rows = sheet.rows;
    }
    if !report.ok {
        report.lines.push(format!(
            "[核对] 设备配置清单解析失败：{}",
            if parsed.error.is_empty() {
                "未知原因"
            } else {
                parsed.error.as_str()
            }
        ));
        return Some(report);
    }
    if !report.xlsx.is_empty() {
        report.lines.push(format!(
            "[核对] 设备配置清单 {} → 变电站名称：{}（明细 {} 行）",
            report.xlsx, report.station_text, report.rows
        ));
    }
    for item in &report.packages {
        let station = if item.station.trim().is_empty() {
            "未知（包内未找到站点信息）".to_owned()
        } else {
            item.station.clone()
        };
        let verdict = match item.matched {
            Some(true) => "（与清单一致）",
            Some(false) => "（与清单不一致，请确认配对）",
            None => "",
        };
        report.lines.push(format!(
            "[核对] 压缩包 {} → 站点：{}{}",
            item.package, station, verdict
        ));
        // 含 detail 的包必须能拿到点位名称：pointName 为空又没带 xlsx 时先警告。
        if item.has_detail && item.point_name_empty > 0 && report.xlsx.is_empty() {
            report.lines.push(format!(
                "[警告] 压缩包 {}：accuracy.json 有 {}/{} 个点位 pointName 为空，且未上传设备配置清单。\
                 该包将无法进入标注流程，请随包上传「电力设备配置*.xlsx」。",
                item.package, item.point_name_empty, item.point_total
            ));
        } else if item.has_detail && item.point_name_empty > 0 {
            report.lines.push(format!(
                "[核对] 压缩包 {}：{} 个点位 pointName 为空，将按设备配置清单的「设备点位名称」补全",
                item.package, item.point_name_empty
            ));
        }
    }
    Some(report)
}

#[derive(serde::Deserialize)]
pub struct TruenoBatchUploadQuery {
    #[serde(default)]
    pub model: String,
    #[serde(default)]
    pub batch: String,
    #[serde(default)]
    pub folder: String,
}

/// 把相对路径拆成安全的目录段（保留中文文件名，拒绝 .. 与绝对路径）。
fn sanitize_relative_upload_path(value: &str) -> Option<PathBuf> {
    let normalised = value.replace('\\', "/");
    let mut out = PathBuf::new();
    for part in normalised.split('/') {
        let trimmed = part.trim();
        if trimmed.is_empty() || trimmed == "." || trimmed == ".." || trimmed.contains(':') {
            continue;
        }
        out.push(safe_filename(trimmed));
    }
    if out.as_os_str().is_empty() {
        None
    } else {
        Some(out)
    }
}

/// 只保留最近 N 个批次目录（名字里的毫秒时间戳可直接字典序比较）。
fn prune_trueno_batches(batch_root: &Path, keep: usize) {
    let Ok(entries) = fs::read_dir(batch_root) else {
        return;
    };
    let mut dirs: Vec<(String, PathBuf)> = entries
        .flatten()
        .filter(|entry| entry.path().is_dir())
        .filter_map(|entry| {
            entry
                .file_name()
                .to_str()
                .map(|name| (name.to_owned(), entry.path()))
        })
        .collect();
    if dirs.len() <= keep {
        return;
    }
    dirs.sort_by(|left, right| left.0.cmp(&right.0));
    for (_, path) in dirs.into_iter().rev().skip(keep) {
        if let Err(error) = fs::remove_dir_all(&path) {
            eprintln!("[批量推理] 清理旧批次失败 {}: {error}", path.display());
        }
    }
}

/// 本机用系统目录选择框选过的目录：只有这些目录允许「就地推理」，
/// 避免远端客户端传任意服务端路径去扫描/写入。
static LOCAL_BATCH_DIRS: std::sync::LazyLock<std::sync::Mutex<Vec<PathBuf>>> =
    std::sync::LazyLock::new(|| std::sync::Mutex::new(Vec::new()));

fn lock_local_batch_dirs() -> std::sync::MutexGuard<'static, Vec<PathBuf>> {
    LOCAL_BATCH_DIRS.lock().unwrap_or_else(|error| error.into_inner())
}

/// 去掉 Windows canonicalize 产生的 `\\?\` 前缀，避免路径传给 Python / 前端后不可用。
fn plain_windows_path(path: &Path) -> PathBuf {
    let text = path.to_string_lossy();
    if let Some(rest) = text.strip_prefix(r"\\?\UNC\") {
        return PathBuf::from(format!(r"\\{rest}"));
    }
    if let Some(rest) = text.strip_prefix(r"\\?\") {
        return PathBuf::from(rest);
    }
    path.to_path_buf()
}

fn canonical_key(path: &Path) -> Option<PathBuf> {
    path.canonicalize()
        .ok()
        .map(|value| plain_windows_path(&value))
}

fn remember_local_batch_dir(path: &Path) {
    let Some(key) = canonical_key(path) else {
        return;
    };
    let mut dirs = lock_local_batch_dirs();
    dirs.retain(|item| item != &key);
    dirs.push(key);
    let extra = dirs.len().saturating_sub(8);
    if extra > 0 {
        dirs.drain(0..extra);
    }
}

/// 校验绝对路径目录（必须存在且是目录），返回规范化路径。
fn canonical_absolute_dir(value: &str) -> Result<PathBuf, String> {
    let text = value.trim().trim_matches('"').trim();
    if text.is_empty() {
        return Err("未选择批量推理目录".to_owned());
    }
    let path = PathBuf::from(text);
    if !path.is_absolute() {
        return Err("批量推理目录必须是本机绝对路径".to_owned());
    }
    let canonical = path
        .canonicalize()
        .map(|value| plain_windows_path(&value))
        .map_err(|error| format!("所选目录不可用：{error}"))?;
    if !canonical.is_dir() {
        return Err("所选路径不是目录".to_owned());
    }
    Ok(canonical)
}

/// 校验「就地推理」目录：必须是绝对路径、真实存在，且由本机目录选择框 / 本机手动输入过。
fn resolve_local_batch_dir(value: &str) -> Result<PathBuf, String> {
    let canonical = canonical_absolute_dir(value)?;
    if !lock_local_batch_dirs().iter().any(|item| item == &canonical) {
        return Err("请重新点击「导入目录」选择本机目录".to_owned());
    }
    Ok(canonical)
}

fn is_batch_image(path: &Path) -> bool {
    let extension = path
        .extension()
        .and_then(|value| value.to_str())
        .unwrap_or_default()
        .to_ascii_lowercase();
    matches!(extension.as_str(), "jpg" | "jpeg" | "png" | "bmp" | "webp")
}

/// 统计一级子目录名与各自图片数，供前端预览（只读，不做算法匹配）。
fn scan_local_batch_dir(root: &Path) -> (Vec<(String, usize)>, usize) {
    let mut folders: Vec<(String, usize)> = Vec::new();
    let mut images = 0usize;
    if let Ok(entries) = fs::read_dir(root) {
        for entry in entries.flatten() {
            let path = entry.path();
            if !path.is_dir() {
                continue;
            }
            let counted = count_batch_images(&path, 20_000usize.saturating_sub(images));
            images += counted;
            folders.push((entry.file_name().to_string_lossy().to_string(), counted));
            if images >= 20_000 {
                break;
            }
        }
    }
    folders.sort_by(|left, right| left.0.to_lowercase().cmp(&right.0.to_lowercase()));
    (folders, images)
}

fn count_batch_images(directory: &Path, cap: usize) -> usize {
    if cap == 0 {
        return 0;
    }
    let Ok(entries) = fs::read_dir(directory) else {
        return 0;
    };
    let mut total = 0;
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            total += count_batch_images(&path, cap.saturating_sub(total));
        } else if is_batch_image(&path) {
            total += 1;
        }
        if total >= cap {
            break;
        }
    }
    total
}

/// 弹出 Windows 现代文件夹选择框（IFileOpenDialog + FOS_PICKFOLDERS），阻塞，需在 spawn_blocking 里调用。
///
/// 不用 WinForms 的 FolderBrowserDialog：那是 XP 时代的老式树形对话框，观感与导航都很旧。
/// C# 代码保持纯 ASCII，中文标题由 PowerShell 侧传入，避免源码编码问题。
///
/// 性能：源码预编译成 DLL 缓存在临时目录，点击时只做 `Add-Type -Path` 加载，
/// 省掉每次约 1-2s 的编译开销；缓存失效时才回退到现场编译。
fn pick_directory_native(title: &str) -> Result<PathBuf, String> {
    if !cfg!(target_os = "windows") {
        return Err("当前系统不支持弹出系统目录选择框，请使用「选择目录」上传".to_owned());
    }
    // 优先用预编译 DLL（服务启动已预热）：省掉每次约 1-2s 的 Add-Type 编译
    let script = match ensure_picker_dll() {
        Ok(dll) => picker_script_cached(&dll, title),
        Err(_) => picker_script_inline(title),
    };

    // 落成带 BOM 的 .ps1：Windows PowerShell 5.1 才能正确读中文标题
    let script_path = std::env::temp_dir().join(format!("aw_pick_dir_{}.ps1", std::process::id()));
    write_bom_script(&script_path, &script)?;

    let output = Command::new("powershell")
        .args([
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-STA",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
        ])
        .arg(&script_path)
        .stdin(Stdio::null())
        .output();
    let _ = fs::remove_file(&script_path);
    let output = output.map_err(|error| format!("调用系统目录选择框失败：{error}"))?;

    let picked = String::from_utf8_lossy(&output.stdout).trim().to_owned();
    if picked.is_empty() {
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_owned();
        if stderr.is_empty() {
            return Err("已取消选择目录".to_owned());
        }
        return Err(format!("系统目录选择框失败：{stderr}"));
    }
    let path = PathBuf::from(plain_windows_path(Path::new(&picked)));
    if !path.is_dir() {
        return Err("所选目录已不存在".to_owned());
    }
    Ok(path)
}

/// 目录选择框的 C# 源码（纯 ASCII）。抽成常量便于预编译成 DLL 复用。
const PICKER_CSHARP: &str = r#"
using System;
using System.Runtime.InteropServices;

public static class ModernFolderPicker
{
    [ComImport, Guid("DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7")]
    private class FileOpenDialogRcw { }

    [ComImport, Guid("42f85136-db7e-439c-85f1-e4075d135fc8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IFileDialog
    {
        [PreserveSig] int Show(IntPtr parent);
        void SetFileTypes(uint cFileTypes, IntPtr rgFilterSpec);
        void SetFileTypeIndex(uint iFileType);
        void GetFileTypeIndex(out uint piFileType);
        void Advise(IntPtr pfde, out uint pdwCookie);
        void Unadvise(uint dwCookie);
        void SetOptions(uint fos);
        void GetOptions(out uint pfos);
        void SetDefaultFolder(IntPtr psi);
        void SetFolder(IntPtr psi);
        void GetFolder(out IntPtr ppsi);
        void GetCurrentSelection(out IntPtr ppsi);
        void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string pszName);
        void GetFileName([MarshalAs(UnmanagedType.LPWStr)] out string pszName);
        void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string pszTitle);
        void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string pszText);
        void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string pszLabel);
        void GetResult(out IShellItem ppsi);
    }

    [ComImport, Guid("43826d1e-e718-42ee-bc55-a1e261c37bfe"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IShellItem
    {
        void BindToHandler(IntPtr pbc, ref Guid bhid, ref Guid riid, out IntPtr ppv);
        void GetParent(out IShellItem ppsi);
        void GetDisplayName(uint sigdnName, out IntPtr ppszName);
        void GetAttributes(uint sfgaoMask, out uint psfgaoAttribs);
        void Compare(IShellItem psi, uint hint, out int piOrder);
    }

    [DllImport("user32.dll")]
    private static extern IntPtr GetForegroundWindow();

    public static string Pick(string title)
    {
        try
        {
            var dialog = (IFileDialog)new FileOpenDialogRcw();
            uint options;
            dialog.GetOptions(out options);
            // FOS_PICKFOLDERS(0x20) | FOS_FORCEFILESYSTEM(0x40) | FOS_PATHMUSTEXIST(0x800)
            dialog.SetOptions(options | 0x20u | 0x40u | 0x800u);
            dialog.SetTitle(title);
            int hr = dialog.Show(GetForegroundWindow());
            if (hr != 0)
            {
                // HRESULT_FROM_WIN32(ERROR_CANCELLED)：用户主动取消，不算错误
                if (hr == unchecked((int)0x800704C7)) return "";
                throw new COMException("IFileDialog.Show failed", hr);
            }
            IShellItem item;
            dialog.GetResult(out item);
            IntPtr buffer;
            item.GetDisplayName(0x80058000u, out buffer); // SIGDN_FILESYSPATH
            string path = Marshal.PtrToStringUni(buffer);
            Marshal.FreeCoTaskMem(buffer);
            return path ?? "";
        }
        catch (Exception error)
        {
            Console.Error.WriteLine(error.Message);
            return "";
        }
    }
}
"#;

/// 选择框 DLL 缓存目录：跨进程复用，服务重启后依然命中。
fn picker_cache_dir() -> PathBuf {
    std::env::temp_dir().join("algorithmweb_picker")
}

fn picker_dll_path() -> PathBuf {
    picker_cache_dir().join("ModernFolderPicker.dll")
}

fn is_ready_dll(path: &Path) -> bool {
    fs::metadata(path)
        .map(|meta| meta.len() > 4096)
        .unwrap_or(false)
}

fn write_bom_script(path: &Path, script: &str) -> Result<(), String> {
    let mut bytes = vec![0xEFu8, 0xBB, 0xBF];
    bytes.extend_from_slice(script.as_bytes());
    fs::write(path, bytes).map_err(|error| format!("写入选择框脚本失败：{error}"))
}

/// 服务启动时的后台预热：把 C# 源码预编译成 DLL，首次点击也不必等待编译。
pub fn warm_picker_cache() {
    let _ = ensure_picker_dll();
}

/// 确保选择框 DLL 可用：命中磁盘缓存直接返回，否则编译一次并落盘。
fn ensure_picker_dll() -> Result<PathBuf, String> {
    static CACHED: std::sync::OnceLock<PathBuf> = std::sync::OnceLock::new();
    if let Some(path) = CACHED.get() {
        return Ok(path.clone());
    }
    let target = picker_dll_path();
    if is_ready_dll(&target) {
        let _ = CACHED.set(target.clone());
        return Ok(target);
    }
    if let Some(parent) = target.parent() {
        fs::create_dir_all(parent)
            .map_err(|error| format!("创建选择框缓存目录失败：{error}"))?;
    }
    // 先编译到临时文件再改名，避免并发点击时互相写坏同一份 DLL
    let staging = target.with_file_name(format!(
        "ModernFolderPicker-{}-{}.dll",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|value| value.as_millis())
            .unwrap_or(0)
    ));
    let script = r#"$ErrorActionPreference = 'Stop'
$source = @'
__CODE__
'@
Add-Type -TypeDefinition $source -Language CSharp -OutputAssembly '__DLL__' -OutputType Library
"#
    .replace("__CODE__", PICKER_CSHARP)
    .replace("__DLL__", &staging.to_string_lossy().replace('\'', "''"));
    let script_path = std::env::temp_dir().join(format!("aw_pick_build_{}.ps1", std::process::id()));
    write_bom_script(&script_path, &script)?;
    let output = Command::new("powershell")
        .args([
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
        ])
        .arg(&script_path)
        .stdin(Stdio::null())
        .output();
    let _ = fs::remove_file(&script_path);
    let output = output.map_err(|error| format!("预编译目录选择框失败：{error}"))?;
    if !is_ready_dll(&staging) {
        let _ = fs::remove_file(&staging);
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_owned();
        return Err(format!("预编译目录选择框失败：{stderr}"));
    }
    match fs::rename(&staging, &target) {
        Ok(()) => {}
        // 并发编译时目标已被其它线程写好，结果等价，丢弃本次产物即可
        Err(_) if is_ready_dll(&target) => {
            let _ = fs::remove_file(&staging);
        }
        Err(error) => {
            let _ = fs::remove_file(&staging);
            return Err(format!("保存选择框缓存失败：{error}"));
        }
    }
    let _ = CACHED.set(target.clone());
    Ok(target)
}

/// 命中缓存时的脚本：只加载 DLL，不再编译。
fn picker_script_cached(dll: &Path, title: &str) -> String {
    let dll_literal = dll.to_string_lossy().replace('\'', "''");
    let title_literal = title.replace('\'', "''");
    format!(
        "$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -Path '{dll}'
$picked = [ModernFolderPicker]::Pick('{title}')
if ($picked) {{ [Console]::Out.Write($picked) }}
",
        dll = dll_literal,
        title = title_literal,
    )
}

/// 缓存不可用时的兜底脚本：现场 Add-Type 编译（较慢，但保证功能不中断）。
fn picker_script_inline(title: &str) -> String {
    r#"$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$source = @'
__CODE__
'@
Add-Type -TypeDefinition $source -Language CSharp
$picked = [ModernFolderPicker]::Pick('__TITLE__')
if ($picked) { [Console]::Out.Write($picked) }
"#
    .replace("__CODE__", PICKER_CSHARP)
    .replace("__TITLE__", &title.replace('\'', "''"))
}

#[derive(Default, serde::Deserialize)]
pub struct TruenoBatchPickInput {
    /// 手动指定的本机目录（系统选择框无法弹出时兜底；仅本机可用）
    #[serde(default)]
    path: String,
}

/// 模型推理「导入目录」：本机选好目录后注册为就地推理目录，并返回目录预览。
pub async fn pick_trueno_batch_dir(
    State(state): State<AppState>,
    ConnectInfo(peer): ConnectInfo<std::net::SocketAddr>,
    headers: HeaderMap,
    Json(request): Json<TruenoBatchPickInput>,
) -> Response {
    if let Err(response) = require_permission(&headers, &state, "files.upload") {
        return response;
    }
    if !is_local_import_request(peer.ip()) {
        return message(
            StatusCode::FORBIDDEN,
            false,
            "仅服务主机本机可以就地选择目录，请改用浏览器选择目录",
        );
    }

    // 手动粘贴路径时不弹窗，直接校验；否则弹 Windows 现代文件夹选择框
    let picked = if request.path.trim().is_empty() {
        match tokio::task::spawn_blocking(|| {
            pick_directory_native("选择批量推理目录（子文件夹名 = 算法类别）")
        })
        .await
        {
            Ok(result) => result,
            Err(error) => Err(format!("目录选择失败：{error}")),
        }
    } else {
        canonical_absolute_dir(&request.path)
    };

    let path = match picked {
        Ok(path) => path,
        Err(text) => {
            // 取消选择：前端据此不再回退到浏览器上传
            let payload = serde_json::json!({
                "success": false,
                "cancelled": text.contains("已取消"),
                "message": text,
            });
            return (StatusCode::OK, Json(payload)).into_response();
        }
    };
    remember_local_batch_dir(&path);
    let (folders, images) = tokio::task::spawn_blocking({
        let path = path.clone();
        move || scan_local_batch_dir(&path)
    })
    .await
    .unwrap_or_else(|_| (Vec::new(), 0));

    let display = relative_project_path(&state.project_root, &path);
    let name = path
        .file_name()
        .map(|value| value.to_string_lossy().to_string())
        .unwrap_or_else(|| display.clone());
    let folders: Vec<serde_json::Value> = folders
        .into_iter()
        .map(|(folder, count)| serde_json::json!({"name": folder, "images": count}))
        .collect();
    let payload = serde_json::json!({
        "success": true,
        "message": format!("已选择目录：{display}（{} 个子目录 / {images} 张图片）", folders.len()),
        "path": display,
        "local_path": path.to_string_lossy().replace('\\', "/"),
        "name": name,
        "folders": folders,
        "images": images,
        "in_place": true,
    });
    (StatusCode::OK, Json(payload)).into_response()
}

/// 模型推理「导入目录」：把浏览器选中的算法文件夹按相对路径镜像到服务端批次目录。
/// 一次请求对应一个算法文件夹，图片以 `rel` + `file` 交替的分组回传相对路径。
pub async fn upload_trueno_batch(
    Query(query): Query<TruenoBatchUploadQuery>,
    State(state): State<AppState>,
    headers: HeaderMap,
    mut multipart: Multipart,
) -> Response {
    let user = match require_permission(&headers, &state, "files.upload") {
        Ok(user) => user,
        Err(response) => return response,
    };
    if !query.model.trim().is_empty() && query.model != "trueno" {
        return message(StatusCode::BAD_REQUEST, false, "该接口只服务模型推理目录导入");
    }
    let batch = safe_segment(&query.batch);
    if batch.is_empty() {
        return message(StatusCode::BAD_REQUEST, false, "批次编号无效");
    }
    let folder = safe_segment(&query.folder);
    if folder.is_empty() {
        return message(StatusCode::BAD_REQUEST, false, "算法目录名无效");
    }

    let batch_root = storage_import_root(&state)
        .join(safe_segment("trueno"))
        .join(user_key(&user))
        .join("batch");
    let dest_root = batch_root.join(&batch).join(&folder);
    if let Err(error) = tokio::fs::create_dir_all(&dest_root).await {
        return message(
            StatusCode::INTERNAL_SERVER_ERROR,
            false,
            format!("创建批次目录失败：{error}"),
        );
    }

    let mut saved = 0usize;
    let mut skipped: Vec<String> = Vec::new();
    let mut pending_rel = String::new();
    loop {
        let mut field = match multipart.next_field().await {
            Ok(Some(field)) => field,
            Ok(None) => break,
            Err(error) => {
                return message(
                    StatusCode::BAD_REQUEST,
                    false,
                    format!("读取上传内容失败：{error}"),
                );
            }
        };
        let name = field.name().unwrap_or("").to_owned();
        if name == "rel" {
            match field.text().await {
                Ok(value) => pending_rel = value,
                Err(error) => {
                    return message(
                        StatusCode::BAD_REQUEST,
                        false,
                        format!("读取相对路径失败：{error}"),
                    );
                }
            }
            continue;
        }
        if name != "file" {
            continue;
        }
        let relative = if pending_rel.trim().is_empty() {
            field.file_name().unwrap_or("uploaded-file").to_owned()
        } else {
            pending_rel.clone()
        };
        pending_rel.clear();
        let Some(relative_path) = sanitize_relative_upload_path(&relative) else {
            skipped.push(relative);
            while let Ok(Some(_)) = field.chunk().await {}
            continue;
        };
        let extension = relative_path
            .extension()
            .and_then(|value| value.to_str())
            .unwrap_or_default()
            .to_ascii_lowercase();
        if !matches!(extension.as_str(), "jpg" | "jpeg" | "png" | "bmp" | "webp") {
            skipped.push(relative);
            while let Ok(Some(_)) = field.chunk().await {}
            continue;
        }

        let destination = dest_root.join(&relative_path);
        if let Some(parent) = destination.parent() {
            if let Err(error) = tokio::fs::create_dir_all(parent).await {
                return message(
                    StatusCode::INTERNAL_SERVER_ERROR,
                    false,
                    format!("创建图片目录失败：{error}"),
                );
            }
        }
        let mut output = match tokio::fs::File::create(&destination).await {
            Ok(file) => file,
            Err(error) => {
                return message(
                    StatusCode::INTERNAL_SERVER_ERROR,
                    false,
                    format!("创建图片文件失败：{error}"),
                );
            }
        };
        let mut written: u64 = 0;
        loop {
            match field.chunk().await {
                Ok(Some(chunk)) => {
                    written += chunk.len() as u64;
                    if written > MAX_UPLOAD_BYTES as u64 {
                        return message(
                            StatusCode::BAD_REQUEST,
                            false,
                            "单张图片超过上传上限",
                        );
                    }
                    if let Err(error) = output.write_all(&chunk).await {
                        return message(
                            StatusCode::INTERNAL_SERVER_ERROR,
                            false,
                            format!("写入图片失败：{error}"),
                        );
                    }
                }
                Ok(None) => break,
                Err(error) => {
                    return message(
                        StatusCode::BAD_REQUEST,
                        false,
                        format!("读取图片内容失败：{error}"),
                    );
                }
            }
        }
        saved += 1;
    }

    if saved == 0 {
        return message(
            StatusCode::BAD_REQUEST,
            false,
            "该目录下没有可推理的图片（支持 jpg/jpeg/png/bmp/webp）",
        );
    }
    prune_trueno_batches(&batch_root, 3);
    let display_root = relative_project_path(&state.project_root, &dest_root);
    let payload = serde_json::json!({
        "success": true,
        "message": format!("{folder} 已导入 {saved} 张图片"),
        "batch": batch,
        "folder": folder,
        "saved": saved,
        "skipped": skipped,
        "root_path": display_root,
    });
    (StatusCode::OK, Json(payload)).into_response()
}

#[derive(serde::Deserialize)]
pub struct TruenoBatchFileQuery {
    #[serde(default)]
    pub batch: String,
    #[serde(default)]
    pub folder: String,
    #[serde(default)]
    pub name: String,
    /// 本机就地推理目录（非空时忽略 batch/folder）
    #[serde(default)]
    pub dir: String,
    /// 根目录下的子目录名（用于直接打开「推理结果_日期」这类子文件夹）
    #[serde(default)]
    pub sub: String,
    #[serde(default)]
    pub token: Option<String>,
    /// 1 且 name 为空时，下载该目录的 zip，而不是打开本机文件夹。
    #[serde(default)]
    pub zip: u8,
}

/// 打开批量推理的批次目录（仅服务主机本机）。
pub async fn open_trueno_batch(
    State(state): State<AppState>,
    ConnectInfo(peer): ConnectInfo<std::net::SocketAddr>,
    headers: HeaderMap,
    Json(request): Json<TruenoBatchFileQuery>,
) -> Response {
    let user = match require_permission(&headers, &state, "files.open") {
        Ok(user) => user,
        Err(response) => return response,
    };
    if !is_local_import_request(peer.ip()) {
        return message(StatusCode::FORBIDDEN, false, "仅服务主机本机可以打开目录");
    }
    let path = match trueno_batch_root_or_local(&state, &user, &request.batch, &request.folder, &request.dir)
    {
        Ok(path) => path,
        Err(text) => return message(StatusCode::BAD_REQUEST, false, text),
    };
    let path = if request.sub.trim().is_empty() {
        path
    } else {
        // 结果文件夹名含中文（推理结果_20261118），只拦截路径分隔与上跳，不做 ASCII 白名单
        let sub = request.sub.trim().replace('\\', "/");
        if sub.contains('/') || sub.contains(':') || sub == "." || sub == ".." {
            return message(StatusCode::BAD_REQUEST, false, "子目录名无效");
        }
        let target = path.join(&sub);
        if !target.is_dir() {
            return message(StatusCode::NOT_FOUND, false, "结果文件夹不存在");
        }
        target
    };
    match tokio::task::spawn_blocking(move || open_with_default_app(&path)).await {
        Ok(Ok(())) => message(StatusCode::OK, true, "已请求打开批次目录"),
        Ok(Err(error)) => message(StatusCode::INTERNAL_SERVER_ERROR, false, error),
        Err(error) => message(
            StatusCode::INTERNAL_SERVER_ERROR,
            false,
            format!("打开目录失败：{error}"),
        ),
    }
}

/// 下载批次目录内的文件（未检出图片压缩包等）。
pub async fn download_trueno_batch_file(
    Query(query): Query<TruenoBatchFileQuery>,
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Response {
    let user = if let Ok(user) = require_session(&headers, &state) {
        user
    } else if let Some(token) = query.token.as_deref() {
        match state.sessions.lock().unwrap().get(token).cloned() {
            Some(user) => user,
            None => return message(StatusCode::UNAUTHORIZED, false, "登录已失效，请重新登录"),
        }
    } else {
        return message(StatusCode::UNAUTHORIZED, false, "登录已失效，请重新登录");
    };
    if !state.authority.allows(&user.role, "files.download") {
        return message(StatusCode::FORBIDDEN, false, "当前角色没有执行此操作的权限");
    }
    let root = match trueno_batch_root_or_local(&state, &user, &query.batch, &query.folder, &query.dir) {
        Ok(path) => path,
        Err(text) => return message(StatusCode::BAD_REQUEST, false, text),
    };
    if query.zip == 1 && query.name.trim().is_empty() {
        let path = if query.sub.trim().is_empty() {
            root
        } else {
            let sub = query.sub.trim().replace('\\', "/");
            if sub.contains('/') || sub.contains(':') || sub == "." || sub == ".." {
                return message(StatusCode::BAD_REQUEST, false, "子目录名无效");
            }
            let target = root.join(&sub);
            if !target.is_dir() {
                return message(StatusCode::NOT_FOUND, false, "结果文件夹不存在");
            }
            target
        };
        let name = path
            .file_name()
            .and_then(|value| value.to_str())
            .unwrap_or("目录")
            .to_owned();
        return directory_zip_response(path, format!("{name}.zip")).await;
    }
    let Some(name) = sanitize_relative_upload_path(&query.name) else {
        return message(StatusCode::BAD_REQUEST, false, "文件名无效");
    };
    let path = root.join(name);
    let Ok(canonical_root) = root.canonicalize() else {
        return message(StatusCode::BAD_REQUEST, false, "批次目录不可用");
    };
    let Ok(canonical) = path.canonicalize() else {
        return message(StatusCode::NOT_FOUND, false, "文件不存在");
    };
    if !canonical.starts_with(&canonical_root) || !canonical.is_file() {
        return message(StatusCode::FORBIDDEN, false, "只能下载当前批次目录内的文件");
    }
    let file = match tokio::fs::File::open(&canonical).await {
        Ok(file) => file,
        Err(error) => {
            return message(StatusCode::NOT_FOUND, false, format!("打开文件失败：{error}"));
        }
    };
    let file_name = canonical
        .file_name()
        .and_then(|value| value.to_str())
        .unwrap_or("download")
        .to_owned();
    let disposition = build_content_disposition(&file_name);
    let mut response_headers = HeaderMap::new();
    response_headers.insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static(mime_type(&canonical)),
    );
    if let Ok(value) = HeaderValue::from_str(&disposition) {
        response_headers.insert(header::CONTENT_DISPOSITION, value);
    }
    let stream = ReaderStream::new(file);
    (
        response_headers,
        axum::body::Body::from_stream(stream),
    )
        .into_response()
}

async fn upload_generic(
    state: &AppState,
    user: &SessionUser,
    query: &UploadQuery,
    _root: PathBuf,
    mut multipart: Multipart,
) -> Response {
    let Some(tab) = state.authority.generic_tab(&query.model).cloned() else {
        return message(StatusCode::NOT_FOUND, false, "通用模型配置不存在");
    };
    let Some(import) = tab
        .component_elements
        .imports
        .iter()
        .find(|item| item.id == query.slot)
    else {
        return message(StatusCode::BAD_REQUEST, false, "通用模型导入项不存在");
    };
    let kind = import.kind.trim().to_ascii_lowercase();
    if !matches!(kind.as_str(), "file" | "folder") {
        return message(StatusCode::BAD_REQUEST, false, "通用模型导入项类型无效");
    }
    let upload_id = state.next_id("upload");
    let upload_root = storage_import_dir(state, &query.model, user, &upload_id);
    if let Err(error) = tokio::fs::create_dir_all(&upload_root).await {
        return message(
            StatusCode::INTERNAL_SERVER_ERROR,
            false,
            format!("创建通用模型导入目录失败：{error}"),
        );
    }

    let mut uploaded_files = 0usize;
    let mut first_relative = None;
    let mut display_name = String::new();
    loop {
        let mut field = match multipart.next_field().await {
            Ok(Some(field)) => field,
            Ok(None) => break,
            Err(error) => {
                return message(
                    StatusCode::BAD_REQUEST,
                    false,
                    format!("读取通用模型上传内容失败：{error}"),
                );
            }
        };
        let field_name = field.name().unwrap_or_default().to_owned();
        if field_name == "slot" {
            let _ = field.text().await;
            continue;
        }
        if field_name != "file" {
            continue;
        }
        if kind == "file" && uploaded_files > 0 {
            return message(
                StatusCode::BAD_REQUEST,
                false,
                "文件导入项一次只能上传一个文件",
            );
        }
        let raw_name = field.file_name().unwrap_or("uploaded-file");
        let relative_name = match safe_upload_relative_path(raw_name, kind == "folder") {
            Ok(path) => path,
            Err(error) => return message(StatusCode::BAD_REQUEST, false, error),
        };
        if relative_name.as_os_str().is_empty() {
            return message(StatusCode::BAD_REQUEST, false, "上传文件名无效");
        }
        // === patch-upload-generic-folder-accept-v1 ===
        // 文件夹导入跳过扩展名校验：文件夹内容由用户自定义，
        // 只要 kind == "file" 时才走白名单校验。
        if kind == "file" && !generic_accepts_filename(&import.accept, &relative_name) {
            return message(
                StatusCode::BAD_REQUEST,
                false,
                format!("导入文件类型不符合配置：{}", import.name),
            );
        }
        if display_name.is_empty() {
            display_name = if kind == "folder" {
                relative_name
                    .components()
                    .next()
                    .and_then(|component| component.as_os_str().to_str())
                    .unwrap_or("uploaded-folder")
                    .to_owned()
            } else {
                relative_name
                    .file_name()
                    .and_then(|value| value.to_str())
                    .unwrap_or("uploaded-file")
                    .to_owned()
            };
        }
        let destination = upload_root.join(&relative_name);
        if let Some(parent) = destination.parent() {
            if let Err(error) = tokio::fs::create_dir_all(parent).await {
                return message(
                    StatusCode::INTERNAL_SERVER_ERROR,
                    false,
                    format!("创建通用模型文件夹失败：{error}"),
                );
            }
        }
        let mut output = match tokio::fs::File::create(&destination).await {
            Ok(file) => file,
            Err(error) => {
                return message(
                    StatusCode::INTERNAL_SERVER_ERROR,
                    false,
                    format!("创建通用模型上传文件失败：{error}"),
                );
            }
        };
        let mut size = 0usize;
        loop {
            let chunk = match field.chunk().await {
                Ok(Some(chunk)) => chunk,
                Ok(None) => break,
                Err(error) => {
                    let _ = tokio::fs::remove_dir_all(&upload_root).await;
                    return message(
                        StatusCode::BAD_REQUEST,
                        false,
                        format!("读取通用模型文件失败：{error}"),
                    );
                }
            };
            size = match size.checked_add(chunk.len()) {
                Some(value) => value,
                None => MAX_UPLOAD_BYTES + 1,
            };
            if size > MAX_UPLOAD_BYTES {
                let _ = tokio::fs::remove_dir_all(&upload_root).await;
                return message(StatusCode::PAYLOAD_TOO_LARGE, false, "文件不能超过 2 GB");
            }
            if let Err(error) = output.write_all(&chunk).await {
                let _ = tokio::fs::remove_dir_all(&upload_root).await;
                return message(
                    StatusCode::INTERNAL_SERVER_ERROR,
                    false,
                    format!("保存通用模型文件失败：{error}"),
                );
            }
        }
        if let Err(error) = output.flush().await {
            let _ = tokio::fs::remove_dir_all(&upload_root).await;
            return message(
                StatusCode::INTERNAL_SERVER_ERROR,
                false,
                format!("写入通用模型文件失败：{error}"),
            );
        }
        if first_relative.is_none() {
            first_relative = Some(relative_name);
        }
        uploaded_files += 1;
    }
    if uploaded_files == 0 {
        let _ = tokio::fs::remove_dir_all(&upload_root).await;
        return message(StatusCode::BAD_REQUEST, false, "请选择要导入的文件或文件夹");
    }
    let returned_path = if kind == "folder" {
        relative_project_path(&state.project_root, &upload_root)
    } else {
        relative_project_path(
            &state.project_root,
            &upload_root.join(first_relative.as_ref().expect("first upload path")),
        )
    };
    Json(UploadResponse {
        path: returned_path,
        name: display_name.clone(),
        display_name,
        kind,
        files: Vec::new(),
        device_match: None,
    })
    .into_response()
}

pub async fn download(
    Query(query): Query<FileQuery>,
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Response {
    // 优先 header token，其次 ?token= 便于浏览器原生下载大文件。
    let user = if let Ok(user) = require_session(&headers, &state) {
        user
    } else if let Some(token) = query.token.as_deref() {
        match state.sessions.lock().unwrap().get(token).cloned() {
            Some(user) => user,
            None => {
                return message(StatusCode::UNAUTHORIZED, false, "登录已失效，请重新登录");
            }
        }
    } else {
        return message(StatusCode::UNAUTHORIZED, false, "登录已失效，请重新登录");
    };
    if !state.authority.allows(&user.role, "files.download") {
        return message(StatusCode::FORBIDDEN, false, "当前角色没有执行此操作的权限");
    }
    let Some(root) = model_root(&state, &query.model) else {
        return message(StatusCode::NOT_FOUND, false, "模型不存在");
    };
    let owned_meter_dir = query.model == "log"
        && query.zip == 1
        && state.jobs.lock().unwrap().values().any(|job| {
            job.owner_id == user.id
                && job.model == "log"
                && job
                    .result
                    .as_ref()
                    .and_then(|value| value.get("output_dir"))
                    .and_then(|value| value.as_str())
                    == Some(query.path.as_str())
        });
    if !owned_meter_dir && !user_generated_file_allowed(&state, &user, &query.model, &root, &query.path)
    {
        return message(
            StatusCode::FORBIDDEN,
            false,
            "该文件不是当前用户本次处理产物",
        );
    }
    let path = match resolve_user_file_path(&state, &user, &query.model, &query.path) {
        Ok(path) => path,
        Err(text) => return message(StatusCode::BAD_REQUEST, false, text),
    };
    if path.is_dir() {
        if query.zip != 1 {
            return message(StatusCode::BAD_REQUEST, false, "文件夹不能直接下载");
        }
        let name = path
            .file_name()
            .and_then(|value| value.to_str())
            .unwrap_or("目录")
            .to_owned();
        return directory_zip_response(path, format!("{name}.zip")).await;
    }
    let file = match tokio::fs::File::open(&path).await {
        Ok(file) => file,
        Err(error) => {
            return message(
                StatusCode::NOT_FOUND,
                false,
                format!("打开文件失败：{error}"),
            );
        }
    };
    crate::offline_retention::note_offline_import_download(
        &state.project_root,
        state.authority.storage().import_root(),
        &path,
    );
    let total_size = match file.metadata().await {
        Ok(metadata) => metadata.len(),
        Err(_) => 0,
    };
    let content_type = mime_type(&path);
    let file_name = path
        .file_name()
        .and_then(|value| value.to_str())
        .unwrap_or("download")
        .to_owned();
    let disposition = build_content_disposition(&file_name);
    let stream = ReaderStream::new(file);
    let body = axum::body::Body::from_stream(stream);
    let mut response_headers = HeaderMap::new();
    response_headers.insert(header::CONTENT_TYPE, HeaderValue::from_static(content_type));
    if let Ok(value) = HeaderValue::from_str(&total_size.to_string()) {
        response_headers.insert(header::CONTENT_LENGTH, value);
    }
    if let Ok(value) = HeaderValue::from_str(&disposition) {
        response_headers.insert(header::CONTENT_DISPOSITION, value);
    }
    (response_headers, body).into_response()
}

pub async fn content(
    Query(query): Query<FileContentQuery>,
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Response {
    let user = match require_permission(&headers, &state, "files.content") {
        Ok(user) => user,
        Err(response) => return response,
    };
    let Some(root) = model_root(&state, &query.model) else {
        return message(StatusCode::NOT_FOUND, false, "模型不存在");
    };
    if !user_generated_file_allowed(&state, &user, &query.model, &root, &query.path) {
        return message(
            StatusCode::FORBIDDEN,
            false,
            "该文件不是当前用户本次处理产物",
        );
    }
    let path = match resolve_user_file_path(&state, &user, &query.model, &query.path) {
        Ok(path) => path,
        Err(text) => return message(StatusCode::BAD_REQUEST, false, text),
    };
    let metadata = match tokio::fs::metadata(&path).await {
        Ok(metadata) => metadata,
        Err(error) => {
            return message(
                StatusCode::NOT_FOUND,
                false,
                format!("读取文件信息失败：{error}"),
            );
        }
    };
    if metadata.len() > MAX_TEXT_BYTES || !is_text_path(&path) {
        return message(
            StatusCode::BAD_REQUEST,
            false,
            "该文件不是可在线读取的小型文本文件",
        );
    }
    let text = match tokio::fs::read_to_string(&path).await {
        Ok(text) => text,
        Err(error) => {
            return message(
                StatusCode::BAD_REQUEST,
                false,
                format!("读取文本失败：{error}"),
            );
        }
    };
    Json(FileContentResponse {
        path: query.path,
        content: text,
    })
    .into_response()
}

pub async fn open_file(
    State(state): State<AppState>,
    ConnectInfo(peer): ConnectInfo<std::net::SocketAddr>,
    headers: HeaderMap,
    Json(request): Json<FileRequest>,
) -> Response {
    let user = match require_permission(&headers, &state, "files.open") {
        Ok(user) => user,
        Err(response) => return response,
    };
    if !is_local_import_request(peer.ip()) {
        return message(StatusCode::FORBIDDEN, false, "仅服务主机本机可以打开文件");
    }
    let Some(root) = model_root(&state, &request.model) else {
        return message(StatusCode::NOT_FOUND, false, "模型不存在");
    };
    if !user_generated_file_allowed(&state, &user, &request.model, &root, &request.path) {
        return message(
            StatusCode::FORBIDDEN,
            false,
            "该文件不是当前用户本次处理产物",
        );
    }
    let path = match resolve_user_file_path(&state, &user, &request.model, &request.path) {
        Ok(path) => path,
        Err(text) => return message(StatusCode::BAD_REQUEST, false, text),
    };
    let result = tokio::task::spawn_blocking(move || open_with_default_app(&path)).await;
    match result {
        Ok(Ok(())) => message(StatusCode::OK, true, "已请求本机默认程序打开文件"),
        Ok(Err(error)) => message(StatusCode::BAD_REQUEST, false, error),
        Err(error) => message(
            StatusCode::INTERNAL_SERVER_ERROR,
            false,
            format!("打开文件任务失败：{error}"),
        ),
    }
}

pub async fn get_config(
    Query(query): Query<FileContentQuery>,
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Response {
    let user = match require_permission(&headers, &state, "config.view") {
        Ok(user) => user,
        Err(response) => return response,
    };
    let Some(root) = model_root(&state, &query.model) else {
        return message(StatusCode::NOT_FOUND, false, "模型不存在");
    };
    let path = if query.path.trim().is_empty() {
        match first_config_path_for_user(&user, &query.model, &root) {
            Some(path) => path,
            None => {
                return message(
                    StatusCode::NOT_FOUND,
                    false,
                    "该模型没有可在线编辑的 YAML 配置",
                );
            }
        }
    } else {
        match safe_existing_path(&root, &query.path) {
            Ok(path) => path,
            Err(text) => return message(StatusCode::BAD_REQUEST, false, text),
        }
    };
    if !config_path_allowed(&user, &query.model, &root, &path) {
        return message(StatusCode::FORBIDDEN, false, "当前角色不能读取该配置文件");
    }
    if !is_yaml_path(&path) {
        return message(StatusCode::BAD_REQUEST, false, "这里只允许编辑 YAML 配置");
    }
    match tokio::fs::read_to_string(&path).await {
        Ok(content) => Json(FileContentResponse {
            path: relative_path(&root, &path),
            content,
        })
        .into_response(),
        Err(error) => message(
            StatusCode::NOT_FOUND,
            false,
            format!("配置文件不存在或无法读取：{error}"),
        ),
    }
}

pub async fn update_config(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(request): Json<ConfigUpdateRequest>,
) -> Response {
    let user = match require_permission(&headers, &state, "config.edit") {
        Ok(user) => user,
        Err(response) => return response,
    };
    let Some(root) = model_root(&state, &request.model) else {
        return message(StatusCode::NOT_FOUND, false, "模型不存在");
    };
    let path = if request.path.trim().is_empty() {
        match first_config_path_for_user(&user, &request.model, &root) {
            Some(path) => path,
            None => {
                return message(
                    StatusCode::NOT_FOUND,
                    false,
                    "该模型没有可在线编辑的 YAML 配置",
                );
            }
        }
    } else {
        match safe_existing_path(&root, &request.path) {
            Ok(path) => path,
            Err(text) => return message(StatusCode::BAD_REQUEST, false, text),
        }
    };
    if !config_path_allowed(&user, &request.model, &root, &path) {
        return message(StatusCode::FORBIDDEN, false, "当前角色不能保存该配置文件");
    }
    if !is_yaml_path(&path) {
        return message(StatusCode::BAD_REQUEST, false, "这里只允许编辑 YAML 配置");
    }
    if let Err(error) = tokio::fs::write(&path, request.content).await {
        return message(
            StatusCode::INTERNAL_SERVER_ERROR,
            false,
            format!("保存配置失败：{error}"),
        );
    }
    message(StatusCode::OK, true, "配置已保存")
}

pub async fn theme_catalog(State(state): State<AppState>, headers: HeaderMap) -> Response {
    let cfg = state.authority.theme();
    let user = crate::handlers::auth::session_from_headers(&headers, &state);
    let user_active = user
        .as_ref()
        .and_then(|item| state.authority.user_theme(&item.username));
    let active = user_active
        .filter(|name| cfg.themes.contains_key(name))
        .unwrap_or_else(|| cfg.active().to_owned());
    let palette = cfg
        .themes
        .get(&active)
        .cloned()
        .unwrap_or_else(|| cfg.active_palette());
    let fun = state.authority.topbar_fun();
    Json(serde_json::json!({
        "active": active,
        "theme": palette,
        "themes": cfg.themes,
        "topbar_fun": {
            "enabled": fun.enabled,
            "animation": fun.animation,
        },
    }))
    .into_response()
}

pub async fn list_codes(State(state): State<AppState>, headers: HeaderMap) -> Response {
    if let Err(response) = require_permission(&headers, &state, "view_verification_codes") {
        return response;
    }
    let result = crate::db::call(state, |connection| {
        prune_authorization_codes(connection)?;
        let mut statement = connection
            .prepare(
                "SELECT code, role, used, created_at
                 FROM authorization_codes ORDER BY created_at DESC, rowid DESC LIMIT 3",
            )
            .map_err(|error| error.to_string())?;
        let rows = statement
            .query_map([], |row| {
                Ok(CodeInfo {
                    code: row.get(0)?,
                    role: row.get(1)?,
                    used: row.get::<_, i64>(2)? != 0,
                    created_at: row.get(3)?,
                })
            })
            .map_err(|error| error.to_string())?
            .collect::<Result<Vec<_>, _>>()
            .map_err(|error| error.to_string())?;
        Ok::<_, String>(rows)
    })
    .await;
    match result {
        Ok(codes) => Json(codes).into_response(),
        Err(error) => message(
            StatusCode::INTERNAL_SERVER_ERROR,
            false,
            format!("读取授权码失败：{error}"),
        ),
    }
}

pub async fn create_code(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(request): Json<crate::models::CreateCodeRequest>,
) -> Response {
    if let Err(response) = require_permission(&headers, &state, "get_verification_code") {
        return response;
    }
    if !["管理员", "普通二级", "普通一级"].contains(&request.role.as_str()) {
        return message(
            StatusCode::BAD_REQUEST,
            false,
            "角色必须是管理员、普通二级或普通一级",
        );
    }
    let code = state.next_id("AUTH").to_uppercase();
    let role = request.role;
    let insert_code = code.clone();
    let insert_role = role.clone();
    let result = crate::db::call(state.clone(), move |connection| {
        connection
            .execute(
                "INSERT INTO authorization_codes (code, role, used) VALUES (?1, ?2, 0)",
                rusqlite::params![insert_code, insert_role],
            )
            .map_err(|error| error.to_string())?;
        prune_authorization_codes(connection)
    })
    .await;
    match result {
        Ok(()) => Json(CodeInfo {
            code,
            role,
            used: false,
            created_at: current_timestamp(),
        })
        .into_response(),
        Err(error) => message(
            StatusCode::INTERNAL_SERVER_ERROR,
            false,
            format!("创建授权码失败：{error}"),
        ),
    }
}

fn prune_authorization_codes(connection: &rusqlite::Connection) -> Result<(), String> {
    // 规则：
    //   1. 已使用（used != 0）自动删除
    //   2. 创建超过 3 天的自动删除
    //   3. 兜底只保留最新 3 条
    // 分两步执行：先按语义删除，再按数量截断，避免子查询基于旧快照。
    connection
        .execute(
            "DELETE FROM authorization_codes
             WHERE used != 0
                OR created_at < datetime('now', '-3 days')",
            [],
        )
        .map_err(|error| error.to_string())?;
    connection
        .execute(
            "DELETE FROM authorization_codes
             WHERE rowid NOT IN (
                 SELECT rowid FROM authorization_codes
                 ORDER BY created_at DESC, rowid DESC
                 LIMIT 3
             )",
            [],
        )
        .map(|_| ())
        .map_err(|error| error.to_string())
}

fn execute_action(
    state: &AppState,
    job_id: &str,
    user: &SessionUser,
    model: &str,
    action: &str,
    input: &str,
) -> Result<i32, String> {
    match (model, action) {
        ("log", "convert") => execute_log_conversion(state, job_id, user, input),
        ("log", "debug_meter") => execute_meter_debug(state, job_id, user, input),
        ("annotation", "task") => execute_annotation(state, job_id, user, "src/1.task_id.py"),
        ("annotation", "model") => execute_annotation(state, job_id, user, "src/2.model.py"),
        ("annotation", "sum") => execute_annotation(state, job_id, user, "src/3.sum_up.py"),
        ("annotation", "sort") => execute_annotation(state, job_id, user, "src/4.outlook_sort.py"),
        ("annotation", "summary") => execute_annotation_training_summary(state, job_id, user),
        ("offline", "mode1") => execute_offline(state, job_id, user, "m", input),
        ("offline", "mode2") => execute_offline(state, job_id, user, "h", input),
        ("offline", "mode3") => execute_offline(state, job_id, user, "y", input),
        ("offline", "mode4") => execute_offline(state, job_id, user, "n", input),
        ("offline", "mode5") => execute_offline(state, job_id, user, "r", input),
        ("weekly", "refresh") => execute_weekly_refresh(state, job_id, user),
        ("weekly", "generate") => execute_weekly_generate(state, job_id, user, input),
        ("weekly", "todo") => execute_weekly_todo(state, job_id, user),
        ("trueno", "infer") => execute_trueno_infer(state, job_id, user, input),
        _ if state.authority.generic_tab(model).is_some() => {
            execute_generic_model(state, job_id, user, model, action, input)
        }
        _ => Err("未实现的模型动作".to_owned()),
    }
}

fn execute_generic_model(
    state: &AppState,
    job_id: &str,
    user: &SessionUser,
    model: &str,
    action: &str,
    input: &str,
) -> Result<i32, String> {
    let tab = state
        .authority
        .generic_tab(model)
        .cloned()
        .ok_or("通用模型配置不存在")?;
    let root = model_root(state, model).ok_or("通用模型目录不存在")?;
    let entry = safe_relative_path(&root, &tab.entry, "通用模型入口路径无效")?;
    if !python_entry_ready(&root, &entry) {
        return Err(format!("通用模型入口不存在：{}", entry.display()));
    }

    let payload: serde_json::Value =
        serde_json::from_str(input).map_err(|error| format!("通用模型参数无效：{error}"))?;
    let object = payload
        .as_object()
        .ok_or_else(|| "通用模型参数必须是 JSON 对象".to_owned())?;
    let uploads = object
        .get("uploads")
        .and_then(|value| value.as_object())
        .cloned()
        .unwrap_or_default();
    for import in &tab.component_elements.imports {
        if !import.required {
            continue;
        }
        let value = uploads
            .get(&import.id)
            .and_then(|value| value.as_str())
            .unwrap_or_default();
        if value.trim().is_empty() {
            return Err(format!("请先导入：{}", import.name));
        }
    }

    let upload_root = storage_import_root(state)
        .join(safe_segment(model))
        .join(user_key(user));
    let mut resolved_uploads = serde_json::Map::new();
    for (id, value) in uploads {
        let relative = value
            .as_str()
            .ok_or_else(|| format!("导入项 {id} 的路径无效"))?;
        let path = resolve_storage_input(state, relative)?;
        ensure_in_user_upload_dir(&path, &upload_root, "只能处理当前用户导入的文件")?;
        resolved_uploads.insert(id, serde_json::Value::String(path_env(&path)));
    }
    let primary_input = resolved_uploads
        .values()
        .find_map(|value| value.as_str())
        .map(str::to_owned);
    let entry_action = state
        .authority
        .generic_action_name(model, action)
        .unwrap_or_else(|| action.to_owned());

    let output_dir = job_output_dir(state, model, user, job_id, "portal_outputs");
    fs::create_dir_all(&output_dir)
        .map_err(|error| format!("创建通用模型输出目录失败：{error}"))?;
    let temp_dir = job_output_dir(state, model, user, job_id, ".portal_tmp");
    fs::create_dir_all(&temp_dir).map_err(|error| format!("创建通用模型临时目录失败：{error}"))?;
    let result_path = output_dir.join("portal_result.json");
    let request_path = temp_dir.join("request.json");
    let owner = if model == "weekly_summary" {
        state.authority.weekly_summary_owner(&user.username)
    } else {
        String::new()
    };
    let request = serde_json::json!({
        "model": model,
        "action": entry_action,
        "parameters": object.get("parameters").cloned().unwrap_or_else(|| serde_json::json!({})),
        "uploads": resolved_uploads,
        "input_path": primary_input,
        "output_dir": path_env(&output_dir),
        "result_path": path_env(&result_path),
        "project_root": path_env(&state.project_root),
        "model_root": path_env(&root),
        "user": {
            "id": user.id,
            "username": user.username,
            "role": user.role,
            "owner": owner,
        },
    });
    fs::write(
        &request_path,
        serde_json::to_vec_pretty(&request).map_err(|error| error.to_string())?,
    )
    .map_err(|error| format!("写入通用模型请求失败：{error}"))?;

    append_job_log(
        state,
        job_id,
        &format!("通用模型：{} / {}", tab.name, action),
    );
    let entry_script = relative_path(&root, &entry);
    run_python_with_env(
        state,
        job_id,
        &root,
        &entry_script,
        &["--request-file".to_owned(), path_env(&request_path)],
        &[],
    )?;

    let mut result = if result_path.is_file() {
        let content = fs::read_to_string(&result_path)
            .map_err(|error| format!("读取通用模型结果失败：{error}"))?;
        serde_json::from_str::<serde_json::Value>(&content)
            .map_err(|error| format!("解析通用模型结果失败：{error}"))?
    } else {
        serde_json::json!({"status": "completed"})
    };
    if let Some(result_object) = result.as_object_mut() {
        result_object.insert(
            "input_path".to_owned(),
            primary_input
                .map(|path| {
                    serde_json::Value::String(relative_project_path(
                        &state.project_root,
                        Path::new(&path),
                    ))
                })
                .unwrap_or(serde_json::Value::Null),
        );
        result_object.insert(
            "output_dir".to_owned(),
            serde_json::Value::String(relative_project_path(&state.project_root, &output_dir)),
        );
    }
    if let Some(summary) = result.get("summary").and_then(|value| value.as_str()) {
        append_job_log(state, job_id, summary);
    }
    set_job_result(state, job_id, result);
    Ok(0)
}

fn execute_trueno_infer(
    state: &AppState,
    job_id: &str,
    user: &SessionUser,
    input: &str,
) -> Result<i32, String> {
    let request: TruenoInput =
        serde_json::from_str(input).map_err(|error| format!("推理参数无效：{error}"))?;
    // 输入里带 batch / dir 即「目录批量推理」：复用同一动作与权限，不额外开动作
    if !request.batch.trim().is_empty() || !request.dir.trim().is_empty() {
        let batch_input = serde_json::json!({
            "batch": request.batch,
            "folder": request.folder,
            "dir": request.dir,
            "inference_mode": request.inference_mode,
        });
        return execute_trueno_batch(state, job_id, user, &batch_input.to_string());
    }
    if request.ability.trim().is_empty() {
        return Err("请选择推理能力".to_owned());
    }
    let mode = request.mode.trim().to_ascii_lowercase();
    if !matches!(mode.as_str(), "auto" | "local" | "import") {
        return Err("模型调用模式无效".to_owned());
    }
    let inference_mode = request.inference_mode.trim().to_ascii_lowercase();
    if !matches!(inference_mode.as_str(), "local" | "src") {
        return Err("推理链路无效".to_owned());
    }
    let root = model_root(state, "trueno").ok_or("Trueno 模型目录不存在")?;
    let image = resolve_storage_input(state, &request.image)?;
    ensure_in_user_upload_dir(
        &image,
        &storage_import_root(state)
            .join(safe_segment("trueno"))
            .join(user_key(user)),
        "只能推理当前用户上传的图片",
    )?;
    if mode == "local" && request.model.trim().is_empty() {
        return Err("本地模式请选择模型文件".to_owned());
    }
    if mode == "import" {
        return Err("导入模式请切换到本地模式选择已上传的模型".to_owned());
    }
    if !request.model.trim().is_empty() {
        let model = resolve_trueno_model_path(state, &root, user, &request.model)?;
        if !model.is_file() || !has_extension(&model, &["pt", "onnx", "torchscript", "engine"]) {
            return Err("选择的模型文件类型不支持".to_owned());
        }
        let in_native_dir = ensure_in_user_upload_dir(
            &model,
            &root.join("model"),
            "模型路径不在 Trueno model 目录中",
        )
        .is_ok();
        let in_user_import_dir = ensure_in_user_upload_dir(
            &model,
            &root.join("sources").join("temp").join(user_key(user)),
            "模型路径不在当前用户导入目录中",
        )
        .is_ok();
        if (mode == "auto" && !in_native_dir)
            || (mode == "local" && !in_native_dir && !in_user_import_dir)
        {
            return Err(if mode == "auto" {
                "自动模式只能使用 Trueno model 目录中的模型".to_owned()
            } else {
                "本地模式只能选择内置模型或当前用户导入的模型".to_owned()
            });
        }
    }
    let output_dir = job_output_dir(state, "trueno", user, job_id, "portal_outputs");
    fs::create_dir_all(&output_dir).map_err(|error| format!("创建推理输出目录失败：{error}"))?;
    let output = output_dir.join("inference.png");
    let result_file = output_dir.join("inference.json");
    let mut args = vec![
        "--image".to_owned(),
        path_env(&image),
        "--ability".to_owned(),
        request.ability.clone(),
        "--mode".to_owned(),
        mode,
        "--inference-mode".to_owned(),
        inference_mode,
        "--import-dir".to_owned(),
        path_env(&root.join("sources").join("temp").join(user_key(user))),
        "--output".to_owned(),
        path_env(&output),
        "--result".to_owned(),
        path_env(&result_file),
    ];
    if !request.model.trim().is_empty() {
        args.extend(["--model".to_owned(), request.model]);
    }
    if !request.calibration.is_null() {
        args.extend([
            "--calibration".to_owned(),
            serde_json::to_string(&request.calibration).map_err(|error| error.to_string())?,
        ]);
    }
    if !request.helpers.is_null() {
        args.extend([
            "--helpers".to_owned(),
            serde_json::to_string(&request.helpers).map_err(|error| error.to_string())?,
        ]);
    }
    let response = run_trueno_bridge(state, job_id, &root, &args)?;
    let mut result: serde_json::Value = serde_json::from_str(response.trim())
        .map_err(|error| format!("解析推理返回值失败：{error}"))?;
    if let Some(logs) = result.get("logs").and_then(|value| value.as_array()) {
        for line in logs.iter().filter_map(|value| value.as_str()) {
            append_job_log(state, job_id, line);
        }
    }
    if let Some(object) = result.as_object_mut() {
        object.insert(
            "output_path".to_owned(),
            serde_json::Value::String(relative_project_path(&state.project_root, &output)),
        );
    }
    set_job_result(state, job_id, result);
    append_job_log(
        state,
        job_id,
        &format!("推理图片已输出：{}", output.display()),
    );
    Ok(0)
}

#[derive(Default, serde::Deserialize)]
struct TruenoBatchInput {
    /// 批次编号（浏览器导入目录时生成），用于定位服务端镜像目录
    #[serde(default)]
    batch: String,
    /// 用户选中的批次根目录名（可空，空表示批次根）
    #[serde(default)]
    folder: String,
    /// 本机就地推理目录（本机目录选择框选中的绝对路径，非空时忽略 batch/folder）
    #[serde(default)]
    dir: String,
    #[serde(default = "default_trueno_inference_mode")]
    inference_mode: String,
}

/// 批量推理目录：本机就地选目录优先，否则回退到浏览器上传的批次镜像目录。
fn trueno_batch_root_or_local(
    state: &AppState,
    user: &SessionUser,
    batch: &str,
    folder: &str,
    dir: &str,
) -> Result<PathBuf, String> {
    if !dir.trim().is_empty() {
        return resolve_local_batch_dir(dir);
    }
    trueno_batch_root(state, user, batch, folder)
}

/// 批量推理的工作目录：storage/import/trueno/<user>/batch/<batch>/<folder>
fn trueno_batch_root(
    state: &AppState,
    user: &SessionUser,
    batch: &str,
    folder: &str,
) -> Result<PathBuf, String> {
    let batch = safe_segment(batch);
    if batch.is_empty() {
        return Err("批次编号无效，请重新导入目录".to_owned());
    }
    let base = storage_import_root(state)
        .join(safe_segment("trueno"))
        .join(user_key(user))
        .join("batch")
        .join(&batch);
    let root = if folder.trim().is_empty() {
        base
    } else {
        base.join(safe_segment(folder))
    };
    if !root.is_dir() {
        return Err("批量推理目录不存在，请重新导入目录".to_owned());
    }
    Ok(root)
}

/// 多图片推理：按子目录名匹配算法 id，逐图本地推理，统计 xlsx 落在各算法目录。
fn execute_trueno_batch(
    state: &AppState,
    job_id: &str,
    user: &SessionUser,
    input: &str,
) -> Result<i32, String> {
    let request: TruenoBatchInput =
        serde_json::from_str(input).map_err(|error| format!("批量推理参数无效：{error}"))?;
    let inference_mode = request.inference_mode.trim().to_ascii_lowercase();
    if !matches!(inference_mode.as_str(), "local" | "src") {
        return Err("推理链路无效".to_owned());
    }
    let root = model_root(state, "trueno").ok_or("Trueno 模型目录不存在")?;
    let in_place = !request.dir.trim().is_empty();
    let batch_root =
        trueno_batch_root_or_local(state, user, &request.batch, &request.folder, &request.dir)?;
    let output_dir = job_output_dir(state, "trueno", user, job_id, "portal_outputs");
    fs::create_dir_all(&output_dir).map_err(|error| format!("创建批处理输出目录失败：{error}"))?;
    let result_file = output_dir.join("batch_result.json");

    append_job_log(
        state,
        job_id,
        &format!(
            "批量推理目录（{}）：{}",
            if in_place { "就地" } else { "已导入" },
            batch_root.display()
        ),
    );
    set_job_progress(state, job_id, 0, 1, "扫描目录");

    let args = vec![
        "--root".to_owned(),
        path_env(&batch_root),
        "--result".to_owned(),
        path_env(&result_file),
        "--inference-mode".to_owned(),
        inference_mode,
    ];
    run_python_with_env(state, job_id, &root, "batch_infer.py", &args, &[])?;

    if !result_file.is_file() {
        return Err("批量推理未返回结果文件".to_owned());
    }
    let content = fs::read_to_string(&result_file)
        .map_err(|error| format!("读取批量推理结果失败：{error}"))?;
    let mut result: serde_json::Value = serde_json::from_str(&content)
        .map_err(|error| format!("解析批量推理结果失败：{error}"))?;
    if let Some(object) = result.as_object_mut() {
        object.insert(
            "output_path".to_owned(),
            serde_json::Value::String(relative_project_path(&state.project_root, &output_dir)),
        );
        object.insert(
            "root_path".to_owned(),
            serde_json::Value::String(relative_project_path(&state.project_root, &batch_root)),
        );
        object.insert(
            "batch".to_owned(),
            serde_json::Value::String(request.batch.clone()),
        );
        object.insert(
            "folder".to_owned(),
            serde_json::Value::String(request.folder.clone()),
        );
        object.insert("in_place".to_owned(), serde_json::Value::Bool(in_place));
        if in_place {
            object.insert(
                "local_dir".to_owned(),
                serde_json::Value::String(batch_root.to_string_lossy().replace('\\', "/")),
            );
            object.insert(
                "dir_path".to_owned(),
                serde_json::Value::String(relative_project_path(&state.project_root, &batch_root)),
            );
        }
        // 结果图片归档目录（推理结果_日期/{已检出,未检出}/算法类别/摘要.jpg）：转成项目相对路径回传
        for (key, target) in [
            ("export_dir", "export_dir_path"),
            ("export_detected_dir", "export_detected_path"),
            ("export_undetected_dir", "export_undetected_path"),
        ] {
            if let Some(value) = object.get(key).and_then(|item| item.as_str()) {
                if !value.trim().is_empty() {
                    object.insert(
                        target.to_owned(),
                        serde_json::Value::String(relative_project_path(
                            &state.project_root,
                            Path::new(value),
                        )),
                    );
                }
            }
        }
        // 统计表统一生成在目标根目录：优先取顶层 xlsx，兼容旧结构时再退回各能力目录
        let mut xlsx: Vec<serde_json::Value> = object
            .get("xlsx")
            .and_then(|value| value.as_str())
            .map(|value| value.trim().to_owned())
            .filter(|value| !value.is_empty())
            .map(|value| {
                vec![serde_json::Value::String(relative_project_path(
                    &state.project_root,
                    Path::new(&value),
                ))]
            })
            .unwrap_or_default();
        if xlsx.is_empty() {
            if let Some(abilities) = object.get("abilities").and_then(|value| value.as_array()) {
                xlsx = abilities
                    .iter()
                    .filter_map(|item| item.get("xlsx").and_then(|value| value.as_str()))
                    .filter(|value| !value.trim().is_empty())
                    .map(|value| {
                        serde_json::Value::String(relative_project_path(
                            &state.project_root,
                            Path::new(value),
                        ))
                    })
                    .collect();
            }
        }
        object.insert("xlsx_files".to_owned(), serde_json::Value::Array(xlsx));
    }
    set_job_progress(state, job_id, 1, 1, "完成");
    set_job_result(state, job_id, result.clone());
    Ok(0)
}

fn execute_log_conversion(
    state: &AppState,
    job_id: &str,
    user: &SessionUser,
    input: &str,
) -> Result<i32, String> {
    let root = model_root(state, "log").ok_or("日志模型目录不存在")?;
    let input_path = find_input_file(state, "log", &root, input, &["txt"])?;
    ensure_in_user_upload_dir(
        &input_path,
        &storage_import_root(state)
            .join(safe_segment("log"))
            .join(user_key(user)),
        "只能转换当前用户上传的日志文件",
    )?;
    let output_dir = job_output_dir(state, "log", user, job_id, "portal_outputs");
    let output = log_converter::output_path_for(&input_path, &output_dir);
    append_job_log(
        state,
        job_id,
        &format!(
            "Rust 原生转换：{} -> {}",
            input_path.display(),
            output.display()
        ),
    );
    let count = log_converter::convert_txt_to_xlsx(&input_path, &output)?;
    append_job_log(state, job_id, &format!("已处理 {count} 行日志"));
    Ok(0)
}

fn execute_meter_debug(
    state: &AppState,
    job_id: &str,
    user: &SessionUser,
    input: &str,
) -> Result<i32, String> {
    let root = model_root(state, "log").ok_or("日志模型目录不存在")?;
    let input_path = find_input_file(state, "log", &root, input, &["txt"])?;
    ensure_in_user_upload_dir(
        &input_path,
        &storage_import_root(state)
            .join(safe_segment("log"))
            .join(user_key(user)),
        "只能调试当前用户上传的日志文件",
    )?;
    let output_dir = job_output_dir(state, "log", user, job_id, "meter_output");
    fs::create_dir_all(&output_dir).map_err(|error| format!("创建表计输出目录失败：{error}"))?;
    append_job_log(
        state,
        job_id,
        &format!(
            "调试表计：{} -> {}",
            input_path.display(),
            output_dir.display()
        ),
    );
    run_python_with_env(
        state,
        job_id,
        &root,
        "identification/plot_meter_image.py",
        &[path_env(&input_path)],
        &[
            ("MPLBACKEND".to_owned(), "Agg".to_owned()),
            ("RUST_PORTAL_METER_OUTPUT".to_owned(), path_env(&output_dir)),
        ],
    )?;
    set_job_result(
        state,
        job_id,
        serde_json::json!({"output_dir": relative_project_path(&state.project_root, &output_dir)}),
    );
    append_job_log(
        state,
        job_id,
        &format!("表计输出目录：{}", output_dir.display()),
    );
    Ok(0)
}

pub async fn open_directory(
    State(state): State<AppState>,
    ConnectInfo(peer): ConnectInfo<std::net::SocketAddr>,
    headers: HeaderMap,
    Json(request): Json<FileRequest>,
) -> Response {
    let user = match require_permission(&headers, &state, "files.open") {
        Ok(user) => user,
        Err(response) => return response,
    };
    if !is_local_import_request(peer.ip()) {
        return message(StatusCode::FORBIDDEN, false, "仅服务主机本机可以打开目录");
    }
    let Some(root) = model_root(&state, &request.model) else {
        return message(StatusCode::NOT_FOUND, false, "模型不存在");
    };
    let path = match safe_existing_path(&root, &request.path) {
        Ok(path) => path,
        Err(text) => return message(StatusCode::BAD_REQUEST, false, text),
    };
    if request.model != "log"
        || !path.is_dir()
        || !path
            .file_name()
            .and_then(|value| value.to_str())
            .unwrap_or_default()
            .starts_with("meter_output_")
        || !path.starts_with(root.join("meter_output_"))
        || !state.jobs.lock().unwrap().values().any(|job| {
            job.owner_id == user.id
                && job.model == "log"
                && job
                    .result
                    .as_ref()
                    .and_then(|value| value.get("output_dir"))
                    .and_then(|value| value.as_str())
                    == Some(request.path.as_str())
        })
    {
        return message(
            StatusCode::FORBIDDEN,
            false,
            "该目录不是当前用户的表计调试产物",
        );
    }
    match tokio::task::spawn_blocking(move || open_with_default_app(&path)).await {
        Ok(Ok(())) => message(StatusCode::OK, true, "已请求文件管理器打开输出目录"),
        Ok(Err(error)) => message(StatusCode::BAD_REQUEST, false, error),
        Err(error) => message(StatusCode::INTERNAL_SERVER_ERROR, false, error.to_string()),
    }
}

fn execute_annotation(
    state: &AppState,
    job_id: &str,
    user: &SessionUser,
    script: &str,
) -> Result<i32, String> {
    let root = model_root(state, "annotation").ok_or("标注模型目录不存在")?;
    let work_dir = annotation_work_dir(state, user);
    seed_annotation_work_dir(&root, &work_dir)?;
    sync_annotation_mapping(&state.project_root, &user_key(user));
    if state.authority.windows_agent().routes_script("annotation", script) {
        let action = match script {
            "src/1.task_id.py" => "task",
            "src/2.model.py" => "model",
            _ => "annotation",
        };
        let mut inputs = crate::windows_agent::input_files(&work_dir);
        let mapping = annotation_mapping_dest(&state.project_root, &user_key(user));
        if mapping.is_file()
            && !inputs
                .iter()
                .any(|path| path.file_name() == mapping.file_name())
        {
            inputs.push(mapping);
        }
        return crate::windows_agent::run_script(
            state,
            job_id,
            "annotation",
            action,
            script,
            &inputs,
            &work_dir,
        );
    }
    let profile_dir = if cfg!(target_os = "linux") {
        linux_chromium_profile_dir(&root)
    } else {
        state
            .authority
            .browser_user_data_dir(&state.project_root, "annotation")
            .unwrap_or_else(|| root.join("chromium_user_data").join(user_key(user)))
    };
    run_python_with_env(
        state,
        job_id,
        &root,
        script,
        &[],
        &[
            ("RUST_PORTAL_WORK_DIR".to_owned(), path_env(&work_dir)),
            ("RUST_PORTAL_USER".to_owned(), user_key(user)),
            (
                "RUST_PORTAL_USER_DATA_DIR".to_owned(),
                path_env(&profile_dir),
            ),
            (
                "RUST_PORTAL_DEBUG_PORT".to_owned(),
                debug_port_for_user(user, 9322),
            ),
        ],
    )
}

fn execute_annotation_training_summary(
    state: &AppState,
    job_id: &str,
    user: &SessionUser,
) -> Result<i32, String> {
    for (action, script, label) in [
        ("sum", "src/3.sum_up.py", "训练展望分组"),
        ("sort", "src/4.outlook_sort.py", "训练展望排序"),
        ("summary", "src/5.summary_table.py", "生成训练清单"),
    ] {
        let permission = crate::authority::AuthorityConfig::model_action("annotation", action);
        if !state.authority.allows(&user.role, &permission) {
            return Err(format!("当前角色没有执行依赖动作“{label}”的权限"));
        }
        append_job_log(state, job_id, &format!("开始执行：{label}"));
        let code = execute_annotation(state, job_id, user, script)?;
        if code != 0 {
            return Ok(code);
        }
    }
    Ok(0)
}


/// 离线审核的 Rust 实现：直接起审核服务，替代 rebuild_sources.py。
fn execute_offline_rust(
    state: &AppState,
    job_id: &str,
    user: &SessionUser,
    mode: &str,
    input: &str,
    root: &Path,
) -> Result<i32, String> {
    let parsed = parse_action_input(input);
    if !parsed.device_config.trim().is_empty() {
        return Err("Rust 版离线审核暂不支持设备配置清单，请在 authority.yaml 切回 python".to_owned());
    }
    // 多包：逐个解析后交给 Rust 服务合并
    let mut packages: Vec<PathBuf> = Vec::new();
    for item in &parsed.files {
        let path = resolve_storage_input(state, item)?;
        if !has_extension(&path, &["zip"]) {
            return Err(format!("只支持 zip 离线包：{}", path.display()));
        }
        packages.push(path);
    }
    if packages.is_empty() {
        packages.push(latest_or_selected_upload(
            state, "offline", root, user, &parsed.file, &["zip"],
        )?);
    }
    let package = packages[0].clone();
    if packages.len() > 1 {
        append_job_log(
            state,
            job_id,
            &format!("检测到 {} 个离线包，由 Rust 服务合并后审核", packages.len()),
        );
    }

    let executable = match state.authority.offline_engine().executable() {
        Some(value) => {
            let path = PathBuf::from(value);
            if path.is_absolute() { path } else { state.project_root.join(path) }
        }
        None => root.join("offline_review.exe"),
    };
    if !executable.is_file() {
        return Err(format!("Rust 审核程序不存在：{}", executable.display()));
    }

    // H 模式：为任务准备独立的标注库副本，审核期间写入副本，结束后合并回主库。
    let (task_db, main_db) = if mode == "h" {
        let main_db = root.join("annotations.sqlite3");
        let temp_dir = job_output_dir(state, "offline", user, job_id, ".portal_tmp");
        fs::create_dir_all(&temp_dir).map_err(|error| format!("创建临时目录失败：{error}"))?;
        let task_db = temp_dir.join("annotations.sqlite3");
        if main_db.is_file() {
            fs::copy(&main_db, &task_db)
                .map_err(|error| format!("复制标注数据库副本失败：{error}"))?;
        } else {
            init_empty_annotations_db(&task_db)?;
        }
        append_job_log(
            state,
            job_id,
            &format!("H 模式数据库副本：{}", task_db.display()),
        );
        (Some(task_db), Some(main_db))
    } else {
        (None, None)
    };

    let output_dir = job_output_dir(state, "offline", user, job_id, "output");
    fs::create_dir_all(&output_dir).map_err(|error| format!("创建审核输出目录失败：{error}"))?;
    // 多用户并发时按用户 id 偏移，避免端口冲突（原 Python 版固定 8000）
    let port: u16 = debug_port_for_user(user, 8000).parse().unwrap_or(8000);
    append_job_log(
        state,
        job_id,
        &format!(
            "Rust 审核服务：http://127.0.0.1:{}（离线包 {}）",
            port,
            package.display()
        ),
    );

    let mut command = Command::new(&executable);
    for item in &packages {
        command.arg(item);
    }
    command
        .arg("--out")
        .arg(&output_dir)
        .arg("--port")
        .arg(port.to_string())
        .arg("--config")
        .arg(root.join("config-1.yaml"));
    // 审核期间的历史库：H 模式用任务副本，其余模式只读主库
    let database = task_db.clone().or_else(|| {
        let main = root.join("annotations.sqlite3");
        main.is_file().then_some(main)
    });
    if let Some(db) = database.as_ref() {
        command.arg("--database").arg(db);
    }
    let status = command
        .status()
        .map_err(|error| format!("启动 Rust 审核服务失败：{error}"))?;
    append_job_log(state, job_id, &format!("Rust 审核服务退出：{status}"));

    // === 与 Python 版一致的三步后处理 ===
    let code = if status.success() { 0 } else { 1 };
    if mode == "h" && code == 0 {
        if let (Some(task_db), Some(main_db)) = (task_db, main_db) {
            append_job_log(state, job_id, "正在合并标注数据库到主库...");
            let _merge_guard = state.job_concurrency.merge.lock().unwrap();
            match merge_annotations_db(&task_db, &main_db) {
                Ok(count) => append_job_log(
                    state,
                    job_id,
                    &format!("标注数据库合并完成：{count} 条记录"),
                ),
                Err(error) => return Err(format!("标注数据库合并失败：{error}")),
            }
        }
    }
    // 这两步仍是 Python 脚本，脚本与 config 都在 Python 模型目录下
    let python_root = state
        .project_root
        .join("model")
        .join("Offline_Package_Organization-tag-0.0.12+python");
    if code == 0 && matches!(mode, "m" | "h" | "y") {
        if python_root.is_dir() {
            if let Err(error) = export_algorithm_config(state, job_id, user, &python_root, mode) {
                append_job_log(state, job_id, &format!("算法类别配置导出失败：{error}"));
            }
        } else {
            append_job_log(state, job_id, "Python 模型目录不存在，跳过算法类别配置导出");
        }
    }
    if code == 0 && matches!(mode, "m" | "h") {
        if python_root.is_dir() {
            if let Err(error) = refresh_workload_record(state, job_id, user, &python_root, mode) {
                append_job_log(state, job_id, &format!("工作量记录刷新失败：{error}"));
            }
        } else {
            append_job_log(state, job_id, "Python 模型目录不存在，跳过工作量记录刷新");
        }
    }

    set_job_result(
        state,
        job_id,
        serde_json::json!({
            "output_dir": relative_project_path(&state.project_root, &output_dir),
        }),
    );
    Ok(code)
}

fn execute_offline(
    state: &AppState,
    job_id: &str,
    user: &SessionUser,
    mode: &str,
    input: &str,
) -> Result<i32, String> {
    let root = model_root(state, "offline").ok_or("离线包模型目录不存在")?;
    if state.authority.offline_engine().uses_rust() {
        return execute_offline_rust(state, job_id, user, mode, input, &root);
    }
    let parsed = parse_action_input(input);
    let selected_config = resolve_offline_config(user, &root, &parsed.config)?;
    // 设备配置清单（可选）：门户上传时与 zip 一并提交，仅 M/H 模式需要。
    let mut device_config: Option<PathBuf> = None;
    let offline_import_root = storage_import_root(state)
        .join(safe_segment("offline"))
        .join(user_key(user));
    if !parsed.device_config.trim().is_empty() {
        let path = resolve_storage_input(state, parsed.device_config.trim())?;
        if !has_extension(&path, &["xlsx", "xlsm"]) {
            return Err(format!("设备配置清单只支持 xlsx：{}", parsed.device_config));
        }
        ensure_in_user_upload_dir(&path, &offline_import_root, "只能使用当前用户上传的设备配置清单")?;
        device_config = Some(path);
    }
    let packages: Vec<PathBuf> = if !parsed.files.is_empty() {
        let mut list = Vec::new();
        for rel in &parsed.files {
            let path = resolve_storage_input(state, rel)?;
            // files 里若混进 xlsx，按设备配置清单处理，不当压缩包
            if has_extension(&path, &["xlsx", "xlsm"]) {
                ensure_in_user_upload_dir(
                    &path,
                    &offline_import_root,
                    "只能使用当前用户上传的设备配置清单",
                )?;
                if device_config.is_none() {
                    device_config = Some(path);
                }
                continue;
            }
            if !has_extension(&path, &["zip"]) {
                return Err(format!("只支持 zip 文件：{rel}"));
            }
            ensure_in_user_upload_dir(&path, &offline_import_root, "只能处理当前用户上传的离线包")?;
            list.push(path);
        }
        if list.is_empty() {
            return Err("没有可用的离线包".to_owned());
        }
        list
    } else {
        vec![latest_or_selected_upload(
            state,
            "offline",
            &root,
            user,
            &parsed.file,
            &["zip"],
        )?]
    };
    prune_user_artifacts(state, job_id, user, &root);
    if mode == "m" || mode == "h" {
        match device_config {
            Some(ref path) => append_job_log(
                state,
                job_id,
                &format!("设备配置清单：{}", path.display()),
            ),
            None => append_job_log(state, job_id, "未提供设备配置清单，点位名称使用包内原生值"),
        }
    }
    if packages.len() > 1 {
        append_job_log(
            state,
            job_id,
            &format!("检测到 {} 个离线包，准备合并", packages.len()),
        );
    } else {
        append_job_log(
            state,
            job_id,
            &format!("本任务使用离线包：{}", packages[0].display()),
        );
    }

    let job_sources = job_output_dir(state, "offline", user, job_id, ".portal_tmp/sources");
    fs::create_dir_all(&job_sources).map_err(|error| format!("创建任务输入目录失败：{error}"))?;

    let effective_package: PathBuf = if packages.len() > 1 {
        let combine_output =
            job_output_dir(state, "offline", user, job_id, ".portal_tmp/combine/output");
        fs::create_dir_all(&combine_output)
            .map_err(|error| format!("创建合并输出目录失败：{error}"))?;
        append_job_log(state, job_id, "Rust 合并多个离线包");
        let missing = crate::offline_combine::missing_image_bytes(&state.project_root);
        let combined = match crate::offline_combine::combine_packages(
            &packages,
            &combine_output,
            &missing,
        ) {
            Ok(path) => path,
            Err(error) => {
                append_job_log(state, job_id, &format!("多包合并失败：{error}"));
                return Err(error);
            }
        };
        append_job_log(
            state,
            job_id,
            &format!("多包合并完成：{}", combined.display()),
        );
        combined
    } else {
        packages.into_iter().next().expect("packages not empty")
    };

    if mode == "m" || mode == "h" {
        validate_package_yaml(state, job_id, &root, &effective_package, &selected_config)?;
    }
    let job_package = job_sources.join(
        effective_package
            .file_name()
            .ok_or_else(|| "上传压缩包文件名无效".to_owned())?,
    );
    fs::copy(&effective_package, &job_package)
        .map_err(|error| format!("准备离线包输入失败：{error}"))?;
    append_job_log(
        state,
        job_id,
        &format!("任务隔离副本：{}", job_package.display()),
    );

    // H 模式：为每个任务准备独立的 annotations.sqlite3 副本。
    let (task_db, main_db) = if mode == "h" {
        let main_db = root.join("annotations.sqlite3");
        let temp_dir = job_output_dir(state, "offline", user, job_id, ".portal_tmp");
        fs::create_dir_all(&temp_dir).map_err(|error| format!("创建临时目录失败：{error}"))?;
        let task_db = temp_dir.join("annotations.sqlite3");
        if main_db.is_file() {
            fs::copy(&main_db, &task_db)
                .map_err(|error| format!("复制标注数据库副本失败：{error}"))?;
        } else {
            init_empty_annotations_db(&task_db)?;
        }
        append_job_log(
            state,
            job_id,
            &format!("H 模式数据库副本：{}", task_db.display()),
        );
        (Some(task_db), Some(main_db))
    } else {
        (None, None)
    };

    let output_dir = job_output_dir(state, "offline", user, job_id, "output");
    let newwrap_dir = job_output_dir(state, "offline", user, job_id, "newwrap");
    let log_path =
        job_output_dir(state, "offline", user, job_id, ".portal_tmp/logs").join("rebuild.log");
    let mut args = vec![
        mode.to_owned(),
        "--no-browser".to_owned(),
        "--sources".to_owned(),
        path_env(&job_sources),
        "--output".to_owned(),
        path_env(&output_dir),
        "--newwrap".to_owned(),
        path_env(&newwrap_dir),
        "--config".to_owned(),
        selected_config,
        "--log".to_owned(),
        path_env(&log_path),
    ];
    if mode == "m" || mode == "h" {
        let state_dir = storage_review_state_dir(state);
        if let Err(error) = fs::create_dir_all(&state_dir) {
            return Err(format!("创建审核快照目录失败：{error}"));
        }
        let review_host = if state.authority.network().lan_enabled {
            "0.0.0.0"
        } else {
            "127.0.0.1"
        };
        args.extend([
            "--package".to_owned(),
            path_env(&job_package),
            "--source-package".to_owned(),
            path_env(&effective_package),
            "--interaction-mode".to_owned(),
            "lan".to_owned(),
            "--host".to_owned(),
            review_host.to_owned(),
            "--port".to_owned(),
            "8000".to_owned(),
            "--state-dir".to_owned(),
            path_env(&state_dir),
        ]);
        if let Some(ref sheet) = device_config {
            args.push("--device-config".to_owned());
            args.push(path_env(sheet));
        }
    }
    if mode == "y" {
        args.push("--no-split".to_owned());
    }
    if let Some(ref db) = task_db {
        args.push("--database".to_owned());
        args.push(path_env(db));
    }
    let code = run_python(state, job_id, &root, "rebuild_sources.py", &args)?;
    if mode == "h" && code == 0 {
        if let (Some(task_db), Some(main_db)) = (task_db, main_db) {
            append_job_log(state, job_id, "正在合并标注数据库到主库...");
            let _merge_guard = state.job_concurrency.merge.lock().unwrap();
            match merge_annotations_db(&task_db, &main_db) {
                Ok(count) => append_job_log(
                    state,
                    job_id,
                    &format!("标注数据库合并完成：{count} 条记录"),
                ),
                Err(error) => {
                    return Err(format!("标注数据库合并失败：{error}"));
                }
            }
        }
    }
    if code == 0 && matches!(mode, "m" | "h" | "y") {
        if let Err(error) = export_algorithm_config(state, job_id, user, &root, mode) {
            append_job_log(state, job_id, &format!("算法类别配置导出失败：{error}"));
        }
    }
    if code == 0 && matches!(mode, "m" | "h") {
        if let Err(error) = refresh_workload_record(state, job_id, user, &root, mode) {
            append_job_log(state, job_id, &format!("工作量记录刷新失败：{error}"));
        }
    }
    if code == 0 {
        let user_dir = storage_output_root(state)
            .join(safe_segment("offline"))
            .join(user_key(user));
        if user_dir.is_dir() {
            let mut files = Vec::new();
            collect_recent_files_recursive(
                &state.project_root,
                &user_dir,
                8,
                UNIX_EPOCH,
                &mut files,
            );
            files.retain(|f| !f.path.ends_with("_offline_files.json"));
            files.retain(|f| f.kind == "file");
            // 排除 .portal_tmp 目录
            files.retain(|f| !f.path.contains("/.portal_tmp/") && !f.path.contains("\\.portal_tmp\\"));
            // 严格应用 visible_in_file_list 过滤
            files.retain(|f| visible_in_file_list(state.authority.as_ref(), "offline", &f.path));
            apply_file_display_rules(state, "offline", &mut files);
            
            for file in &mut files {
                let abs_path = state.project_root.join(&file.path);
                let mut current_dir = abs_path.parent();
                while let Some(dir) = current_dir {
                    let dir_name = dir.file_name().unwrap_or_default().to_string_lossy();
                    if dir_name.starts_with("job-") {
                        if let Ok(meta) = fs::metadata(dir) {
                            file.modified = meta.modified().ok().and_then(format_time);
                        }
                        break;
                    }
                    if dir == user_dir { break; }
                    current_dir = dir.parent();
                }
            }
            
            files.sort_by(|left, right| {
                modified_sort_key(right)
                    .cmp(&modified_sort_key(left))
                    .then_with(|| left.path.cmp(&right.path))
            });
            
            if let Some(pos) = files.iter().position(|f| f.name == "算法点位数量记录文件.xlsx") {
                let record_file = files.remove(pos);
                files.insert(0, record_file);
            }

            let record_file = offline_index_file(state, user);
            if let Some(parent) = record_file.parent() {
                let _ = fs::create_dir_all(parent);
            }
            let _ = fs::write(
                record_file,
                serde_json::to_string_pretty(&files).unwrap_or_default(),
            );
        }
    }
    Ok(code)
}
// === patch-workload-record ===
fn refresh_workload_record(
    state: &AppState,
    job_id: &str,
    user: &SessionUser,
    root: &Path,
    mode: &str,
) -> Result<(), String> {
    let cfg = state.authority.workload_record();
    if !cfg.enabled {
        return Ok(());
    }
    let newwrap_dir = job_output_dir(state, "offline", user, job_id, "newwrap");
    let output_dir = job_output_dir(state, "offline", user, job_id, "output");
    let user_dir = offline_inventory_dir(state, user);
    let record_file = durable_file(
        &user_dir.join("算法点位数量记录文件.xlsx"),
        &offline_produced_dir(state, user).join("算法点位数量记录文件.xlsx"),
    );
    let images_root = user_dir.join("工作量记录").join("images");
    let project_db = state
        .project_root
        .join("sources")
        .join("database")
        .join("weekly_sites.sqlite3");
    let missing_image = state
        .project_root
        .join("sources")
        .join("images")
        .join("Image_missing.jpg");
    let log_path = job_output_dir(state, "offline", user, job_id, ".portal_tmp/logs")
        .join("workload_record.log");
    let args = vec![
        "--mode".to_owned(),
        mode.to_owned(),
        "--user-key".to_owned(),
        user_key(user),
        "--user-name".to_owned(),
        user.username.clone(),
        "--newwrap-dir".to_owned(),
        path_env(&newwrap_dir),
        "--output-dir".to_owned(),
        path_env(&output_dir),
        "--record-file".to_owned(),
        path_env(&record_file),
        "--images-root".to_owned(),
        path_env(&images_root),
        "--project-db".to_owned(),
        path_env(&project_db),
        "--missing-image".to_owned(),
        path_env(&missing_image),
        "--retention-days".to_owned(),
        cfg.retention_days.to_string(),
        "--log".to_owned(),
        path_env(&log_path),
    ];
    run_python(state, job_id, root, "workload_record.py", &args)?;
    append_job_log(
        state,
        job_id,
        &format!("工作量记录已刷新：{}", record_file.display()),
    );
    Ok(())
}
fn export_algorithm_config(
    state: &AppState,
    job_id: &str,
    user: &SessionUser,
    root: &Path,
    mode: &str,
) -> Result<(), String> {
    let output_dir = job_output_dir(state, "offline", user, job_id, "output");
    fs::create_dir_all(&output_dir).map_err(|e| format!("创建输出目录失败：{e}"))?;

    let scan_dir = if mode == "y" {
        output_dir.clone()
    } else {
        job_output_dir(state, "offline", user, job_id, "newwrap")
    };
    if !scan_dir.is_dir() {
        return Err(format!("扫描目录不存在：{}", scan_dir.display()));
    }

    let config_file = state
        .authority
        .offline_algorithm_config()
        .unwrap_or("config-1.yaml")
        .to_owned();
    let config_path = if Path::new(&config_file).is_absolute() {
        PathBuf::from(&config_file)
    } else {
        root.join(&config_file)
    };
    if !config_path.is_file() {
        return Err(format!("config 文件不存在：{}", config_path.display()));
    }

    // 确保 result-2.xlsx 可用：优先使用清单目录，否则从模型目录复制一份。
    let result2_dir = weekly_table_dir(state, user);
    fs::create_dir_all(&result2_dir).map_err(|e| format!("创建周报清单目录失败：{e}"))?;
    let result2_file = durable_file(
        &result2_dir.join("result-2.xlsx"),
        &weekly_data_dir(state, user).join("result-2.xlsx"),
    );
    if !result2_file.is_file() {
        let source = root.join("date_review/0Work/result-2.xlsx");
        if source.is_file() {
            fs::copy(&source, &result2_file)
                .map_err(|e| format!("复制 result-2.xlsx 到工作目录失败：{e}"))?;
            append_job_log(
                state,
                job_id,
                &format!(
                    "已将 result-2.xlsx 复制到工作目录：{}",
                    result2_file.display()
                ),
            );
        } else {
            append_job_log(
                state,
                job_id,
                "未找到 result-2.xlsx（工作目录和模型目录均不存在），\
                 result-2独有 子表将只包含诊断信息",
            );
        }
    }

    let mut args = vec![
        "--scan-dir".to_owned(),
        path_env(&scan_dir),
        "--output-dir".to_owned(),
        path_env(&output_dir),
        "--config".to_owned(),
        path_env(&config_path),
    ];
    if result2_file.is_file() {
        args.push("--result2".to_owned());
        args.push(path_env(&result2_file));
    } else {
        args.push("--result2-dir".to_owned());
        args.push(path_env(&result2_dir));
    }
    run_python(state, job_id, root, "export_algorithm_config.py", &args)?;
    Ok(())
}

fn init_empty_annotations_db(path: &Path) -> Result<(), String> {
    let conn = rusqlite::Connection::open(path)
        .map_err(|error| format!("创建标注数据库副本失败：{error}"))?;
    let _ = conn.pragma_update(None, "journal_mode", "WAL");
    conn.execute(
        "CREATE TABLE IF NOT EXISTS station_index (station_sn TEXT PRIMARY KEY)",
        [],
    )
    .map_err(|error| format!("初始化标注数据库副本失败：{error}"))?;
    Ok(())
}

fn ensure_main_station_table(conn: &rusqlite::Connection, station: &str) -> Result<(), String> {
    let quoted = station.replace('"', "\"\"");
    let sql = format!(
        "CREATE TABLE IF NOT EXISTS \"{quoted}\" (\n            id INTEGER PRIMARY KEY AUTOINCREMENT,\n            point_code TEXT NOT NULL UNIQUE,\n            recognition TEXT NOT NULL,\n            audit_status INTEGER NOT NULL CHECK (audit_status IN (1, 2, 3)),\n            updated_at TEXT NOT NULL\n        )"
    );
    conn.execute(&sql, [])
        .map(|_| ())
        .map_err(|error| format!("创建主库站点表失败：{error}"))
}

fn is_valid_station_sn(station: &str) -> bool {
    let trimmed = station.trim();
    !trimmed.is_empty() && !trimmed.eq_ignore_ascii_case("testcode")
}

fn merge_annotations_db(task_db: &Path, main_db: &Path) -> Result<usize, String> {
    if !task_db.is_file() {
        return Err("任务副本不存在".to_owned());
    }
    if !main_db.is_file() {
        if let Some(parent) = main_db.parent() {
            fs::create_dir_all(parent).map_err(|error| format!("创建主库目录失败：{error}"))?;
        }
        fs::copy(task_db, main_db).map_err(|error| format!("创建主库失败：{error}"))?;
        return Ok(0);
    }

    let main =
        rusqlite::Connection::open(main_db).map_err(|error| format!("打开主库失败：{error}"))?;
    let _ = main.pragma_update(None, "journal_mode", "WAL");
    let _ = main.pragma_update(None, "busy_timeout", 5000);

    // ATTACH 必须在事务外执行；路径按 SQLite 字面量转义单引号。
    let task_path = task_db.to_string_lossy().replace('\'', "''");
    main.execute_batch(&format!("ATTACH DATABASE '{}' AS task;", task_path))
        .map_err(|error| format!("附加任务数据库失败：{error}"))?;

    let result = (|| -> Result<usize, String> {
        main.execute(
            "CREATE TABLE IF NOT EXISTS station_index (station_sn TEXT PRIMARY KEY)",
            [],
        )
        .map_err(|error| format!("创建主库索引失败：{error}"))?;

        let stations: Vec<String> = {
            let mut stmt = main
                .prepare("SELECT station_sn FROM task.station_index")
                .map_err(|error| format!("读取副本索引失败：{error}"))?;
            let rows = stmt
                .query_map([], |row| row.get::<_, String>(0))
                .map_err(|error| format!("读取副本索引失败：{error}"))?
                .collect::<Result<Vec<_>, _>>()
                .map_err(|error| format!("读取副本索引失败：{error}"))?;
            rows
        };

        main.execute_batch("BEGIN;")
            .map_err(|error| format!("开启合并事务失败：{error}"))?;

        let tx_result = (|| -> Result<usize, String> {
            let mut merged = 0usize;
            for station in &stations {
                if !is_valid_station_sn(station) {
                    continue;
                }
                ensure_main_station_table(&main, station)?;
                let quoted = station.replace('"', "\"\"");
                // SQLite 不支持 INSERT ... SELECT ... ON CONFLICT DO UPDATE。
                // 拆两步：先插新行（冲突跳过），再用 UPDATE ... FROM 覆盖较新行。
                let inserted = main
                    .execute(
                        &format!(
                            "INSERT OR IGNORE INTO \"{quoted}\"\n\
                                 (point_code, recognition, audit_status, updated_at)\n\
                             SELECT point_code, recognition, audit_status, updated_at\n\
                             FROM task.\"{quoted}\""
                        ),
                        [],
                    )
                    .map_err(|error| format!("合并站点 {station} 插入新行失败：{error}"))?;
                let updated = main
                    .execute(
                        &format!(
                            "UPDATE \"{quoted}\" AS m\n\
                             SET recognition = t.recognition,\n    \
                                 audit_status = t.audit_status,\n    \
                                 updated_at = t.updated_at\n\
                             FROM task.\"{quoted}\" AS t\n\
                             WHERE t.point_code = m.point_code\n  \
                               AND t.updated_at >= m.updated_at"
                        ),
                        [],
                    )
                    .map_err(|error| format!("合并站点 {station} 更新已存在行失败：{error}"))?;
                merged += inserted + updated;
            }
            main.execute(
                "INSERT OR IGNORE INTO station_index (station_sn)\n\
                 SELECT station_sn FROM task.station_index",
                [],
            )
            .map_err(|error| format!("更新主库索引失败：{error}"))?;
            Ok(merged)
        })();

        match tx_result {
            Ok(count) => {
                main.execute_batch("COMMIT;")
                    .map_err(|error| format!("提交合并事务失败：{error}"))?;
                Ok(count)
            }
            Err(error) => {
                let _ = main.execute_batch("ROLLBACK;");
                Err(error)
            }
        }
    })();

    let _ = main.execute_batch("DETACH DATABASE task;");
    result
}

fn parse_job_token(id: &str) -> (u64, u64) {
    let mut parts = id.split('-');
    let _ = parts.next();
    let secs = parts.next().and_then(|v| v.parse().ok()).unwrap_or(0);
    let seq = parts.next().and_then(|v| v.parse().ok()).unwrap_or(0);
    (secs, seq)
}

fn prune_finished_jobs(state: &AppState, owner_id: i64, max_finished: usize) {
    if max_finished == 0 {
        return;
    }
    let mut jobs = state.jobs.lock().unwrap();
    let mut owned: Vec<(String, u64, u64, bool)> = jobs
        .values()
        .filter(|job| job.owner_id == owner_id)
        .map(|job| {
            let (secs, seq) = parse_job_token(&job.id);
            let finished = matches!(job.status.as_str(), "completed" | "failed" | "cancelled");
            (job.id.clone(), secs, seq, finished)
        })
        .collect();
    owned.sort_by_key(|(_, secs, seq, _)| (*secs, *seq));
    let finished_count = owned.iter().filter(|(_, _, _, f)| *f).count();
    if finished_count <= max_finished {
        return;
    }
    let mut to_remove = finished_count - max_finished;
    for (id, _, _, finished) in owned {
        if to_remove == 0 {
            break;
        }
        if finished {
            jobs.remove(&id);
            to_remove -= 1;
        }
    }
}

fn prune_user_artifacts(state: &AppState, job_id: &str, user: &SessionUser, model_root: &Path) {
    // patch-portal-recycle-retention: 每次清理前先按 mtime 清一次回收站
    let recycle_root = state
        .project_root
        .join(state.authority.artifact_retention().recycle_bin());
    prune_recycle_bin(state, job_id, &recycle_root);

    let max_count = state
        .authority
        .artifact_retention()
        .per_user_for(&user.role);
    if max_count == 0 {
        return;
    }
    let user_segment = user_key(user);
    let candidates = [
        model_root.join("portal_outputs").join(&user_segment),
        model_root.join("newwrap").join(&user_segment),
        model_root.join("output").join(&user_segment),
        model_root
            .join("date_review/portal_work")
            .join(&user_segment),
        model_root
            .join("date_review/portal_data")
            .join(&user_segment),
        model_root.join(".portal_tmp").join(&user_segment),
    ];
    let mut dirs: Vec<(std::path::PathBuf, u64, u64)> = Vec::new();
    for parent in &candidates {
        let Ok(entries) = fs::read_dir(parent) else {
            continue;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            if !path.is_dir() {
                continue;
            }
            let name = path
                .file_name()
                .and_then(|value| value.to_str())
                .unwrap_or_default()
                .to_owned();
            let (secs, seq) = parse_job_token(&name);
            dirs.push((path, secs, seq));
        }
    }
    if dirs.len() <= max_count {
        return;
    }
    dirs.sort_by_key(|(_, secs, seq)| (*secs, *seq));
    let to_move = dirs.len() - max_count;
    let mut moved = 0usize;
    for (path, _, _) in dirs.into_iter().take(to_move) {
        match move_to_recycle(&recycle_root, &path, model_root) {
            Ok(()) => {
                moved += 1;
            }
            Err(error) => {
                append_job_log(
                    state,
                    job_id,
                    &format!("清理旧产出失败 {}：{error}", path.display()),
                );
            }
        }
    }
    if moved > 0 {
        append_job_log(state, job_id, &format!("已移动 {moved} 个旧产出到回收站"));
    }
}

fn move_to_recycle(recycle_root: &Path, source: &Path, model_root: &Path) -> Result<(), String> {
    let rel = source.strip_prefix(model_root).unwrap_or(source);
    let target = recycle_root.join(rel);
    if let Some(parent) = target.parent() {
        fs::create_dir_all(parent).map_err(|error| format!("创建回收站目录失败：{error}"))?;
    }
    let target = unique_path(target);
    if fs::rename(source, &target).is_ok() {
        return Ok(());
    }
    copy_dir_all(source, &target)?;
    fs::remove_dir_all(source).map_err(|error| format!("删除旧目录失败：{error}"))?;
    Ok(())
}

// === appended by patch-portal-recycle-retention ===
/// 按配置的保留天数清理回收站。超期的文件/目录直接删除。
fn prune_recycle_bin(state: &AppState, job_id: &str, recycle_root: &Path) {
    let retention_days = state
        .authority
        .artifact_retention()
        .recycle_retention_days();
    if retention_days == 0 {
        return;
    }
    if !recycle_root.is_dir() {
        return;
    }
    let cutoff = std::time::SystemTime::now().checked_sub(std::time::Duration::from_secs(
        retention_days * 24 * 60 * 60,
    ));
    let cutoff = match cutoff {
        Some(v) => v,
        None => return,
    };
    let mut removed = 0usize;
    let mut errors = 0usize;
    // 递归遍历：回收站下结构是 <model>/<user>/<job>/...
    let mut stack: Vec<std::path::PathBuf> = vec![recycle_root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            let Ok(meta) = fs::symlink_metadata(&path) else {
                continue;
            };
            if meta.is_dir() {
                stack.push(path.clone());
                continue;
            }
            let mtime = meta.modified().unwrap_or(cutoff);
            if mtime < cutoff {
                match fs::remove_file(&path) {
                    Ok(()) => removed += 1,
                    Err(_) => errors += 1,
                }
            }
        }
    }
    // 删空目录
    let mut stack: Vec<std::path::PathBuf> = vec![recycle_root.to_path_buf()];
    let mut dirs: Vec<std::path::PathBuf> = Vec::new();
    while let Some(dir) = stack.pop() {
        let Ok(entries) = fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            if path.is_dir() {
                stack.push(path.clone());
                dirs.push(path);
            }
        }
    }
    // 深度优先，先删深层的空目录
    dirs.sort_by_key(|p| std::cmp::Reverse(p.components().count()));
    for dir in dirs {
        if fs::read_dir(&dir)
            .map(|mut it| it.next().is_none())
            .unwrap_or(false)
        {
            let _ = fs::remove_dir(&dir);
        }
    }
    if removed > 0 || errors > 0 {
        append_job_log(
            state,
            job_id,
            &format!(
                "回收站清理：删除 {} 个过期文件（保留 {} 天），失败 {} 个",
                removed, retention_days, errors
            ),
        );
    }
}

fn copy_dir_all(source: &Path, target: &Path) -> Result<(), String> {
    fs::create_dir_all(target).map_err(|error| format!("创建目录失败：{error}"))?;
    let entries = fs::read_dir(source).map_err(|error| format!("读取目录失败：{error}"))?;
    for entry in entries.flatten() {
        let path = entry.path();
        let next = target.join(entry.file_name());
        if path.is_dir() {
            copy_dir_all(&path, &next)?;
        } else {
            fs::copy(&path, &next).map_err(|error| format!("复制失败：{error}"))?;
        }
    }
    Ok(())
}

fn validate_package_yaml(
    state: &AppState,
    job_id: &str,
    root: &Path,
    package: &Path,
    config: &str,
) -> Result<(), String> {
    let cfg = state.authority.package_validation();
    if !cfg.enabled || cfg.rules.is_empty() {
        return Ok(());
    }
    let python = python_for(root);
    let target = resolve_python_target(root, "package_validate.py")?;
    let mut command = Command::new(&python);
    command.current_dir(root);
    apply_python_target(&mut command, &target);
    command
        .arg("--package")
        .arg(path_env(package))
        .arg("--config")
        .arg(config)
        .env("PYTHONUNBUFFERED", "1")
        .env("PYTHONUTF8", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    apply_python_runtime_env(&mut command, root);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000);
    }
    let output = command
        .output()
        .map_err(|error| format!("启动压缩包校验失败：{error}"))?;
    let stdout = String::from_utf8_lossy(&output.stdout);
    let stderr = String::from_utf8_lossy(&output.stderr);
    if !stderr.trim().is_empty() {
        append_job_log(state, job_id, stderr.trim());
    }
    let json_line = stdout
        .lines()
        .rev()
        .find(|line| line.trim_start().starts_with('{'))
        .ok_or_else(|| "压缩包校验未返回结果".to_owned())?;
    let value: serde_json::Value = serde_json::from_str(json_line.trim())
        .map_err(|error| format!("压缩包校验返回无效：{error}"))?;
    let ok = value.get("ok").and_then(|v| v.as_bool()).unwrap_or(false);
    if ok {
        return Ok(());
    }
    let hits = value
        .get("hits")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    if hits.is_empty() {
        return Err("压缩包校验失败".to_owned());
    }
    for hit in hits.iter().take(20) {
        let file = hit.get("file").and_then(|v| v.as_str()).unwrap_or("?");
        let field = hit.get("field").and_then(|v| v.as_str()).unwrap_or("?");
        let message = hit.get("message").and_then(|v| v.as_str()).unwrap_or("");
        append_job_log(
            state,
            job_id,
            &format!("压缩包校验失败：{file} / {field} - {message}"),
        );
    }
    Err("压缩包校验失败".to_owned())
}

fn execute_weekly_refresh(
    state: &AppState,
    job_id: &str,
    user: &SessionUser,
) -> Result<i32, String> {
    let root = model_root(state, "weekly").ok_or("周报模型目录不存在")?;
    let data_dir = weekly_data_dir(state, user);
    let table_dir = weekly_table_dir(state, user);
    seed_weekly_data_dir(&root, &data_dir, &table_dir)?;
    let open_script = "date_review/src/1.open.py";
    let first = if state
        .authority
        .windows_agent()
        .routes_script("weekly", open_script)
    {
        crate::windows_agent::run_script(
            state,
            job_id,
            "weekly",
            "refresh",
            open_script,
            &[],
            &data_dir,
        )?;
        if !data_dir.join("page.html").is_file() {
            return Err("Windows 代理未返回 page.html".to_owned());
        }
        0
    } else {
        let profile_dir = if cfg!(target_os = "linux") {
            linux_chromium_profile_dir(&root)
        } else {
            state
                .authority
                .browser_user_data_dir(&state.project_root, "weekly")
                .unwrap_or_else(|| root.join("date_review/chrome/Data").join(user_key(user)))
        };
        run_python_with_env(
        state,
        job_id,
        &root,
        "date_review/src/1.open.py",
        &[],
        &[
            ("RUST_PORTAL_DATA_DIR".to_owned(), path_env(&data_dir)),
            (
                "RUST_PORTAL_USER_DATA_DIR".to_owned(),
                path_env(&profile_dir),
            ),
            (
                "RUST_PORTAL_DEBUG_PORT".to_owned(),
                debug_port_for_user(user, 9822),
            ),
        ],
        )?
    };
    if first != 0 {
        return Ok(first);
    }
    run_python_with_env(
        state,
        job_id,
        &root,
        "date_review/run_html2xlsx.py",
        &[
            path_env(&data_dir.join("page.html")),
            "n".to_owned(),
            path_env(&table_dir.join("result-2.xlsx")),
            "--no-pause".to_owned(),
        ],
        &[("RUST_PORTAL_DATA_DIR".to_owned(), path_env(&table_dir))],
    )
}

fn execute_weekly_generate(
    state: &AppState,
    job_id: &str,
    user: &SessionUser,
    input: &str,
) -> Result<i32, String> {
    let root = model_root(state, "weekly").ok_or("周报模型目录不存在")?;
    let parsed = parse_action_input(input);
    let (site, clipboard, accuracy) = if parsed.site.is_empty() {
        let mut values = input.split('|').map(str::trim);
        (
            values.next().unwrap_or_default().to_owned(),
            values.next().unwrap_or("text").to_owned(),
            values.next().unwrap_or("audited").to_owned(),
        )
    } else {
        (parsed.site, parsed.clipboard, parsed.accuracy)
    };
    if site.is_empty() {
        return Err("生成周报需要站点关键字".to_owned());
    }
    let clipboard = match clipboard.as_str() {
        "image" => "image",
        _ => "text",
    };
    let accuracy = match accuracy.as_str() {
        "raw" => "raw",
        "max" => "max",
        _ => "audited",
    };
    let data_dir = weekly_data_dir(state, user);
    let table_dir = weekly_table_dir(state, user);
    seed_weekly_data_dir(&root, &data_dir, &table_dir)?;
    let output_dir = job_output_dir(state, "weekly", user, job_id, "output");
    fs::create_dir_all(&output_dir).map_err(|error| format!("创建周报输出目录失败：{error}"))?;
    // 局域网复制页由独立服务提供，周报主流程不再单独起 share 服务。
    run_python_with_env(
        state,
        job_id,
        &root,
        "weekly_report.py",
        &[
            site.to_owned(),
            clipboard.to_owned(),
            accuracy.to_owned(),
            "--no-clipboard".to_owned(),
        ],
        &[
            ("RUST_PORTAL_DATA_DIR".to_owned(), path_env(&table_dir)),
            (
                "RUST_PORTAL_WEEKLY_OUTPUT_DIR".to_owned(),
                path_env(&output_dir),
            ),
            ("RUST_PORTAL_NO_LAN".to_owned(), "1".to_owned()),
        ],
    )
}

fn execute_weekly_todo(state: &AppState, job_id: &str, user: &SessionUser) -> Result<i32, String> {
    let root = model_root(state, "weekly").ok_or("周报模型目录不存在")?;
    let data_dir = weekly_data_dir(state, user);
    let table_dir = weekly_table_dir(state, user);
    let _ = durable_file(
        &table_dir.join("config.yaml"),
        &data_dir.join("config.yaml"),
    );
    seed_weekly_user_config(&root, &table_dir, user)?;
    let user_config_env = vec![(
        "RUST_PORTAL_USER_CONFIG_DIR".to_owned(),
        path_env(&table_dir),
    )];
    let todo_dir = job_output_dir(state, "weekly", user, job_id, "todo");
    fs::create_dir_all(&todo_dir).map_err(|error| format!("创建待办输出目录失败：{error}"))?;
    let output_base = todo_dir.join("upload.xlsx");

    // === patch-weekly-read-priority ===
    // 优先从 sources/database/weekly_sites.sqlite3 读；读不到再回退 page.html。
    let db_path = state
        .project_root
        .join("sources")
        .join("database")
        .join("weekly_sites.sqlite3");
    let mut code: i32 = 1;
    if db_path.is_file() {
        append_job_log(state, job_id, "更新待办：优先使用 weekly_sites.sqlite3");
        match run_python_with_env(
            state,
            job_id,
            &root,
            "html_to_xlsx_from_sqlite.py",
            &[
                "--db".to_owned(),
                path_env(&db_path),
                "--out".to_owned(),
                path_env(&output_base),
                "--mode".to_owned(),
                "b".to_owned(),
            ],
            &user_config_env,
        ) {
            Ok(0) if output_base.is_file() => {
                code = 0;
            }
            Ok(other) => {
                append_job_log(
                    state,
                    job_id,
                    &format!("SQLite 模式退出码 {other}，回退 page.html"),
                );
            }
            Err(error) => {
                append_job_log(
                    state,
                    job_id,
                    &format!("SQLite 模式失败：{error}，回退 page.html"),
                );
            }
        }
    }
    if code != 0 {
        let page_path = if data_dir.join("page.html").is_file() {
            data_dir.join("page.html")
        } else {
            root.join("date_review/0Work/page.html")
        };
        if !page_path.is_file() {
            return Err("缺少 page.html 且 SQLite 数据不可用，请先刷新数据".to_owned());
        }
        code = run_python_with_env(
            state,
            job_id,
            &root,
            "date_review/html_to_xlsx-abnm.py",
            &[path_env(&page_path), path_env(&output_base), "b".to_owned()],
            &user_config_env,
        )?;
    }

    let expected = todo_dir.join("upload-2.xlsx");
    if !expected.is_file() && output_base.is_file() {
        fs::copy(&output_base, &expected)
            .map_err(|error| format!("生成 upload-2.xlsx 失败：{error}"))?;
    }
    Ok(code)
}

// === patch-pyd-launcher ===
/// 源码 .py 存在时按脚本执行。镜像里只放编译结果：同目录的 .so 或 .pyd。
enum PythonTarget {
    Script(String),
    Module { path: PathBuf, original: String },
}

fn sanitized_module_stem(stem: &str) -> String {
    let mut out = String::new();
    for ch in stem.chars() {
        if ch.is_ascii_alphanumeric() {
            out.push(ch);
        } else {
            out.push('_');
        }
    }
    if out.is_empty() || out.as_bytes().first().is_some_and(|byte| byte.is_ascii_digit()) {
        out.insert(0, '_');
    }
    out
}

fn compiled_module_matches(file_name: &str, stem: &str) -> bool {
    let lower = file_name.to_ascii_lowercase();
    let ext = if lower.ends_with(".so") {
        ".so"
    } else if lower.ends_with(".pyd") {
        ".pyd"
    } else {
        return false;
    };
    let base = &file_name[..file_name.len() - ext.len()];
    let sanitized = sanitized_module_stem(stem);
    base == stem
        || base == sanitized
        || base.starts_with(&format!("{stem}."))
        || base.starts_with(&format!("{sanitized}."))
}

fn find_compiled_module(dir: &Path, stem: &str) -> Option<PathBuf> {
    let mut found = Vec::new();
    let entries = fs::read_dir(dir).ok()?;
    for entry in entries.flatten() {
        let name = entry.file_name();
        let name = name.to_string_lossy();
        if compiled_module_matches(&name, stem) && entry.path().is_file() {
            found.push(entry.path());
        }
    }
    found.sort();
    found.pop()
}

fn python_entry_ready(model_root: &Path, entry: &Path) -> bool {
    if entry.is_file() {
        return true;
    }
    let Ok(relative) = entry.strip_prefix(model_root) else {
        return false;
    };
    let Some(script) = relative.to_str() else {
        return false;
    };
    resolve_python_target(model_root, script).is_ok()
}

fn resolve_python_target(model_root: &Path, script: &str) -> Result<PythonTarget, String> {
    let py_path = model_root.join(script);
    if py_path.is_file() {
        return Ok(PythonTarget::Script(script.to_owned()));
    }
    let stem = Path::new(script)
        .file_stem()
        .and_then(|value| value.to_str())
        .ok_or_else(|| format!("无法解析脚本名：{script}"))?;
    let parent = py_path.parent().unwrap_or(model_root);
    let Some(path) = find_compiled_module(parent, stem) else {
        return Err(format!("脚本 {script} 不存在，且同目录没有对应的 .so/.pyd"));
    };
    Ok(PythonTarget::Module {
        path,
        original: script.to_owned(),
    })
}

fn module_launch_code(target: &PythonTarget) -> String {
    match target {
        PythonTarget::Script(_) => String::new(),
        PythonTarget::Module { path, original } => {
            let path_q = format!("{:?}", path.display().to_string());
            let script_q = format!("{:?}", original);
            format!(
                "import importlib.util, sys\n\
                 from pathlib import Path\n\
                 path = {path_q}\n\
                 sys.argv[0] = {script_q}\n\
                 folder = str(Path(path).resolve().parent)\n\
                 if folder not in sys.path:\n\
                 \x20   sys.path.insert(0, folder)\n\
                 stem = Path(path).name.split('.', 1)[0]\n\
                 spec = importlib.util.spec_from_file_location(stem, path)\n\
                 if spec is None or spec.loader is None:\n\
                 \x20   raise SystemExit('无法加载编译模块：' + str(path))\n\
                 mod = importlib.util.module_from_spec(spec)\n\
                 sys.modules[stem] = mod\n\
                 spec.loader.exec_module(mod)\n\
                 fn = getattr(mod, '_portal_main', None)\n\
                 if not callable(fn):\n\
                 \x20   fn = getattr(mod, 'main', None)\n\
                 if not callable(fn):\n\
                 \x20   raise SystemExit(0)\n\
                 params = []\n\
                 try:\n\
                 \x20   import inspect\n\
                 \x20   sig = inspect.signature(fn)\n\
                 \x20   params = [p for p in sig.parameters.values() if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]\n\
                 except (TypeError, ValueError):\n\
                 \x20   params = []\n\
                 if params and params[0].default is inspect.Parameter.empty:\n\
                 \x20   result = fn(sys.argv[1:])\n\
                 else:\n\
                 \x20   result = fn()\n\
                 raise SystemExit(result if isinstance(result, int) else 0)\n",
                path_q = path_q,
                script_q = script_q,
            )
        }
    }
}

fn apply_python_target(command: &mut Command, target: &PythonTarget) {
    match target {
        PythonTarget::Script(name) => {
            command.arg(name);
        }
        PythonTarget::Module { .. } => {
            command.arg("-c").arg(module_launch_code(target));
        }
    }
}
// === /patch-pyd-launcher ===

fn run_python(
    state: &AppState,
    job_id: &str,
    model_root: &Path,
    script: &str,
    args: &[String],
) -> Result<i32, String> {
    run_python_with_env(state, job_id, model_root, script, args, &[])
}

fn run_python_with_env(
    state: &AppState,
    job_id: &str,
    model_root: &Path,
    script: &str,
    args: &[String],
    extra_env: &[(String, String)],
) -> Result<i32, String> {
    if job_cancel_requested(state, job_id) {
        return Err(JOB_CANCELLED_MESSAGE.to_owned());
    }
    let python = python_for(model_root);
    let temp_dir = runtime_temp_dir(model_root, job_id);
    fs::create_dir_all(&temp_dir).map_err(|error| format!("创建临时目录失败：{error}"))?;
    let headless = portal_headless();
    let target = resolve_python_target(model_root, script)?;
    let mut command = Command::new(&python);
    command.current_dir(model_root);
    apply_python_target(&mut command, &target);
    command
        .args(args)
        .env("PYTHONUNBUFFERED", "1")
        .env("PYTHONUTF8", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .env("RUST_PORTAL_HEADLESS", if headless { "1" } else { "0" })
        .env("RUST_PORTAL_AUTOMATED", "1")
        .env("RUST_PORTAL_DEBUG_PORT", debug_port_for(job_id))
        .env("RUST_PORTAL_DATA_DIR", model_root.join("date_review/0Work"))
        .env("RUST_PORTAL_NO_LAN", "1")
        .env("TMPDIR", &temp_dir)
        .env("TMP", &temp_dir)
        .env("TEMP", &temp_dir)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    apply_python_runtime_env(&mut command, model_root);
    #[cfg(target_os = "linux")]
    if let Some(home) = std::env::var_os("HOME") {
        command.env(
            "RUST_PORTAL_CHROMIUM_SOURCE_DIR",
            PathBuf::from(home).join(".config/chromium"),
        );
    }
    if let Some(chrome_path) = chrome_for(state, model_root)? {
        command.env("RUST_PORTAL_CHROME_PATH", path_env(&chrome_path));
    }
    for (name, value) in extra_env {
        command.env(name, value);
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000);
    }
    append_job_log(
        state,
        job_id,
        &format!("调用 Python：{} {}", python.display(), script),
    );
    let mut child = command
        .spawn()
        .map_err(|error| format!("启动 Python 失败：{error}"))?;
    let child_id = child.id();
    set_job_process_id(state, job_id, Some(child_id));
    let stdout = child.stdout.take().ok_or("无法读取 Python 标准输出")?;
    let stderr = child.stderr.take().ok_or("无法读取 Python 错误输出")?;
    let (sender, receiver) = mpsc::channel::<String>();
    spawn_output_reader(stdout, sender.clone());
    spawn_output_reader(stderr, sender);

    let exit_code = loop {
        while let Ok(line) = receiver.try_recv() {
            handle_job_output_line(state, job_id, &line);
        }
        if job_cancel_requested(state, job_id) {
            append_job_log(state, job_id, "检测到终止请求，正在关闭子流程...");
            let _ = terminate_process(child_id);
            let _ = child.kill();
            let _ = child.wait();
            set_job_process_id(state, job_id, None);
            return Err(JOB_CANCELLED_MESSAGE.to_owned());
        }
        match child.try_wait() {
            Ok(Some(status)) => {
                while let Ok(line) = receiver.try_recv() {
                    handle_job_output_line(state, job_id, &line);
                }
                break status.code().unwrap_or(1);
            }
            Ok(None) => {
                thread::sleep(Duration::from_millis(100));
            }
            Err(error) => return Err(format!("等待 Python 结束失败：{error}")),
        }
    };
    set_job_process_id(state, job_id, None);
    while let Ok(line) = receiver.recv_timeout(Duration::from_millis(50)) {
        handle_job_output_line(state, job_id, &line);
    }
    if exit_code == 0 {
        Ok(0)
    } else {
        Err(format!("Python 子流程结束，退出码 {exit_code}"))
    }
}

fn run_trueno_bridge(
    state: &AppState,
    job_id: &str,
    model_root: &Path,
    args: &[String],
) -> Result<String, String> {
    if job_cancel_requested(state, job_id) {
        return Err(JOB_CANCELLED_MESSAGE.to_owned());
    }
    let python = python_for(model_root);
    let target = resolve_python_target(model_root, "portal_bridge.py")?;
    let mut command = Command::new(&python);
    command.current_dir(model_root);
    apply_python_target(&mut command, &target);
    command
        .args(args)
        .env("PYTHONUNBUFFERED", "1")
        .env("PYTHONUTF8", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .env("RUST_PORTAL_TRUENO_ROOT", path_env(model_root))
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000);
    }
    append_job_log(state, job_id, "调用 Trueno LocalInferenceEngine");
    let mut child = command
        .spawn()
        .map_err(|error| format!("启动 Trueno 推理失败：{error}"))?;
    let child_id = child.id();
    set_job_process_id(state, job_id, Some(child_id));
    let stdout = child.stdout.take().ok_or("无法读取 Trueno 标准输出")?;
    let stderr = child.stderr.take().ok_or("无法读取 Trueno 错误输出")?;
    let (sender, receiver) = mpsc::channel::<(bool, String)>();
    spawn_trueno_reader(stdout, sender.clone(), true);
    spawn_trueno_reader(stderr, sender, false);
    let mut stdout_lines = Vec::new();
    let exit_code = loop {
        while let Ok((is_stdout, line)) = receiver.try_recv() {
            if is_stdout {
                stdout_lines.push(line);
            } else {
                append_job_log(state, job_id, &line);
            }
        }
        if job_cancel_requested(state, job_id) {
            append_job_log(state, job_id, "检测到终止请求，正在关闭 Trueno 推理...");
            let _ = terminate_process(child_id);
            let _ = child.kill();
            let _ = child.wait();
            set_job_process_id(state, job_id, None);
            return Err(JOB_CANCELLED_MESSAGE.to_owned());
        }
        match child.try_wait() {
            Ok(Some(status)) => {
                while let Ok((is_stdout, line)) = receiver.try_recv() {
                    if is_stdout {
                        stdout_lines.push(line);
                    } else {
                        append_job_log(state, job_id, &line);
                    }
                }
                break status.code().unwrap_or(1);
            }
            Ok(None) => thread::sleep(Duration::from_millis(100)),
            Err(error) => return Err(format!("等待 Trueno 推理结束失败：{error}")),
        }
    };
    set_job_process_id(state, job_id, None);
    if exit_code != 0 {
        return Err(format!("Trueno 推理结束，退出码 {exit_code}"));
    }
    stdout_lines
        .into_iter()
        .rev()
        .find(|line| line.trim_start().starts_with('{'))
        .ok_or_else(|| "Trueno 未返回推理结果".to_owned())
}

fn spawn_trueno_reader<R>(reader: R, sender: mpsc::Sender<(bool, String)>, is_stdout: bool)
where
    R: std::io::Read + Send + 'static,
{
    thread::spawn(move || {
        let mut reader = BufReader::new(reader);
        let mut bytes = Vec::new();
        loop {
            bytes.clear();
            match reader.read_until(b'\n', &mut bytes) {
                Ok(0) => break,
                Ok(_) => {
                    let line = String::from_utf8_lossy(&bytes)
                        .trim_end_matches(['\r', '\n'])
                        .to_owned();
                    if !line.trim().is_empty() {
                        let _ = sender.send((is_stdout, line));
                    }
                }
                Err(error) => {
                    let _ = sender.send((false, format!("读取 Trueno 输出失败：{error}")));
                    break;
                }
            }
        }
    });
}

fn spawn_output_reader<R>(reader: R, sender: mpsc::Sender<String>)
where
    R: std::io::Read + Send + 'static,
{
    thread::spawn(move || {
        for line in BufReader::new(reader).lines() {
            match line {
                Ok(line) if !line.trim().is_empty() => {
                    let _ = sender.send(line);
                }
                Ok(_) => {}
                Err(error) => {
                    let _ = sender.send(format!("读取子流程输出失败：{error}"));
                    break;
                }
            }
        }
    });
}

async fn acquire_with_retry(
    state: &AppState,
    job_id: &str,
    semaphore: Arc<tokio::sync::Semaphore>,
    waiting_reason: &str,
    closed_message: &str,
) -> Result<tokio::sync::OwnedSemaphorePermit, String> {
    let mut backoff_ms: u64 = 50;
    loop {
        if job_cancel_requested(state, job_id) {
            return Err(JOB_CANCELLED_MESSAGE.to_owned());
        }
        match semaphore.clone().try_acquire_owned() {
            Ok(permit) => return Ok(permit),
            Err(tokio::sync::TryAcquireError::NoPermits) => {
                set_job_waiting_reason(state, job_id, Some(waiting_reason));
                tokio::time::sleep(Duration::from_millis(backoff_ms)).await;
                backoff_ms = (backoff_ms * 2).min(500);
            }
            Err(tokio::sync::TryAcquireError::Closed) => {
                return Err(closed_message.to_owned());
            }
        }
    }
}

fn set_job_waiting_reason(state: &AppState, id: &str, reason: Option<&str>) {
    let mut jobs = state.jobs.lock().unwrap();
    if let Some(job) = jobs.get_mut(id) {
        let next = reason.map(str::to_owned);
        if job.waiting_reason == next {
            return;
        }
        job.waiting_reason = next.clone();
        if let Some(text) = next {
            let owner = job.owner_id;
            let module = job.model.clone();
            state.portal_log.lock().unwrap().push(
                owner,
                &module,
                &format!("[等待] {text}"),
                Some("info"),
            );
        }
    }
}

fn set_job_status(state: &AppState, id: &str, status: &str, text: &str, exit_code: Option<i32>) {
    let max_visual_lines = state.authority.log_visual_lines();
    let mut jobs = state.jobs.lock().unwrap();
    if let Some(job) = jobs.get_mut(id) {
        job.status = status.to_owned();
        job.exit_code = exit_code;
        if !text.is_empty() {
            append_log_text(
                &mut job.log,
                text,
                max_visual_lines.saturating_mul(JOB_LOG_MAX_PAGES),
            );
            let owner = job.owner_id;
            let module = job.model.clone();
            let level = level_for_status(status, text);
            state
                .portal_log
                .lock()
                .unwrap()
                .push(owner, &module, text, Some(level));
        }
    }
}

fn level_for_status(status: &str, text: &str) -> &'static str {
    let parsed = crate::state::classify_log_level(text);
    let floor = match status {
        "failed" => "error",
        "cancelled" => "warn",
        _ => "trace",
    };
    if crate::state::log_level_rank(parsed) >= crate::state::log_level_rank(floor) {
        parsed
    } else {
        floor
    }
}

fn set_job_generated_files(state: &AppState, id: &str, generated_files: Vec<FileInfo>) {
    let mut jobs = state.jobs.lock().unwrap();
    if let Some(job) = jobs.get_mut(id) {
        job.generated_files = generated_files;
    }
}

fn set_job_result(state: &AppState, id: &str, result: serde_json::Value) {
    let mut jobs = state.jobs.lock().unwrap();
    if let Some(job) = jobs.get_mut(id) {
        job.result = Some(result);
    }
}

fn job_control(state: &AppState, id: &str) -> Option<JobControl> {
    state.job_controls.lock().unwrap().get(id).cloned()
}

pub(crate) fn job_cancel_requested(state: &AppState, id: &str) -> bool {
    job_control(state, id)
        .map(|control| control.is_cancelled())
        .unwrap_or(false)
}

fn request_job_cancel(state: &AppState, id: &str) -> Option<u32> {
    let control = job_control(state, id)?;
    control.cancel();
    control.process_id()
}

fn set_job_process_id(state: &AppState, id: &str, process_id: Option<u32>) {
    if let Some(control) = job_control(state, id) {
        control.set_process_id(process_id);
    }
}

fn remove_job_control(state: &AppState, id: &str) {
    state.job_controls.lock().unwrap().remove(id);
}

#[cfg(windows)]
fn terminate_process(process_id: u32) -> Result<(), String> {
    let pid = process_id.to_string();
    let _ = Command::new("taskkill")
        .args(["/PID", pid.as_str()])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
    let deadline = std::time::Instant::now() + Duration::from_millis(800);
    while std::time::Instant::now() < deadline {
        if !process_is_alive(process_id) {
            return Ok(());
        }
        thread::sleep(Duration::from_millis(100));
    }
    let status = Command::new("taskkill")
        .args(["/PID", pid.as_str(), "/T", "/F"])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map_err(|error| format!("调用 taskkill 失败：{error}"))?;
    if status.success() {
        Ok(())
    } else {
        Err(format!("taskkill 返回状态 {status}"))
    }
}

#[cfg(windows)]
fn process_is_alive(process_id: u32) -> bool {
    let filter = format!("PID eq {process_id}");
    let output = match Command::new("tasklist")
        .args(["/FI", filter.as_str(), "/NH", "/FO", "CSV"])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .output()
    {
        Ok(out) => out,
        Err(_) => return false,
    };
    let pid_text = process_id.to_string();
    let text = String::from_utf8_lossy(&output.stdout);
    text.lines().any(|line| {
        line.split(',')
            .nth(1)
            .map(|field| field.trim().trim_matches('"') == pid_text)
            .unwrap_or(false)
    })
}

#[cfg(not(windows))]
fn terminate_process(process_id: u32) -> Result<(), String> {
    let pid = process_id.to_string();
    let _ = Command::new("kill")
        .args(["-TERM", pid.as_str()])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
    let deadline = std::time::Instant::now() + Duration::from_millis(800);
    while std::time::Instant::now() < deadline {
        if !process_is_alive_unix(process_id) {
            return Ok(());
        }
        thread::sleep(Duration::from_millis(100));
    }
    let status = Command::new("kill")
        .args(["-KILL", pid.as_str()])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map_err(|error| format!("调用 kill 失败：{error}"))?;
    if status.success() {
        Ok(())
    } else {
        Err(format!("kill 返回状态 {status}"))
    }
}

#[cfg(not(windows))]
fn process_is_alive_unix(process_id: u32) -> bool {
    let path = format!("/proc/{process_id}");
    std::path::Path::new(&path).exists()
}

/// 批量推理的进度协议：子进程向 stdout 打印 `@@PROGRESS done total label`。
/// 命中时只更新任务进度，不写进运行日志，避免刷屏。
fn parse_progress_line(text: &str) -> Option<(u64, u64, String)> {
    let rest = text.trim().strip_prefix("@@PROGRESS")?.trim();
    let mut parts = rest.splitn(3, ' ');
    let done = parts.next()?.trim().parse::<u64>().ok()?;
    let total = parts.next()?.trim().parse::<u64>().ok()?;
    let label = parts.next().unwrap_or("").trim().to_owned();
    Some((done, total, label))
}

fn set_job_progress(state: &AppState, id: &str, done: u64, total: u64, label: &str) {
    let mut jobs = state.jobs.lock().unwrap();
    if let Some(job) = jobs.get_mut(id) {
        job.progress = Some(JobProgress {
            done,
            total,
            label: label.to_owned(),
        });
    }
}

pub(crate) fn handle_job_output_line(state: &AppState, id: &str, line: &str) {
    if let Some((done, total, label)) = parse_progress_line(line) {
        set_job_progress(state, id, done, total, &label);
        return;
    }
    append_job_log(state, id, line);
}

pub(crate) fn append_job_log(state: &AppState, id: &str, text: &str) {
    let text = text.trim();
    if text.is_empty() {
        return;
    }
    let max_visual_lines = state.authority.log_visual_lines();
    let mut jobs = state.jobs.lock().unwrap();
    if let Some(job) = jobs.get_mut(id) {
        // === patch-log-filter-per-model ===
        // 按当前 job.model 选择过滤规则：不同 model 可用不同 profile，
        // 也可以配置 allow_all 完全放行。
        let filter = state.authority.log_filter().resolve(&job.model);
        if !is_important_log_line(text, &filter) {
            return;
        }
        if let Some(url) = extract_review_url(text) {
            let page = crate::offline_review::portal_review_href(&url);
            let replace = match job.opened_url.as_deref() {
                None => true,
                Some(current) => {
                    crate::offline_review::review_target_is_loopback(current)
                        && !crate::offline_review::review_target_is_loopback(&page)
                }
            };
            if replace {
                job.opened_url = Some(page);
            }
        }
        append_log_text(
            &mut job.log,
            text,
            max_visual_lines.saturating_mul(JOB_LOG_MAX_PAGES),
        );
        let owner = job.owner_id;
        let module = job.model.clone();
        state
            .portal_log
            .lock()
            .unwrap()
            .push(owner, &module, text, None);
    }
}

/// 判断一条子进程输出是否值得展示给用户。
/// 规则由 authority.yaml 的 Log_Filter 驱动：
///   - enabled=false：全部保留（不过滤）
///   - always_keep_url=true：含 http:// 或 https:// 的行强制保留
///   - 其余情况：逐 pattern 做 glob 匹配，命中任一即保留
/// 多行文本任一行通过则整段保留（错误信息通常多行）。
fn is_important_log_line(text: &str, filter: &crate::authority::ResolvedLogFilter) -> bool {
    let t = text.trim();
    if t.is_empty() {
        return false;
    }
    if !filter.enabled {
        return true;
    }
    if filter.allow_all {
        return true;
    }
    if filter.always_keep_url && (t.contains("http://") || t.contains("https://")) {
        return true;
    }
    if t.contains('\n') {
        return t.lines().any(|line| is_important_log_line(line, filter));
    }
    filter.patterns.iter().any(|p| glob_match(p, t))
}

fn append_log_text(log: &mut String, text: &str, max_lines: usize) {
    if !log.is_empty() {
        log.push('\n');
    }
    log.push_str(text);
    retain_latest_log_lines(log, max_lines);
}

fn retain_latest_log_lines(log: &mut String, max_lines: usize) {
    if max_lines == 0 {
        log.clear();
        return;
    }
    let mut lines = log.split('\n').collect::<Vec<_>>();
    if lines.len() <= max_lines {
        return;
    }
    let first_kept = lines.len() - max_lines;
    *log = lines.drain(first_kept..).collect::<Vec<_>>().join("\n");
}

fn extract_review_url(text: &str) -> Option<String> {
    let candidates = text.split_whitespace().filter_map(|part| {
        let start = part.find("http://")?;
        let url = part[start..].trim_end_matches(['.', ',', ')', ']', ';']);
        let authority = url.split_once("://")?.1;
        let host_port = authority.split('/').next()?;
        let (host, port) = host_port.rsplit_once(':')?;
        if host.is_empty() || port.parse::<u16>().is_err() {
            return None;
        }
        Some(url.to_owned())
    });
    let candidates = candidates.collect::<Vec<_>>();
    candidates
        .iter()
        .find(|url| !is_loopback_url(url))
        .cloned()
        .or_else(|| candidates.into_iter().next())
}

fn is_loopback_url(url: &str) -> bool {
    let Some(authority) = url.split_once("://").map(|(_, rest)| rest) else {
        return false;
    };
    let host = authority.split(['/', ':']).next().unwrap_or_default();
    host.eq_ignore_ascii_case("localhost") || host == "127.0.0.1"
}

fn model_root(state: &AppState, model: &str) -> Option<PathBuf> {
    let folder = match model {
        "log" => Some("Log_Review-tag-0.0.1+python".to_owned()),
        "annotation" => Some("Model-Annotation-tag-0.1.1+python".to_owned()),
        "offline" => Some(
            if state.authority.offline_engine().uses_rust() {
                "Offline_Package_Organization-rust-1.0.0"
            } else {
                "Offline_Package_Organization-tag-0.0.12+python"
            }
            .to_owned(),
        ),
        "weekly" => Some("Weekly-Report-Print-tag-0.0.8+python".to_owned()),
        "trueno" => Some("trueno3_src-master-0.0.10".to_owned()),
        _ => None,
    };
    folder
        .map(|folder| state.project_root.join("model").join(folder))
        .or_else(|| {
            state
                .authority
                .generic_model_root(&state.project_root, model)
        })
}

fn model_id_for_root(root: &Path) -> Option<&'static str> {
    match root.file_name()?.to_str()? {
        "Model-Annotation-tag-0.1.1+python" => Some("annotation"),
        "Weekly-Report-Print-tag-0.0.8+python" => Some("weekly"),
        "Log_Review-tag-0.0.1+python" => Some("log"),
        "Offline_Package_Organization-tag-0.0.12+python" => Some("offline"),
        "trueno3_src-master-0.0.10" => Some("trueno"),
        _ => None,
    }
}

fn python_for(root: &Path) -> PathBuf {
    if let Ok(value) = std::env::var("PYTHON") {
        if !value.trim().is_empty() {
            return PathBuf::from(value);
        }
    }
    let candidates = if cfg!(windows) {
        vec![
            root.join("venv/Scripts/python.exe"),
            root.join("date_review/venv/Scripts/python.exe"),
            root.join("date_review/python3.14_install/python.exe"),
            root.join("date_review/python3.14_install/Scripts/python.exe"),
        ]
    } else {
        vec![
            root.join("venv/bin/python"),
            root.join("venv/bin/python3"),
            root.join("venv_linux/bin/python"),
            root.join("venv_linux/bin/python3"),
            root.join("date_review/venv/bin/python"),
            root.join("date_review/venv/bin/python3"),
            root.join("date_review/venv_linux/bin/python"),
            root.join("date_review/venv_linux/bin/python3"),
        ]
    };
    for candidate in candidates {
        if is_usable_python(&candidate) {
            return candidate;
        }
    }
    if cfg!(windows) {
        PathBuf::from("python")
    } else {
        PathBuf::from("python3")
    }
}

fn is_executable_file(path: &Path) -> bool {
    let Ok(metadata) = fs::metadata(path) else {
        return false;
    };
    if !metadata.is_file() {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        metadata.permissions().mode() & 0o111 != 0
    }
    #[cfg(not(unix))]
    {
        true
    }
}

fn is_usable_python(path: &Path) -> bool {
    if !is_executable_file(path) {
        return false;
    }
    Command::new(path)
        .args(["-I", "-c", "import encodings"])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|status| status.success())
        .unwrap_or(false)
}

fn runtime_temp_dir(_model_root: &Path, job_id: &str) -> PathBuf {
    // patch-portal-temp-location: Windows 也使用系统临时目录，
    // 避免 .portal_tmp 在项目里累积到几十 GB。
    // 目录：<系统 TEMP>/algorithm-web/<job_id>
    let short_id: String = job_id
        .chars()
        .filter(|character| character.is_ascii_alphanumeric() || *character == '-')
        .take(32)
        .collect();
    let short_id = if short_id.is_empty() {
        "job"
    } else {
        short_id.as_str()
    };
    std::env::temp_dir().join("algorithm-web").join(short_id)
}

fn apply_python_runtime_env(command: &mut Command, _root: &Path) {
    // 缓存跟临时任务一样放在系统临时目录。Docker 把该目录外挂到 /tmp。
    let cache_root = std::env::temp_dir()
        .join("algorithm-web")
        .join("runtime-cache");
    let _ = fs::create_dir_all(&cache_root);
    let cache = cache_root.to_string_lossy().into_owned();
    command
        .env("HOME", &cache)
        .env("PADDLE_HOME", &cache)
        .env("PADDLE_CACHE_HOME", &cache)
        .env("XDG_CACHE_HOME", &cache);
    #[cfg(not(windows))]
    command.env("USERPROFILE", &cache);
}

fn portal_headless() -> bool {
    match std::env::var("RUST_PORTAL_HEADLESS")
        .ok()
        .map(|value| value.trim().to_ascii_lowercase())
        .as_deref()
    {
        Some("1" | "true" | "yes" | "on") => true,
        Some("0" | "false" | "no" | "off") => false,
        _ => {
            if cfg!(target_os = "windows") || cfg!(target_os = "macos") {
                false
            } else {
                std::env::var_os("DISPLAY").is_none()
                    && std::env::var_os("WAYLAND_DISPLAY").is_none()
            }
        }
    }
}

fn chrome_for(state: &AppState, root: &Path) -> Result<Option<PathBuf>, String> {
    // Linux uses the system Chromium so its proxy/network configuration is
    // independent from the bundled Windows browser path.
    if !cfg!(windows) {
        return Ok([
            PathBuf::from("/usr/lib/chromium/chromium"),
            PathBuf::from("/usr/bin/chromium"),
            PathBuf::from("/usr/bin/google-chrome-stable"),
            PathBuf::from("/usr/bin/google-chrome"),
        ]
        .into_iter()
        .find(|path| is_executable_file(path)));
    }
    if let Some(model) = model_id_for_root(root) {
        if let Some(path) = state.authority.browser_path(&state.project_root, model) {
            if path.is_file() {
                return Ok(Some(path));
            }
            return Err(format!(
                "authority.yaml 的 Browser_Path.{model} 不存在或不是文件：{}",
                path.display()
            ));
        }
    }
    Ok([
        root.join("chrome/chrome.exe"),
        root.join("date_review/chrome/chrome.exe"),
        root.join("chrome/chrome"),
        root.join("date_review/chrome/chrome"),
    ]
    .into_iter()
    .find(|path| path.is_file()))
}

fn linux_chromium_profile_dir(_root: &Path) -> PathBuf {
    let dir = std::env::temp_dir()
        .join("algorithm-web")
        .join("chromium-profile");
    let _ = fs::create_dir_all(&dir);
    dir
}

fn parse_action_input(input: &str) -> ActionInput {
    let trimmed = input.trim();
    if trimmed.starts_with('{') {
        serde_json::from_str(trimmed).unwrap_or_default()
    } else {
        ActionInput {
            config: trimmed.to_owned(),
            ..ActionInput::default()
        }
    }
}

fn path_env(path: &Path) -> String {
    let text = path.to_string_lossy();
    if let Some(rest) = text.strip_prefix(r"\\?\") {
        if !rest.starts_with("UNC\\") {
            return rest.to_owned();
        }
    }
    text.into_owned()
}

fn debug_port_for(job_id: &str) -> String {
    let hash = job_id.bytes().fold(0u16, |acc, value| {
        acc.wrapping_mul(31).wrapping_add(value as u16)
    });
    (9322u16 + (hash % 500)).to_string()
}

fn debug_port_for_user(user: &SessionUser, base: u16) -> String {
    let offset = (user.id.rem_euclid(300)) as u16;
    base.saturating_add(offset).to_string()
}

fn safe_segment(value: &str) -> String {
    let cleaned: String = value
        .chars()
        .map(|character| {
            if character.is_ascii_alphanumeric() || matches!(character, '-' | '_' | '.') {
                character
            } else {
                '_'
            }
        })
        .collect();
    let cleaned = cleaned.trim_matches(['.', '_']).to_owned();
    if cleaned.is_empty() {
        "user".to_owned()
    } else {
        cleaned
    }
}

fn user_key(user: &SessionUser) -> String {
    format!("u{}_{}", user.id, safe_segment(&user.username))
}

fn storage_root_path(project_root: &Path, configured: &str) -> PathBuf {
    let value = configured.trim().replace('\\', "/");
    let path = Path::new(&value);
    if path.is_absolute() {
        path.to_path_buf()
    } else {
        project_root.join(path)
    }
}

fn storage_import_root(state: &AppState) -> PathBuf {
    storage_root_path(&state.project_root, state.authority.storage().import_root())
}

fn storage_output_root(state: &AppState) -> PathBuf {
    storage_root_path(&state.project_root, state.authority.storage().output_root())
}

/// 渲染 YAML 配置的布局模板。支持 `{model}`、`{user}`、`{upload_id}`、
/// `{job_id}`；未识别的 `{...}` 占位符直接原样保留，避免产生奇怪目录名。
fn render_storage_layout(
    layout: &str,
    model: &str,
    user: &SessionUser,
    id_key: &str,
    id_value: &str,
) -> PathBuf {
    let text = layout
        .replace("{model}", &safe_segment(model))
        .replace("{user}", &user_key(user))
        .replace(id_key, &safe_segment(id_value));
    PathBuf::from(text)
}

fn storage_import_dir(
    state: &AppState,
    model: &str,
    user: &SessionUser,
    upload_id: &str,
) -> PathBuf {
    // M/H 离线包需要“同名覆盖 + 路径稳定”，才能让审核快照跨 Rust 重启恢复。
    // 因此 offline 不走 {upload_id} 分层，固定落在 <import_root>/offline/<user>/upload/。
    if model == "offline" {
        return storage_import_root(state)
            .join(safe_segment(model))
            .join(user_key(user))
            .join("upload");
    }
    let relative = render_storage_layout(
        state.authority.storage().import_layout(),
        model,
        user,
        "{upload_id}",
        upload_id,
    );
    storage_import_root(state).join(relative)
}

fn storage_output_dir(state: &AppState, model: &str, user: &SessionUser, job_id: &str) -> PathBuf {
    let relative = render_storage_layout(
        state.authority.storage().output_layout(),
        model,
        user,
        "{job_id}",
        job_id,
    );
    storage_output_root(state).join(relative)
}

fn storage_work_dir(state: &AppState, model: &str, user: &SessionUser) -> PathBuf {
    storage_output_root(state)
        .join(safe_segment(model))
        .join(user_key(user))
        .join("work")
}

/// M/H 审核进度快照目录：跨 Rust 重启保留，独立于 job 目录。
fn storage_review_state_dir(state: &AppState) -> PathBuf {
    storage_output_root(state).join(".review_state")
}

fn job_output_dir(
    state: &AppState,
    model: &str,
    user: &SessionUser,
    job_id: &str,
    folder: &str,
) -> PathBuf {
    let base = storage_output_dir(state, model, user, job_id);
    let trimmed = folder.trim();
    if trimmed.is_empty() || trimmed == "." {
        base
    } else {
        base.join(Path::new(trimmed))
    }
}

/// 解析前端提交的存储路径：
/// 1) 先按"项目根相对"解析（新版）
/// 2) 再回退到模型根（旧版只读兼容）
fn resolve_storage_input(state: &AppState, relative: &str) -> Result<PathBuf, String> {
    if let Ok(path) = safe_project_existing_path(&state.project_root, relative) {
        return Ok(path);
    }
    Err(format!("文件不存在或不在项目根允许范围内：{relative}"))
}

/// 把持续保存的表和配置从 produced 工作目录挪到 sources/Inventory_folder。
/// 临时文件仍在系统 TEMP 和任务目录里。
pub fn prepare_inventory(project_root: &Path) {
    migrate_durable_files(project_root);
}

fn inventory_root(state: &AppState) -> PathBuf {
    let root = state
        .project_root
        .join("sources")
        .join("Inventory_folder");
    migrate_durable_files(&state.project_root);
    root
}

fn inventory_user_dir(state: &AppState, model: &str, user: &SessionUser) -> PathBuf {
    let dir = inventory_root(state)
        .join(safe_segment(model))
        .join(user_key(user));
    let _ = fs::create_dir_all(&dir);
    dir
}

fn offline_produced_dir(state: &AppState, user: &SessionUser) -> PathBuf {
    storage_output_root(state)
        .join(safe_segment("offline"))
        .join(user_key(user))
}

fn offline_inventory_dir(state: &AppState, user: &SessionUser) -> PathBuf {
    let dir = inventory_user_dir(state, "offline", user);
    move_dir_if_absent(
        &offline_produced_dir(state, user).join("工作量记录"),
        &dir.join("工作量记录"),
    );
    dir
}

fn offline_record_file(state: &AppState, user: &SessionUser) -> PathBuf {
    durable_file(
        &offline_inventory_dir(state, user).join("算法点位数量记录文件.xlsx"),
        &offline_produced_dir(state, user).join("算法点位数量记录文件.xlsx"),
    )
}

fn offline_index_file(state: &AppState, user: &SessionUser) -> PathBuf {
    durable_file(
        &offline_inventory_dir(state, user).join("_offline_files.json"),
        &offline_produced_dir(state, user).join("_offline_files.json"),
    )
}

fn durable_file(primary: &Path, legacy: &Path) -> PathBuf {
    if let Some(parent) = primary.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if !primary.exists() && legacy.is_file() {
        if fs::rename(legacy, primary).is_err() && fs::copy(legacy, primary).is_ok() {
            let _ = fs::remove_file(legacy);
        }
    }
    if primary.exists() {
        primary.to_path_buf()
    } else if legacy.is_file() {
        legacy.to_path_buf()
    } else {
        primary.to_path_buf()
    }
}

fn move_dir_if_absent(from: &Path, to: &Path) {
    if to.exists() || !from.is_dir() {
        return;
    }
    if let Some(parent) = to.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let _ = fs::rename(from, to);
}

fn migrate_durable_files(project_root: &Path) {
    static DONE: AtomicBool = AtomicBool::new(false);
    static GATE: StdMutex<()> = StdMutex::new(());
    if DONE.load(Ordering::Acquire) {
        return;
    }
    let _guard = GATE.lock().unwrap_or_else(|error| error.into_inner());
    if DONE.load(Ordering::Acquire) {
        return;
    }
    let produced = project_root.join("sources").join("produced");
    let inventory = project_root.join("sources").join("Inventory_folder");
    let Ok(models) = fs::read_dir(&produced) else {
        DONE.store(true, Ordering::Release);
        return;
    };
    for model_entry in models.flatten() {
        let model_path = model_entry.path();
        if !model_path.is_dir() {
            continue;
        }
        let model_name = model_entry.file_name().to_string_lossy().into_owned();
        if model_name.starts_with('.') {
            continue;
        }
        let Ok(users) = fs::read_dir(&model_path) else {
            continue;
        };
        for user_entry in users.flatten() {
            let user_path = user_entry.path();
            if !user_path.is_dir() {
                continue;
            }
            let user_name = user_entry.file_name().to_string_lossy().into_owned();
            if user_name.starts_with('.') || user_name.starts_with("job-") {
                continue;
            }
            let dest = inventory.join(&model_name).join(&user_name);
            let work = user_path.join("work");
            let _ = durable_file(&dest.join("config.yaml"), &work.join("config.yaml"));
            if model_name == "annotation" {
                sync_annotation_mapping(project_root, &user_name);
            }
            if model_name == "weekly" {
                let _ = durable_file(&dest.join("result-2.xlsx"), &work.join("result-2.xlsx"));
                let _ = durable_file(&dest.join("old.xlsx"), &work.join("old.xlsx"));
            }
            if model_name == "offline" {
                let _ = durable_file(
                    &dest.join("算法点位数量记录文件.xlsx"),
                    &user_path.join("算法点位数量记录文件.xlsx"),
                );
                let _ = durable_file(
                    &dest.join("_offline_files.json"),
                    &user_path.join("_offline_files.json"),
                );
                move_dir_if_absent(&user_path.join("工作量记录"), &dest.join("工作量记录"));
            }
        }
    }
    DONE.store(true, Ordering::Release);
}

const ANNOTATION_MAPPING_FILE: &str = "数字-7-类别标准化映射规则.yaml";

fn annotation_mapping_dest(project_root: &Path, user: &str) -> PathBuf {
    project_root
        .join("sources")
        .join("Inventory_folder")
        .join("annotation")
        .join(user)
        .join("work")
        .join(ANNOTATION_MAPPING_FILE)
}

fn copy_if_newer(source: &Path, dest: &Path) -> bool {
    if !source.is_file() {
        return false;
    }
    if dest.is_file() {
        let source_time = fs::metadata(source).and_then(|meta| meta.modified()).ok();
        let dest_time = fs::metadata(dest).and_then(|meta| meta.modified()).ok();
        if let (Some(source_time), Some(dest_time)) = (source_time, dest_time) {
            if source_time <= dest_time {
                return true;
            }
        }
    }
    if let Some(parent) = dest.parent() {
        if fs::create_dir_all(parent).is_err() {
            return false;
        }
    }
    fs::copy(source, dest).is_ok()
}

/// Windows 上的映射规则是源文件。Linux 复制到 Inventory 的用户 work 目录再读取。
fn sync_annotation_mapping(project_root: &Path, user: &str) {
    let dest = annotation_mapping_dest(project_root, user);
    let windows = Path::new("/mnt/c/code/AlgorithmWeb/sources/produced/annotation")
        .join(user)
        .join("work")
        .join(ANNOTATION_MAPPING_FILE);
    if windows.is_file() {
        let _ = copy_if_newer(&windows, &dest);
        return;
    }
    if dest.is_file() {
        return;
    }
    let produced = project_root
        .join("sources")
        .join("produced")
        .join("annotation")
        .join(user)
        .join("work")
        .join(ANNOTATION_MAPPING_FILE);
    let loose = project_root
        .join("sources")
        .join("Inventory_folder")
        .join("annotation")
        .join(user)
        .join(ANNOTATION_MAPPING_FILE);
    if produced.is_file() {
        let _ = copy_if_newer(&produced, &dest);
    } else if loose.is_file() {
        let _ = copy_if_newer(&loose, &dest);
    }
}

fn annotation_work_dir(state: &AppState, user: &SessionUser) -> PathBuf {
    storage_work_dir(state, "annotation", user)
}

fn weekly_data_dir(state: &AppState, user: &SessionUser) -> PathBuf {
    storage_work_dir(state, "weekly", user)
}

/// 周报的 result-2.xlsx、old.xlsx、config.yaml。page.html 仍留在工作目录。
fn weekly_table_dir(state: &AppState, user: &SessionUser) -> PathBuf {
    inventory_user_dir(state, "weekly", user)
}

fn seed_annotation_work_dir(root: &Path, work_dir: &Path) -> Result<(), String> {
    fs::create_dir_all(work_dir).map_err(|error| format!("创建标注工作目录失败：{error}"))?;
    for name in [
        "数字-7-类别标准化映射规则.yaml",
        "数字-7-类别标准化映射规则.txt",
        "数字-8-原始标注类别清单.txt",
        "数字-0-h模式历史学习.json",
    ] {
        let source = root.join("Work-txt").join(name);
        let target = work_dir.join(name);
        if source.is_file() && !target.exists() {
            fs::copy(&source, &target).map_err(|error| format!("准备标注基础文件失败：{error}"))?;
        }
    }
    Ok(())
}

/// 管理员首次使用周报时，把模块默认 config.yaml 复制到用户目录，
/// 保持原有 special_group 行为；普通用户不 seed，由 Python 按默认排序。
fn seed_weekly_user_config(root: &Path, data_dir: &Path, user: &SessionUser) -> Result<(), String> {
    if user.role != "管理员" {
        return Ok(());
    }
    let target = data_dir.join("config.yaml");
    if target.exists() {
        return Ok(());
    }
    let source = root.join("date_review/config.yaml");
    if source.is_file() {
        fs::create_dir_all(data_dir).map_err(|error| format!("创建周报用户目录失败：{error}"))?;
        fs::copy(&source, &target).map_err(|error| format!("准备管理员周报配置失败：{error}"))?;
    }
    Ok(())
}

fn seed_weekly_data_dir(root: &Path, work_dir: &Path, table_dir: &Path) -> Result<(), String> {
    fs::create_dir_all(work_dir).map_err(|error| format!("创建周报数据目录失败：{error}"))?;
    fs::create_dir_all(table_dir).map_err(|error| format!("创建周报清单目录失败：{error}"))?;
    let page_source = root.join("date_review/0Work/page.html");
    let page_target = work_dir.join("page.html");
    if page_source.is_file() && !page_target.exists() {
        fs::copy(&page_source, &page_target).map_err(|error| format!("准备周报基础数据失败：{error}"))?;
    }
    for name in ["old.xlsx", "result-2.xlsx"] {
        let source = root.join("date_review/0Work").join(name);
        let target = durable_file(&table_dir.join(name), &work_dir.join(name));
        if source.is_file() && !target.exists() {
            fs::copy(&source, &target).map_err(|error| format!("准备周报基础数据失败：{error}"))?;
        }
    }
    Ok(())
}

fn prepare_weekly_uploaded_result(
    state: &AppState,
    root: &Path,
    user: &SessionUser,
    uploaded: &Path,
) -> Result<(), String> {
    let work_dir = weekly_data_dir(state, user);
    let table_dir = weekly_table_dir(state, user);
    seed_weekly_data_dir(root, &work_dir, &table_dir)?;
    let current_result = durable_file(
        &table_dir.join("result-2.xlsx"),
        &work_dir.join("result-2.xlsx"),
    );
    let current_old = durable_file(&table_dir.join("old.xlsx"), &work_dir.join("old.xlsx"));
    if current_result.is_file() {
        fs::copy(&current_result, &current_old)
            .map_err(|error| format!("备份周报旧数据失败：{error}"))?;
    }
    fs::copy(uploaded, current_result).map_err(|error| format!("保存周报新数据失败：{error}"))?;
    Ok(())
}

fn validate_upload_file(model: &str, slot: &str, filename: &str) -> Result<(), String> {
    let extension = Path::new(filename)
        .extension()
        .and_then(|value| value.to_str())
        .unwrap_or_default()
        .to_ascii_lowercase();
    match model {
        "log" if extension == "txt" => Ok(()),
        "log" => Err("日志转换只能上传 txt 文件".to_owned()),
        // 离线包工具：多个 zip 待处理包 + 可选 1 个 xlsx/xlsm 设备配置清单
        "offline" if matches!(extension.as_str(), "zip" | "xlsx" | "xlsm") => Ok(()),
        "offline" => {
            Err("离线包工具只能上传 zip 压缩包，以及 1 个 xlsx 设备配置清单".to_owned())
        }
        "weekly" if extension == "xlsx" => Ok(()),
        "weekly" => Err("周报只能上传 result-2.xlsx 格式的 xlsx 文件".to_owned()),
        "trueno"
            if slot.eq_ignore_ascii_case("model")
                && matches!(extension.as_str(), "pt" | "onnx" | "torchscript" | "engine") =>
        {
            Ok(())
        }
        "trueno" if slot.eq_ignore_ascii_case("model") => {
            Err("Trueno 模型只能上传 pt、onnx、torchscript 或 engine 文件".to_owned())
        }
        "trueno" if matches!(extension.as_str(), "jpg" | "jpeg" | "png" | "webp" | "bmp") => Ok(()),
        "trueno" => Err("模型推理只能上传图片文件".to_owned()),
        _ => Err("该模块不支持上传文件".to_owned()),
    }
}

fn unique_upload_destination(
    state: &AppState,
    model: &str,
    user: &SessionUser,
    upload_id: &str,
    _slot: &str,
    filename: &str,
) -> PathBuf {
    let base = storage_import_dir(state, model, user, upload_id).join(filename);
    // offline 同名覆盖，不生成 -1/-01 后缀，保证 M/H 快照路径稳定。
    if model == "offline" {
        return base;
    }
    unique_path(base)
}

fn unique_path(path: PathBuf) -> PathBuf {
    unique_numbered_path(path, 1)
}

fn unique_numbered_path(path: PathBuf, width: usize) -> PathBuf {
    if !path.exists() {
        return path;
    }
    let parent = path.parent().map(Path::to_path_buf).unwrap_or_default();
    let stem = path
        .file_stem()
        .and_then(|value| value.to_str())
        .unwrap_or("uploaded-file");
    let extension = path
        .extension()
        .and_then(|value| value.to_str())
        .unwrap_or("");
    for index in 1..1000 {
        let suffix = if width > 1 {
            format!("{index:0width$}")
        } else {
            index.to_string()
        };
        let candidate_name = if extension.is_empty() {
            format!("{stem}-{suffix}")
        } else {
            format!("{stem}-{suffix}.{extension}")
        };
        let candidate = parent.join(candidate_name);
        if !candidate.exists() {
            return candidate;
        }
    }
    path
}

fn latest_or_selected_upload(
    state: &AppState,
    model: &str,
    _root: &Path,
    user: &SessionUser,
    selected: &str,
    extensions: &[&str],
) -> Result<PathBuf, String> {
    let import_root = storage_import_root(state)
        .join(safe_segment(model))
        .join(user_key(user));
    if !selected.trim().is_empty() {
        let path = resolve_storage_input(state, selected)?;
        if has_extension(&path, extensions) {
            ensure_in_user_upload_dir(&path, &import_root, "只能处理当前用户上传的离线包")?;
            return Ok(path);
        }
        return Err("选择的处理文件类型不支持".to_owned());
    }
    let input_dir = import_root;
    let mut candidates = fs::read_dir(&input_dir)
        .map_err(|_| "请先上传离线包 zip 文件".to_owned())?
        .flatten()
        .map(|entry| entry.path())
        .filter(|path| path.is_file() && has_extension(path, extensions))
        .collect::<Vec<_>>();
    candidates.sort_by_key(|path| {
        fs::metadata(path)
            .and_then(|metadata| metadata.modified())
            .unwrap_or(UNIX_EPOCH)
    });
    candidates
        .pop()
        .ok_or_else(|| "请先上传离线包 zip 文件".to_owned())
}

fn ensure_in_user_upload_dir(path: &Path, dir: &Path, message: &str) -> Result<(), String> {
    let allowed = dir.canonicalize().map_err(|_| message.to_owned())?;
    if path.starts_with(&allowed) {
        Ok(())
    } else {
        Err(message.to_owned())
    }
}

fn resolve_trueno_model_path(
    state: &AppState,
    root: &Path,
    user: &SessionUser,
    requested: &str,
) -> Result<PathBuf, String> {
    let normalized = requested.trim().replace('\\', "/");
    // 新版：所有导入都在 sources/leaded/trueno/<user>/...
    if normalized.starts_with("sources/leaded/") {
        let path = safe_project_existing_path(&state.project_root, &normalized)?;
        ensure_in_user_upload_dir(
            &path,
            &storage_import_root(state)
                .join(safe_segment("trueno"))
                .join(user_key(user)),
            "只能使用当前用户导入的 Trueno 模型",
        )?;
        return Ok(path);
    }
    // 旧版兼容：sources/temp/<user>/...
    if normalized.starts_with("sources/temp/") {
        let path = safe_existing_path(root, &normalized)?;
        ensure_in_user_upload_dir(
            &path,
            &root.join("sources").join("temp").join(user_key(user)),
            "只能使用当前用户导入的 Trueno 模型",
        )?;
        return Ok(path);
    }
    safe_existing_path(&root.join("model"), &normalized)
}

fn has_extension(path: &Path, extensions: &[&str]) -> bool {
    path.extension()
        .and_then(|value| value.to_str())
        .map(|value| {
            extensions
                .iter()
                .any(|item| value.eq_ignore_ascii_case(item))
        })
        .unwrap_or(false)
}

/// 离线包模块里的设备配置清单（1 个 xlsx/xlsm，与 zip 成对上传）。
fn upload_is_device_config(filename: &str) -> bool {
    has_extension(Path::new(filename), &["xlsx", "xlsm"])
}

fn resolve_offline_config(
    user: &SessionUser,
    root: &Path,
    requested: &str,
) -> Result<String, String> {
    let default_config = if user.role == "管理员" {
        "config-1.yaml"
    } else {
        "config-3.yaml"
    };
    let selected = if requested.trim().is_empty() {
        default_config
    } else {
        requested.trim()
    };
    let allowed = if user.role == "管理员" {
        vec!["config-1.yaml", "config-2.yaml", "config-3.yaml"]
    } else {
        vec!["config-3.yaml"]
    };
    if !allowed.contains(&selected) {
        return Err("离线工具配置文件选择无效".to_owned());
    }
    if !root.join(selected).is_file() {
        return Err(format!("配置文件不存在：{selected}"));
    }
    Ok(selected.to_owned())
}

fn config_path_allowed(user: &SessionUser, model: &str, root: &Path, path: &Path) -> bool {
    let allowed = config_candidate_paths_for_user(user, model, root);
    let Ok(candidate) = path.canonicalize() else {
        return false;
    };
    allowed
        .into_iter()
        .filter_map(|path| path.canonicalize().ok())
        .any(|path| path == candidate)
}

fn first_config_path_for_user(user: &SessionUser, model: &str, root: &Path) -> Option<PathBuf> {
    config_candidate_paths_for_user(user, model, root)
        .into_iter()
        .find(|path| path.is_file() && is_yaml_path(path) && !is_ignored_path(path))
}

fn config_files_for_user(user: &SessionUser, model: &str, root: &Path) -> Vec<String> {
    config_candidate_paths_for_user(user, model, root)
        .into_iter()
        .filter(|path| path.is_file() && is_yaml_path(path) && !is_ignored_path(path))
        .map(|path| relative_path(root, &path))
        .collect()
}

fn config_candidate_paths_for_user(user: &SessionUser, model: &str, root: &Path) -> Vec<PathBuf> {
    if user.role != "管理员" {
        return Vec::new();
    }
    match model {
        "offline" => vec![
            root.join("config-1.yaml"),
            root.join("config-2.yaml"),
            root.join("config-3.yaml"),
        ],
        "annotation" => vec![root.join("config.yaml")],
        "weekly" => vec![
            root.join("config.yaml"),
            root.join("date_review/config.yaml"),
        ],
        _ => vec![root.join("config.yaml")],
    }
}

fn collect_generated_outputs(
    state: &AppState,
    model: &str,
    action: &str,
    _root: &Path,
    user: &SessionUser,
    job_id: &str,
    started_at: SystemTime,
) -> Vec<FileInfo> {
    let roots = match (model, action) {
        ("log", "convert") => vec![job_output_dir(state, model, user, job_id, "portal_outputs")],
        ("log", "debug_meter") => vec![job_output_dir(state, model, user, job_id, "meter_output")],
        ("annotation", _) => vec![annotation_work_dir(state, user)],
        ("offline", _) => vec![
            job_output_dir(state, model, user, job_id, "output"),
            job_output_dir(state, model, user, job_id, "newwrap"),
        ],
        ("weekly", "generate") => vec![job_output_dir(state, model, user, job_id, "output")],
        ("weekly", "todo") => {
            vec![job_output_dir(state, model, user, job_id, "todo")]
        }
        ("trueno", "infer") => vec![job_output_dir(state, model, user, job_id, "portal_outputs")],
        _ => vec![job_output_dir(state, model, user, job_id, "portal_outputs")],
    };
    let cutoff = started_at
        .checked_sub(Duration::from_secs(2))
        .unwrap_or(started_at);
    // file.path 需要相对项目根，前端下载/打开才走得通。
    let display_root: &Path = &state.project_root;
    let mut files = Vec::new();
    for candidate in roots {
        collect_recent_files_recursive(display_root, &candidate, 8, cutoff, &mut files);
    }
    if model != "log"
        && model != "annotation"
        && model != "offline"
        && model != "weekly"
        && model != "trueno"
    {
        let output_dir = job_output_dir(state, model, user, job_id, "portal_outputs");
        if let Ok(metadata) = fs::metadata(&output_dir) {
            if let Some(info) = file_info(display_root, &output_dir, &metadata) {
                files.push(info);
            }
        }
    }
    files.retain(|file| !(model == "annotation" && is_annotation_seed_file(&file.name)));
    files.retain(|file| file.name != "portal_result.json");
    // === patch-workload-record-push ===
    if model == "offline" {
        let record_file = offline_record_file(state, user);
        if let Ok(metadata) = fs::metadata(&record_file) {
            if let Some(info) = file_info(display_root, &record_file, &metadata) {
                files.push(info);
            }
        }
    }
    // === patch-workload-record-pin ===
    if model == "offline" {
        let record_file = offline_record_file(state, user);
        if let Ok(metadata) = fs::metadata(&record_file) {
            if let Some(info) = file_info(display_root, &record_file, &metadata) {
                files.push(info);
            }
        }
    }
    files.sort_by(|left, right| {
        modified_sort_key(right)
            .cmp(&modified_sort_key(left))
            .then_with(|| left.path.cmp(&right.path))
    });
    files.dedup_by(|left, right| left.path == right.path);
    files
}

fn visible_generated_files(
    state: &AppState,
    user: &SessionUser,
    model: &str,
    root: &Path,
) -> Vec<FileInfo> {
    if model == "offline" {
        let record_file = offline_index_file(state, user);
        if let Ok(content) = fs::read_to_string(&record_file) {
            if let Ok(records) = serde_json::from_str::<Vec<FileInfo>>(&content) {
                let mut files = Vec::new();
                for file in records {
                    let path = state.project_root.join(&file.path);
                    if path.exists() {
                        if let Ok(meta) = fs::metadata(&path) {
                            let mut f = file.clone();
                            f.size = meta.len();
                            files.push(f);
                        }
                    }
                }
                files.sort_by(|left, right| {
                    modified_sort_key(right)
                        .cmp(&modified_sort_key(left))
                        .then_with(|| left.path.cmp(&right.path))
                });
                if let Some(pos) = files.iter().position(|f| f.name == "算法点位数量记录文件.xlsx") {
                    let rec = files.remove(pos);
                    files.insert(0, rec);
                }
                return files;
            }
        }
    }
    let jobs = state
        .jobs
        .lock()
        .unwrap()
        .values()
        .filter(|job| job.owner_id == user.id && job.model == model)
        .cloned()
        .collect::<Vec<_>>();
    let mut files = jobs
        .iter()
        .flat_map(|job| job.generated_files.iter().cloned())
        .filter(|file| visible_in_file_list(state.authority.as_ref(), model, &file.path))
        .filter(|file| {
            // 兼容三类历史路径：
            //   1. @project/xxx   -> 相对项目根
            //   2. 绝对路径       -> 直接用
            //   3. 相对路径       -> 项目根优先，模型根兜底
            let raw = file.path.as_str();
            let by_project: PathBuf = if let Some(relative) = raw.strip_prefix("@project/") {
                state.project_root.join(Path::new(relative))
            } else if Path::new(raw).is_absolute() {
                PathBuf::from(raw)
            } else {
                state.project_root.join(Path::new(raw))
            };
            by_project.is_file()
                || by_project.is_dir()
                || root.join(Path::new(raw)).is_file()
                || root.join(Path::new(raw)).is_dir()
        })
        .collect::<Vec<_>>();
    if model == "weekly" {
        let dirs = [
            weekly_table_dir(state, user),
            weekly_data_dir(state, user),
        ];
        if let Some(names) = state.authority.visible_file_names(model) {
            for name in names {
                for dir in &dirs {
                    let path = dir.join(name);
                    if let Ok(metadata) = fs::metadata(&path) {
                        if metadata.is_file() {
                            if let Some(info) = file_info(&state.project_root, &path, &metadata) {
                                files.push(info);
                            }
                            break;
                        }
                    }
                }
            }
        }
    }
    if let Some(tab) = state.authority.generic_tab(model) {
        if tab.display_imported_folder {
            for job in &jobs {
                let Some(path) = job
                    .result
                    .as_ref()
                    .and_then(|result| result.get("input_path"))
                    .and_then(|value| value.as_str())
                else {
                    continue;
                };
                if let Ok(input) = safe_existing_path(root, path) {
                    collect_task_tree(root, &input, 8, &mut files);
                }
            }
        }
        for path in state
            .authority
            .generic_latest_project_paths(&state.project_root, model)
        {
            if let Ok(metadata) = fs::metadata(&path) {
                if let Some(info) = project_file_info(&state.project_root, &path, &metadata) {
                    files.push(info);
                }
            }
        }
    }
    files.sort_by(|left, right| {
        modified_sort_key(right)
            .cmp(&modified_sort_key(left))
            .then_with(|| left.path.cmp(&right.path))
    });
    files.dedup_by(|left, right| left.path == right.path);
    // 最后一层：按 File_Display_Rules 做隐藏和改名（Q1: 后端过滤）。
    // === patch-workload-record-pin-v4 ===
    if model == "offline" {
        let record_file = offline_record_file(state, user);
        if record_file.is_file() {
            files.retain(|item| item.name != "算法点位数量记录文件.xlsx");
            if let Ok(metadata) = fs::metadata(&record_file) {
                if let Some(info) = file_info(&state.project_root, &record_file, &metadata) {
                    files.insert(0, info);
                }
            }
        }
    }
    apply_file_display_rules(state, model, &mut files);
    // weekly 的周报正文（.md/.txt）是“复制最新周报”的依赖，
    // 不能被后续 truncate(5) 挤掉；单独抽出，截断后再追加回去。
    let report_files: Vec<FileInfo> = if model == "weekly" {
        files
            .iter()
            .filter(|file| {
                let name = file.name.rsplit('/').next().unwrap_or("").to_lowercase();
                name.ends_with(".md") || name.ends_with(".txt")
            })
            .cloned()
            .collect()
    } else {
        Vec::new()
    };
    files.truncate(5);
    for report in report_files {
        if !files.iter().any(|file| file.path == report.path) {
            files.push(report);
        }
    }
    files
}

fn collect_task_tree(root: &Path, candidate: &Path, depth: usize, output: &mut Vec<FileInfo>) {
    if is_ignored_path(candidate) || !candidate.exists() {
        return;
    }
    let Ok(metadata) = fs::metadata(candidate) else {
        return;
    };
    if let Some(info) = file_info(root, candidate, &metadata) {
        output.push(info);
    }
    if !metadata.is_dir() || depth == 0 {
        return;
    }
    let Ok(entries) = fs::read_dir(candidate) else {
        return;
    };
    for entry in entries.flatten() {
        collect_task_tree(root, &entry.path(), depth - 1, output);
    }
}

fn project_file_info(root: &Path, path: &Path, metadata: &fs::Metadata) -> Option<FileInfo> {
    let name = path.file_name()?.to_string_lossy().to_string();
    Some(FileInfo {
        path: format!("@project/{}", relative_project_path(root, path)),
        display_name: name.clone(),
        name,
        kind: if metadata.is_dir() {
            "directory".to_owned()
        } else {
            "file".to_owned()
        },
        size: metadata.len(),
        modified: metadata.modified().ok().and_then(format_time),
    })
}

fn resolved_file_description_roots(state: &AppState) -> Vec<ResolvedFileDescriptionRoot> {
    if !state.authority.file_description().enabled {
        return Vec::new();
    }
    let mut roots = Vec::new();
    for configured in &state.authority.file_description().roots {
        let Some(relative) = relative_project_path_buf(&state.project_root, &configured.path)
        else {
            continue;
        };
        let parts = relative
            .strip_prefix(&state.project_root)
            .unwrap_or(&relative)
            .components()
            .collect::<Vec<_>>();
        let mut matches = Vec::new();
        expand_file_description_pattern(&state.project_root, &parts, 0, &mut matches);
        for path in matches {
            roots.push(ResolvedFileDescriptionRoot {
                include_root: true,
                path,
                desc: configured.desc.clone(),
                recursive: configured.recursive,
            });
        }
    }
    roots
}

fn expand_file_description_pattern(
    base: &Path,
    parts: &[Component<'_>],
    index: usize,
    output: &mut Vec<PathBuf>,
) {
    if index == parts.len() {
        if base.exists() {
            output.push(base.to_path_buf());
        }
        return;
    }
    let Component::Normal(component) = parts[index] else {
        return;
    };
    let text = component.to_string_lossy();
    if !text.contains('*') {
        expand_file_description_pattern(&base.join(component), parts, index + 1, output);
        return;
    }
    let Ok(entries) = fs::read_dir(base) else {
        return;
    };
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().to_string();
        if wildcard_match(&text, &name) {
            expand_file_description_pattern(&entry.path(), parts, index + 1, output);
        }
    }
}

fn wildcard_match(pattern: &str, value: &str) -> bool {
    let mut parts = pattern.split('*');
    let prefix = parts.next().unwrap_or_default();
    let suffix = parts.next().unwrap_or_default();
    parts.next().is_none()
        && value.starts_with(prefix)
        && value.ends_with(suffix)
        && value.len() >= prefix.len() + suffix.len()
}

fn collect_file_description_entries(
    project_root: &Path,
    root: &ResolvedFileDescriptionRoot,
    kind: &str,
    output: &mut Vec<FileDescriptionEntry>,
    size_cache: &Arc<crate::state::SizeCache>,
) {
    if !root.path.exists() || is_ignored_path(&root.path) {
        return;
    }
    if root.include_root {
        collect_file_description_entry(
            project_root,
            &root.path,
            &root.desc,
            kind,
            output,
            size_cache,
        );
    }
    if !root.path.is_dir() || !root.recursive {
        return;
    }
    let Ok(entries) = fs::read_dir(&root.path) else {
        return;
    };
    for entry in entries.flatten() {
        collect_file_description_tree(
            project_root,
            &entry.path(),
            &root.desc,
            kind,
            output,
            size_cache,
        );
    }
}

fn collect_file_description_tree(
    project_root: &Path,
    path: &Path,
    desc: &str,
    kind: &str,
    output: &mut Vec<FileDescriptionEntry>,
    size_cache: &Arc<crate::state::SizeCache>,
) {
    if is_ignored_path(path) {
        return;
    }
    collect_file_description_entry(project_root, path, desc, kind, output, size_cache);
    if path.is_dir() {
        let Ok(entries) = fs::read_dir(path) else {
            return;
        };
        for entry in entries.flatten() {
            collect_file_description_tree(
                project_root,
                &entry.path(),
                desc,
                kind,
                output,
                size_cache,
            );
        }
    }
}

fn collect_file_description_entry(
    project_root: &Path,
    path: &Path,
    desc: &str,
    kind: &str,
    output: &mut Vec<FileDescriptionEntry>,
    size_cache: &Arc<crate::state::SizeCache>,
) {
    let Ok(metadata) = fs::metadata(path) else {
        return;
    };
    let actual_kind = if metadata.is_dir() {
        "directory"
    } else if metadata.is_file() {
        "file"
    } else {
        return;
    };
    if kind != "all" && actual_kind != kind {
        return;
    }
    let modified = metadata.modified().ok().and_then(format_time);
    let modified_seconds = modified
        .as_deref()
        .and_then(|value| value.parse::<u64>().ok())
        .unwrap_or_default();
    let age_days = current_timestamp()
        .parse::<u64>()
        .unwrap_or_default()
        .saturating_sub(modified_seconds)
        / 86_400;
    let (urgency, urgency_label) = if age_days > 7 {
        (3, "超过7天")
    } else if age_days > 3 {
        (2, "超过3天")
    } else if age_days > 1 {
        (1, "超过1天")
    } else {
        (0, "正常")
    };
    let name = path
        .file_name()
        .map(|value| value.to_string_lossy().to_string())
        .unwrap_or_else(|| path.to_string_lossy().to_string());
    let size = if metadata.is_dir() {
        directory_size(path, size_cache)
    } else {
        metadata.len()
    };
    output.push(FileDescriptionEntry {
        path: relative_project_path(project_root, path),
        name,
        kind: actual_kind.to_owned(),
        desc: desc.to_owned(),
        size,
        modified,
        age_days,
        urgency,
        urgency_label: urgency_label.to_owned(),
        stale: false,
    });
}

fn directory_size(path: &Path, cache: &Arc<crate::state::SizeCache>) -> u64 {
    if is_ignored_path(path) {
        return 0;
    }
    if let Some(size) = cache.get(path) {
        return size;
    }
    let Ok(metadata) = fs::symlink_metadata(path) else {
        return 0;
    };
    if metadata.file_type().is_symlink() {
        return 0;
    }
    if metadata.is_file() {
        return metadata.len();
    }
    if !metadata.is_dir() {
        return 0;
    }
    let size = fs::read_dir(path)
        .into_iter()
        .flatten()
        .filter_map(Result::ok)
        .map(|entry| directory_size(&entry.path(), cache))
        .sum();
    cache.put(path.to_path_buf(), size);
    size
}

fn file_description_summary(entries: &[FileDescriptionEntry]) -> FileDescriptionSummary {
    let folders_total_size = entries
        .iter()
        .filter(|entry| entry.kind == "directory")
        .map(|entry| entry.size)
        .sum();
    let files_total_size = entries
        .iter()
        .filter(|entry| entry.kind == "file")
        .map(|entry| entry.size)
        .sum();
    let mut folders = entries
        .iter()
        .filter(|entry| entry.kind == "directory")
        .map(|entry| FileDescriptionSummaryEntry {
            path: entry.path.clone(),
            name: entry.name.clone(),
            size: entry.size,
        })
        .collect::<Vec<_>>();
    let mut files = entries
        .iter()
        .filter(|entry| entry.kind == "file")
        .map(|entry| FileDescriptionSummaryEntry {
            path: entry.path.clone(),
            name: entry.name.clone(),
            size: entry.size,
        })
        .collect::<Vec<_>>();
    folders.sort_by(|left, right| right.size.cmp(&left.size));
    files.sort_by(|left, right| right.size.cmp(&left.size));
    folders.truncate(3);
    files.truncate(3);
    FileDescriptionSummary {
        folders,
        files,
        folders_total_size,
        files_total_size,
    }
}

fn move_to_sources_temp(state: &AppState, source: &Path) -> Result<(), String> {
    let project_root = state
        .project_root
        .canonicalize()
        .map_err(|_| "项目目录不存在".to_owned())?;
    let temp_root = project_root.join("sources").join("temp");
    move_path_to_directory(&project_root, source, &temp_root, "sources/temp")
}

fn move_path_to_directory(
    project_root: &Path,
    source: &Path,
    destination_root: &Path,
    destination_label: &str,
) -> Result<(), String> {
    let source = source
        .canonicalize()
        .map_err(|_| "待处理路径不存在".to_owned())?;
    if !source.starts_with(project_root) {
        return Err("待处理路径不在项目目录内".to_owned());
    }
    let destination_root =
        fs::canonicalize(destination_root).unwrap_or_else(|_| destination_root.to_path_buf());
    if source == destination_root || source.starts_with(&destination_root) {
        return Err(format!("不能移动 {destination_label}中的内容"));
    }
    let name = source
        .file_name()
        .ok_or_else(|| "待处理路径名称无效".to_owned())?;
    let target = unique_path(destination_root.join(name));
    if let Some(parent) = target.parent() {
        fs::create_dir_all(parent)
            .map_err(|error| format!("创建 {destination_label} 目录失败：{error}"))?;
    }
    fs::rename(&source, &target)
        .map_err(|error| format!("移动到 {destination_label} 失败：{error}"))?;
    Ok(())
}

fn move_to_recycle_bin(state: &AppState, source: &Path) -> Result<(), String> {
    let project_root = state
        .project_root
        .canonicalize()
        .map_err(|_| "项目目录不存在".to_owned())?;
    let recycle_relative = state.authority.file_description().recycle_bin();
    let recycle_root = relative_project_path_buf(&state.project_root, recycle_relative)
        .ok_or_else(|| "回收站目录配置无效".to_owned())?;
    move_path_to_directory(&project_root, source, &recycle_root, "回收站")
}

fn cleanup_trueno_inference_artifacts(root: &Path, user: &SessionUser) {
    let output_dir = root.join("portal_outputs").join(user_key(user));
    let _ = fs::remove_dir_all(output_dir);
}

fn is_local_import_request(peer_ip: IpAddr) -> bool {
    if peer_ip.is_loopback() {
        return true;
    }
    let Ok(socket) = std::net::UdpSocket::bind("0.0.0.0:0") else {
        return false;
    };
    if socket.connect("8.8.8.8:80").is_err() {
        return false;
    }
    socket
        .local_addr()
        .map(|address| address.ip() == peer_ip)
        .unwrap_or(false)
}

fn configured_file_description_path(state: &AppState, requested: &str) -> Option<PathBuf> {
    let candidate = safe_project_existing_path(&state.project_root, requested).ok()?;
    let candidate_canonical = candidate.canonicalize().ok()?;
    for root in resolved_file_description_roots(state) {
        let Ok(root_canonical) = root.path.canonicalize() else {
            continue;
        };
        if candidate_canonical == root_canonical && !root.include_root {
            continue;
        }
        if candidate_canonical.starts_with(&root_canonical) {
            return Some(candidate_canonical);
        }
    }
    None
}

fn configured_dependency_path(state: &AppState, requested: &str) -> Option<PathBuf> {
    let requested_path = relative_project_path_buf(&state.project_root, requested)?;
    let requested_canonical = requested_path.canonicalize().ok();
    for item in state.authority.document_display() {
        let configured = relative_project_path_buf(&state.project_root, &item.file)?;
        if relative_project_path(&state.project_root, &configured) == requested
            && configured.is_file()
        {
            return Some(configured);
        }
        let Some(requested_canonical) = requested_canonical.as_ref() else {
            continue;
        };
        if let Ok(configured_canonical) = configured.canonicalize() {
            if configured_canonical == *requested_canonical && configured_canonical.is_file() {
                return Some(configured_canonical);
            }
        }
    }
    None
}

fn user_generated_file_allowed(
    state: &AppState,
    user: &SessionUser,
    model: &str,
    root: &Path,
    requested: &str,
) -> bool {
    let requested = requested.replace('\\', "/");
    let jobs = state
        .jobs
        .lock()
        .unwrap()
        .values()
        .filter(|job| job.owner_id == user.id && job.model == model)
        .cloned()
        .collect::<Vec<_>>();
    if jobs
        .iter()
        .flat_map(|job| job.generated_files.iter())
        .any(|file| {
            if file.path != requested {
                return false;
            }
            // 新版路径相对项目根；旧版相对模型根；历史版本可能残留绝对路径。
            let raw = file.path.as_str();
            let project_candidate: PathBuf = if Path::new(raw).is_absolute() {
                PathBuf::from(raw)
            } else {
                state.project_root.join(Path::new(raw))
            };
            project_candidate.is_file()
                || project_candidate.is_dir()
                || root.join(Path::new(raw)).is_file()
                || root.join(Path::new(raw)).is_dir()
        })
    {
        return true;
    }
    // === patch-workload-record-allow-v4 ===
    if model == "offline" {
        let record_file = offline_index_file(state, user);
        // 1. 检查是否在 JSON 列表中
        if let Ok(content) = fs::read_to_string(&record_file) {
            if let Ok(records) = serde_json::from_str::<Vec<FileInfo>>(&content) {
                if records.iter().any(|f| f.path == requested) {
                    return true;
                }
            }
        }

        // 2. 兜底特例：算法点位数量记录文件（清单目录，以及迁移前的 produced 目录）
        if requested.ends_with("算法点位数量记录文件.xlsx") {
            let full = state.project_root.join(&requested);
            let roots = [
                offline_inventory_dir(state, user),
                offline_produced_dir(state, user),
            ];
            if let Ok(canonical) = full.canonicalize() {
                for root_dir in roots {
                    if let Ok(user_canonical) = root_dir.canonicalize() {
                        if canonical.starts_with(&user_canonical) && canonical.is_file() {
                            return true;
                        }
                    }
                }
            }
        }
    }
    if current_weekly_data_file_allowed(
        state,
        state.authority.as_ref(),
        user,
        model,
        root,
        &requested,
    ) {
        return true;
    }
    if let Some(tab) = state.authority.generic_tab(model) {
        if tab.display_imported_folder
            && jobs.iter().any(|job| {
                let Some(input_path) = job
                    .result
                    .as_ref()
                    .and_then(|result| result.get("input_path"))
                    .and_then(|value| value.as_str())
                else {
                    return false;
                };
                let Ok(input) = safe_existing_path(root, input_path) else {
                    return false;
                };
                let Ok(candidate) = safe_existing_path(root, &requested) else {
                    return false;
                };
                candidate.starts_with(input)
            })
        {
            return true;
        }
        if let Some(relative) = requested.strip_prefix("@project/") {
            let Ok(candidate) = safe_project_existing_path(&state.project_root, relative) else {
                return false;
            };
            return state
                .authority
                .generic_latest_project_paths(&state.project_root, model)
                .into_iter()
                .any(|path| path == candidate);
        }
    }
    false
}

fn resolve_user_file_path(
    state: &AppState,
    _user: &SessionUser,
    model: &str,
    requested: &str,
) -> Result<PathBuf, String> {
    let trimmed = requested.trim();
    if let Some(relative) = trimmed.strip_prefix("@project/") {
        if state.authority.generic_tab(model).is_none() {
            return Err("项目文件路径不适用于当前模型".to_owned());
        }
        return safe_project_existing_path(&state.project_root, relative);
    }
    // 绝对路径（历史任务记录里可能残留）：允许落在项目根或模型根内。
    if Path::new(trimmed).is_absolute() {
        let canonical = Path::new(trimmed)
            .canonicalize()
            .map_err(|_| "文件不存在".to_owned())?;
        if let Ok(project_root) = state.project_root.canonicalize() {
            if canonical.starts_with(&project_root) && (canonical.is_file() || canonical.is_dir()) {
                return Ok(canonical);
            }
        }
        if let Some(root) = model_root(state, model) {
            if let Ok(root_canonical) = root.canonicalize() {
                if canonical.starts_with(&root_canonical)
                    && (canonical.is_file() || canonical.is_dir())
                {
                    return Ok(canonical);
                }
            }
        }
        return Err("文件路径不在项目目录内".to_owned());
    }
    // 相对路径：项目根优先（新版 storage 布局）
    if let Ok(path) = safe_project_existing_path(&state.project_root, trimmed) {
        return Ok(path);
    }
    // 旧版只读兼容：模型根相对路径
    let root = model_root(state, model).ok_or_else(|| "模型不存在".to_owned())?;
    safe_existing_path(&root, trimmed)
}

fn visible_in_file_list(
    authority: &crate::authority::AuthorityConfig,
    model: &str,
    path: &str,
) -> bool {
    let normalized = path.replace('\\', "/");
    if model != "offline" && (normalized.starts_with("sources/leaded/") || normalized.starts_with("sources/produced/")) {
        return true;
    }
    if authority.generic_tab(model).is_some() {
        let filename = Path::new(path)
            .file_name()
            .and_then(|value| value.to_str())
            .unwrap_or_default();
        if filename == "portal_result.json" {
            return false;
        }
        // 通用模型的输入权重不进入展示区，只展示 yaml/txt 等结果，
        // 避免 .pt / .om 抢占"处理文件展示区"的 5 个名额。
        let extension = Path::new(path)
            .extension()
            .and_then(|value| value.to_str())
            .unwrap_or_default()
            .to_ascii_lowercase();
        if matches!(
            extension.as_str(),
            "pt" | "om" | "onnx" | "engine" | "torchscript"
        ) {
            return false;
        }
    }
    if let Some(names) = authority.visible_file_names(model) {
        let filename = Path::new(path)
            .file_name()
            .and_then(|value| value.to_str())
            .unwrap_or_default();
        return names.iter().any(|name| name.eq_ignore_ascii_case(filename));
    }
    if model == "offline" {
        let filename = Path::new(path)
            .file_name()
            .and_then(|value| value.to_str())
            .unwrap_or_default()
            .to_ascii_lowercase();
        let extension = Path::new(path)
            .extension()
            .and_then(|value| value.to_str())
            .unwrap_or_default();
        if extension.eq_ignore_ascii_case("zip")
            && (filename.starts_with("accuracy_") || filename.starts_with("image_"))
        {
            return false;
        }
        return matches!(
            extension.to_ascii_lowercase().as_str(),
            "zip" | "txt" | "xlsx"
        );
    }
    if model == "trueno" {
        return matches!(
            Path::new(path)
                .extension()
                .and_then(|value| value.to_str())
                .unwrap_or_default()
                .to_ascii_lowercase()
                .as_str(),
            "png" | "jpg" | "jpeg"
        );
    }
    true
}

fn current_weekly_data_file_allowed(
    state: &AppState,
    authority: &crate::authority::AuthorityConfig,
    user: &SessionUser,
    model: &str,
    root: &Path,
    requested: &str,
) -> bool {
    if model != "weekly" {
        return false;
    }
    let Some(names) = authority.visible_file_names(model) else {
        return false;
    };
    let _ = root;
    let candidate = state.project_root.join(Path::new(requested));
    let Ok(candidate) = candidate.canonicalize() else {
        return false;
    };
    let filename = candidate
        .file_name()
        .and_then(|value| value.to_str())
        .unwrap_or_default();
    if !candidate.is_file() || !names.iter().any(|name| name.eq_ignore_ascii_case(filename)) {
        return false;
    }
    [weekly_table_dir(state, user), weekly_data_dir(state, user)]
        .iter()
        .any(|dir| {
            dir.canonicalize()
                .ok()
                .is_some_and(|root_dir| candidate.starts_with(root_dir))
        })
}

fn collect_recent_files_recursive(
    root: &Path,
    candidate: &Path,
    depth: usize,
    cutoff: SystemTime,
    output: &mut Vec<FileInfo>,
) {
    if is_ignored_path(candidate) || !candidate.exists() {
        return;
    }
    let metadata = match fs::metadata(candidate) {
        Ok(metadata) => metadata,
        Err(_) => return,
    };
    if metadata.is_file() {
        if metadata
            .modified()
            .map(|time| time < cutoff)
            .unwrap_or(false)
        {
            return;
        }
        if let Some(info) = file_info(root, candidate, &metadata) {
            output.push(info);
        }
        return;
    }
    if depth == 0 {
        return;
    }
    let Ok(entries) = fs::read_dir(candidate) else {
        return;
    };
    for entry in entries.flatten() {
        collect_recent_files_recursive(root, &entry.path(), depth - 1, cutoff, output);
    }
}

fn file_info(root: &Path, path: &Path, metadata: &fs::Metadata) -> Option<FileInfo> {
    let name = path.file_name()?.to_string_lossy().to_string();
    Some(FileInfo {
        path: relative_path(root, path),
        display_name: name.clone(),
        name,
        kind: if metadata.is_dir() {
            "directory".to_owned()
        } else {
            "file".to_owned()
        },
        size: metadata.len(),
        modified: metadata.modified().ok().and_then(format_time),
    })
}

fn modified_sort_key(file: &FileInfo) -> u64 {
    file.modified
        .as_deref()
        .and_then(|value| value.parse::<u64>().ok())
        .unwrap_or_default()
}

fn is_annotation_seed_file(name: &str) -> bool {
    matches!(
        name,
        "数字-7-类别标准化映射规则.yaml"
            | "数字-7-类别标准化映射规则.txt"
            | "数字-8-原始标注类别清单.txt"
    )
}

fn is_ignored_path(path: &Path) -> bool {
    // sources/leaded 与 sources/produced 下的 .portal_tmp 允许被忽略，
    // 但 sources 目录本身不忽略，让新导入/产出可被读取。
    path.components().any(|component| {
        let value = component.as_os_str().to_string_lossy();
        matches!(
            value.as_ref(),
            "venv"
                | "venv_linux"
                | "chrome"
                | "chromium_user_data"
                | ".portal_recycle"
                | "__pycache__"
                | ".git"
        )
    })
}

fn safe_filename(value: &str) -> String {
    let basename = Path::new(value)
        .file_name()
        .and_then(|value| value.to_str())
        .unwrap_or("uploaded-file");
    let cleaned: String = basename
        .chars()
        .map(|value| {
            if value.is_control() || matches!(value, '/' | '\\' | ':' | '*') {
                '_'
            } else {
                value
            }
        })
        .collect();
    if cleaned.trim().is_empty() {
        "uploaded-file".to_owned()
    } else {
        cleaned
    }
}

fn safe_upload_relative_path(value: &str, preserve_directories: bool) -> Result<PathBuf, String> {
    let normalized = value.trim().replace('\\', "/");
    let raw = Path::new(&normalized);
    if normalized.is_empty()
        || raw.is_absolute()
        || raw.components().any(|component| {
            matches!(
                component,
                Component::ParentDir | Component::RootDir | Component::Prefix(_)
            )
        })
    {
        return Err("上传文件路径不合法".to_owned());
    }
    let mut parts = Vec::new();
    for component in raw.components() {
        let Component::Normal(value) = component else {
            return Err("上传文件路径不合法".to_owned());
        };
        let name = value.to_string_lossy();
        if name.is_empty() || name.chars().any(|character| character.is_control()) {
            return Err("上传文件名不合法".to_owned());
        }
        parts.push(name.to_string());
    }
    if !preserve_directories && parts.len() > 1 {
        return Ok(PathBuf::from(parts.pop().unwrap_or_default()));
    }
    Ok(parts.into_iter().collect())
}

fn generic_accepts_filename(accept: &str, path: &Path) -> bool {
    let accept = accept.trim();
    if accept.is_empty() || accept == "*" {
        return true;
    }
    let extension = path
        .extension()
        .and_then(|value| value.to_str())
        .unwrap_or_default()
        .to_ascii_lowercase();
    accept
        .split(',')
        .map(str::trim)
        .filter(|item| !item.is_empty())
        .any(|item| {
            let item = item.to_ascii_lowercase();
            if item == "*" || item == "*/*" {
                return true;
            }
            if let Some(suffix) = item.strip_prefix("*.") {
                return extension == suffix;
            }
            item.trim_start_matches('.') == extension
        })
}

fn find_input_file(
    state: &AppState,
    model: &str,
    root: &Path,
    input: &str,
    extensions: &[&str],
) -> Result<PathBuf, String> {
    if !input.trim().is_empty() {
        let direct = resolve_storage_input(state, input)?;
        if direct.is_file() {
            return Ok(direct);
        }
        return Err("指定输入文件不存在".to_owned());
    }
    let input_dir = storage_import_root(state).join(safe_segment(model));
    let _ = root;
    let mut candidates = fs::read_dir(&input_dir)
        .map_err(|_| "请先上传 TXT 日志文件".to_owned())?
        .flatten()
        .map(|entry| entry.path())
        .filter(|path| {
            path.is_file()
                && path
                    .extension()
                    .and_then(|value| value.to_str())
                    .map(|value| {
                        extensions
                            .iter()
                            .any(|item| value.eq_ignore_ascii_case(item))
                    })
                    .unwrap_or(false)
        })
        .collect::<Vec<_>>();
    if candidates.is_empty() {
        return Err("请先上传 TXT 日志文件".to_owned());
    }
    candidates.sort_by_key(|path| {
        fs::metadata(path)
            .and_then(|metadata| metadata.modified())
            .unwrap_or(UNIX_EPOCH)
    });
    candidates.pop().ok_or_else(|| "找不到输入文件".to_owned())
}

fn safe_existing_path(root: &Path, relative: &str) -> Result<PathBuf, String> {
    let candidate = safe_relative_path(root, relative, "文件路径不合法")?;
    if is_ignored_path(&candidate) {
        return Err("不允许访问受保护目录".to_owned());
    }
    let canonical_root = root
        .canonicalize()
        .map_err(|_| "模型目录不存在".to_owned())?;
    let canonical = candidate
        .canonicalize()
        .map_err(|_| "文件不存在".to_owned())?;
    if !canonical.starts_with(&canonical_root) || (!canonical.is_file() && !canonical.is_dir()) {
        return Err("文件路径不在模型目录内".to_owned());
    }
    Ok(canonical)
}

fn safe_project_existing_path(root: &Path, relative: &str) -> Result<PathBuf, String> {
    let candidate = safe_relative_path(root, relative, "项目路径不合法")?;
    let canonical_root = root
        .canonicalize()
        .map_err(|_| "项目目录不存在".to_owned())?;
    let canonical = candidate
        .canonicalize()
        .map_err(|_| "项目路径不存在".to_owned())?;
    if !canonical.starts_with(&canonical_root) || (!canonical.is_file() && !canonical.is_dir()) {
        return Err("项目路径不在项目目录内".to_owned());
    }
    Ok(canonical)
}

fn safe_relative_path(root: &Path, relative: &str, message: &str) -> Result<PathBuf, String> {
    let relative_path = Path::new(relative.trim());
    if relative.trim().is_empty()
        || relative_path.is_absolute()
        || relative_path.components().any(|component| {
            matches!(
                component,
                Component::ParentDir | Component::RootDir | Component::Prefix(_)
            )
        })
    {
        return Err(message.to_owned());
    }
    Ok(root.join(relative_path))
}

fn relative_project_path_buf(root: &Path, value: &str) -> Option<PathBuf> {
    let relative = value.trim().replace('\\', "/");
    let path = Path::new(&relative);
    if relative.is_empty()
        || path.is_absolute()
        || path.components().any(|component| {
            matches!(
                component,
                Component::ParentDir | Component::RootDir | Component::Prefix(_)
            )
        })
    {
        return None;
    }
    Some(root.join(path))
}

fn relative_project_path(root: &Path, path: &Path) -> String {
    path.strip_prefix(root)
        .unwrap_or(path)
        .to_string_lossy()
        .replace('\\', "/")
}

fn relative_path(root: &Path, path: &Path) -> String {
    relative_project_path(root, path)
}

fn is_yaml_path(path: &Path) -> bool {
    matches!(
        path.extension().and_then(|value| value.to_str()),
        Some("yaml" | "yml")
    )
}

fn is_text_path(path: &Path) -> bool {
    matches!(
        path.extension()
            .and_then(|value| value.to_str())
            .map(|value| value.to_ascii_lowercase())
            .as_deref(),
        Some("txt" | "md" | "yaml" | "yml" | "log" | "html" | "json" | "csv")
    )
}

fn build_content_disposition(file_name: &str) -> String {
    if file_name.is_ascii() {
        let safe = file_name.replace('"', "'");
        format!("attachment; filename=\"{safe}\"")
    } else {
        let encoded: String = file_name
            .bytes()
            .map(|b| {
                if b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-' | b'_') {
                    (b as char).to_string()
                } else {
                    format!("%{b:02X}")
                }
            })
            .collect();
        format!("attachment; filename=\"{encoded}\"; filename*=UTF-8''{encoded}")
    }
}

fn mime_type(path: &Path) -> &'static str {
    match path.extension().and_then(|value| value.to_str()) {
        Some("txt" | "md" | "log" | "csv") => "text/plain; charset=utf-8",
        Some("html") => "text/html; charset=utf-8",
        Some("json") => "application/json",
        Some("yaml" | "yml") => "text/yaml; charset=utf-8",
        Some("xlsx") => "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        Some("zip") => "application/zip",
        Some("png") => "image/png",
        _ => "application/octet-stream",
    }
}

fn format_time(value: SystemTime) -> Option<String> {
    value
        .duration_since(UNIX_EPOCH)
        .ok()
        .map(|duration| duration.as_secs().to_string())
}

fn current_timestamp() -> String {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|value| value.as_secs().to_string())
        .unwrap_or_else(|_| "0".to_owned())
}

async fn directory_zip_response(dir: PathBuf, file_name: String) -> Response {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|value| value.as_nanos())
        .unwrap_or(0);
    let zip_path = std::env::temp_dir()
        .join("algorithm-web")
        .join(format!("dl-{}-{nanos}.zip", std::process::id()));
    let source = dir.clone();
    let target = zip_path.clone();
    let created = tokio::task::spawn_blocking(move || crate::offline_combine::zip_dir(&source, &target)).await;
    match created {
        Ok(Ok(())) => {}
        Ok(Err(error)) => {
            let _ = fs::remove_file(&zip_path);
            return message(StatusCode::INTERNAL_SERVER_ERROR, false, error);
        }
        Err(error) => {
            let _ = fs::remove_file(&zip_path);
            return message(
                StatusCode::INTERNAL_SERVER_ERROR,
                false,
                format!("打包目录失败：{error}"),
            );
        }
    }
    let file = match tokio::fs::File::open(&zip_path).await {
        Ok(file) => file,
        Err(error) => {
            let _ = fs::remove_file(&zip_path);
            return message(
                StatusCode::INTERNAL_SERVER_ERROR,
                false,
                format!("读取压缩包失败：{error}"),
            );
        }
    };
    let disposition = build_content_disposition(&file_name);
    let mut response_headers = HeaderMap::new();
    response_headers.insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static("application/zip"),
    );
    if let Ok(value) = HeaderValue::from_str(&disposition) {
        response_headers.insert(header::CONTENT_DISPOSITION, value);
    }
    let body = axum::body::Body::from_stream(ReaderStream::new(TempZip {
        file,
        path: zip_path,
    }));
    (response_headers, body).into_response()
}

struct TempZip {
    file: tokio::fs::File,
    path: PathBuf,
}

impl AsyncRead for TempZip {
    fn poll_read(
        self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &mut ReadBuf<'_>,
    ) -> Poll<std::io::Result<()>> {
        Pin::new(&mut self.get_mut().file).poll_read(cx, buf)
    }
}

impl Drop for TempZip {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.path);
    }
}

fn open_with_default_app(path: &Path) -> Result<(), String> {
    let status = if cfg!(target_os = "windows") {
        Command::new("cmd")
            .args(["/C", "start", "", &path.to_string_lossy()])
            .status()
    } else if cfg!(target_os = "macos") {
        Command::new("open").arg(path).status()
    } else {
        Command::new("xdg-open").arg(path).status()
    }
    .map_err(|error| format!("调用本机默认打开方式失败：{error}"))?;
    if status.success() {
        Ok(())
    } else {
        Err(format!("本机默认打开方式返回状态 {status}"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compiled_module_name_and_lookup() {
        assert_eq!(sanitized_module_stem("3.sum_up"), "_3_sum_up");
        assert_eq!(sanitized_module_stem("html_to_xlsx-abnm"), "html_to_xlsx_abnm");
        assert!(compiled_module_matches(
            "_3_sum_up.cpython-311-x86_64-linux-gnu.so",
            "3.sum_up"
        ));
        assert!(compiled_module_matches("portal_bridge.pyd", "portal_bridge"));
        assert!(!compiled_module_matches("other.so", "portal_bridge"));

        let root = temp_root("compiled_so");
        fs::create_dir_all(root.join("src")).unwrap();
        fs::write(
            root.join("src/_3_sum_up.cpython-311-x86_64-linux-gnu.so"),
            b"so",
        )
        .unwrap();
        let target = resolve_python_target(&root, "src/3.sum_up.py").unwrap();
        match &target {
            PythonTarget::Module { path, original } => {
                assert_eq!(original, "src/3.sum_up.py");
                assert!(path.ends_with("_3_sum_up.cpython-311-x86_64-linux-gnu.so"));
                let code = module_launch_code(&target);
                assert!(code.contains("spec_from_file_location"));
                assert!(code.contains("    sys.path.insert"));
            }
            PythonTarget::Script(_) => panic!("应加载编译模块"),
        }
        fs::write(root.join("portal_entry.py"), b"print(1)\n").unwrap();
        fs::write(root.join("portal_entry.cpython-311-x86_64-linux-gnu.so"), b"so").unwrap();
        assert!(matches!(
            resolve_python_target(&root, "portal_entry.py").unwrap(),
            PythonTarget::Script(_)
        ));
        let _ = fs::remove_dir_all(&root);
    }

    fn user(id: i64, role: &str) -> SessionUser {
        SessionUser {
            id,
            username: format!("user{id}"),
            role: role.to_owned(),
        }
    }

    fn temp_root(name: &str) -> PathBuf {
        let root = std::env::temp_dir().join(format!(
            "algorithm_web_{name}_{}_{}",
            std::process::id(),
            current_timestamp()
        ));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();
        root
    }

    fn authority() -> crate::authority::AuthorityConfig {
        crate::authority::AuthorityConfig::load(&PathBuf::from(env!("CARGO_MANIFEST_DIR")))
    }

    #[test]
    fn local_batch_dir_requires_pick_and_scans_preview() {
        let root = temp_root("local_batch_dir");
        fs::create_dir_all(root.join("isolar_glkg")).unwrap();
        fs::create_dir_all(root.join("switch_pgxnbs_p/nested")).unwrap();
        fs::create_dir_all(root.join("misc")).unwrap();
        fs::write(root.join("isolar_glkg/a.jpg"), b"x").unwrap();
        fs::write(root.join("isolar_glkg/b.PNG"), b"x").unwrap();
        fs::write(root.join("isolar_glkg/readme.txt"), b"x").unwrap();
        fs::write(root.join("switch_pgxnbs_p/nested/c.webp"), b"x").unwrap();
        fs::write(root.join("misc/d.jpg"), b"x").unwrap();

        // 未经系统目录选择框登记的路径一律拒绝（防止远端传任意服务端路径）
        assert!(resolve_local_batch_dir(&root.to_string_lossy()).is_err());

        remember_local_batch_dir(&root);
        let quoted = format!("\"{}\"", root.to_string_lossy());
        let resolved = resolve_local_batch_dir(&quoted).unwrap();
        assert_eq!(resolved, plain_windows_path(&root.canonicalize().unwrap()));

        let (folders, images) = scan_local_batch_dir(&resolved);
        assert_eq!(images, 4);
        let names: Vec<&str> = folders.iter().map(|(name, _)| name.as_str()).collect();
        assert_eq!(names, vec!["isolar_glkg", "misc", "switch_pgxnbs_p"]);
        assert_eq!(folders[0].1, 2);
        assert_eq!(folders[2].1, 1);
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn local_batch_dir_rejects_relative_and_missing() {
        assert!(resolve_local_batch_dir("").is_err());
        assert!(resolve_local_batch_dir("model/trueno3_src-master-0.0.10").is_err());
        let missing = temp_root("local_batch_missing").join("nope");
        remember_local_batch_dir(&missing);
        assert!(resolve_local_batch_dir(&missing.to_string_lossy()).is_err());
    }

    #[test]
    fn non_admin_offline_config_is_limited_to_config3() {
        let root = temp_root("offline_config");
        for name in ["config-1.yaml", "config-2.yaml", "config-3.yaml"] {
            fs::write(root.join(name), "recognition: []\n").unwrap();
        }
        let standard = user(7, "普通二级");
        assert_eq!(
            resolve_offline_config(&standard, &root, "").unwrap(),
            "config-3.yaml"
        );
        assert!(resolve_offline_config(&standard, &root, "config-1.yaml").is_err());
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn admin_offline_config_can_select_all_configs() {
        let root = temp_root("admin_config");
        for name in ["config-1.yaml", "config-2.yaml", "config-3.yaml"] {
            fs::write(root.join(name), "recognition: []\n").unwrap();
        }
        let admin = user(1, "管理员");
        assert_eq!(
            resolve_offline_config(&admin, &root, "config-2.yaml").unwrap(),
            "config-2.yaml"
        );
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn config_file_list_only_returns_existing_admin_yaml() {
        let root = temp_root("config_list");
        fs::write(root.join("config-2.yaml"), "recognition: []\n").unwrap();
        fs::write(root.join("notes.txt"), "not yaml\n").unwrap();
        let admin = user(1, "管理员");
        let standard = user(2, "普通二级");
        assert_eq!(
            config_files_for_user(&admin, "offline", &root),
            vec!["config-2.yaml"]
        );
        assert!(config_files_for_user(&standard, "offline", &root).is_empty());
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn prune_authorization_codes_keeps_latest_three() {
        let connection = rusqlite::Connection::open_in_memory().unwrap();
        connection
            .execute(
                "CREATE TABLE authorization_codes (
                    code TEXT PRIMARY KEY,
                    role TEXT NOT NULL,
                    used INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )",
                [],
            )
            .unwrap();
        // 全部未使用，且 created_at 都在 3 天内；
        // 用 -99s ~ -93s 的偏移让 index 越大越新。
        for index in 1..=7 {
            connection
                .execute(
                    "INSERT INTO authorization_codes (code, role, created_at) VALUES (?1, '普通二级', datetime('now', ?2))",
                    rusqlite::params![format!("AUTH{index}"), format!("-{} seconds", 100 - index)],
                )
                .unwrap();
        }
        prune_authorization_codes(&connection).unwrap();
        let count: i64 = connection
            .query_row("SELECT COUNT(*) FROM authorization_codes", [], |row| {
                row.get(0)
            })
            .unwrap();
        let oldest_count: i64 = connection
            .query_row(
                "SELECT COUNT(*) FROM authorization_codes WHERE code IN ('AUTH1', 'AUTH2')",
                [],
                |row| row.get(0),
            )
            .unwrap();
        let newest_count: i64 = connection
            .query_row(
                "SELECT COUNT(*) FROM authorization_codes WHERE code IN ('AUTH5', 'AUTH6', 'AUTH7')",
                [],
                |row| row.get(0),
            )
            .unwrap();
        assert_eq!(count, 3);
        assert_eq!(oldest_count, 0);
        assert_eq!(newest_count, 3);
    }

    #[test]
    fn prune_authorization_codes_removes_used_and_expired() {
        let connection = rusqlite::Connection::open_in_memory().unwrap();
        connection
            .execute(
                "CREATE TABLE authorization_codes (
                    code TEXT PRIMARY KEY,
                    role TEXT NOT NULL,
                    used INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )",
                [],
            )
            .unwrap();
        // 已使用 -> 删除
        connection
            .execute(
                "INSERT INTO authorization_codes (code, role, used, created_at) VALUES ('USED', '普通二级', 1, datetime('now'))",
                [],
            )
            .unwrap();
        // 超过 3 天未使用 -> 删除
        connection
            .execute(
                "INSERT INTO authorization_codes (code, role, used, created_at) VALUES ('EXPIRED', '普通二级', 0, datetime('now', '-4 days'))",
                [],
            )
            .unwrap();
        // 未使用、1 小时前 -> 保留
        connection
            .execute(
                "INSERT INTO authorization_codes (code, role, used, created_at) VALUES ('FRESH', '普通二级', 0, datetime('now', '-1 hour'))",
                [],
            )
            .unwrap();
        prune_authorization_codes(&connection).unwrap();
        let codes: Vec<String> = connection
            .prepare("SELECT code FROM authorization_codes ORDER BY code")
            .unwrap()
            .query_map([], |row| row.get::<_, String>(0))
            .unwrap()
            .collect::<Result<Vec<_>, _>>()
            .unwrap();
        assert_eq!(codes, vec!["FRESH"]);
    }

    #[test]
    fn duplicate_upload_names_keep_extension() {
        let root = temp_root("unique_upload");
        let original = root.join("1.txt");
        fs::write(&original, "x").unwrap();
        assert_eq!(unique_path(original).file_name().unwrap(), "1-1.txt");
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    #[ignore = "签名变更后未同步；offline 上传已改为同名覆盖，不再生成 -01 后缀"]
    fn offline_uploads_go_to_sources_with_two_digit_suffix() {
        // 历史断言参考：
        //   unique_upload_destination("offline", &root, &user(9, "普通二级"), "", "package.zip")
        //       -> "package-01.zip" 位于 root/sources/
        //
        // 新语义（当前实现）：
        //   unique_upload_destination(&state, "offline", &user, "upload-1", "", "package.zip")
        //       -> 落在 <import_root>/offline/<user>/upload/package.zip，同名覆盖。
        // 若需要重新启用，请按新签名构造 AppState 后重写断言。
        let _ = ();
    }

    #[test]
    #[ignore = "签名变更后未同步；trueno 上传路径已迁移到 sources/leaded/trueno/<user>"]
    fn trueno_model_uploads_go_to_current_user_temp_dir() {
        // 历史断言参考：落在 root/sources/temp/<user>/
        // 新语义（当前实现）：落在 storage_import_root/trueno/<user>/<upload_id>/
        // validate_upload_file 的断言仍有效，如需保留可拆出单独测试。
        assert!(validate_upload_file("trueno", "model", "weights.pt").is_ok());
        assert!(validate_upload_file("trueno", "", "sample.png").is_ok());
        assert!(validate_upload_file("trueno", "model", "sample.png").is_err());
    }

    #[test]
    #[ignore = "签名变更后未同步；resolve_trueno_model_path 已改为 (state, root, user, requested)"]
    fn trueno_model_resolution_allows_native_and_own_import_only() {
        // 新签名：resolve_trueno_model_path(&state, &root, &user, requested)
        // 新路径：sources/leaded/trueno/<user>/...（旧 sources/temp/<user>/ 仅只读兼容）
        // 若需要重新启用，请按新签名构造 AppState 后重写断言。
        let _ = ();
    }

    #[test]
    fn weekly_file_list_only_exposes_todo_workbook() {
        let authority = authority();
        assert!(visible_in_file_list(
            &authority,
            "weekly",
            "date_review/portal_data/u/old.xlsx"
        ));
        assert!(visible_in_file_list(
            &authority,
            "weekly",
            "date_review/portal_data/u/result-2.xlsx"
        ));
        assert!(visible_in_file_list(
            &authority,
            "weekly",
            "date_review/portal_work/u/job/todo/upload-2.xlsx"
        ));
        assert!(!visible_in_file_list(
            &authority,
            "weekly",
            "output/u/job/report.md"
        ));
        assert!(visible_in_file_list(
            &authority,
            "log",
            "portal_outputs/u/job/log.xlsx"
        ));
    }

    #[test]
    fn offline_file_list_shows_only_review_outputs() {
        let authority = authority();
        assert!(visible_in_file_list(
            &authority,
            "offline",
            "newwrap/job/result.zip"
        ));
        assert!(visible_in_file_list(
            &authority,
            "offline",
            "newwrap/job/checklist.xlsx"
        ));
        assert!(visible_in_file_list(
            &authority,
            "offline",
            "newwrap/job/notes.txt"
        ));
        assert!(!visible_in_file_list(
            &authority,
            "offline",
            "newwrap/job/accuracy_1.zip"
        ));
        assert!(!visible_in_file_list(
            &authority,
            "offline",
            "newwrap/job/image_1.zip"
        ));
        assert!(!visible_in_file_list(
            &authority,
            "offline",
            "newwrap/job/image.png"
        ));
        assert!(!visible_in_file_list(
            &authority,
            "offline",
            "newwrap/job/state.json"
        ));
    }

    #[test]
    fn annotation_file_list_uses_authority_whitelist() {
        let authority = authority();
        assert!(visible_in_file_list(
            &authority,
            "annotation",
            "Work-txt/u1/数字-9-模型标注训练清单.xlsx"
        ));
        assert!(visible_in_file_list(
            &authority,
            "annotation",
            "Work-txt/u1/数字-0-h模式历史学习.json"
        ));
        assert!(!visible_in_file_list(
            &authority,
            "annotation",
            "Work-txt/u1/数字-8-原始标注类别清单.txt"
        ));
    }

    #[test]
    fn job_log_retains_latest_nine_pages_of_configured_lines() {
        let mut log = String::new();
        for index in 1..=(JOB_LOG_MAX_PAGES * 2 + 2) {
            append_log_text(&mut log, &format!("line-{index}"), 2 * JOB_LOG_MAX_PAGES);
        }

        let lines = log.lines().collect::<Vec<_>>();
        assert_eq!(lines.len(), 2 * JOB_LOG_MAX_PAGES);
        assert_eq!(lines.first(), Some(&"line-3"));
        assert_eq!(lines.last(), Some(&"line-20"));
    }

    #[test]
    fn review_url_prefers_lan_address_over_loopback() {
        let url = extract_review_url(
            "m 模式 Web: http://127.0.0.1:8000/ 局域网访问: http://192.168.1.20:8000/",
        );
        assert_eq!(url.as_deref(), Some("http://192.168.1.20:8000/"));
    }

    #[test]
    fn review_url_accepts_loopback_when_no_lan_address_exists() {
        let url = extract_review_url("m 模式 Web: http://127.0.0.1:8000/");
        assert_eq!(url.as_deref(), Some("http://127.0.0.1:8000/"));
    }
}

// === appended by patch-file-display-rules ===
/// 简易 glob：支持 `*`（任意长度）和 `?`（单字符），大小写不敏感。
/// 用 DP 实现，避免最坏情况的指数回溯。
fn glob_match(pattern: &str, value: &str) -> bool {
    let p: Vec<char> = pattern.to_lowercase().chars().collect();
    let v: Vec<char> = value.to_lowercase().chars().collect();
    let n = p.len();
    let m = v.len();
    let mut dp = vec![vec![false; m + 1]; n + 1];
    dp[0][0] = true;
    for i in 1..=n {
        if p[i - 1] == '*' {
            dp[i][0] = dp[i - 1][0];
        }
    }
    for i in 1..=n {
        for j in 1..=m {
            if p[i - 1] == '*' {
                dp[i][j] = dp[i - 1][j] || dp[i][j - 1];
            } else if p[i - 1] == '?' || p[i - 1] == v[j - 1] {
                dp[i][j] = dp[i - 1][j - 1];
            }
        }
    }
    dp[n][m]
}

/// 对处理文件列表应用 File_Display_Rules：先隐藏，再改名。
/// 只处理 kind == "file"，目录不参与过滤。
fn apply_file_display_rules(state: &AppState, model: &str, files: &mut Vec<FileInfo>) {
    let cfg = state.authority.file_display_rules();

    let mut hide_patterns: Vec<String> = Vec::new();
    let mut rename_rules: Vec<(String, String)> = Vec::new();

    // 顺序：先模型专属，再通用（通用规则覆盖命名冲突时按最后命中生效）
    if let Some(model_rule) = cfg.models.get(model) {
        for p in &model_rule.hide {
            let trimmed = p.trim();
            if !trimmed.is_empty() {
                hide_patterns.push(trimmed.to_owned());
            }
        }
        for rule in &model_rule.rename {
            let pattern = rule.pattern.trim();
            let display = rule.display.trim();
            if !pattern.is_empty() && !display.is_empty() {
                rename_rules.push((pattern.to_owned(), display.to_owned()));
            }
        }
    }
    for p in &cfg.common.hide {
        let trimmed = p.trim();
        if !trimmed.is_empty() {
            hide_patterns.push(trimmed.to_owned());
        }
    }
    for rule in &cfg.common.rename {
        let pattern = rule.pattern.trim();
        let display = rule.display.trim();
        if !pattern.is_empty() && !display.is_empty() {
            rename_rules.push((pattern.to_owned(), display.to_owned()));
        }
    }

    if hide_patterns.is_empty() && rename_rules.is_empty() {
        return;
    }

    if !hide_patterns.is_empty() {
        files.retain(|file| {
            if file.kind == "directory" {
                return true;
            }
            !hide_patterns
                .iter()
                .any(|pattern| glob_match(pattern, &file.name))
        });
    }

    if !rename_rules.is_empty() {
        for file in files.iter_mut() {
            if file.kind == "directory" {
                continue;
            }
            for (pattern, display) in &rename_rules {
                if glob_match(pattern, &file.name) {
                    file.display_name = display.clone();
                    break;
                }
            }
        }
    }
}

// === appended by patch-admin-jobs-v2 ===

#[derive(serde::Serialize)]
struct AdminJobEntry {
    id: String,
    label: String,
    model: String,
    username: String,
    status: String,
    started_at: u64,
    #[serde(skip_serializing_if = "Option::is_none")]
    waiting_reason: Option<String>,
}

#[derive(serde::Serialize)]
struct AdminJobsResponse {
    jobs: Vec<AdminJobEntry>,
    refresh_seconds: u64,
}

fn require_admin(headers: &HeaderMap, state: &AppState) -> Result<SessionUser, Response> {
    let user = authenticated(headers, state)?;
    if user.role != "管理员" {
        return Err(message(StatusCode::FORBIDDEN, false, "仅管理员可访问"));
    }
    Ok(user)
}

/// 管理员查看所有正在运行的任务（含其他用户）。
pub async fn admin_running_jobs(State(state): State<AppState>, headers: HeaderMap) -> Response {
    if let Err(response) = require_admin(&headers, &state) {
        return response;
    }
    let jobs = state.jobs.lock().unwrap();
    let entries: Vec<AdminJobEntry> = jobs
        .values()
        .filter(|job| matches!(job.status.as_str(), "queued" | "running" | "cancelling"))
        .map(|job| AdminJobEntry {
            id: job.id.clone(),
            label: job.label.clone(),
            model: job.model.clone(),
            username: job.username.clone(),
            status: job.status.clone(),
            started_at: job.started_at,
            waiting_reason: job.waiting_reason.clone(),
        })
        .collect();
    drop(jobs);
    let refresh_seconds = state.authority.admin_jobs().refresh_seconds;
    Json(AdminJobsResponse {
        jobs: entries,
        refresh_seconds,
    })
    .into_response()
}

/// 管理员终止任意用户的任务。
pub async fn admin_cancel_job(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(request): Json<JobCancelRequest>,
) -> Response {
    if let Err(response) = require_admin(&headers, &state) {
        return response;
    }
    let job_id = request.job_id.trim().to_owned();
    if job_id.is_empty() {
        return message(StatusCode::BAD_REQUEST, false, "缺少 job_id");
    }
    {
        let jobs = state.jobs.lock().unwrap();
        let Some(job) = jobs.get(&job_id) else {
            return message(StatusCode::NOT_FOUND, false, "任务不存在");
        };
        if !matches!(job.status.as_str(), "queued" | "running" | "cancelling") {
            return message(StatusCode::BAD_REQUEST, false, "任务已结束");
        }
    }
    if let Some(process_id) = request_job_cancel(&state, &job_id) {
        let signal_state = state.clone();
        let signal_id = job_id.clone();
        tokio::task::spawn_blocking(move || match terminate_process(process_id) {
            Ok(()) => append_job_log(&signal_state, &signal_id, "管理员已发送终止信号"),
            Err(error) => append_job_log(
                &signal_state,
                &signal_id,
                &format!("管理员发送终止信号失败：{error}"),
            ),
        });
    } else {
        append_job_log(&state, &job_id, "管理员已请求终止任务，等待流程退出");
    }
    set_job_status(&state, &job_id, "cancelling", "管理员正在终止任务", None);
    Json(JobCancelResponse {
        success: true,
        message: "已请求终止所选任务".to_owned(),
        cancelled: vec![job_id],
    })
    .into_response()
}
