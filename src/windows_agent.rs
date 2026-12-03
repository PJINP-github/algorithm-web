use std::{
    fs,
    path::{Path, PathBuf},
    thread,
    time::{Duration, Instant},
};

use sha2::{Digest, Sha256};

use crate::{
    handlers::workspace::{self, JOB_CANCELLED_MESSAGE},
    state::AppState,
};

const POLL_INTERVAL: Duration = Duration::from_millis(400);
const JOB_DEADLINE: Duration = Duration::from_secs(2 * 60 * 60);
const MAX_INPUT_BYTES: u64 = 20 * 1024 * 1024;

pub fn run_script(
    state: &AppState,
    job_id: &str,
    model: &str,
    action: &str,
    script: &str,
    inputs: &[PathBuf],
    output_dir: &Path,
) -> Result<i32, String> {
    let agent = state.authority.windows_agent();
    let base_url = agent.base_url();
    if base_url.is_empty() {
        return Err("Windows 代理未配置 base_url".to_owned());
    }
    if agent.token().is_empty() {
        return Err("Windows 代理未配置 token".to_owned());
    }
    let client = reqwest::blocking::Client::builder()
        .timeout(Duration::from_secs(60))
        .build()
        .map_err(|error| format!("创建 Windows 代理客户端失败：{error}"))?;
    workspace::append_job_log(state, job_id, &format!("调用 Windows 代理：{script}"));

    let health = client
        .get(format!("{base_url}/v1/health"))
        .bearer_auth(agent.token())
        .send()
        .map_err(|error| format!("连接 Windows 代理失败：{error}"))?;
    if !health.status().is_success() {
        return Err(format!("Windows 代理探活失败：HTTP {}", health.status()));
    }
    let health_body: serde_json::Value = health
        .json()
        .map_err(|error| format!("解析 Windows 代理探活结果失败：{error}"))?;
    if health_body.get("ok").and_then(|value| value.as_bool()) != Some(true) {
        return Err(format!("Windows 代理不可用：{health_body}"));
    }

    let created = client
        .post(format!("{base_url}/v1/jobs"))
        .bearer_auth(agent.token())
        .json(&serde_json::json!({
            "job_id": job_id,
            "model": model,
            "action": action,
            "script": script,
        }))
        .send()
        .map_err(|error| format!("提交 Windows 作业失败：{error}"))?;
    if !created.status().is_success() {
        let body = created.text().unwrap_or_default();
        return Err(format!("提交 Windows 作业失败：{body}"));
    }

    for path in inputs {
        let Some(name) = path.file_name().and_then(|value| value.to_str()) else {
            continue;
        };
        let bytes = fs::read(path).map_err(|error| format!("读取待上传文件失败：{error}"))?;
        let response = client
            .put(format!(
                "{}/inputs/{}",
                job_url(base_url, job_id),
                encode_path_segment(name)
            ))
            .bearer_auth(agent.token())
            .body(bytes)
            .send()
            .map_err(|error| format!("上传 {name} 失败：{error}"))?;
        if !response.status().is_success() {
            let body = response.text().unwrap_or_default();
            return Err(format!("上传 {name} 失败：{body}"));
        }
    }

    let started = client
        .post(format!("{}/start", job_url(base_url, job_id)))
        .bearer_auth(agent.token())
        .send()
        .map_err(|error| format!("启动 Windows 作业失败：{error}"))?;
    if !started.status().is_success() {
        let body = started.text().unwrap_or_default();
        return Err(format!("启动 Windows 作业失败：{body}"));
    }

    let mut log_offset = 0usize;
    let deadline = Instant::now() + JOB_DEADLINE;
    loop {
        if workspace::job_cancel_requested(state, job_id) {
            let _ = client
                .post(format!("{}/cancel", job_url(base_url, job_id)))
                .bearer_auth(agent.token())
                .send();
            return Err(JOB_CANCELLED_MESSAGE.to_owned());
        }
        if Instant::now() > deadline {
            let _ = client
                .post(format!("{}/cancel", job_url(base_url, job_id)))
                .bearer_auth(agent.token())
                .send();
            return Err("Windows 代理执行超时".to_owned());
        }
        thread::sleep(POLL_INTERVAL);
        log_offset = pull_log(&client, agent.token(), base_url, job_id, state, log_offset)?;
        let status = client
            .get(job_url(base_url, job_id))
            .bearer_auth(agent.token())
            .send()
            .map_err(|error| format!("查询 Windows 作业失败：{error}"))?;
        if !status.status().is_success() {
            return Err(format!("查询 Windows 作业失败：HTTP {}", status.status()));
        }
        let body: serde_json::Value = status
            .json()
            .map_err(|error| format!("解析 Windows 作业状态失败：{error}"))?;
        let state_name = body
            .get("state")
            .and_then(|value| value.as_str())
            .unwrap_or("");
        if matches!(state_name, "queued" | "running" | "created") {
            continue;
        }
        pull_log(&client, agent.token(), base_url, job_id, state, log_offset)?;
        if state_name == "cancelled" {
            return Err(JOB_CANCELLED_MESSAGE.to_owned());
        }
        let exit_code = body
            .get("exit_code")
            .and_then(|value| value.as_i64())
            .unwrap_or(1) as i32;
        if exit_code != 0 || state_name == "failed" {
            return Err(format!("Windows 代理结束，退出码 {exit_code}"));
        }
        download_outputs(&client, agent.token(), base_url, job_id, output_dir)?;
        return Ok(0);
    }
}

pub fn input_files(directory: &Path) -> Vec<PathBuf> {
    let Ok(entries) = fs::read_dir(directory) else {
        return Vec::new();
    };
    let mut files = Vec::new();
    for entry in entries.flatten() {
        let path = entry.path();
        if !path.is_file() {
            continue;
        }
        let Ok(metadata) = entry.metadata() else {
            continue;
        };
        if metadata.len() > MAX_INPUT_BYTES {
            continue;
        }
        let extension = path
            .extension()
            .and_then(|value| value.to_str())
            .unwrap_or_default()
            .to_ascii_lowercase();
        if matches!(extension.as_str(), "txt" | "json" | "yaml" | "yml") {
            files.push(path);
        }
    }
    files.sort();
    files
}

fn pull_log(
    client: &reqwest::blocking::Client,
    token: &str,
    base_url: &str,
    job_id: &str,
    state: &AppState,
    offset: usize,
) -> Result<usize, String> {
    let response = client
        .get(format!("{}/log?offset={offset}", job_url(base_url, job_id)))
        .bearer_auth(token)
        .send()
        .map_err(|error| format!("读取 Windows 日志失败：{error}"))?;
    if !response.status().is_success() {
        return Err(format!("读取 Windows 日志失败：HTTP {}", response.status()));
    }
    let body: serde_json::Value = response
        .json()
        .map_err(|error| format!("解析 Windows 日志失败：{error}"))?;
    if let Some(text) = body.get("text").and_then(|value| value.as_str()) {
        for line in text.lines() {
            let line = line.trim_end();
            if !line.is_empty() {
                workspace::handle_job_output_line(state, job_id, line);
            }
        }
    }
    Ok(body
        .get("next_offset")
        .and_then(|value| value.as_u64())
        .unwrap_or(offset as u64) as usize)
}

fn download_outputs(
    client: &reqwest::blocking::Client,
    token: &str,
    base_url: &str,
    job_id: &str,
    output_dir: &Path,
) -> Result<(), String> {
    let response = client
        .get(format!("{}/files", job_url(base_url, job_id)))
        .bearer_auth(token)
        .send()
        .map_err(|error| format!("列出 Windows 产物失败：{error}"))?;
    if !response.status().is_success() {
        return Err(format!("列出 Windows 产物失败：HTTP {}", response.status()));
    }
    let body: serde_json::Value = response
        .json()
        .map_err(|error| format!("解析 Windows 产物清单失败：{error}"))?;
    let files = body
        .get("files")
        .and_then(|value| value.as_array())
        .cloned()
        .unwrap_or_default();
    fs::create_dir_all(output_dir).map_err(|error| format!("创建输出目录失败：{error}"))?;
    for item in files {
        let name = item
            .get("name")
            .and_then(|value| value.as_str())
            .unwrap_or("");
        let expected = item
            .get("sha256")
            .and_then(|value| value.as_str())
            .unwrap_or("");
        if name.is_empty() || name.contains('/') || name.contains('\\') || name.contains("..") {
            return Err(format!("Windows 返回了无效文件名：{name}"));
        }
        let response = client
            .get(format!(
                "{}/files/{}",
                job_url(base_url, job_id),
                encode_path_segment(name)
            ))
            .bearer_auth(token)
            .send()
            .map_err(|error| format!("下载 {name} 失败：{error}"))?;
        if !response.status().is_success() {
            return Err(format!("下载 {name} 失败：HTTP {}", response.status()));
        }
        let bytes = response
            .bytes()
            .map_err(|error| format!("读取 {name} 失败：{error}"))?;
        let actual = sha256_bytes(&bytes);
        if !expected.is_empty() && !actual.eq_ignore_ascii_case(expected) {
            return Err(format!("{name} 校验失败"));
        }
        let destination = output_dir.join(name);
        fs::write(&destination, &bytes).map_err(|error| format!("保存 {name} 失败：{error}"))?;
    }
    Ok(())
}

fn sha256_bytes(bytes: &[u8]) -> String {
    let digest = Sha256::digest(bytes);
    digest.iter().map(|byte| format!("{byte:02x}")).collect()
}

fn job_url(base_url: &str, job_id: &str) -> String {
    format!("{base_url}/v1/jobs/{}", encode_path_segment(job_id))
}

fn encode_path_segment(value: &str) -> String {
    let mut out = String::new();
    for byte in value.bytes() {
        match byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' => {
                out.push(byte as char);
            }
            _ => out.push_str(&format!("%{byte:02X}")),
        }
    }
    out
}

