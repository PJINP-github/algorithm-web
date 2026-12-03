pub fn build(state: crate::state::AppState) -> axum::Router {
    axum::Router::new()
        .route("/", axum::routing::get(index))
        .route("/style.css", axum::routing::get(style))
        .route("/script.js", axum::routing::get(script))
        .route("/workspace", axum::routing::get(workspace))
        .route(
            "/offline-review",
            axum::routing::get(crate::offline_review::page),
        )
        .route(
            "/api/theme",
            axum::routing::get(crate::handlers::workspace::theme_catalog),
        )
        .route("/theme-loader.js", axum::routing::get(theme_loader))
        .route("/workspace.css", axum::routing::get(workspace_style))
        .route("/workspace.js", axum::routing::get(workspace_script))
        .route("/features", axum::routing::get(features))
        .route("/features.css", axum::routing::get(features_style))
        .route("/features.js", axum::routing::get(features_script))
        .route("/dependencies", axum::routing::get(dependencies))
        .route("/dependencies.css", axum::routing::get(dependencies_style))
        .route("/dependencies.js", axum::routing::get(dependencies_script))
        .route("/file-description", axum::routing::get(file_description))
        .route(
            "/file-description.css",
            axum::routing::get(file_description_style),
        )
        .route(
            "/file-description.js",
            axum::routing::get(file_description_script),
        )
        .route("/user-icon.svg", axum::routing::get(user_icon))
        .route(
            "/api/register",
            axum::routing::post(crate::handlers::auth::register),
        )
        .route(
            "/api/login",
            axum::routing::post(crate::handlers::auth::login),
        )
        .route(
            "/api/logout",
            axum::routing::post(crate::handlers::auth::logout),
        )
        .route(
            "/api/workspace",
            axum::routing::get(crate::handlers::workspace::catalog),
        )
        .route(
            "/mcp",
            axum::routing::post(crate::handlers::ai_mcp::mcp),
        )
        .route(
            "/api/ai/ui-state",
            axum::routing::post(crate::handlers::ai_mcp::post_ui_state),
        )
        .route(
            "/api/ai/ui-actions",
            axum::routing::get(crate::handlers::ai_mcp::get_ui_actions),
        )
        .route(
            "/api/model/run",
            axum::routing::post(crate::handlers::workspace::start_job),
        )
        .route(
            "/api/trueno/catalog",
            axum::routing::get(crate::handlers::workspace::trueno_catalog),
        )
        .route(
            "/api/trueno/batch-upload",
            axum::routing::post(crate::handlers::workspace::upload_trueno_batch).layer(
                axum::extract::DefaultBodyLimit::max(16 * 1024 * 1024 * 1024),
            ),
        )
        .route(
            "/api/trueno/pick-batch-dir",
            axum::routing::post(crate::handlers::workspace::pick_trueno_batch_dir),
        )
        .route(
            "/api/trueno/open-batch",
            axum::routing::post(crate::handlers::workspace::open_trueno_batch),
        )
        .route(
            "/api/trueno/batch-file",
            axum::routing::get(crate::handlers::workspace::download_trueno_batch_file),
        )
        .route(
            "/api/weekly/latest-report",
            axum::routing::get(crate::handlers::workspace::weekly_latest_report),
        )
        .route(
            "/api/dependencies",
            axum::routing::get(crate::handlers::workspace::dependency_catalog),
        )
        .route(
            "/api/dependencies/download",
            axum::routing::get(crate::handlers::workspace::download_dependency),
        )
        .route(
            "/api/dependencies/open",
            axum::routing::post(crate::handlers::workspace::open_dependency),
        )
        .route(
            "/api/file-description",
            axum::routing::get(crate::handlers::workspace::file_description_catalog),
        )
        .route(
            "/api/file-description/delete",
            axum::routing::post(crate::handlers::workspace::delete_file_description),
        )
        .route(
            "/api/logs",
            axum::routing::get(crate::handlers::workspace::portal_logs)
                .post(crate::handlers::workspace::append_portal_log),
        )
        .route(
            "/api/jobs/{id}",
            axum::routing::get(crate::handlers::workspace::job),
        )
        .route(
            "/api/job-control/running",
            axum::routing::get(crate::handlers::workspace::running_jobs),
        )
        .route(
            "/api/job-control/cancel",
            axum::routing::post(crate::handlers::workspace::cancel_jobs),
        )
        .route(
            "/api/files",
            axum::routing::get(crate::handlers::workspace::list_files),
        )
        .route(
            "/api/files/upload",
            axum::routing::post(crate::handlers::workspace::upload).layer(
                axum::extract::DefaultBodyLimit::max(16 * 1024 * 1024 * 1024),
            ),
        )
        .route(
            "/api/files/check-upload",
            axum::routing::get(crate::handlers::workspace::check_upload),
        )
        .route(
            "/api/files/local-import",
            axum::routing::post(crate::handlers::workspace::local_import),
        )
        .route(
            "/api/files/download",
            axum::routing::get(crate::handlers::workspace::download),
        )
        .route(
            "/api/files/content",
            axum::routing::get(crate::handlers::workspace::content),
        )
        .route(
            "/api/files/open",
            axum::routing::post(crate::handlers::workspace::open_file),
        )
        .route(
            "/api/files/open-directory",
            axum::routing::post(crate::handlers::workspace::open_directory),
        )
        .route(
            "/api/config",
            axum::routing::get(crate::handlers::workspace::get_config)
                .put(crate::handlers::workspace::update_config),
        )
        .route(
            "/api/admin/codes",
            axum::routing::get(crate::handlers::workspace::list_codes)
                .post(crate::handlers::workspace::create_code),
        )
        .route(
            "/api/admin/jobs",
            axum::routing::get(crate::handlers::workspace::admin_running_jobs),
        )
        .route(
            "/api/admin/jobs/cancel",
            axum::routing::post(crate::handlers::workspace::admin_cancel_job),
        )
        .route("/todos", axum::routing::get(crate::handlers::list::list))
        .route("/add", axum::routing::post(crate::handlers::add::add))
        .layer(axum::middleware::from_fn(cache_static_headers))
        .with_state(state)
}

async fn cache_static_headers(
    req: axum::extract::Request,
    next: axum::middleware::Next,
) -> axum::response::Response {
    let path = req.uri().path().to_ascii_lowercase();
    let is_static = path == "/"
        || path.ends_with(".css")
        || path.ends_with(".js")
        || path.ends_with(".svg")
        || path.ends_with(".html");
    let mut res = next.run(req).await;
    if is_static {
        // 保留浏览器缓存，但每次使用前必须回源校验；
        // 配合 ETag：未变化返回 304，变化才重传内容。
        res.headers_mut().insert(
            axum::http::header::CACHE_CONTROL,
            axum::http::HeaderValue::from_static("no-cache"),
        );
    }
    res
}

/// 静态资源响应：
/// - 用内容 hash 生成 ETag
/// - 请求带 If-None-Match 且命中 -> 304 Not Modified
/// - 否则 200 + Content-Type + ETag
fn static_asset(
    content_type: &'static str,
    body: &'static str,
    headers: &axum::http::HeaderMap,
) -> axum::response::Response {
    use axum::http::{HeaderValue, StatusCode, header};
    use axum::response::IntoResponse;
    use std::collections::hash_map::DefaultHasher;
    use std::hash::{Hash, Hasher};

    let mut hasher = DefaultHasher::new();
    body.hash(&mut hasher);
    let etag = format!("\"{:016x}\"", hasher.finish());

    if let Some(client) = headers.get(header::IF_NONE_MATCH) {
        if let Ok(text) = client.to_str() {
            if text.trim() == etag {
                return StatusCode::NOT_MODIFIED.into_response();
            }
        }
    }

    let mut res = ([(header::CONTENT_TYPE, content_type)], body).into_response();
    if let Ok(value) = HeaderValue::from_str(&etag) {
        res.headers_mut().insert(header::ETAG, value);
    }
    res
}

async fn index(headers: axum::http::HeaderMap) -> axum::response::Response {
    static_asset(
        "text/html; charset=utf-8",
        crate::views::leptos_pages::login_html(),
        &headers,
    )
}

async fn style(headers: axum::http::HeaderMap) -> axum::response::Response {
    static_asset(
        "text/css; charset=utf-8",
        include_str!("views/index/style.css"),
        &headers,
    )
}

async fn script(headers: axum::http::HeaderMap) -> axum::response::Response {
    static_asset(
        "application/javascript; charset=utf-8",
        include_str!("views/index/script.js"),
        &headers,
    )
}

async fn theme_loader(headers: axum::http::HeaderMap) -> axum::response::Response {
    static_asset(
        "application/javascript; charset=utf-8",
        include_str!("views/theme_loader.js"),
        &headers,
    )
}

async fn workspace(headers: axum::http::HeaderMap) -> axum::response::Response {
    static_asset(
        "text/html; charset=utf-8",
        crate::views::leptos_pages::workspace_html(),
        &headers,
    )
}

async fn workspace_style(headers: axum::http::HeaderMap) -> axum::response::Response {
    static_asset(
        "text/css; charset=utf-8",
        include_str!("views/workspace/workspace.css"),
        &headers,
    )
}

async fn workspace_script(headers: axum::http::HeaderMap) -> axum::response::Response {
    static_asset(
        "application/javascript; charset=utf-8",
        include_str!("views/workspace/workspace.js"),
        &headers,
    )
}

async fn features(headers: axum::http::HeaderMap) -> axum::response::Response {
    static_asset(
        "text/html; charset=utf-8",
        crate::views::leptos_pages::features_html(),
        &headers,
    )
}

async fn features_style(headers: axum::http::HeaderMap) -> axum::response::Response {
    static_asset(
        "text/css; charset=utf-8",
        include_str!("views/features/features.css"),
        &headers,
    )
}

async fn features_script(headers: axum::http::HeaderMap) -> axum::response::Response {
    static_asset(
        "application/javascript; charset=utf-8",
        include_str!("views/features/features.js"),
        &headers,
    )
}

async fn dependencies(headers: axum::http::HeaderMap) -> axum::response::Response {
    static_asset(
        "text/html; charset=utf-8",
        crate::views::leptos_pages::dependencies_html(),
        &headers,
    )
}

async fn dependencies_style(headers: axum::http::HeaderMap) -> axum::response::Response {
    static_asset(
        "text/css; charset=utf-8",
        include_str!("views/dependencies/dependencies.css"),
        &headers,
    )
}

async fn dependencies_script(headers: axum::http::HeaderMap) -> axum::response::Response {
    static_asset(
        "application/javascript; charset=utf-8",
        include_str!("views/dependencies/dependencies.js"),
        &headers,
    )
}

async fn file_description(headers: axum::http::HeaderMap) -> axum::response::Response {
    static_asset(
        "text/html; charset=utf-8",
        crate::views::leptos_pages::file_description_html(),
        &headers,
    )
}

async fn file_description_style(headers: axum::http::HeaderMap) -> axum::response::Response {
    static_asset(
        "text/css; charset=utf-8",
        include_str!("views/file_description/file_description.css"),
        &headers,
    )
}

async fn file_description_script(headers: axum::http::HeaderMap) -> axum::response::Response {
    static_asset(
        "application/javascript; charset=utf-8",
        include_str!("views/file_description/file_description.js"),
        &headers,
    )
}

async fn user_icon(
    axum::extract::Query(query): axum::extract::Query<std::collections::HashMap<String, String>>,
) -> impl axum::response::IntoResponse {
    let icon = match query.get("role").map(String::as_str) {
        Some("管理员") => include_str!("../sources/icons/users/管理员用户.svg"),
        Some("普通一级") => include_str!("../sources/icons/users/一级用户.svg"),
        Some("普通二级") => include_str!("../sources/icons/users/二级用户.svg"),
        _ => include_str!("../sources/icons/users/二级用户.svg"),
    };
    (
        [(
            axum::http::header::CONTENT_TYPE,
            "image/svg+xml; charset=utf-8",
        )],
        icon,
    )
}
