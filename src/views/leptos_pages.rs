//! 五个页面的 Leptos SSR 外壳。
//! 结构和原来的 HTML 一致，样式与交互仍由 views 里的 CSS/JS 负责。

use leptos::prelude::*;
use std::sync::OnceLock;

fn render_document(build: impl FnOnce() -> String) -> String {
    let owner = Owner::new();
    let body = owner.with(build);
    format!("<!DOCTYPE html>\n{body}")
}

fn cached(slot: &'static OnceLock<String>, build: impl FnOnce() -> String) -> &'static str {
    slot.get_or_init(|| render_document(build)).as_str()
}

pub fn login_html() -> &'static str {
    static HTML: OnceLock<String> = OnceLock::new();
    cached(&HTML, || view! { <LoginPage/> }.to_html())
}

pub fn workspace_html() -> &'static str {
    static HTML: OnceLock<String> = OnceLock::new();
    cached(&HTML, || view! { <WorkspacePage/> }.to_html())
}

pub fn features_html() -> &'static str {
    static HTML: OnceLock<String> = OnceLock::new();
    cached(&HTML, || view! { <FeaturesPage/> }.to_html())
}

pub fn dependencies_html() -> &'static str {
    static HTML: OnceLock<String> = OnceLock::new();
    cached(&HTML, || view! { <DependenciesPage/> }.to_html())
}

pub fn file_description_html() -> &'static str {
    static HTML: OnceLock<String> = OnceLock::new();
    cached(&HTML, || view! { <FileDescriptionPage/> }.to_html())
}

#[component]
fn LoginPage() -> impl IntoView {
    view! {
        <html lang="zh-CN">
            <head>
                <meta charset="utf-8"/>
                <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
                <title>"登录"</title>
                <link rel="stylesheet" href="./style.css"/>
                <script src="/theme-loader.js"></script>
            </head>
            <body>
                <div class="container">
                    <div class="login-box">
                        <div class="apple-btn login-apple">
                            <li class="red-btn"></li>
                            <li class="yellow-btn"></li>
                            <li class="green-btn"></li>
                        </div>
                        <div class="title">"Login"</div>
                        <div class="input">
                            <input type="text" id="login-user" placeholder="Input your username" autocomplete="username"/>
                        </div>
                        <div class="input">
                            <input type="password" id="login-password" placeholder="Input your password" autocomplete="current-password"/>
                        </div>
                        <button type="button" class="btn login-btn">
                            <span>"登录"</span>
                        </button>
                        <div class="auth-message" id="login-message" role="status" aria-live="polite"></div>
                        <div class="change-box login-change">
                            <div class="change-btn toSign">
                                <span>"去注册"</span>
                            </div>
                        </div>
                    </div>
                    <div class="sign-box">
                        <div class="apple-btn sign-apple">
                            <li class="red-btn"></li>
                            <li class="yellow-btn"></li>
                            <li class="green-btn"></li>
                        </div>
                        <div class="title">"Sign"</div>
                        <div class="input">
                            <input type="text" id="sign-user" placeholder="Have A Good Name?" autocomplete="username"/>
                        </div>
                        <div class="input">
                            <input type="password" id="sign-password" placeholder="Keep Secret" autocomplete="new-password"/>
                        </div>
                        <div class="input">
                            <input type="text" id="sign-code" placeholder="Authorization Code" autocomplete="off"/>
                        </div>
                        <button type="button" class="btn sign-btn">
                            <span>"注册"</span>
                        </button>
                        <div class="auth-message" id="sign-message" role="status" aria-live="polite"></div>
                        <div class="change-box sign-change">
                            <div class="change-btn toLogin">
                                <span>"去登陆"</span>
                            </div>
                        </div>
                    </div>
                </div>
                <script src="./script.js"></script>
            </body>
        </html>
    }
}

#[component]
fn WorkspacePage() -> impl IntoView {
    view! {
        <html lang="zh-CN">
            <head>
                <meta charset="utf-8"/>
                <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
                <title>"模型工作区"</title>
                <link rel="stylesheet" href="/workspace.css"/>
                <script src="/theme-loader.js"></script>
            </head>
            <body>
                <header class="topbar">
                    <div>
                        <h1>"工作区"</h1>
                        <p id="model-description">"正在载入模型入口"</p>
                    </div>
                    <div class="session">
                        <span class="agent-badge hidden" id="agent-badge" title="Agent 已接入：正在通过本页面操作 AlgorithmWeb" aria-live="polite">
                            <span class="agent-badge-dot">"A"</span>
                            <span id="agent-badge-text">"agent代理"</span>
                        </span>
                        <img id="session-user-icon" class="session-user-icon" alt="" aria-hidden="true"/>
                        <div class="job-control hidden" id="job-control">
                            <select id="running-job-select" aria-label="运行中的任务"></select>
                            <button type="button" id="stop-job-button">"终止"</button>
                        </div>
                        <button type="button" id="logout-button">"返回"</button>
                    </div>
                </header>
                <main class="shell">
                    <section class="workspace-panel" id="workspace-panel"></section>
                    <aside class="side-panel">
                        <section class="jobs-box">
                            <div class="section-head">
                                <h2>"运行日志"</h2>
                                <div class="job-head-actions">
                                    <label class="log-level-filter">
                                        "级别"
                                        <select id="log-level" aria-label="日志级别，显示该级别及以上">
                                            <option value="trace">"trace"</option>
                                            <option value="debug">"debug"</option>
                                            <option value="info">"info"</option>
                                            <option value="warn">"warn"</option>
                                            <option value="error">"error"</option>
                                            <option value="fatal">"fatal"</option>
                                        </select>
                                    </label>
                                    <div class="pager">
                                        <button type="button" id="log-prev">"上一页"</button>
                                        <span id="log-page">"0/0"</span>
                                        <button type="button" id="log-next">"下一页"</button>
                                    </div>
                                </div>
                            </div>
                            <pre id="job-log">"等待任务运行。"</pre>
                        </section>
                        <section class="config-box">
                            <div class="section-head">
                                <div class="config-title-wrap">
                                    <h2 id="config-title">"YAML 配置"</h2>
                                    <select id="config-view-select" class="config-view-select hidden" aria-label="面板视图">
                                        <option value="result">"推理结果"</option>
                                        <option value="points">"点绘制"</option>
                                    </select>
                                </div>
                                <div class="inline-actions" id="config-actions">
                                    <div class="config-picker" id="config-picker">
                                        <button type="button" id="config-menu-button" aria-haspopup="true" aria-expanded="false">"配置"</button>
                                        <div class="config-menu hidden" id="config-menu" role="menu" aria-label="配置文件"></div>
                                    </div>
                                    <div class="pager hidden" id="trueno-point-pager">
                                        <button type="button" id="trueno-point-previous">"上一页"</button>
                                        <span id="trueno-point-page">"1/1"</span>
                                        <button type="button" id="trueno-point-next">"下一页"</button>
                                    </div>
                                    <button type="button" id="config-save">"保存"</button>
                                </div>
                            </div>
                            <textarea id="config-editor" spellcheck="false"></textarea>
                            <div id="trueno-point-panel" class="hidden"></div>
                            <div id="trueno-result-panel" class="trueno-result-panel hidden"></div>
                            <p id="config-message"></p>
                        </section>
                    </aside>
                </main>
                <nav class="model-tabs" id="model-tabs" aria-label="模型标签页"></nav>
                <template id="file-row-template">
                    <div class="file-row">
                        <button type="button" class="file-name"></button>
                        <span class="file-size"></span>
                        <button type="button" class="download-button">"下载"</button>
                    </div>
                </template>
                <script src="https://unpkg.com/lucide@latest/dist/umd/lucide.js"></script>
                <script>
                    {r#"window.addEventListener('DOMContentLoaded', function () {
            if (window.lucide && typeof window.lucide.createIcons === 'function') {
                window.lucide.createIcons();
            }
        });"#}
                </script>
                <script src="/workspace.js"></script>
            </body>
        </html>
    }
}

#[component]
fn FeaturesPage() -> impl IntoView {
    view! {
        <html lang="zh-CN">
            <head>
                <meta charset="utf-8"/>
                <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
                <title>"功能选择"</title>
                <link rel="stylesheet" href="/features.css"/>
                <script src="/theme-loader.js"></script>
            </head>
            <body>
                <header class="topbar">
                    <div>
                        <h1>"功能选择"</h1>
                        <p id="session-user" aria-hidden="true"></p>
                    </div>
                    <button type="button" id="exit-button">"退出"</button>
                </header>
                <main class="feature-grid">
                    <button type="button" class="feature-card" id="dependency-button">
                        <strong>"算法依赖区"</strong>
                        <span>"查看和下载算法依赖文件"</span>
                    </button>
                    <button type="button" class="feature-card" id="workspace-button">
                        <strong>"算法工作台"</strong>
                        <span>"进入模型工作区"</span>
                    </button>
                    <button type="button" class="feature-card disabled" id="document-button">
                        <strong>"文件说明区"</strong>
                        <span>"查看文件状态并批量清理"</span>
                    </button>
                </main>
                <script src="/features.js"></script>
            </body>
        </html>
    }
}

#[component]
fn DependenciesPage() -> impl IntoView {
    view! {
        <html lang="zh-CN">
            <head>
                <meta charset="utf-8"/>
                <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
                <title>"依赖区"</title>
                <link rel="stylesheet" href="/dependencies.css"/>
                <script src="/theme-loader.js"></script>
            </head>
            <body>
                <header class="topbar">
                    <div>
                        <h1>"依赖区"</h1>
                        <p id="session-user" aria-hidden="true"></p>
                    </div>
                    <button type="button" id="back-button">"返回"</button>
                </header>
                <main class="dependency-shell">
                    <section class="category-bar" id="category-bar"></section>
                    <section class="dependency-box">
                        <div class="section-head">
                            <h2>"算法下载文件区域"</h2>
                            <span id="page-label"></span>
                        </div>
                        <div class="file-list" id="file-list"></div>
                        <div class="pager hidden" id="pager">
                            <button type="button" id="prev-button">"上一页"</button>
                            <button type="button" id="next-button">"下一页"</button>
                        </div>
                    </section>
                    <pre id="notes"></pre>
                </main>
                <script src="/dependencies.js"></script>
            </body>
        </html>
    }
}

#[component]
fn FileDescriptionPage() -> impl IntoView {
    view! {
        <html lang="zh-CN">
            <head>
                <meta charset="utf-8"/>
                <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
                <title>"文件说明区"</title>
                <link rel="stylesheet" href="/file-description.css"/>
                <script src="/theme-loader.js"></script>
            </head>
            <body>
                <header class="topbar">
                    <div>
                        <h1>"文件说明区"</h1>
                        <p id="session-user" aria-hidden="true"></p>
                    </div>
                    <div class="top-actions">
                        <button id="select-all-button">"全选"</button>
                        <button type="button" id="select-page-button" disabled>"全选"</button>
                        <button type="button" id="delete-button" class="danger" disabled>"批量删除"</button>
                        <button type="button" id="back-button">"返回"</button>
                    </div>
                </header>
                <main class="description-shell">
                    <section class="filter-bar">
                        <button type="button" class="active" data-kind="file">"文件"</button>
                        <button type="button" data-kind="directory">"文件夹"</button>
                        <span id="summary"></span>
                    </section>
                    <section class="description-box">
                        <div class="section-head">
                            <h2>"遗留文件"</h2>
                            <span id="refresh-time"></span>
                        </div>
                        <div class="entry-list" id="entry-list"></div>
                        <div class="pager hidden" id="pager">
                            <button type="button" id="previous-page">"上一页"</button>
                            <span id="page-label">"1/1"</span>
                            <button type="button" id="next-page">"下一页"</button>
                        </div>
                    </section>
                </main>
                <div class="dialog-overlay hidden" id="stale-dialog" role="dialog" aria-modal="true" aria-labelledby="stale-title">
                    <section class="stale-frame">
                        <div class="section-head">
                            <h2 id="stale-title">"超过时间的遗留内容"</h2>
                            <span id="stale-total"></span>
                        </div>
                        <div class="stale-group">
                            <h3 id="stale-folder-title">"文件夹--文件夹内总大小"</h3>
                            <ul id="stale-folders"></ul>
                        </div>
                        <div class="stale-group">
                            <h3 id="stale-file-title">"文件---文件总大小"</h3>
                            <ul id="stale-files"></ul>
                        </div>
                        <div class="stale-actions">
                            <button type="button" class="danger" id="stale-delete">"删除"</button>
                            <button type="button" class="primary" id="stale-move">"移动"</button>
                            <button type="button" id="stale-cancel">"取消"</button>
                        </div>
                    </section>
                </div>
                <script src="/file-description.js"></script>
            </body>
        </html>
    }
}
