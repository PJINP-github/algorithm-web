use std::net::{IpAddr, ToSocketAddrs};

mod authority;
mod state;
// 声明 state 模块，存放 AppState 定义
mod db;
// 声明 db 模块，存放数据库初始化和通用查询包装
mod models;
// 声明 models 模块，存放数据模型
mod views;
// 声明 views 模块，存放 Maud 页面模板
mod handlers;
// 声明 handlers 模块，存放请求处理函数
mod log_converter;
mod windows_agent;
mod offline_combine;
mod offline_retention;
mod offline_review;
mod routes;
// 声明 routes 模块，存放路由组装逻辑
#[tokio::main]
// Tokio 异步主函数，自动初始化多线程运行时
async fn main() {
    let project_root = runtime_project_root();
    let db_path = std::env::var("DB_PATH")
        .ok()
        .map(|value| anchored_path(&project_root, &value))
        .unwrap_or_else(|| {
            project_root
                .join("sources")
                .join("database")
                .join("todo.db")
        });
    if let Some(parent) = db_path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let state = db::init(&db_path, project_root);
    crate::handlers::workspace::prepare_inventory(&state.project_root);
    let sweep_jobs = state.jobs.clone();
    let sweep_root = state.project_root.clone();
    let sweep_import = state.authority.storage().import_root().to_owned();
    tokio::spawn(async move {
        loop {
            let jobs = sweep_jobs.clone();
            let root = sweep_root.clone();
            let import = sweep_import.clone();
            let _ = tokio::task::spawn_blocking(move || {
                let active = {
                    let guard = jobs.lock().unwrap_or_else(|error| error.into_inner());
                    crate::offline_retention::active_offline_users(&guard)
                };
                crate::offline_retention::sweep_once(&root, &import, &active);
            })
            .await;
            tokio::time::sleep(std::time::Duration::from_secs(30)).await;
        }
    });
    let lan_enabled = state.authority.network().lan_enabled;
    let app = routes::build(state);
    let requested_port = std::env::var("PORT")
        .ok()
        .and_then(|value| value.parse::<u16>().ok())
        .unwrap_or(3000);
    let bind_host = if lan_enabled { "0.0.0.0" } else { "127.0.0.1" };
    let listener = bind_listener(bind_host, requested_port).await;
    let address = listener.local_addr().expect("读取监听地址失败");
    let port = address.port();
    let url = format!("http://127.0.0.1:{port}");
    println!("工作区已启动：{url}");
    if lan_enabled {
        if let Some(lan_url) = lan_url(port) {
            println!("局域网访问：{lan_url}");
        }
    }
    if std::env::var("OPEN_BROWSER").as_deref() != Ok("0") {
        let browser_url = url.clone();
        tokio::task::spawn_blocking(move || {
            let _ = open_with_default_app(&browser_url);
        });
    }
    // 后台预热目录选择框 DLL：首次点击「导入目录」也不必等 C# 编译
    tokio::task::spawn_blocking(crate::handlers::workspace::warm_picker_cache);
    axum::serve(
        listener,
        app.into_make_service_with_connect_info::<std::net::SocketAddr>(),
    )
    .await
    .unwrap();
}

fn runtime_project_root() -> std::path::PathBuf {
    let mut starts = Vec::new();
    if let Ok(value) = std::env::var("RUST_PORTAL_PROJECT_ROOT") {
        if !value.trim().is_empty() {
            starts.push(std::path::PathBuf::from(value));
        }
    }
    if let Ok(value) = std::env::current_dir() {
        starts.push(value);
    }
    if let Ok(value) = std::env::current_exe() {
        if let Some(parent) = value.parent() {
            starts.push(parent.to_path_buf());
        }
    }

    for start in starts {
        if let Some(root) = find_project_root(&start) {
            return root;
        }
    }

    std::env::current_dir().expect("无法确定项目运行目录，请设置 RUST_PORTAL_PROJECT_ROOT")
}

fn find_project_root(start: &std::path::Path) -> Option<std::path::PathBuf> {
    let mut current = strip_verbatim_path(start.canonicalize().ok()?);
    if current.is_file() {
        current.pop();
    }
    loop {
        let has_model_dir = current.join("model").is_dir();
        let has_project_marker =
            current.join("Cargo.toml").is_file() || current.join("Document").is_dir();
        if has_model_dir && has_project_marker {
            return Some(current);
        }
        if !current.pop() {
            return None;
        }
    }
}

fn strip_verbatim_path(path: std::path::PathBuf) -> std::path::PathBuf {
    let text = path.to_string_lossy();
    if let Some(rest) = text.strip_prefix(r"\\?\") {
        if !rest.starts_with("UNC\\") {
            return std::path::PathBuf::from(rest);
        }
    }
    path
}

fn anchored_path(root: &std::path::Path, value: &str) -> std::path::PathBuf {
    let path = std::path::Path::new(value.trim());
    if path.is_absolute() {
        path.to_path_buf()
    } else {
        root.join(path)
    }
}

async fn bind_listener(host: &str, requested_port: u16) -> tokio::net::TcpListener {
    for offset in 0..20 {
        let port = requested_port.saturating_add(offset);
        if let Ok(listener) = tokio::net::TcpListener::bind((host, port)).await {
            return listener;
        }
    }
    panic!(
        "无法绑定端口 {} 至 {}",
        requested_port,
        requested_port.saturating_add(19)
    );
}

fn lan_url(port: u16) -> Option<String> {
    candidate_lan_ip().map(|ip| format!("http://{ip}:{port}"))
}

fn candidate_lan_ip() -> Option<IpAddr> {
    let mut candidates = Vec::new();
    if let Ok(socket) = std::net::UdpSocket::bind("0.0.0.0:0") {
        if socket.connect("8.8.8.8:80").is_ok() {
            if let Ok(address) = socket.local_addr() {
                append_lan_ip(&mut candidates, address.ip());
            }
        }
    }

    for host in [
        std::env::var("COMPUTERNAME").ok(),
        std::env::var("HOSTNAME").ok(),
    ]
    .into_iter()
    .flatten()
    {
        if host.trim().is_empty() {
            continue;
        }
        if let Ok(addresses) = (host.as_str(), 0).to_socket_addrs() {
            for address in addresses {
                append_lan_ip(&mut candidates, address.ip());
            }
        }
    }

    candidates
        .iter()
        .copied()
        .find(is_private_lan_ip)
        .or_else(|| candidates.into_iter().find(is_usable_lan_ip))
}

fn append_lan_ip(candidates: &mut Vec<IpAddr>, ip: IpAddr) {
    if is_usable_lan_ip(&ip) && !candidates.contains(&ip) {
        candidates.push(ip);
    }
}

fn is_private_lan_ip(ip: &IpAddr) -> bool {
    matches!(ip, IpAddr::V4(value) if value.is_private())
}

fn is_usable_lan_ip(ip: &IpAddr) -> bool {
    match ip {
        IpAddr::V4(value) => {
            !(value.is_loopback()
                || value.is_unspecified()
                || value.is_link_local()
                || value.is_multicast())
        }
        IpAddr::V6(_) => false,
    }
}

fn open_with_default_app(url: &str) -> std::io::Result<()> {
    if cfg!(target_os = "windows") {
        std::process::Command::new("cmd")
            .args(["/C", "start", "", url])
            .status()?;
    } else if cfg!(target_os = "macos") {
        std::process::Command::new("open").arg(url).status()?;
    } else {
        std::process::Command::new("xdg-open").arg(url).status()?;
    }
    Ok(())
}
