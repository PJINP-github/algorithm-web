//! 离线包模式 1、2 的标注页。
//!
//! 页面由门户的 Leptos 路由发出，标记、检索、画框、表格和导出仍交给
//! Python 审核服务（openpyxl、PyYAML、OpenCV）。这样快捷键和按钮与原来一致。
//! `<base>` 把页面里的 `/api/...`、`/image/...` 指回该 Python 服务。

use std::{
    net::IpAddr,
    path::Path,
    time::Duration,
};

use axum::{
    extract::{Query, State},
    http::header,
    response::{IntoResponse, Response},
};
use leptos::prelude::*;

use crate::state::AppState;

#[derive(serde::Deserialize)]
pub struct ReviewQuery {
    api: Option<String>,
}

pub fn review_target_is_loopback(href: &str) -> bool {
    let decoded = href
        .split("api=")
        .nth(1)
        .map(|value| percent_decode(value.split(['&', ' ']).next().unwrap_or(value)))
        .unwrap_or_else(|| href.to_owned());
    let host = decoded
        .split("://")
        .nth(1)
        .unwrap_or(decoded.as_str());
    let host = host.split(['/', ':']).next().unwrap_or("");
    host.eq_ignore_ascii_case("localhost") || host == "127.0.0.1" || host == "[::1]" || host == "::1"
}

fn percent_decode(value: &str) -> String {
    let bytes = value.as_bytes();
    let mut out = String::new();
    let mut index = 0;
    while index < bytes.len() {
        if bytes[index] == b'%' && index + 2 < bytes.len() {
            if let Ok(byte) = u8::from_str_radix(&value[index + 1..index + 3], 16) {
                out.push(char::from(byte));
                index += 3;
                continue;
            }
        }
        out.push(char::from(bytes[index]));
        index += 1;
    }
    out
}

pub fn portal_review_href(api: &str) -> String {
    let api = if api.ends_with('/') {
        api.to_owned()
    } else {
        format!("{api}/")
    };
    format!("/offline-review?api={}", query_encode(&api))
}

pub fn review_api_base(raw: &str) -> Option<String> {
    let raw = raw.trim();
    let (scheme, rest) = if let Some(rest) = raw.strip_prefix("http://") {
        ("http", rest)
    } else if let Some(rest) = raw.strip_prefix("https://") {
        ("https", rest)
    } else {
        return None;
    };
    if rest.contains('@') || rest.contains('\\') {
        return None;
    }
    let authority = rest.split('/').next().unwrap_or("");
    if !rest[authority.len()..].trim_start_matches('/').is_empty() {
        return None;
    }
    let (host, port) = authority.rsplit_once(':')?;
    let port: u16 = port.parse().ok()?;
    if port == 0 || !host_is_local(host) {
        return None;
    }
    Some(format!("{scheme}://{host}:{port}/"))
}

pub async fn page(
    State(state): State<AppState>,
    Query(query): Query<ReviewQuery>,
) -> Response {
    let Some(api) = query.api.as_deref().and_then(review_api_base) else {
        return html_response(waiting_html());
    };
    let home = portal_review_href(&api);
    let theme = theme_override(&state.authority.theme().active_palette());
    let api_fetch = api.clone();
    let snapshot = tokio::task::spawn_blocking(move || fetch_review_snapshot(&api_fetch))
        .await
        .ok()
        .and_then(Result::ok);
    let body = match snapshot.as_ref().map(|item| item.phase.as_str()) {
        Some("export") => export_document(&api, &home, &theme, snapshot.as_ref().unwrap()),
        Some("review") => inject_host(
            include_str!("views/offline_review/review.html"),
            &api,
            &home,
            &theme,
        ),
        Some("import") => inject_host(
            include_str!("views/offline_review/import.html"),
            &api,
            &home,
            &theme,
        ),
        _ => waiting_html(),
    };
    html_response(body)
}

fn host_is_local(host: &str) -> bool {
    let host = host.trim_matches(['[', ']']);
    if host.eq_ignore_ascii_case("localhost") {
        return true;
    }
    match host.parse::<IpAddr>() {
        Ok(IpAddr::V4(ip)) => ip.is_loopback() || ip.is_private(),
        Ok(IpAddr::V6(ip)) => ip.is_loopback(),
        Err(_) => false,
    }
}

fn query_encode(value: &str) -> String {
    let mut out = String::new();
    for byte in value.bytes() {
        match byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                out.push(byte as char);
            }
            _ => out.push_str(&format!("%{byte:02X}")),
        }
    }
    out
}

fn html_response(body: String) -> Response {
    (
        [
            (header::CONTENT_TYPE, "text/html; charset=utf-8"),
            (header::CACHE_CONTROL, "no-store"),
        ],
        body,
    )
        .into_response()
}

fn waiting_html() -> String {
    let owner = Owner::new();
    let body = owner.with(|| view! { <ReviewWaiting/> }.to_html());
    format!("<!DOCTYPE html>\n{body}")
}

#[component]
fn ReviewWaiting() -> impl IntoView {
    view! {
        <html lang="zh-CN">
            <head>
                <meta charset="utf-8"/>
                <meta name="viewport" content="width=device-width, initial-scale=1"/>
                <title>"巡视点位确认"</title>
            </head>
            <body style="margin:0;min-height:100vh;background:#10151b;color:#eef3f8;font:14px/1.5 'Microsoft YaHei',sans-serif;display:grid;place-items:center">
                <p>"标注界面还没有连上审核服务。请先启动离线包模式 1 或模式 2。"</p>
            </body>
        </html>
    }
}

struct ReviewSnapshot {
    phase: String,
    package_name: String,
    package_size: String,
    checklist_name: String,
    checklist_size: String,
    orig_name: String,
    orig_size: String,
    has_orig: bool,
}

fn fetch_review_snapshot(api: &str) -> Result<ReviewSnapshot, String> {
    let client = reqwest::blocking::Client::builder()
        .timeout(Duration::from_secs(3))
        .build()
        .map_err(|error| error.to_string())?;
    let response = client
        .get(format!("{api}api/state"))
        .send()
        .map_err(|error| error.to_string())?;
    if !response.status().is_success() {
        return Err(format!("审核服务状态 {}", response.status()));
    }
    let value: serde_json::Value = response.json().map_err(|error| error.to_string())?;
    let phase = value
        .get("phase")
        .and_then(|item| item.as_str())
        .unwrap_or("import")
        .to_owned();
    let exported = value.get("exported");
    let package = exported
        .and_then(|item| item.get("package"))
        .and_then(|item| item.as_str())
        .unwrap_or("");
    let checklist = exported
        .and_then(|item| item.get("checklist"))
        .and_then(|item| item.as_str())
        .unwrap_or("");
    let orig = exported
        .and_then(|item| item.get("orig_images_zip"))
        .and_then(|item| item.as_str())
        .unwrap_or("");
    let (package_name, package_size) = file_label(package);
    let (checklist_name, checklist_size) = file_label(checklist);
    let (orig_name, orig_size) = file_label(orig);
    Ok(ReviewSnapshot {
        phase,
        package_name,
        package_size,
        checklist_name,
        checklist_size,
        has_orig: !orig.is_empty() && Path::new(orig).is_file(),
        orig_name,
        orig_size,
    })
}

fn file_label(path: &str) -> (String, String) {
    if path.is_empty() {
        return (String::new(), String::new());
    }
    let file = Path::new(path);
    let name = file
        .file_name()
        .map(|value| value.to_string_lossy().into_owned())
        .unwrap_or_else(|| path.to_owned());
    let size = file
        .metadata()
        .ok()
        .map(|meta| format_size(meta.len()))
        .unwrap_or_default();
    (name, size)
}

fn format_size(bytes: u64) -> String {
    if bytes < 1024 {
        return format!("{bytes} B");
    }
    let kb = bytes as f64 / 1024.0;
    if kb < 1024.0 {
        return format!("{kb:.1} KB");
    }
    format!("{:.1} MB", kb / 1024.0)
}

fn theme_override(palette: &crate::authority::ThemePalette) -> String {
    let bg = filled(&palette.bg, "#10151b");
    let panel = filled(&palette.bg_alt, bg);
    let strong = filled(&palette.bg_soft, panel);
    let text = filled(&palette.text, "#eef3f8");
    let muted = filled(&palette.text_dim, "#9eacba");
    let line = filled(&palette.line, "#334150");
    let focus = filled(&palette.focus, "#6366f1");
    let scheme = if luminance(bg) > 0.5 { "light" } else { "dark" };
    format!(
        "<style>:root{{color-scheme:{scheme};--bg:{bg};--panel:{panel};--panel-strong:{strong};--text:{text};--muted:{muted};--line:{line};--blue:{focus};}}</style>"
    )
}

fn filled<'a>(value: &'a str, fallback: &'a str) -> &'a str {
    if value.trim().is_empty() { fallback } else { value.trim() }
}

fn luminance(hex_color: &str) -> f32 {
    let text = hex_color.trim().trim_start_matches('#');
    if text.len() != 6 {
        return 0.0;
    }
    let Ok(r) = u8::from_str_radix(&text[0..2], 16) else {
        return 0.0;
    };
    let Ok(g) = u8::from_str_radix(&text[2..4], 16) else {
        return 0.0;
    };
    let Ok(b) = u8::from_str_radix(&text[4..6], 16) else {
        return 0.0;
    };
    (0.2126 * r as f32 + 0.7152 * g as f32 + 0.0722 * b as f32) / 255.0
}

fn inject_host(html: &str, api: &str, home: &str, theme_css: &str) -> String {
    let home_js = serde_json::to_string(home).unwrap_or_else(|_| "\"/offline-review\"".to_owned());
    let boot = format!(
        "<base href=\"{}\"><script>window.REVIEW_HOME={};</script>{}",
        escape_html(api),
        home_js,
        theme_css
    );
    let html = match html.find("<head>") {
        Some(index) => {
            let at = index + "<head>".len();
            format!("{}{}{}", &html[..at], boot, &html[at..])
        }
        None => html.to_owned(),
    };
    html.replace(
        "window.location.href = \"/\"",
        "window.location.href = window.REVIEW_HOME || \"/\"",
    )
}

fn export_document(api: &str, home: &str, theme_css: &str, snap: &ReviewSnapshot) -> String {
    let home_js = serde_json::to_string(home).unwrap_or_else(|_| "\"/offline-review\"".to_owned());
    let orig = if snap.has_orig {
        format!(
            r#"<div class="file-row"><div><div class="file-name">{name}</div><div class="file-size">{size}</div></div><a class="download" href="/download/orig_images">下载辅助原图包</a></div>"#,
            name = escape_html(&snap.orig_name),
            size = escape_html(&snap.orig_size),
        )
    } else {
        String::new()
    };
    format!(
        r#"<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <base href="{api}">
  <script>window.REVIEW_HOME={home_js};</script>
  {theme_css}
  <title>导出文件</title>
  <style>
    body {{ margin: 0; min-height: 100vh; background: var(--bg, #10151b); color: var(--text, #eef3f8); font: 14px/1.5 "Microsoft YaHei", sans-serif; }}
    .flow {{ display: grid; grid-template-rows: 54px minmax(0, 1fr); min-height: 100vh; padding: 10px; gap: 10px; }}
    .topbar, .export-panel {{ border: 1px solid var(--line, #334150); background: var(--panel, #19222c); }}
    .topbar {{ display: flex; align-items: center; justify-content: space-between; padding: 8px 12px; }}
    .brand {{ font-size: 16px; font-weight: 700; }}
    .export-panel {{ display: grid; align-content: center; justify-items: center; padding: 28px; }}
    .export-box {{ width: min(760px, 100%); display: grid; gap: 14px; }}
    .file-row {{ display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 12px; align-items: center; padding: 12px; border: 1px solid var(--line, #334150); }}
    .file-name {{ font-weight: 700; word-break: break-all; }}
    .file-size {{ color: var(--muted, #9eacba); }}
    .download, .reset {{ display: inline-flex; align-items: center; min-height: 38px; border: 1px solid #57d38c; border-radius: 6px; background: #173c2a; color: #57d38c; padding: 8px 14px; font-weight: 700; text-decoration: none; }}
    .reset {{ position: fixed; right: 18px; bottom: 18px; cursor: pointer; }}
  </style>
</head>
<body>
  <main class="flow">
    <header class="topbar"><div class="brand">巡视点位确认</div><div>导出文件</div></header>
    <section class="export-panel">
      <div class="export-box">
        <h1>导出文件</h1>
        <div class="file-row"><div><div class="file-name">{package}</div><div class="file-size">{package_size}</div></div><a class="download" href="/download/package">下载完整压缩包</a></div>
        <div class="file-row"><div><div class="file-name">{checklist}</div><div class="file-size">{checklist_size}</div></div><a class="download" href="/download/checklist">下载清单</a></div>
        {orig}
      </div>
    </section>
  </main>
  <button id="resetButton" class="reset" type="button">重新导入</button>
  <script>
    document.getElementById("resetButton").addEventListener("click", async () => {{
      await fetch("/api/reset", {{method: "POST"}});
      window.location.href = window.REVIEW_HOME || "/";
    }});
  </script>
</body>
</html>
"#,
        api = escape_html(api),
        home_js = home_js,
        theme_css = theme_css,
        package = escape_html(&snap.package_name),
        package_size = escape_html(&snap.package_size),
        checklist = escape_html(&snap.checklist_name),
        checklist_size = escape_html(&snap.checklist_size),
        orig = orig,
    )
}

fn escape_html(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn review_page_stays_on_the_portal_and_rejects_remote_hosts() {
        let href = portal_review_href("http://127.0.0.1:8000");
        assert!(href.starts_with("/offline-review?api=http%3A%2F%2F127.0.0.1%3A8000%2F"));
        assert_eq!(
            review_api_base("http://127.0.0.1:8000/").as_deref(),
            Some("http://127.0.0.1:8000/")
        );
        assert!(review_api_base("http://192.168.1.20:8000/").is_some());
        assert!(review_api_base("http://evil.example/").is_none());
        assert!(review_api_base("http://127.0.0.1:8000/api/state").is_none());
        assert!(review_api_base("file:///tmp/x").is_none());
        let loopback = portal_review_href("http://127.0.0.1:8000/");
        let lan = portal_review_href("http://192.168.1.20:8000/");
        assert!(review_target_is_loopback(&loopback));
        assert!(!review_target_is_loopback(&lan));
    }
}
