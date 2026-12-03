use axum::{
    extract::{ConnectInfo, Query, State},
    http::{StatusCode, header},
    response::{IntoResponse, Response},
    Json,
};
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    net::SocketAddr,
    sync::atomic::Ordering,
    time::{SystemTime, UNIX_EPOCH},
};

use crate::state::{AiUiAction, AppState};

const ALLOWED_ACTIONS: [&str; 8] = [
    "setStatus",
    "selectModel",
    "startAction",
    "stopAllJobs",
    "openFolder",
    "pickTruenoDirectory",
    "openReviewLink",
    "reviewStep",
];

fn local_guard(addr: &SocketAddr) -> Option<Response> {
    if addr.ip().is_loopback() {
        None
    } else {
        Some(
            (
                StatusCode::FORBIDDEN,
                [(header::CONTENT_TYPE, "application/json; charset=utf-8")],
                json!({"error": "AI MCP 接口仅允许本机访问"}).to_string(),
            )
                .into_response(),
        )
    }
}

fn now_seconds() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|value| value.as_secs())
        .unwrap_or_default()
}

fn tool_result(value: Value, is_error: bool) -> Value {
    json!({
        "content": [{
            "type": "text",
            "text": serde_json::to_string(&value).unwrap_or_else(|_| "{}".to_string())
        }],
        "isError": is_error
    })
}

fn tool_error(message: &str) -> Value {
    tool_result(json!({"error": message}), true)
}

pub async fn post_ui_state(
    State(state): State<AppState>,
    ConnectInfo(addr): ConnectInfo<SocketAddr>,
    Json(payload): Json<Value>,
) -> Response {
    if let Some(response) = local_guard(&addr) {
        return response;
    }
    if !payload.is_object() {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({"error": "ui state 必须是对象"})),
        )
            .into_response();
    }
    let mut value = payload;
    if let Some(map) = value.as_object_mut() {
        map.insert("receivedAt".to_string(), json!(now_seconds()));
    }
    let mut slot = state.ai_ui_state.lock().unwrap_or_else(|error| error.into_inner());
    *slot = value.clone();
    Json(json!({"ok": true, "state": value})).into_response()
}

pub async fn get_ui_actions(
    State(state): State<AppState>,
    ConnectInfo(addr): ConnectInfo<SocketAddr>,
    Query(query): Query<HashMap<String, String>>,
) -> Response {
    if let Some(response) = local_guard(&addr) {
        return response;
    }
    let after = query
        .get("after")
        .and_then(|value| value.parse::<u64>().ok())
        .unwrap_or(0);
    let actions = state
        .ai_ui_actions
        .lock()
        .unwrap_or_else(|error| error.into_inner())
        .iter()
        .filter(|item| item.seq > after)
        .take(50)
        .cloned()
        .collect::<Vec<AiUiAction>>();
    let cursor = actions.last().map(|item| item.seq).unwrap_or(after);
    Json(json!({"cursor": cursor, "actions": actions})).into_response()
}

fn tool_definitions() -> Value {
    json!([
        {
            "name": "ui.get_state",
            "description": "读取 Rust 页面最近上报的状态快照。",
            "inputSchema": {"type": "object", "properties": {}}
        },
        {
            "name": "ui.list_actions",
            "description": "列出允许 AI 触发的页面语义动作。",
            "inputSchema": {"type": "object", "properties": {}}
        },
        {
            "name": "ui.run_action",
            "description": "向页面队列提交语义动作；openReviewLink/reviewStep 通过页面按钮与 postMessage 操作标注页，系统目录选择仍需要用户手势。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ALLOWED_ACTIONS},
                    "args": {"type": "object", "default": {}}
                },
                "required": ["action"]
            }
        }
    ])
}

fn dispatch_tool(state: &AppState, name: &str, args: &Value) -> Value {
    match name {
        "ui.get_state" => {
            let snapshot = state
                .ai_ui_state
                .lock()
                .unwrap_or_else(|error| error.into_inner())
                .clone();
            tool_result(json!({"state": snapshot}), false)
        }
        "ui.list_actions" => tool_result(
            json!({
                "actions": ALLOWED_ACTIONS,
                "note": "pickTruenoDirectory 依赖系统原生对话框，浏览器安全策略可能要求用户手势。"
            }),
            false,
        ),
        "ui.run_action" => {
            let action = args
                .get("action")
                .or_else(|| args.get("name"))
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            if !ALLOWED_ACTIONS.contains(&action.as_str()) {
                return tool_error(&format!("不允许的页面动作: {action}"));
            }
            let action_args = args.get("args").cloned().unwrap_or_else(|| json!({}));
            let seq = state.ai_ui_action_seq.fetch_add(1, Ordering::Relaxed);
            let queued = AiUiAction {
                seq,
                action,
                args: action_args,
                created_at: now_seconds(),
            };
            let mut actions = state
                .ai_ui_actions
                .lock()
                .unwrap_or_else(|error| error.into_inner());
            actions.push(queued.clone());
            if actions.len() > 200 {
                let overflow = actions.len() - 200;
                actions.drain(0..overflow);
            }
            tool_result(
                json!({"queued": true, "seq": queued.seq, "action": queued.action}),
                false,
            )
        }
        _ => tool_error(&format!("未知工具: {name}")),
    }
}

pub async fn mcp(
    State(state): State<AppState>,
    ConnectInfo(addr): ConnectInfo<SocketAddr>,
    Json(payload): Json<Value>,
) -> Response {
    if let Some(response) = local_guard(&addr) {
        return response;
    }
    if !payload.is_object() {
        return Json(json!({
            "jsonrpc": "2.0",
            "id": Value::Null,
            "error": {"code": -32600, "message": "请求必须是 JSON 对象"}
        }))
        .into_response();
    }

    let id = payload.get("id").cloned().unwrap_or(Value::Null);
    let method = payload
        .get("method")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let params = payload.get("params").cloned().unwrap_or_else(|| json!({}));

    let response = match method.as_str() {
        "initialize" => {
            let requested = params
                .get("protocolVersion")
                .and_then(Value::as_str)
                .unwrap_or("2025-06-18")
                .to_string();
            json!({
                "jsonrpc": "2.0",
                "id": id,
                "result": {
                    "protocolVersion": requested,
                    "capabilities": {"tools": {}, "resources": {}},
                    "serverInfo": {"name": "algorithmweb-rust-ui", "version": "0.1.0"}
                }
            })
        }
        "tools/list" => json!({
            "jsonrpc": "2.0",
            "id": id,
            "result": {"tools": tool_definitions()}
        }),
        "tools/call" => {
            let name = params
                .get("name")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            let args = params.get("arguments").cloned().unwrap_or_else(|| json!({}));
            json!({
                "jsonrpc": "2.0",
                "id": id,
                "result": dispatch_tool(&state, &name, &args)
            })
        }
        "resources/list" => json!({
            "jsonrpc": "2.0",
            "id": id,
            "result": {"resources": []}
        }),
        "notifications/initialized" | "notifications/cancelled" => json!({
            "jsonrpc": "2.0",
            "id": id,
            "result": {}
        }),
        _ => json!({
            "jsonrpc": "2.0",
            "id": id,
            "error": {"code": -32601, "message": format!("未知方法: {method}")}
        }),
    };
    Json(response).into_response()
}
