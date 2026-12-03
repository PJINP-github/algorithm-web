const state = {
    token: localStorage.getItem("portal_token") || "",
    user: localStorage.getItem("portal_user") || "",
    role: localStorage.getItem("portal_role") || "",
    models: [],
    activeModel: "log",
    files: [],
    filePage: 0,
    fileSearchQuery: "",
    logRecords: [],
    logSeq: 0,
    logLevel: "trace",
    portalLogTimer: null,
    logPage: 0,
    currentJob: null,
    runningJobs: [],
    runningRefreshTimer: null,
    modelRequestId: 0,
    modelLoading: false,
    stopHoldTimer: null,
    stopArmTimer: null,
    stopAllArmed: false,
    stopHoldFired: false,
    suppressStopClick: false,
    currentConfigPath: "",
    selectedUploads: {},
    genericUploads: {},
    genericParameterCombination: {},
    latestReportPath: "",
    latestWeeklyFiles: {},
    truenoCatalog: null,
    truenoCatalogLoading: false,
    truenoCatalogPromise: null,
    truenoImageDataUrl: "",
    truenoCalibrationPoints: [],
    truenoCalibrationPolygon: null,       // 已完成的标定框（最多一个）
    truenoCalibrationDrawing: false,
    truenoCalibrationCursor: null,        // 绘制中：鼠标实时位置
    truenoCalibrationHoverClose: false,   // 绘制中：是否悬停在首点附近
    /* patch-trueno-hide-calibration-v3:
       控制推理结果图上是否绘制标定框。
         true  => 显示标定框（原图编辑视图）
         false => 不显示标定框（推理结果图）
       推理完成时置为 false；提交推理 / 开始绘制时置回 true。 */
    truenoCalibrationVisible: true,
    truenoPointHelpers: [],
    truenoSavedPointHelpers: [],
    truenoPointSelectionKey: "",
    truenoPointPage: 0,
    truenoPointAutosaveTimer: null,
    truenoPointLastSaved: "",
    truenoPointDrawing: false,
    truenoNeedsPointHelpers: false,
    truenoPanelView: "auto",
    truenoResult: null,
    truenoZoom: 1,
    truenoZoomOrigin: { x: 50, y: 50 },
    truenoMode: localStorage.getItem("portal_trueno_mode") || "auto",
    truenoInferenceMode: "local",
    truenoSelection: null,
    /* 导入目录（批量推理）：{batch, root, folders:[{folder, ability, saved}], skipped, images, rootPath} */
    truenoBatch: null,
    jobProgress: null,
    startingAction: false,
    codes: [],
    adminJobs: [],
    adminJobsTimer: null,
    adminJobsRefreshSeconds: 0,
    adminPendingCancel: { jobId: "", deadline: 0 },
    logVisualLines: 19,
    isLocalAccess: true,
};

const FILE_LIST_LIMIT = 5;
const TRUENO_IMAGE_CACHE = { src: "", image: null };
const LOCAL_HOSTNAMES = new Set(["127.0.0.1", "localhost", "::1", "[::1]", ""]);

function windowsClient() {
    const ua = navigator.userAgent || "";
    const platform = navigator.platform || "";
    return /Windows/i.test(ua) || /^Win/i.test(platform);
}
const LOG_LEVELS = ["trace", "debug", "info", "warn", "error", "fatal"];

const $ = selector => document.querySelector(selector);

document.addEventListener("DOMContentLoaded", async () => {
    if (!state.token) {
        window.location.assign("/");
        return;
    }
    state.isLocalAccess = LOCAL_HOSTNAMES.has(window.location.hostname);
    const roleIcon = {
        "管理员": "管理员",
        "普通一级": "普通一级",
        "普通二级": "普通二级",
    }[state.role] || "普通二级";
    $("#session-user-icon").src = `/user-icon.svg?role=${encodeURIComponent(roleIcon)}`;
    $("#logout-button").addEventListener("click", logout);
    $("#log-prev").addEventListener("click", () => turnLog(-1));
    $("#log-next").addEventListener("click", () => turnLog(1));
    const logLevel = $("#log-level");
    if (logLevel) {
        const saved = localStorage.getItem("portal_log_level") || "trace";
        state.logLevel = LOG_LEVELS.includes(saved) ? saved : "trace";
        logLevel.value = state.logLevel;
        logLevel.addEventListener("change", () => {
            const value = String(logLevel.value || "trace");
            state.logLevel = LOG_LEVELS.includes(value) ? value : "trace";
            localStorage.setItem("portal_log_level", state.logLevel);
            state.logPage = Number.MAX_SAFE_INTEGER;
            renderLog();
        });
    }
    $("#config-menu-button").addEventListener("click", toggleConfigMenu);
    const viewSelectEl = $("#config-view-select");
    if (viewSelectEl) {
        viewSelectEl.addEventListener("change", event => {
            const value = String(event.target.value || "");
            if (value === "points" || value === "result") {
                state.truenoPanelView = value;
                configureConfigBox();
            }
        });
    }
    $("#config-save").addEventListener("click", saveActiveSidePanel);
    $("#trueno-point-previous").addEventListener("click", () => {
        state.truenoPointPage = Math.max(0, state.truenoPointPage - 1);
        renderTruenoPointPanel();
    });
    $("#trueno-point-next").addEventListener("click", () => {
        const pageCount = Math.max(1, Math.ceil(state.truenoPointHelpers.length / 4));
        state.truenoPointPage = Math.min(pageCount - 1, state.truenoPointPage + 1);
        renderTruenoPointPanel();
    });
    setupStopControls();
    document.addEventListener("click", event => {
        if (!event.target.closest("#config-picker")) closeConfigMenu();
        if (!event.target.closest(".trueno-model-picker")) closeTruenoModelMenu();
    });
    document.addEventListener("keydown", event => {
        if (event.key === "Escape") {
            if (state.truenoCalibrationDrawing) {
                event.preventDefault();
                cancelTruenoCalibration();
                return;
            }
            closeConfigMenu();
            closeTruenoModelMenu();
        }
    });
    window.addEventListener("resize", () => {
        renderLog();
        fitGenericRows();
    });
    await loadCatalog();
    startPortalLog();
    await refreshRunningJobs();
    state.runningRefreshTimer = window.setInterval(refreshRunningJobs, 4000);
    startAiUiBridge();
});

async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    headers.set("Authorization", `Bearer ${state.token}`);
    if (options.body && !(options.body instanceof FormData)) {
        headers.set("Content-Type", "application/json");
    }
    const response = await fetch(path, { ...options, headers });
    if (response.status === 401) {
        localStorage.removeItem("portal_token");
        window.location.assign("/");
        throw new Error("未登录");
    }
    return response;
}

async function loadCatalog() {
    const response = await api("/api/workspace");
    if (!response.ok) {
        $("#workspace-panel").textContent = "载入模型入口失败。";
        return;
    }
    state.models = await response.json();
    state.logVisualLines = configuredLogVisualLines();
    applyLogDisplaySettings();
    if (!activeModel()) {
        state.activeModel = state.models[0] ? state.models[0].id : "";
    }
    renderTabs();
    await selectModel(state.activeModel);
}

function renderTabs() {
    const tabs = $("#model-tabs");
    tabs.innerHTML = "";
    for (const model of state.models) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = model.name;
        button.className = model.id === state.activeModel ? "active" : "";
        button.disabled = state.modelLoading && model.id === state.activeModel;
        button.addEventListener("click", () => selectModel(model.id));
        tabs.appendChild(button);
    }
}

async function selectModel(modelId) {
    const requestId = ++state.modelRequestId;
    const previousModelId = state.activeModel;
    state.modelLoading = true;
    state.activeModel = modelId;
    if (modelId !== "trueno" || previousModelId !== "trueno") {
        state.truenoInferenceMode = "local";
    }
    state.filePage = 0;
    state.currentConfigPath = "";
    resetSidePanelForModel(modelId);
    renderTabs();
    const model = activeModel();
    $("#model-description").textContent = model ? model.description : "";
    renderPanel();
    configureConfigBox();
    try {
        if (modelId === "auth") {
            stopAdminJobsPolling();
            await loadAuthCurrentView();
            return;
        }
        stopAdminJobsPolling();
        if (modelId === "trueno") {
            await loadTruenoCatalog();
            return;
        }
        await refreshFiles();
        if (requestId !== state.modelRequestId || state.activeModel !== modelId) return;
        if (shouldShowConfigBox()) {
            await loadConfig();
        }
    } finally {
        if (requestId === state.modelRequestId) {
            state.modelLoading = false;
            renderTabs();
        }
    }
}

function resetSidePanelForModel(modelId) {
    closeConfigMenu();
    saveTruenoPoints(true);
    cancelTruenoPointsAutosave();
    state.truenoPointDrawing = false;
    state.truenoCalibrationDrawing = false;
    state.truenoCalibrationPoints = [];
    state.truenoCalibrationPolygon = null;
    state.truenoCalibrationCursor = null;
    state.truenoCalibrationHoverClose = false;
    updateTruenoCalibrationButton();
    if (modelId !== "trueno") {
        state.truenoNeedsPointHelpers = false;
        state.truenoPointPage = 0;
        if (state.truenoPointAutosaveTimer) {
            window.clearTimeout(state.truenoPointAutosaveTimer);
            state.truenoPointAutosaveTimer = null;
        }
    }
    const editor = $("#config-editor");
    const pointPanel = $("#trueno-point-panel");
    const pointPager = $("#trueno-point-pager");
    const message = $("#config-message");
    if (editor) {
        editor.value = "";
        editor.classList.add("hidden");
    }
    if (pointPanel) {
        pointPanel.innerHTML = "";
        pointPanel.classList.add("hidden");
    }
    if (pointPager) {
        pointPager.classList.add("hidden");
    }
    if (message) {
        message.textContent = "";
    }
}

function activeModel() {
    return state.models.find(model => model.id === state.activeModel);
}

function configuredLogVisualLines() {
    const lines = state.models
        .map(model => Number(model.log_visual_lines))
        .find(value => Number.isFinite(value) && value > 0);
    return Math.min(200, Math.max(1, Math.round(lines || 19)));
}

/* 有进度条时把日志区行数缩到 2/3（少 1/3），把纵向空间让给推理结果。 */
function compactLogVisualLines() {
    return Math.max(3, Math.round(state.logVisualLines * 2 / 3));
}

function effectiveLogVisualLines() {
    return state.jobProgress ? compactLogVisualLines() : state.logVisualLines;
}

function applyLogDisplaySettings() {
    const lines = effectiveLogVisualLines();
    document.documentElement.style.setProperty("--job-log-lines", String(lines));
    document.documentElement.style.setProperty("--job-log-height", `calc(${(lines * 1.55).toFixed(2)}em + 26px)`);
}

function renderPanel() {
    const model = activeModel();
    const panel = $("#workspace-panel");
    if (!model) {
        panel.classList.remove("generic-panel");
        panel.textContent = "模型不存在。";
        return;
    }
    panel.classList.toggle("generic-panel", Boolean(model.generic));
    if (model.id === "auth") {
        renderAuthPanel(model);
        return;
    }
    if (model.id === "trueno") {
        renderTruenoPanel();
        return;
    }
    if (model.generic) {
        renderGenericPanel(model);
        return;
    }
    panel.innerHTML = `
        <div class="section-head">
            <h2>${model.name}</h2>
            <p class="status-line" id="status-line">请选择文件或运行模式。</p>
        </div>
        <div class="tool-row" id="tool-row"></div>
        <div class="action-grid" id="action-grid"></div>
        <div class="file-box">
            <div class="section-head">
                <h3>处理文件</h3>
                <div class="file-pagination-controls" id="file-pagination-controls" style="display:none; align-items:center; gap:8px; margin-left:auto;">
                    <input type="text" id="file-search-input" placeholder="搜索" style="width: 4.5em; padding: 4px 6px; font-size: 12px; border: 1px solid var(--line); border-radius: 4px; background: var(--panel); color: var(--text); outline: none;">
                    <button type="button" id="file-prev-btn" class="download-button">上一页</button>
                    <button type="button" id="file-next-btn" class="download-button">下一页</button>
                </div>
            </div>
            <div class="file-list" id="file-list"></div>
            <a class="review-link primary" id="review-link" target="_blank" rel="noreferrer">打开标注界面</a>
        </div>
    `;
    renderTools();
    renderActions();
    bindFileControls();
}

function renderAuthPanel(model) {
    $("#workspace-panel").innerHTML = `
        <div class="section-head">
            <h2>${escapeHtml(model.name)}</h2>
            <p class="status-line" id="auth-hint"></p>
        </div>
        <div class="tool-row auth-tools">
            <select id="code-role">
                <option value="普通一级">普通一级授权码</option>
                <option value="普通二级">普通二级授权码</option>
                <option value="管理员">管理员授权码</option>
            </select>
            <button type="button" id="create-code-button" class="primary">创建授权码</button>
            <button type="button" id="auth-view-switch-button">切换视图</button>
            <button type="button" id="auth-view-refresh-button">刷新</button>
        </div>
        <div class="file-box auth-box" id="auth-codes-box">
            <div class="section-head">
                <h3>授权码</h3>
            </div>
            <div class="code-list" id="code-list"></div>
        </div>
        <div class="file-box auth-box" id="auth-jobs-box">
            <div class="section-head">
                <h3>后台任务</h3>
            </div>
            <div class="admin-job-list" id="admin-job-list"></div>
        </div>
    `;
    $("#create-code-button").addEventListener("click", createCode);
    $("#auth-view-switch-button").addEventListener("click", switchAuthView);
    $("#auth-view-refresh-button").addEventListener("click", () => {
        loadAuthCurrentView().catch(() => {});
    });
    renderAuthView();
    loadAuthCurrentView().catch(() => {});
}

function switchAuthView() {
    const order = ["codes", "jobs"];
    const idx = order.indexOf(state.authPanelView);
    state.authPanelView = order[(idx + 1) % order.length];
    localStorage.setItem("portal_auth_view", state.authPanelView);
    renderAuthView();
    // 切换后立刻拉一次当前视图数据
    loadAuthCurrentView().catch(() => {});
}

function renderAuthView() {
    const view = state.authPanelView === "jobs" ? "jobs" : "codes";
    const codesBox = document.getElementById("auth-codes-box");
    const jobsBox = document.getElementById("auth-jobs-box");
    // 用 style.display 而非 hidden 属性：CSS 里 .file-box { display:grid }
    // 优先级高于 UA 的 [hidden]{display:none}，会覆盖。
    if (codesBox) codesBox.style.display = view === "codes" ? "" : "none";
    if (jobsBox) jobsBox.style.display = view === "jobs" ? "" : "none";
    if (view === "codes") {
        renderCodes();
    } else {
        renderAdminJobs();
    }
}

async function loadAuthCurrentView() {
    if (state.activeModel !== "auth") return;
    if (state.authPanelView === "jobs") {
        await loadAdminJobs();
    } else {
        await loadCodes();
    }
}

function renderGenericPanel(model) {
    $("#workspace-panel").innerHTML = `
        <div class="section-head">
            <h2>${escapeHtml(model.name)}</h2>
            <p class="status-line" id="status-line">选择输入、处理模式和参数后运行。</p>
        </div>
        <div class="generic-control-row" id="generic-control-row">
            <div class="generic-imports" id="generic-imports"></div>
            <div class="generic-parameter-bar" id="generic-parameter-bar"></div>
            <div class="generic-parameters" id="generic-parameters"></div>
        </div>
        <div class="action-grid generic-action-grid" id="action-grid"></div>
        <div class="file-box">
            <div class="section-head">
                <h3>处理文件</h3>
                <div class="file-pagination-controls" id="file-pagination-controls" style="display:none; align-items:center; gap:8px; margin-left:auto;">
                    <input type="text" id="file-search-input" placeholder="搜索" style="width: 4.5em; padding: 4px 6px; font-size: 12px; border: 1px solid var(--line); border-radius: 4px; background: var(--panel); color: var(--text); outline: none;">
                    <button type="button" id="file-prev-btn" class="download-button">上一页</button>
                    <button type="button" id="file-next-btn" class="download-button">下一页</button>
                </div>
            </div>
            <div class="file-list" id="file-list"></div>
            <a class="review-link primary" id="review-link" target="_blank" rel="noreferrer">打开输出目录</a>
        </div>
    `;
    renderGenericImports(model);
    renderGenericParameters(model);
    renderActions();
    fitGenericRows();
    bindFileControls();
}

function renderGenericImports(model) {
    const container = $("#generic-imports");
    if (!container) return;
    const imports = Array.isArray(model.imports) ? model.imports : [];
    const uploads = state.genericUploads[state.activeModel] || {};
    container.innerHTML = imports.map(item => {
        const isFolder = String(item.kind || "file").toLowerCase() === "folder";
        const selected = uploads[item.id];
        return `
            <label class="upload-label-button generic-import-control">
                ${escapeHtml(item.name)}
                <input type="file"
                    data-generic-import="${escapeHtml(item.id)}"
                    accept="${escapeHtml(item.accept || "")}"
                    ${isFolder ? "webkitdirectory directory multiple" : ""}
                    ${item.required ? "required" : ""}>
            </label>
            <span class="selected-file generic-import-name" data-generic-import-name="${escapeHtml(item.id)}">
                ${escapeHtml(selected?.name || (isFolder ? "未选择文件夹" : "未选择文件"))}
            </span>
        `;
    }).join("");
    for (const input of container.querySelectorAll("[data-generic-import]")) {
        const item = imports.find(candidate => candidate.id === input.dataset.genericImport);
        input.addEventListener("change", () => uploadGenericImport(item, input));
    }
}

async function uploadGenericImport(item, input) {
    if (!item || !input?.files?.length) {
        setStatus("请选择要导入的文件或文件夹。");
        return;
    }
    const files = [...input.files];
    const isFolder = String(item.kind || "file").toLowerCase() === "folder";

    // === patch-model-descriptor-updater-v2 ===
    // model_descriptor_updater 的文件夹导入：只上传 yaml/yml；
    // .pt/.om 只记文件名到 _portal_file_manifest.json，不上传内容。
    if (state.activeModel === "model_descriptor_updater" && isFolder) {
        return uploadModelDescriptorFolder(item, input, files);
    }

    const data = new FormData();
    data.set("slot", item.id);
    for (const file of files) {
        data.append("file", file, file.webkitRelativePath || file.name);
    }
    setStatus(`正在导入${item.name}... 0%`);
    const result = await uploadWithProgress(
        `/api/files/upload?model=${encodeURIComponent(state.activeModel)}&slot=${encodeURIComponent(item.id)}`,
        data,
        percent => setStatus(`正在导入${item.name}... ${percent}%`),
    ).catch(error => ({ ok: false, result: { message: error.message || "导入失败" } }));
    if (!result.ok) {
        setStatus(result.result.message || "导入失败。");
        return;
    }
    if (!state.genericUploads[state.activeModel]) {
        state.genericUploads[state.activeModel] = {};
    }
    state.genericUploads[state.activeModel][item.id] = {
        path: result.result.path,
        name: result.result.display_name || result.result.name || item.name,
        kind: result.result.kind || item.kind || "file",
    };
    const label = document.querySelector(
        `[data-generic-import-name="${cssEscape(item.id)}"]`,
    );
    if (label) {
        label.textContent = state.genericUploads[state.activeModel][item.id].name;
    }
    input.value = "";
    setStatus(`已导入：${state.genericUploads[state.activeModel][item.id].name}`);
    fitGenericRows();
}

// === patch-model-descriptor-updater-v2 ===
// 模型配置的文件夹导入：
//   - .yaml / .yml           → 真实上传内容
//   - .pt / .om              → 只记 name/size/mtime_ms 到清单
//   - 其它后缀               → 忽略
// 生成 _portal_file_manifest.json 与 yaml 一起上传；Rust 端无感。
async function uploadModelDescriptorFolder(item, input, files) {
    const MODEL_SUFFIXES = [".pt", ".om"];
    const manifestFiles = [];
    const uploadFiles = [];
    for (const file of files) {
        const rel = String(file.webkitRelativePath || file.name).replace(/\\/g, "/");
        const name = rel.split("/").pop() || rel;
        const lower = name.toLowerCase();
        if (MODEL_SUFFIXES.some(suffix => lower.endsWith(suffix))) {
            manifestFiles.push({
                name,
                size: Number(file.size) || 0,
                mtime_ms: Number(file.lastModified) || 0,
            });
        } else if (lower.endsWith(".yaml") || lower.endsWith(".yml")) {
            uploadFiles.push({ file, rel });
        }
        // 其他后缀忽略
    }
    if (!uploadFiles.length) {
        setStatus("导入文件夹中没有 yaml/yml 文件。");
        return;
    }
    const data = new FormData();
    data.set("slot", item.id);
    for (const entry of uploadFiles) {
        data.append("file", entry.file, entry.rel);
    }
    if (manifestFiles.length) {
        const manifest = { version: 1, files: manifestFiles };
        const blob = new Blob([JSON.stringify(manifest, null, 2)], {
            type: "application/json",
        });
        // 落在与 yaml 同层的文件夹根目录
        data.append("file", blob, "_portal_file_manifest.json");
    }
    setStatus(`正在导入${item.name}... 0%`);
    const result = await uploadWithProgress(
        `/api/files/upload?model=${encodeURIComponent(state.activeModel)}&slot=${encodeURIComponent(item.id)}`,
        data,
        percent => setStatus(`正在导入${item.name}... ${percent}%`),
    ).catch(error => ({ ok: false, result: { message: error.message || "导入失败" } }));
    if (!result.ok) {
        setStatus(result.result.message || "导入失败。");
        return;
    }
    if (!state.genericUploads[state.activeModel]) {
        state.genericUploads[state.activeModel] = {};
    }
    state.genericUploads[state.activeModel][item.id] = {
        path: result.result.path,
        name: result.result.display_name || result.result.name || item.name,
        kind: result.result.kind || item.kind || "file",
    };
    const label = document.querySelector(
        `[data-generic-import-name="${cssEscape(item.id)}"]`,
    );
    if (label) {
        label.textContent = state.genericUploads[state.activeModel][item.id].name;
    }
    input.value = "";
    const extra = manifestFiles.length ? `（已登记 ${manifestFiles.length} 个模型文件）` : "";
    setStatus(`已导入：${state.genericUploads[state.activeModel][item.id].name}${extra}`);
    fitGenericRows();
}

function cssEscape(value) {
    if (window.CSS?.escape) return window.CSS.escape(String(value));
    return String(value).replace(/[^a-zA-Z0-9_-]/g, "\\$&");
}

function renderGenericParameters(model) {
    const bar = $("#generic-parameter-bar");
    const panel = $("#generic-parameters");
    if (!bar || !panel) return;
    const combinations = Array.isArray(model.parameter_combinations)
        ? model.parameter_combinations
        : [];
    if (combinations.length > 1) {
        const selected = Number.isInteger(state.genericParameterCombination[state.activeModel])
            ? state.genericParameterCombination[state.activeModel]
            : 0;
        state.genericParameterCombination[state.activeModel] =
            Math.min(Math.max(selected, 0), combinations.length - 1);
        bar.innerHTML = `
            <label>参数组合
                <select id="generic-parameter-combination">
                    ${combinations.map((_, index) =>
                        `<option value="${index}" ${index === state.genericParameterCombination[state.activeModel] ? "selected" : ""}>组合 ${index + 1}</option>`
                    ).join("")}
                </select>
            </label>
        `;
        $("#generic-parameter-combination").addEventListener("change", event => {
            state.genericParameterCombination[state.activeModel] = Number(event.target.value) || 0;
            renderGenericParameters(model);
            fitGenericRows();
        });
    } else {
        bar.innerHTML = "";
    }
    const visibleIds = genericVisibleParameterIds(model);
    const parameters = (model.parameters || []).filter(parameter =>
        visibleIds.includes(parameter.id),
    );
    panel.innerHTML = parameters.map(parameterControlHtml).join("");
    fitGenericRows();
}

function fitGenericRows() {
    const panel = $("#workspace-panel");
    if (!panel?.classList.contains("generic-panel")) return;
    const rows = document.querySelectorAll(".generic-control-row, .generic-action-grid");
    for (const row of rows) {
        row.classList.remove("is-compact", "is-ultra-compact");
        if (row.scrollWidth > row.clientWidth + 1) {
            row.classList.add("is-compact");
        }
        if (row.scrollWidth > row.clientWidth + 1) {
            row.classList.add("is-ultra-compact");
        }
    }
}

function genericVisibleParameterIds(model) {
    const combinations = Array.isArray(model.parameter_combinations)
        ? model.parameter_combinations
        : [];
    if (!combinations.length) return (model.parameters || []).map(parameter => parameter.id);
    const index = Math.min(
        Math.max(Number(state.genericParameterCombination[state.activeModel]) || 0, 0),
        combinations.length - 1,
    );
    return combinations[index]
        .map(value => {
            const raw = String(value);
            if ((model.parameters || []).some(parameter => parameter.id === raw)) return raw;
            const numeric = Number(raw);
            return Number.isInteger(numeric) ? model.parameters?.[numeric - 1]?.id : null;
        })
        .filter(Boolean);
}

function parameterControlHtml(parameter) {
    // serde 用 rename = "type" 序列化，JSON 字段名是 "type"；
    // 同时兼容 parameter_type，便于后续若调整 serde 属性也不用改前端。
    const type = String(parameter.type || parameter.parameter_type || "text").toLowerCase();
    const value = parameter.default ?? "";
    const options = Array.isArray(parameter.options) ? parameter.options : [];
    if (type === "checkbox") {
        return `
            <label class="generic-parameter generic-checkbox">
                <input type="checkbox" data-generic-parameter="${escapeHtml(parameter.id)}" ${value === true ? "checked" : ""}>
                <span>${escapeHtml(parameter.name)}</span>
            </label>
        `;
    }
    if (type === "select" || type === "multi_select") {
        return `
            <label class="generic-parameter">
                <span>${escapeHtml(parameter.name)}</span>
                <select data-generic-parameter="${escapeHtml(parameter.id)}" ${type === "multi_select" ? "multiple" : ""}>
                    ${options.map(option => {
                        const optionValue = option.value ?? "";
                        const selected = Array.isArray(value)
                            ? value.map(String).includes(String(optionValue))
                            : String(value) === String(optionValue);
                        return `<option value="${escapeHtml(optionValue)}" ${selected ? "selected" : ""}>${escapeHtml(option.label || optionValue)}</option>`;
                    }).join("")}
                </select>
            </label>
        `;
    }
    return `
        <label class="generic-parameter">
            <span>${escapeHtml(parameter.name)}</span>
            <input type="${type === "number" ? "number" : "text"}"
                data-generic-parameter="${escapeHtml(parameter.id)}"
                value="${escapeHtml(value)}">
        </label>
    `;
}

function renderTruenoPanel() {
    normalizeTruenoMode();
    $("#workspace-panel").innerHTML = `
        <div class="section-head">
            <h2>模型推理</h2>
            <p class="status-line" id="status-line">选择图片后开始模型推理。</p>
        </div>
        <div class="tool-row trueno-toolbar">
            ${uploadControl(".jpg,.jpeg,.png,.webp,.bmp", "导入图片")}
            ${truenoDirectoryControl()}
            <button type="button" id="trueno-mode-button" class="trueno-mode-button"></button>
            ${truenoModelControl()}
            <button type="button" class="primary" id="trueno-infer-button">模型推理</button>
            <button type="button" id="trueno-inference-mode-button">推理链路</button>
            <button type="button" id="trueno-calibration-button">标定框</button>
            <button type="button" id="trueno-points-button" class="hidden">点绘制</button>
            <span class="selected-file" id="selected-file-name">${selectedUploadLabel()}</span>
        </div>
        <div class="trueno-image-area">
            <div class="trueno-image-viewport" id="trueno-image-viewport">
                <canvas id="trueno-image-canvas"></canvas>
            </div>
        </div>
    `;
    $("#upload-file").addEventListener("change", uploadFile);
    const directoryButton = $("#trueno-directory-button");
    if (directoryButton) {
        directoryButton.addEventListener("click", pickTruenoDirectory);
    }
    const directoryInput = $("#trueno-directory-input");
    if (directoryInput) {
        directoryInput.addEventListener("change", importTruenoDirectory);
    }
    updateTruenoModeButton();
    $("#trueno-mode-button").addEventListener("click", cycleTruenoMode);
    updateTruenoInferenceButton();
    $("#trueno-inference-mode-button").addEventListener("click", toggleTruenoInferenceMode);
    const modelUpload = $("#trueno-model-upload");
    if (modelUpload) {
        modelUpload.addEventListener("change", uploadTruenoModels);
    } else {
        $("#trueno-model-button").addEventListener("click", toggleTruenoModelMenu);
    }
    $("#trueno-infer-button").addEventListener("click", () => startAction("infer"));
    $("#trueno-calibration-button").addEventListener("click", toggleTruenoCalibration);
    $("#trueno-points-button").addEventListener("click", toggleTruenoPoints);
    $("#trueno-image-canvas").addEventListener("click", handleTruenoCanvasClick);
    $("#trueno-image-canvas").addEventListener("mousemove", handleTruenoCanvasMouseMove);
    $("#trueno-image-canvas").addEventListener("mouseleave", handleTruenoCanvasMouseLeave);
    $("#trueno-image-canvas").addEventListener("contextmenu", finishTruenoCalibration);
    $("#trueno-image-viewport").addEventListener("wheel", zoomTruenoImage, { passive: false });
    renderTruenoModelOptions();
    renderTruenoImage();
    renderTruenoResult();
}

function normalizeTruenoMode() {
    if (!["auto", "local", "import"].includes(state.truenoMode)) {
        state.truenoMode = "auto";
    }
}

function normalizeTruenoInferenceMode() {
    if (!["local", "src"].includes(state.truenoInferenceMode)) {
        state.truenoInferenceMode = "local";
    }
}

function updateTruenoInferenceButton() {
    const button = $("#trueno-inference-mode-button");
    if (!button) return;
    normalizeTruenoInferenceMode();
    button.textContent = "推理链路";
    button.classList.toggle("mode-src", state.truenoInferenceMode === "src");
    button.classList.toggle("mode-local", state.truenoInferenceMode === "local");
    button.title = state.truenoInferenceMode === "src"
        ? "当前使用 algorithm/src 推理，点击切换为本地自推理"
        : "当前使用本地自推理，点击切换为 algorithm/src 推理";
}

function toggleTruenoInferenceMode() {
    normalizeTruenoInferenceMode();
    state.truenoInferenceMode = state.truenoInferenceMode === "local" ? "src" : "local";
    updateTruenoInferenceButton();
    state.truenoResult = null;
    renderTruenoImage();
    renderTruenoResult();
    setStatus(state.truenoInferenceMode === "src"
        ? "已切换为 algorithm/src 推理。"
        : "已切换为本地自推理。");
}

function truenoModeLabel(mode = state.truenoMode) {
    return {
        auto: "自动",
        local: "本地",
        import: "导入",
    }[mode] || "自动";
}

function updateTruenoModeButton() {
    const button = $("#trueno-mode-button");
    if (!button) return;
    normalizeTruenoMode();
    button.textContent = "模型调用";
    button.classList.remove("mode-auto", "mode-local", "mode-import");
    button.classList.add(`mode-${state.truenoMode}`);
    button.title = `单击切换模型调用模式（${truenoModeLabel()}）`;
}

function truenoModelControl() {
    if (state.truenoMode === "import") {
        return `
            <label class="upload-label-button trueno-model-upload">
                上传模型
                <input type="file" id="trueno-model-upload"
                    accept=".pt,.onnx,.torchscript,.engine" multiple>
            </label>
        `;
    }
    return `
        <div class="trueno-model-picker">
            <button type="button" id="trueno-model-button">选择模型</button>
            <div class="trueno-model-menu hidden" id="trueno-model-menu">
                <label>类别<select id="trueno-ability-select"></select></label>
                <label>模型<select id="trueno-model-select"></select></label>
            </div>
        </div>
    `;
}

function cycleTruenoMode() {
    const modes = ["auto", "local", "import"];
    const current = modes.indexOf(state.truenoMode);
    state.truenoMode = modes[(current + 1) % modes.length];
    localStorage.setItem("portal_trueno_mode", state.truenoMode);
    if (state.truenoMode !== "import") {
        state.truenoCatalog = null;
    }
    closeTruenoModelMenu();
    renderTruenoPanel();
    if (state.truenoMode !== "import") {
        loadTruenoCatalog();
    }
    setStatus("模型调用模式已切换。");
}

async function toggleTruenoModelMenu(event) {
    event.stopPropagation();
    const menu = $("#trueno-model-menu");
    if (!menu) return;
    if (!menu.classList.contains("hidden")) {
        const ability = $("#trueno-ability-select")?.value || "";
        const model = $("#trueno-model-select")?.value || "";
        if (!ability || !model) {
            setStatus("请选择类别和模型后再登记。");
            return;
        }
        const previousSelection = state.truenoSelection;
        saveTruenoPoints(true);
        cancelTruenoPointsAutosave();
        state.truenoSelection = { ability, model };
        if (!previousSelection ||
            previousSelection.ability !== ability ||
            previousSelection.model !== model) {
            state.truenoPointHelpers = [];
            state.truenoSavedPointHelpers = [];
            state.truenoPointSelectionKey = "";
        }
        localStorage.setItem("portal_trueno_selection", JSON.stringify(state.truenoSelection));
        menu.classList.add("hidden");
        renderTruenoModelOptions();
        const registeredEntry = (state.truenoCatalog?.entries || []).find(
            item => item.id === ability,
        );
        const registeredDesc = registeredEntry?.description || ability;
        setStatus(`${registeredDesc} 已登记，后续推理固定使用该模型。`);
        return;
    }
    const button = event.currentTarget;
    button.disabled = true;
    const refreshed = await loadTruenoCatalog();
    button.disabled = false;
    if (!refreshed || state.activeModel !== "trueno") {
        menu.classList.add("hidden");
        return;
    }
    menu.classList.remove("hidden");
    setStatus(state.truenoSelection
        ? "可更换类别或模型，再次点击按钮登记。"
        : "请选择类别和模型，再次点击按钮登记。");
}

async function loadTruenoCatalog() {
    const modelId = state.activeModel;
    if (state.truenoCatalog) {
        renderTruenoModelOptions();
        return true;
    }
    if (state.truenoCatalogPromise) return state.truenoCatalogPromise;
    state.truenoCatalogLoading = true;
    const request = (async () => {
        try {
            const response = await api(`/api/trueno/catalog?refresh=${Date.now()}`, {
                cache: "no-store",
            });
            if (state.activeModel !== modelId) {
                return false;
            }
            if (!response.ok) {
                setStatus((await response.json().catch(() => ({}))).message || "读取 Trueno 模型目录失败。");
                return false;
            }
            state.truenoCatalog = await response.json();
            renderTruenoModelOptions();
            return true;
        } catch (_error) {
            if (state.activeModel === modelId) {
                setStatus("读取 Trueno 模型目录失败。");
            }
            return false;
        } finally {
            state.truenoCatalogLoading = false;
            state.truenoCatalogPromise = null;
        }
    })();
    state.truenoCatalogPromise = request;
    return request;
}

function renderTruenoModelOptions() {
    const abilities = $("#trueno-ability-select");
    const models = $("#trueno-model-select");
    if (!abilities || !models) return;
    normalizeTruenoMode();
    const entries = (state.truenoCatalog?.entries || []).filter(entry =>
        entry.supported !== false &&
        (entry.stages || []).some(stage =>
            stage.executable ||
            stage.source_chain ||
            stage.executor === "src"
        )
    );
    abilities.innerHTML = entries.map(entry =>
        `<option value="${escapeHtml(entry.id)}">${escapeHtml(entry.description || "")}</option>`
    ).join("");
    const candidates = state.truenoCatalog?.models || [];
    models.innerHTML = `<option value="">按能力默认模型</option>` + candidates.map(model =>
        `<option value="${escapeHtml(model.relative_path)}" title="${escapeHtml(model.name)}">${escapeHtml(truenoModelOptionLabel(model))}</option>`
    ).join("");
    models.disabled = state.truenoMode === "auto";
    const abilityById = new Map(entries.map(entry => [entry.id, entry]));
    const applyMappedModel = () => {
        const mapped = abilityById.get(abilities.value)?.mapped_model?.relative_path;
        if (mapped && [...models.options].some(option => option.value === mapped)) {
            models.value = mapped;
        } else {
            models.value = candidates[0]?.relative_path || "";
        }
    };
    const resetPointState = () => {
        saveTruenoPoints(true);
        cancelTruenoPointsAutosave();
        state.truenoPointHelpers = [];
        state.truenoSavedPointHelpers = [];
        state.truenoPointSelectionKey = "";
        state.truenoPointPage = 0;
        state.truenoPointLastSaved = "";
    };
    abilities.onchange = () => {
        resetPointState();
        applyMappedModel();
        if (state.truenoMode === "auto" && abilities.value && models.value) {
            state.truenoSelection = {
                ability: abilities.value,
                model: models.value,
            };
            localStorage.setItem("portal_trueno_selection", JSON.stringify(state.truenoSelection));
        }
        updateTruenoPointPanel();
    };
    models.onchange = () => {
        resetPointState();
        updateTruenoPointPanel();
    };
    let saved = null;
    try {
        saved = JSON.parse(localStorage.getItem("portal_trueno_selection") || "null");
    } catch (_error) {
        localStorage.removeItem("portal_trueno_selection");
    }
    const savedIsValid = saved?.ability &&
        saved?.model &&
        entries.some(entry => entry.id === saved.ability) &&
        [...models.options].some(option => option.value === saved.model);
    if (!state.truenoSelection && savedIsValid) state.truenoSelection = saved;
    if (state.truenoSelection && (
        !entries.some(entry => entry.id === state.truenoSelection.ability) ||
        ![...models.options].some(option => option.value === state.truenoSelection.model)
    )) {
        state.truenoSelection = null;
    }
    const recommended = entries.some(entry => entry.id === state.truenoCatalog?.recommended_ability)
        ? state.truenoCatalog.recommended_ability
        : entries[0]?.id || "";
    abilities.value = state.truenoSelection?.ability ||
        (savedIsValid ? saved.ability : recommended);
    applyMappedModel();
    if (state.truenoMode === "auto" && abilities.value && models.value) {
        state.truenoSelection = {
            ability: abilities.value,
            model: models.value,
        };
        localStorage.setItem("portal_trueno_selection", JSON.stringify(state.truenoSelection));
    } else if (state.truenoSelection) {
        abilities.value = state.truenoSelection.ability;
        models.value = state.truenoSelection.model;
    } else if (saved && !savedIsValid) {
        localStorage.removeItem("portal_trueno_selection");
    }
    if (state.truenoSelection) {
        abilities.value = state.truenoSelection.ability;
        models.value = state.truenoSelection.model;
        const button = $("#trueno-model-button");
        button?.classList.add("selected");
        if (button) {
            button.textContent = state.truenoMode === "auto" ? "自动模型" : "更换模型";
            button.title = `已登记：${truenoSelectedModelLabel(state.truenoSelection.model)}`;
        }
    } else {
        const button = $("#trueno-model-button");
        button?.classList.remove("selected");
        if (button) {
            button.textContent = "选择模型";
            button.title = "选择能力和模型";
        }
    }
    updateTruenoPointPanel();
}

function truenoCatalogModel(path) {
    const normalized = String(path || "").replace(/\\/g, "/");
    return (state.truenoCatalog?.models || []).find(model =>
        String(model.relative_path || "").replace(/\\/g, "/") === normalized
    );
}

function truenoModelOptionLabel(model) {
    if (state.truenoMode === "auto") {
        return model.display_name || model.name || model.relative_path || "";
    }
    return model.name || model.relative_path || "";
}

function truenoSelectedModelLabel(path) {
    const model = truenoCatalogModel(path);
    return state.truenoMode === "auto"
        ? (model?.display_name || model?.name || path)
        : (model?.name || path);
}

function selectedTruenoEntry() {
    const ability = state.truenoSelection?.ability || $("#trueno-ability-select")?.value || "";
    return (state.truenoCatalog?.entries || []).find(entry => entry.id === ability);
}

function updateTruenoPointPanel() {
    const model = state.truenoSelection?.model ||
        $("#trueno-model-select")?.value || "";
    state.truenoNeedsPointHelpers = /at-pmcnc-single\.m/i.test(model);
    prepareTruenoPointState();
    if (state.truenoResult) {
        state.truenoPanelView = "result";
    } else if (state.truenoNeedsPointHelpers) {
        state.truenoPanelView = "points";
    }
    const button = $("#trueno-points-button");
    if (button) {
        button.classList.toggle("hidden", !state.truenoNeedsPointHelpers);
        if (!state.truenoNeedsPointHelpers) {
            state.truenoPointDrawing = false;
            button.textContent = "点绘制";
            button.classList.remove("active");
        }
    }
    configureConfigBox();
    renderTruenoPointPanel();
}

function truenoPointSelectionKey() {
    const selection = state.truenoSelection;
    return selection ? `${selection.ability}::${selection.model}` : "";
}

function prepareTruenoPointState() {
    const key = truenoPointSelectionKey();
    if (state.truenoPointSelectionKey === key) return;
    state.truenoPointSelectionKey = key;
    state.truenoPointHelpers = [];
    state.truenoSavedPointHelpers = [];
    state.truenoPointPage = 0;
    state.truenoPointLastSaved = "";
    if (!key) return;
    try {
        const saved = JSON.parse(localStorage.getItem("portal_trueno_points") || "null");
        if (saved?.key !== key || !Array.isArray(saved.points)) return;
        state.truenoPointHelpers = normalizeTruenoPoints(saved.points);
        state.truenoSavedPointHelpers = normalizeTruenoPoints(saved.points);
        state.truenoPointLastSaved = JSON.stringify(state.truenoSavedPointHelpers);
    } catch (_error) {
        localStorage.removeItem("portal_trueno_points");
    }
}

function normalizeTruenoPoints(points) {
    return (Array.isArray(points) ? points : []).map((point, index) => ({
        id: String(index + 1),
        x: Number(point.x || 0),
        y: Number(point.y || 0),
        value: String(point.value ?? ""),
        stage: 3,
    }));
}

function syncTruenoPointInputs() {
    const panel = $("#trueno-point-panel");
    if (!panel) return;
    panel.querySelectorAll("[data-point-field]").forEach(input => {
        const index = Number(input.dataset.pointIndex);
        const field = input.dataset.pointField;
        if (!state.truenoPointHelpers[index]) return;
        state.truenoPointHelpers[index][field] =
            field === "value" ? input.value : Number(input.value || 0);
    });
}

function hasUnsavedTruenoPoints() {
    return JSON.stringify(normalizeTruenoPoints(state.truenoPointHelpers)) !==
        JSON.stringify(normalizeTruenoPoints(state.truenoSavedPointHelpers));
}

function renderTruenoPointPanel() {
    const panel = $("#trueno-point-panel");
    if (!panel || !state.truenoNeedsPointHelpers) return;
    const pageCount = Math.max(1, Math.ceil(state.truenoPointHelpers.length / 4));
    state.truenoPointPage = Math.min(state.truenoPointPage, pageCount - 1);
    const pageStart = state.truenoPointPage * 4;
    const visiblePoints = state.truenoPointHelpers.slice(pageStart, pageStart + 4);
    const rows = visiblePoints.map((point, pageIndex) => {
        const index = pageStart + pageIndex;
        return `
        <div class="trueno-point-row">
            <span class="trueno-point-index">${index + 1}</span>
            <input type="number" data-point-index="${index}" data-point-field="x" value="${point.x}" aria-label="X坐标">
            <input type="number" data-point-index="${index}" data-point-field="y" value="${point.y}" aria-label="Y坐标">
            <input type="text" data-point-index="${index}" data-point-field="value" value="${escapeHtml(point.value || "")}" placeholder="点数值" aria-label="点数值">
            <button type="button" class="icon-button" data-point-delete="${index}" title="删除点">×</button>
        </div>
        `;
    }).join("");
    panel.innerHTML = `
        <div class="trueno-point-intro">在图片上点击添加刻度点，输入对应数值；右键结束绘制。</div>
        <div class="trueno-point-header"><span>序号</span><span>X</span><span>Y</span><span>数值</span><span></span></div>
        <div class="trueno-point-list">${rows || '<p class="trueno-point-empty">尚未添加点</p>'}</div>
    `;
    panel.querySelectorAll("[data-point-field]").forEach(input => {
        const updatePoint = event => {
            const index = Number(event.target.dataset.pointIndex);
            const field = event.target.dataset.pointField;
            if (!state.truenoPointHelpers[index]) return;
            state.truenoPointHelpers[index][field] =
                field === "value" ? event.target.value : Number(event.target.value || 0);
            renderTruenoImage();
            scheduleTruenoPointsAutosave();
        };
        input.addEventListener("input", updatePoint);
        input.addEventListener("change", updatePoint);
        input.addEventListener("blur", () => scheduleTruenoPointsAutosave(0));
    });
    panel.querySelectorAll("[data-point-delete]").forEach(button => {
        button.addEventListener("click", () => {
            state.truenoPointHelpers.splice(Number(button.dataset.pointDelete), 1);
            state.truenoPointPage = Math.min(
                state.truenoPointPage,
                Math.max(0, Math.ceil(state.truenoPointHelpers.length / 4) - 1),
            );
            renderTruenoPointPanel();
            renderTruenoImage();
            scheduleTruenoPointsAutosave();
        });
    });
    renderTruenoPointPager();
}

function renderTruenoPointPager() {
    const pager = $("#trueno-point-pager");
    const pageLabel = $("#trueno-point-page");
    const previous = $("#trueno-point-previous");
    const next = $("#trueno-point-next");
    if (!pager || !pageLabel || !previous || !next) return;
    const pageCount = Math.max(1, Math.ceil(state.truenoPointHelpers.length / 4));
    pager.classList.toggle("hidden", pageCount <= 1);
    pageLabel.textContent = `${state.truenoPointPage + 1}/${pageCount}`;
    previous.disabled = state.truenoPointPage <= 0;
    next.disabled = state.truenoPointPage >= pageCount - 1;
}

function scheduleTruenoPointsAutosave(delay = 2500) {
    if (!state.truenoNeedsPointHelpers) return;
    cancelTruenoPointsAutosave();
    state.truenoPointAutosaveTimer = window.setTimeout(() => {
        state.truenoPointAutosaveTimer = null;
        saveTruenoPoints(true);
    }, delay);
}

function cancelTruenoPointsAutosave() {
    if (state.truenoPointAutosaveTimer) {
        window.clearTimeout(state.truenoPointAutosaveTimer);
        state.truenoPointAutosaveTimer = null;
    }
}

function toggleTruenoPoints() {
    if (!state.truenoNeedsPointHelpers) return;
    state.truenoPointDrawing = !state.truenoPointDrawing;
    if (state.truenoPointDrawing) {
        state.truenoCalibrationDrawing = false;
        state.truenoCalibrationPoints = [];
        updateTruenoCalibrationButton();
        // 进入点绘制，切到点列表视图
        state.truenoPanelView = "points";
    }
    const button = $("#trueno-points-button");
    if (button) {
        button.textContent = "点绘制";
        button.classList.toggle("active", state.truenoPointDrawing);
    }
    if (!state.truenoPointDrawing) scheduleTruenoPointsAutosave(0);
    configureConfigBox();
    setStatus(state.truenoPointDrawing ? "请在图片上逐点添加刻度点，右键结束。" : "点绘制已暂停。");
}

function handleTruenoCanvasClick(event) {
    if (state.truenoPointDrawing) {
        addTruenoPoint(event);
        return;
    }
    if (!state.truenoCalibrationDrawing) {
        startTruenoCalibration();
    }
    addTruenoCalibrationPoint(event);
}

function addTruenoPoint(event) {
    const canvas = event.currentTarget;
    const rect = canvas.getBoundingClientRect();
    const scaleX = canvas.width / rect.width;
    const scaleY = canvas.height / rect.height;
    state.truenoPointHelpers.push({
        id: String(state.truenoPointHelpers.length + 1),
        x: Math.round((event.clientX - rect.left) * scaleX),
        y: Math.round((event.clientY - rect.top) * scaleY),
        value: String(state.truenoPointHelpers.length + 1),
        stage: 3,
    });
    state.truenoPointPage = Math.floor((state.truenoPointHelpers.length - 1) / 4);
    state.truenoPanelView = "points";
    renderTruenoPointPanel();
    configureConfigBox();
    renderTruenoImage();
    scheduleTruenoPointsAutosave();
    const valueInput = $("#trueno-point-panel")
        ?.querySelector(`[data-point-index="${state.truenoPointHelpers.length - 1}"][data-point-field="value"]`);
    valueInput?.focus();
    valueInput?.select();
}

function saveActiveSidePanel() {
    if (state.activeModel === "trueno" && state.truenoNeedsPointHelpers) {
        saveTruenoPoints();
        return;
    }
    saveConfig();
}

function saveTruenoPoints(silent = false) {
    syncTruenoPointInputs();
    const points = normalizeTruenoPoints(state.truenoPointHelpers);
    const serialized = JSON.stringify(points);
    if (serialized === state.truenoPointLastSaved) {
        return false;
    }
    state.truenoPointHelpers = points;
    state.truenoSavedPointHelpers = normalizeTruenoPoints(points);
    state.truenoPointSelectionKey = truenoPointSelectionKey();
    localStorage.setItem("portal_trueno_points", JSON.stringify({
        key: state.truenoPointSelectionKey,
        points: state.truenoSavedPointHelpers,
    }));
    state.truenoPointLastSaved = serialized;
    if (!silent) {
        setStatus(`点绘制已保存：${state.truenoSavedPointHelpers.length} 个点。`);
        renderTruenoPointPanel();
        renderTruenoImage();
    }
    return true;
}

function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, character => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    }[character]));
}

function toggleTruenoCalibration() {
    if (
        state.truenoCalibrationDrawing ||
        state.truenoCalibrationPoints.length ||
        state.truenoCalibrationPolygon
    ) {
        state.truenoCalibrationDrawing = false;
        state.truenoCalibrationPoints = [];
        state.truenoCalibrationPolygon = null;
        state.truenoCalibrationCursor = null;
        state.truenoCalibrationHoverClose = false;
        state.truenoResult = null;
        updateTruenoCalibrationButton();
        renderTruenoImage();
        renderTruenoResult();
        setStatus("标定框已清除。");
        return;
    }
    state.truenoPointDrawing = false;
    scheduleTruenoPointsAutosave(0);
    const pointsButton = $("#trueno-points-button");
    if (pointsButton) {
        pointsButton.textContent = "点绘制";
        pointsButton.classList.remove("active");
    }
    startTruenoCalibration();
}

// === appended by patch-trueno-calibration-v2 ===
function startTruenoCalibration() {
    // 只支持单个标定框：开始新的绘制即替换旧的。
    state.truenoCalibrationPolygon = null;
    state.truenoCalibrationPoints = [];
    state.truenoCalibrationCursor = null;
    state.truenoCalibrationHoverClose = false;
    state.truenoCalibrationDrawing = true;
    /* patch-trueno-calibration-visible-on-draw:
       重新开始绘制标定框时，恢复标定框可见性，否则会继承上一次推理
       留下的 truenoCalibrationVisible=false 状态导致画的时候看不到框。 */
    state.truenoCalibrationVisible = true;
    state.truenoResult = null;
    updateTruenoCalibrationButton();
    renderTruenoResult();
    renderTruenoImage();
    setStatus("左键单击添加顶点，右键闭合并结束；Esc 取消当前绘制。");
}

function cancelTruenoCalibration() {
    if (!state.truenoCalibrationDrawing) return;
    state.truenoCalibrationDrawing = false;
    state.truenoCalibrationPoints = [];
    state.truenoCalibrationCursor = null;
    state.truenoCalibrationHoverClose = false;
    updateTruenoCalibrationButton();
    renderTruenoImage();
    setStatus("已取消当前标定框绘制。");
}

function handleTruenoCanvasMouseMove(event) {
    if (!state.truenoCalibrationDrawing) return;
    const cursor = truenoCanvasPoint(event);
    state.truenoCalibrationCursor = cursor;
    const first = state.truenoCalibrationPoints[0];
    if (first && state.truenoCalibrationPoints.length >= 3) {
        const dx = cursor[0] - first[0];
        const dy = cursor[1] - first[1];
        state.truenoCalibrationHoverClose = Math.sqrt(dx * dx + dy * dy) < 10;
    } else {
        state.truenoCalibrationHoverClose = false;
    }
    renderTruenoImage();
}

function handleTruenoCanvasMouseLeave() {
    if (!state.truenoCalibrationDrawing) return;
    state.truenoCalibrationCursor = null;
    state.truenoCalibrationHoverClose = false;
    renderTruenoImage();
}

function updateTruenoCalibrationButton() {
    const button = $("#trueno-calibration-button");
    if (!button) return;
    const active = state.truenoCalibrationDrawing ||
        state.truenoCalibrationPoints.length ||
        state.truenoCalibrationPolygon;
    button.classList.toggle("active", active);
    button.textContent = "标定框";
    button.title = active
        ? "点击清除标定框"
        : "点击开始绘制标定框";
}

function truenoCanvasPoint(event) {
    const canvas = event.currentTarget;
    const rect = canvas.getBoundingClientRect();
    const scaleX = canvas.width / rect.width;
    const scaleY = canvas.height / rect.height;
    return [
        Math.round((event.clientX - rect.left) * scaleX),
        Math.round((event.clientY - rect.top) * scaleY),
    ];
}

function addTruenoCalibrationPoint(event) {
    if (!state.truenoCalibrationDrawing) return;
    const point = truenoCanvasPoint(event);
    const last = state.truenoCalibrationPoints[state.truenoCalibrationPoints.length - 1];
    if (last && last[0] === point[0] && last[1] === point[1]) return;
    state.truenoCalibrationPoints.push(point);
    state.truenoCalibrationCursor = point;
    renderTruenoImage();
    updateTruenoCalibrationButton();
    const count = state.truenoCalibrationPoints.length;
    if (count < 3) {
        setStatus(`已添加 ${count} 个顶点，至少需要 3 个顶点才能闭合。`);
    } else {
        setStatus(`已添加 ${count} 个顶点，右键闭合并结束绘制。`);
    }
}

function finishTruenoCalibration(event) {
    event.preventDefault();
    if (state.truenoPointDrawing) {
        state.truenoPointDrawing = false;
        const pointsButton = $("#trueno-points-button");
        if (pointsButton) {
            pointsButton.textContent = "点绘制";
            pointsButton.classList.remove("active");
        }
        scheduleTruenoPointsAutosave(0);
        setStatus("点绘制已完成，可在右侧填写点数值。");
    }
    if (!state.truenoCalibrationDrawing) return;
    if (state.truenoCalibrationPoints.length < 3) {
        updateTruenoCalibrationButton();
        setStatus("标定框至少需要 3 个顶点，当前未闭合。");
        renderTruenoImage();
        return;
    }
    state.truenoCalibrationPolygon = [...state.truenoCalibrationPoints];
    state.truenoCalibrationPoints = [];
    state.truenoCalibrationDrawing = false;
    state.truenoCalibrationCursor = null;
    state.truenoCalibrationHoverClose = false;
    updateTruenoCalibrationButton();
    setStatus(`标定框已确定，共 ${state.truenoCalibrationPolygon.length} 个顶点。`);
    renderTruenoImage();
}

function renderTruenoImage() {
    const canvas = $("#trueno-image-canvas");
    if (!canvas) return;
    const imageSource = state.truenoResult?.annotated_image || state.truenoImageDataUrl;
    canvas.style.transform = `scale(${state.truenoZoom})`;
    canvas.style.transformOrigin =
        `${state.truenoZoomOrigin.x}% ${state.truenoZoomOrigin.y}%`;
    if (!imageSource) {
        canvas.width = 1;
        canvas.height = 1;
        canvas.classList.add("empty");
        TRUENO_IMAGE_CACHE.src = "";
        TRUENO_IMAGE_CACHE.image = null;
        return;
    }
    const paint = image => {
        canvas.width = image.naturalWidth;
        canvas.height = image.naturalHeight;
        canvas.classList.remove("empty");
        const context = canvas.getContext("2d");
        context.drawImage(image, 0, 0);
        drawTruenoOverlay(context, canvas);
    };
    if (TRUENO_IMAGE_CACHE.src === imageSource && TRUENO_IMAGE_CACHE.image) {
        paint(TRUENO_IMAGE_CACHE.image);
        return;
    }
    const image = new Image();
    image.onload = () => {
        TRUENO_IMAGE_CACHE.src = imageSource;
        TRUENO_IMAGE_CACHE.image = image;
        paint(image);
    };
    image.src = imageSource;
}

// === appended by patch-trueno-calibration-v2 ===
const TRUENO_CAL_COLOR_CONFIRMED = "#ffd400"; // 黄色：绘制中已确认的边
const TRUENO_CAL_COLOR_PREVIEW   = "#ff4d4d"; // 红色：绘制中的预览边
const TRUENO_CAL_COLOR_FINAL     = "#22c55e"; // 绿色：已完成的标定框

function drawTruenoOverlay(context, canvas) {
    const tp = state.truenoCatalog?.points || {};
    const baseRadius = Math.max(1, Number(tp.radius) || 3);
    const ratio = Math.max(1, Number(tp.radius_ratio) || 320);
    const overlayRadius = Math.max(baseRadius, canvas.width / ratio);
    const overlayLineWidth = Math.max(1.5, canvas.width / 900);

    /* patch-trueno-hide-calibration-v3
       推理结果图 / 显式关闭时：不画标定框，只画刻度点。 */
    const showingResultImage = Boolean(state.truenoResult?.annotated_image);
    const calibrationHidden = state.truenoCalibrationVisible === false;
    if (showingResultImage || calibrationHidden) {
        drawTruenoPointHelpers(context, canvas, overlayRadius);
        return;
    }

    // 已完成的标定框：绿色
    const finalPolygon = state.truenoCalibrationPolygon;
    if (finalPolygon && finalPolygon.length >= 3) {
        context.beginPath();
        finalPolygon.forEach((point, index) => {
            if (index === 0) context.moveTo(point[0], point[1]);
            else context.lineTo(point[0], point[1]);
        });
        context.closePath();
        context.strokeStyle = TRUENO_CAL_COLOR_FINAL;
        context.lineWidth = overlayLineWidth;
        context.stroke();
        context.fillStyle = hexToRgba(TRUENO_CAL_COLOR_FINAL, 0.12);
        context.fill();
        finalPolygon.forEach(point => {
            context.beginPath();
            context.arc(point[0], point[1], overlayRadius, 0, Math.PI * 2);
            context.fillStyle = TRUENO_CAL_COLOR_FINAL;
            context.fill();
        });
    }

    // 绘制中
    if (state.truenoCalibrationDrawing && state.truenoCalibrationPoints.length) {
        const points = state.truenoCalibrationPoints;
        // 黄色：已确认折线 + 顶点
        context.beginPath();
        points.forEach((point, index) => {
            if (index === 0) context.moveTo(point[0], point[1]);
            else context.lineTo(point[0], point[1]);
        });
        context.strokeStyle = TRUENO_CAL_COLOR_CONFIRMED;
        context.lineWidth = overlayLineWidth;
        context.stroke();
        points.forEach((point, index) => {
            const isFirstHover = index === 0 && state.truenoCalibrationHoverClose;
            context.beginPath();
            context.arc(
                point[0], point[1],
                isFirstHover ? overlayRadius * 1.5 : overlayRadius,
                0, Math.PI * 2,
            );
            context.fillStyle = isFirstHover
                ? TRUENO_CAL_COLOR_PREVIEW
                : TRUENO_CAL_COLOR_CONFIRMED;
            context.fill();
        });

        // 红色：最后一点 → 鼠标（虚线）；首点 → 鼠标（更淡的虚线）
        const cursor = state.truenoCalibrationCursor;
        if (cursor) {
            const last = points[points.length - 1];
            context.beginPath();
            context.moveTo(last[0], last[1]);
            context.lineTo(cursor[0], cursor[1]);
            context.strokeStyle = TRUENO_CAL_COLOR_PREVIEW;
            context.lineWidth = overlayLineWidth;
            context.setLineDash([overlayLineWidth * 4, overlayLineWidth * 4]);
            context.stroke();
            context.setLineDash([]);

            if (points.length >= 2) {
                const first = points[0];
                context.beginPath();
                context.moveTo(first[0], first[1]);
                context.lineTo(cursor[0], cursor[1]);
                context.strokeStyle = hexToRgba(TRUENO_CAL_COLOR_PREVIEW, 0.45);
                context.lineWidth = overlayLineWidth;
                context.setLineDash([overlayLineWidth * 2, overlayLineWidth * 4]);
                context.stroke();
                context.setLineDash([]);
            }
        }
    }

    drawTruenoPointHelpers(context, canvas, overlayRadius);
}

function drawTruenoPointHelpers(context, canvas, overlayRadius) {
    if (!state.truenoPointHelpers.length) return;
    const tp = state.truenoCatalog?.points || {};
    const baseRadius = Math.max(1, Number(tp.radius) || 3);
    const ratio = Math.max(1, Number(tp.radius_ratio) || 320);
    const radius = overlayRadius || Math.max(baseRadius, canvas.width / ratio);
    const color = String(tp.color || "#7dd3fc");
    const labelColor = String(tp.label_color || "#ffffff");
    state.truenoPointHelpers.forEach((point, index) => {
        context.beginPath();
        context.arc(point.x, point.y, radius, 0, Math.PI * 2);
        context.fillStyle = color;
        context.fill();
        context.fillStyle = labelColor;
        context.font = `${Math.max(12, canvas.width / 240)}px Arial`;
        context.fillText(
            String(index + 1),
            point.x + radius + 4,
            point.y - radius,
        );
    });
}

function hexToRgba(hex, alpha) {
    const value = String(hex || "").replace("#", "");
    if (value.length !== 6) return `rgba(255, 255, 255, ${alpha})`;
    const r = parseInt(value.slice(0, 2), 16);
    const g = parseInt(value.slice(2, 4), 16);
    const b = parseInt(value.slice(4, 6), 16);
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

function renderTruenoResult() {
    const panel = $("#trueno-result-panel");
    if (!panel) return;
    const result = state.truenoResult;
    if (!result) {
        panel.classList.add("hidden");
        panel.innerHTML = "";
        return;
    }
    if (result.batch) {
        renderTruenoBatchResult(panel, result);
        return;
    }
    const categories = Array.isArray(result.categories)
        ? result.categories
        : (Array.isArray(result.detections) ? result.detections : []);
    const formatNumeric = value => {
        const s = String(value ?? "");
        if (/^-?\d+(?:\.\d+)?$/.test(s)) {
            const n = Number(s);
            if (Number.isFinite(n)) return n.toFixed(2);
        }
        return s;
    };
    const rows = categories.length
        ? categories.map((category, index) => {
            const rawDisplayName = category.display_name ||
                category.translated_name ||
                category.class_name ||
                category.value ||
                "未命名类别";
            const displayName = formatNumeric(rawDisplayName);
            const rawName = category.class_name && category.class_name !== displayName
                ? `（${category.class_name}）`
                : "";
            const confidenceValue = category.confidence;
            const confidence = confidenceValue !== null &&
                confidenceValue !== undefined &&
                confidenceValue !== "" &&
                Number.isFinite(Number(confidenceValue))
                ? `${(Number(confidenceValue) * 100).toFixed(1)}%`
                : "-";
            const source = category.source_key || category.key || `结果 ${index + 1}`;
            return `
                <div class="trueno-result-row">
                    <span class="trueno-result-key" title="${escapeHtml(source)}">${escapeHtml(source)}</span>
                    <strong class="trueno-result-value" title="${escapeHtml(displayName + rawName)}">${escapeHtml(displayName)}${escapeHtml(rawName)}</strong>
                    <span class="trueno-result-confidence">${escapeHtml(confidence)}</span>
                </div>
            `;
        }).join("")
        : `<div class="trueno-result-empty">${escapeHtml(result.desc || "未返回分类结果。")}</div>`;
    const status = result.status === "detected" ? "已识别" :
        result.status === "empty" ? "未识别" : (result.status || "完成");
    const chain = result.inference_mode === "src" ? "algorithm/src" : "本地自推理";
    panel.classList.remove("hidden");
    panel.innerHTML = `
        <div class="trueno-result-head">
            <strong>推理结果</strong>
            <span>${escapeHtml(status)} · ${escapeHtml(chain)}</span>
        </div>
        <div class="trueno-result-list">${rows}</div>
        ${result.desc ? `<p class="trueno-result-desc">${escapeHtml(result.desc)}</p>` : ""}
    `;
}

function renderTruenoBatchResult(panel, result) {
    const abilities = Array.isArray(result.abilities) ? result.abilities : [];
    const rows = abilities.map(item => {
        const folder = item.folder || item.ability || "";
        const total = Number(item.images) || 0;
        const detected = Number(item.detected) || 0;
        const undetected = Number(item.undetected) || 0;
        const failed = Number(item.failed) || 0;
        const error = String(item.error || "");
        const badge = error
            ? `<span class="trueno-result-confidence">跳过</span>`
            : `<span class="trueno-result-confidence">${detected}/${total}</span>`;
        const detail = error
            ? escapeHtml(error)
            : `未检出 ${undetected}${failed ? ` · 失败 ${failed}` : ""}${item.onnx ? " · onnx" : ""}`;
        return `
            <div class="trueno-result-row">
                <span class="trueno-result-key" title="${escapeHtml(folder)}">${escapeHtml(folder)}</span>
                <strong class="trueno-result-value" title="${escapeHtml(detail)}">${escapeHtml(detail)}</strong>
                ${badge}
            </div>
        `;
    }).join("");
    const skipped = Array.isArray(result.skipped) ? result.skipped : [];
    const exportDir = String(result.export_dir || "");
    const exportName = exportDir.split(/[\\/]/).filter(Boolean).pop() || "";
    const exportDetected = Number(result.export_detected) || 0;
    const exportUndetected = Number(result.export_undetected) || 0;
    const inPlace = Boolean(result.in_place);
    const localDir = String(result.local_dir || "");
    const xlsxCount = (result.xlsx_files || []).length;
    const targetText = inPlace
        ? `结果已写入 ${escapeHtml(result.dir_path || localDir)}`
        : "结果已写入目标目录";
    const filesText = [
        xlsxCount ? "推理统计_日期.xlsx" : "",
        exportName
            ? `${escapeHtml(exportName)}（已检出 ${exportDetected} / 未检出 ${exportUndetected}）`
            : "",
    ].filter(Boolean).join("、");
    panel.classList.remove("hidden");
    panel.innerHTML = `
        <div class="trueno-result-head">
            <strong>批量推理结果</strong>
            <span>已检出 ${Number(result.detected) || 0} · 未检出 ${Number(result.undetected) || 0} · 失败 ${Number(result.failed) || 0}</span>
        </div>
        <div class="trueno-result-list">${rows || `<div class="trueno-result-empty">没有可展示的算法目录。</div>`}</div>
        ${skipped.length ? `<p class="trueno-result-desc">已跳过非算法目录：${escapeHtml(skipped.slice(0, 8).join("、"))}${skipped.length > 8 ? "…" : ""}</p>` : ""}
        <p class="trueno-result-desc">${targetText}（目标目录根下：${filesText || "无产出"}）</p>
        ${exportName ? `<p class="trueno-result-desc">${escapeHtml(exportName)}/ 下分「已检出」「未检出」两个文件夹，按算法类别归档，图片以其结果摘要命名。</p>` : ""}
        <div class="trueno-batch-actions">
            <button type="button" id="trueno-batch-open">${windowsClient() ? "下载目录" : "打开目录"}</button>
            ${exportName ? `<button type="button" id="trueno-batch-export">${windowsClient() ? "下载结果文件夹" : "打开结果文件夹"}</button>` : ""}
        </div>
    `;
    const openFolder = async (sub) => {
        const body = inPlace
            ? { dir: localDir, sub: sub || "" }
            : { batch: result.batch, folder: result.folder || "", sub: sub || "" };
        if (windowsClient()) {
            const params = new URLSearchParams({
                batch: body.batch || "",
                folder: body.folder || "",
                dir: body.dir || "",
                sub: body.sub || "",
                zip: "1",
                token: state.token,
            });
            downloadByUrl(`/api/trueno/batch-file?${params}`, `${sub || "目录"}.zip`);
            setStatus("开始下载目录压缩包。");
            return;
        }
        const response = await api("/api/trueno/open-batch", {
            method: "POST",
            body: JSON.stringify(body),
        }).catch(() => null);
        const payload = response ? await response.json().catch(() => ({})) : {};
        setStatus(payload.message || "已请求打开目录。");
    };
    const openButton = panel.querySelector("#trueno-batch-open");
    if (openButton) {
        openButton.addEventListener("click", () => openFolder(""));
    }
    const exportButton = panel.querySelector("#trueno-batch-export");
    if (exportButton) {
        exportButton.addEventListener("click", () => openFolder(exportName));
    }
}

function zoomTruenoImage(event) {
    const canvas = $("#trueno-image-canvas");
    if (!canvas || canvas.classList.contains("empty")) return;
    event.preventDefault();
    const rect = canvas.getBoundingClientRect();
    const x = Math.max(0, Math.min(100, ((event.clientX - rect.left) / rect.width) * 100));
    const y = Math.max(0, Math.min(100, ((event.clientY - rect.top) / rect.height) * 100));
    const factor = event.deltaY < 0 ? 1.12 : 1 / 1.12;
    state.truenoZoom = Math.max(1, Math.min(4, state.truenoZoom * factor));
    state.truenoZoomOrigin = { x, y };
    renderTruenoImage();
}

function renderTools() {
    const row = $("#tool-row");
    if (state.activeModel === "trueno") {
        return;
    } else if (state.activeModel === "weekly") {
        row.innerHTML = `
            ${uploadControl(".xlsx")}
            <span class="selected-file" id="selected-file-name">${selectedUploadLabel()}</span>
            <input type="text" id="weekly-site" placeholder="站点关键字">
            <select id="weekly-accuracy">
                <option value="raw" selected>原始准确率</option>
                <option value="audited">审核后准确率</option>
                <option value="max">按最大准确率计算</option>
            </select>
            <select id="weekly-clipboard">
                <option value="text">文字+表格</option>
                <option value="image">整页图片</option>
            </select>
            <button type="button" id="copy-report-button">复制最新周报</button>
        `;
        $("#copy-report-button").addEventListener("click", copyLatestReport);
    } else if (state.activeModel === "annotation") {
        row.innerHTML = `<span class="hint">标注任务通过后台浏览器采集和处理，不需要上传文件。</span>`;
    } else {
        // 离线包模块：一次可导入 1 个 zip + 1 个 xlsx（设备配置清单）
        const accept = state.activeModel === "log"
            ? ".txt"
            : state.activeModel === "offline"
                ? ".zip,.xlsx,.xlsm"
                : ".zip";
        const multi = state.activeModel === "offline";
        // 离线包不显示说明文字；多选与设备配置清单的口径放到上传按钮的 title 里
        const uploadTitle = multi
            ? "可一次选择多个 zip（自动合并）+ 1 个 xlsx 设备配置清单"
            : "";
        const hint = uploadHint(state.activeModel);
        row.innerHTML = `
            ${uploadControl(accept, "上传", multi, uploadTitle)}
            <span class="selected-file" id="selected-file-name">${selectedUploadLabel()}</span>
            ${hint ? `<span class="hint">${hint}</span>` : ""}
            ${state.activeModel === "offline" ? offlineConfigControl() : ""}
        `;
    }
    const uploadInput = $("#upload-file");
    if (uploadInput) {
        uploadInput.addEventListener("change", uploadFile);
    }
    const offlineConfig = $("#offline-config");
    if (offlineConfig) {
        offlineConfig.addEventListener("change", () => {
            state.currentConfigPath = offlineConfig.value;
        });
    }
}

function uploadControl(accept, label = "上传", multiple = false, title = "") {
    return `
        <label class="upload-label-button"${title ? ` title="${title}"` : ""}>
            ${label}
            <input type="file" id="upload-file" accept="${accept}" ${multiple ? 'multiple' : ''}>
        </label>
    `;
}

/* 本地部署：「导入目录」直接弹系统文件夹选择框，就地推理、不上传任何文件；
   远程访问（或系统窗口不可用）时才露出「选择目录」走浏览器上传兜底。 */
function truenoDirectoryControl() {
    return `
        <button type="button" class="upload-label-button" id="trueno-directory-button"
                title="选择算法目录（子文件夹名=算法类别），就地批量推理，不上传文件">导入目录</button>
        <label class="upload-label-button" id="trueno-directory-fallback"
               title="选择算法目录（子文件夹名=算法类别）">
            选择目录
            <input type="file" id="trueno-directory-input" webkitdirectory directory multiple
                   accept=".jpg,.jpeg,.png,.bmp,.webp">
        </label>
    `;
}

/* 本机「导入目录」：直接选目录并登记为就地推理目录（不复制、不上传）。
   Linux / WSL 没有系统目录框时，改用浏览器选择目录，和周会汇总等模块的导入文件夹一致。
   选择框被策略拦截时仍可粘贴本机路径。
   弹框请求与算法目录加载并行发起，点击后立即反馈，避免串行等待。 */
async function pickTruenoDirectory() {
    const button = $("#trueno-directory-button");
    if (button && button.dataset.busy === "1") return;
    if (button) {
        button.dataset.busy = "1";
        button.disabled = true;
    }
    setStatus("正在打开系统目录选择框…");
    try {
        const catalogReady = state.truenoCatalog
            ? Promise.resolve(true)
            : Promise.resolve(loadTruenoCatalog()).then(Boolean);
        const results = await Promise.all([catalogReady, requestTruenoPick({})]);
        const hasCatalog = results[0];
        let picked = results[1];
        if (!hasCatalog || !state.truenoCatalog) {
            const current = $("#status-line")?.textContent || "";
            if (!current.includes("读取 Trueno 模型目录失败")) {
                setStatus("读取算法目录失败，无法匹配算法 id。");
            }
            return;
        }
        const ids = truenoAbilityIds();
        if (!ids.length) {
            setStatus("算法目录为空，无法批量推理。");
            return;
        }
        setStatus("请在弹出的窗口中选择批量推理目录（子文件夹名 = 算法类别）…");
        if (picked.ok) {
            applyLocalTruenoDirectory(picked.payload, ids);
            return;
        }
        if (picked.cancelled) {
            setStatus("已取消选择目录。");
            return;
        }
        // Linux / WSL 没有 Windows 目录框。和周会汇总的导入文件夹一样，改用浏览器选择目录。
        if (needsBrowserDirectoryPicker(picked.message)) {
            showTruenoBrowserDirectory();
            return;
        }
        // 选择框弹不出来（如被策略拦截）：允许直接粘贴本机目录路径
        const manual = window.prompt(
            `${picked.message || "无法弹出系统目录选择框"}\n请输入本机目录的完整路径：`,
            ""
        );
        if (manual && manual.trim()) {
            picked = await requestTruenoPick({ path: manual.trim() });
            if (picked.ok) {
                applyLocalTruenoDirectory(picked.payload, ids);
                return;
            }
            setStatus(picked.message || "目录不可用，请重新选择。");
            return;
        }
        const fallback = $("#trueno-directory-fallback");
        if (fallback) {
            // 异步等待后程序化点击可能失去用户激活，改为把兜底按钮露出来让用户自己点
            fallback.classList.remove("hidden");
            setStatus(`${picked.message || "无法就地选择目录"}，请点击「选择目录」上传目录。`);
            return;
        }
        setStatus(picked.message || "导入目录失败。");
    } finally {
        if (button) {
            delete button.dataset.busy;
            button.disabled = false;
        }
    }
}

function needsBrowserDirectoryPicker(message) {
    const text = String(message || "");
    return text.includes("不支持弹出系统目录选择框")
        || text.includes("请改用浏览器选择目录")
        || text.includes("请使用「选择目录」");
}

function showTruenoBrowserDirectory() {
    const fallback = $("#trueno-directory-fallback");
    if (!fallback) return false;
    fallback.classList.remove("hidden");
    setStatus("请点击「选择目录」选择算法文件夹。子文件夹名需要对应算法 id。");
    return true;
}

async function requestTruenoPick(body) {
    const response = await api("/api/trueno/pick-batch-dir", {
        method: "POST",
        body: JSON.stringify(body || {}),
    }).catch(() => null);
    const payload = response ? await response.json().catch(() => ({})) : {};
    return {
        ok: Boolean(response && response.ok && payload.success && payload.local_path),
        cancelled: Boolean(payload.cancelled),
        message: String(payload.message || ""),
        payload,
    };
}

function applyLocalTruenoDirectory(payload, ids) {
    const folders = Array.isArray(payload.folders) ? payload.folders : [];
    const matched = [];
    const skipped = [];
    let images = 0;
    for (const item of folders) {
        const folder = String(item?.name || "");
        const count = Number(item?.images) || 0;
        const ability = matchTruenoAbility(folder, ids);
        if (!ability) {
            skipped.push(folder);
            continue;
        }
        matched.push({ folder, ability, saved: count });
        images += count;
    }
    if (!matched.length) {
        state.truenoBatch = null;
        resetTruenoSingleImage();
        renderTruenoResult();
        setStatus(
            `所选目录下没有匹配算法 id 的子目录（共 ${folders.length} 个）`
            + (skipped.length ? `：${skipped.slice(0, 6).join("、")}${skipped.length > 6 ? "…" : ""}` : "")
            + "。请重新选择目录。"
        );
        return;
    }
    state.truenoBatch = {
        local: true,
        dir: payload.local_path || "",
        display: payload.path || payload.local_path || "",
        name: payload.name || "",
        batch: "",
        root: "",
        folders: matched,
        failed: [],
        skipped,
        skippedFiles: 0,
        images,
        rootPath: payload.path || "",
    };
    // 目录模式与单图模式互斥
    resetTruenoSingleImage();
    state.truenoResult = null;
    renderTruenoResult();
    setStatus(
        `已选择本机目录 ${state.truenoBatch.display}：${matched.length} 个算法目录 / ${images} 张图片`
        + (skipped.length ? `，跳过 ${skipped.length} 个非算法目录` : "")
        + "。点击「模型推理」就地推理（不上传，统计表与结果文件夹写入该目录）。"
    );
}

const TRUENO_IMAGE_SUFFIXES = [".jpg", ".jpeg", ".png", ".bmp", ".webp"];

function truenoAbilityIds() {
    const entries = state.truenoCatalog?.entries || [];
    return entries.map(entry => String(entry.id || "").trim()).filter(Boolean);
}

/* 与 batch_infer.py 的 match_ability 保持一致：
   词尾 -ator/-tor/-or/-ar 归一（isolator ↔ isolar），并容忍多出 p/mn/n/h 后缀段。 */
function canonicalAbilityToken(token) {
    const value = String(token || "").toLowerCase();
    const trimmed = value.replace(/(?:ator|tor|or|ar)$/, "");
    return trimmed || value;
}

function matchTruenoAbility(folder, ids) {
    const name = String(folder || "").trim();
    if (!name) return "";
    const exact = ids.find(id => id.toLowerCase() === name.toLowerCase());
    if (exact) return exact;
    const parts = name.toLowerCase().split("_").filter(Boolean).map(canonicalAbilityToken);
    for (const id of ids) {
        const other = id.toLowerCase().split("_").filter(Boolean).map(canonicalAbilityToken);
        if (parts.length === other.length && parts.every((token, index) => token === other[index])) {
            return id;
        }
        const [shorter, longer] = parts.length <= other.length ? [parts, other] : [other, parts];
        if (
            longer.length - shorter.length <= 2 &&
            shorter.every((token, index) => token === longer[index]) &&
            longer.slice(shorter.length).every(token => ["p", "mn", "n", "h"].includes(token))
        ) {
            return id;
        }
    }
    return "";
}

function relativeDirectoryOf(file) {
    return String(file.webkitRelativePath || file.name || "").replace(/\\/g, "/");
}

/* 目录结构：<批次根>/<算法目录>/图片；也兼容直接选中算法目录（<算法目录>/图片）。 */
function splitDirectoryPath(relativePath) {
    const parts = relativePath.split("/").filter(Boolean);
    if (parts.length < 2) return null;
    if (parts.length === 2) {
        return { root: "", folder: parts[0], inside: parts[1] };
    }
    return { root: parts[0], folder: parts[1], inside: parts.slice(2).join("/") };
}

async function importTruenoDirectory(event) {
    const input = event.target;
    const files = [...(input.files || [])];
    input.value = "";
    if (!files.length) return;
    if (!state.truenoCatalog && !(await loadTruenoCatalog())) {
        const current = $("#status-line")?.textContent || "";
        if (!current.includes("读取 Trueno 模型目录失败")) {
            setStatus("读取算法目录失败，无法匹配算法 id。");
        }
        return;
    }
    const ids = truenoAbilityIds();
    if (!ids.length) {
        setStatus("算法目录为空，无法批量推理。");
        return;
    }

    const groups = new Map();
    const skippedFolders = new Set();
    let skippedFiles = 0;
    let root = "";
    for (const file of files) {
        const parts = splitDirectoryPath(relativeDirectoryOf(file));
        if (!parts) {
            skippedFiles += 1;
            continue;
        }
        const suffix = `.${String(file.name.split(".").pop() || "").toLowerCase()}`;
        if (!TRUENO_IMAGE_SUFFIXES.includes(suffix)) {
            skippedFiles += 1;
            continue;
        }
        const ability = matchTruenoAbility(parts.folder, ids);
        if (!ability) {
            skippedFolders.add(parts.folder);
            continue;
        }
        if (!root) root = parts.root;
        if (!groups.has(parts.folder)) {
            groups.set(parts.folder, { ability, files: [] });
        }
        groups.get(parts.folder).files.push({ file, inside: parts.inside });
    }

    if (!groups.size) {
        setStatus(
            `未匹配到算法目录：已跳过 ${skippedFolders.size} 个目录`
            + (skippedFiles ? ` / ${skippedFiles} 个非图片文件` : "")
        );
        return;
    }

    const batchId = `b${Date.now()}`;
    const uploaded = [];
    const failed = [];
    let savedTotal = 0;
    let index = 0;
    for (const [folder, group] of groups) {
        index += 1;
        setStatus(`正在导入目录 ${index}/${groups.size}：${folder}（${group.files.length} 张）`);
        const form = new FormData();
        for (const item of group.files) {
            form.append("rel", item.inside);
            form.append("file", item.file);
        }
        const response = await api(
            `/api/trueno/batch-upload?model=trueno`
            + `&batch=${encodeURIComponent(batchId)}`
            + `&folder=${encodeURIComponent(folder)}`,
            { method: "POST", body: form }
        ).catch(() => null);
        const payload = response ? await response.json().catch(() => ({})) : {};
        if (!response || !response.ok || payload.success === false) {
            failed.push(`${folder}：${payload.message || "上传失败"}`);
            continue;
        }
        uploaded.push({
            folder,
            ability: group.ability,
            saved: payload.saved || group.files.length,
            rootPath: payload.root_path || "",
        });
        savedTotal += payload.saved || group.files.length;
    }

    if (!uploaded.length) {
        setStatus(`导入目录失败：${failed.slice(0, 2).join("；") || "没有可用的算法目录"}`);
        return;
    }

    state.truenoBatch = {
        batch: batchId,
        root,
        folders: uploaded,
        failed,
        skipped: [...skippedFolders],
        skippedFiles,
        images: savedTotal,
        rootPath: uploaded[0]?.rootPath || "",
    };
    // 目录模式与单图模式互斥：清掉单图状态，避免推理时搞错输入
    resetTruenoSingleImage();
    state.truenoResult = null;
    renderTruenoResult();
    setStatus(
        `已导入目录：${uploaded.length} 个算法目录 / ${savedTotal} 张图片`
        + (failed.length ? `，${failed.length} 个目录上传失败` : "")
        + (skippedFolders.size ? `，跳过 ${skippedFolders.size} 个非算法目录` : "")
        + (skippedFiles ? `，忽略 ${skippedFiles} 个非图片文件` : "")
        + "。点击「模型推理」开始批量推理。"
    );
}

function resetTruenoSingleImage() {
    state.truenoImageDataUrl = "";
    state.truenoResult = null;
    state.truenoPointHelpers = [];
    state.truenoSavedPointHelpers = [];
    state.truenoPointPage = 0;
    state.truenoPointLastSaved = "";
    state.truenoCalibrationPoints = [];
    state.truenoCalibrationPolygon = null;
    state.truenoCalibrationDrawing = false;
    state.truenoCalibrationCursor = null;
    state.truenoCalibrationHoverClose = false;
    localStorage.removeItem("portal_trueno_points");
    state.truenoPointDrawing = false;
    state.truenoZoom = 1;
    state.truenoZoomOrigin = { x: 50, y: 50 };
    updateTruenoCalibrationButton();
    renderTruenoPointPanel();
    renderTruenoImage();
}

function selectedUploadLabel() {
    if (state.activeModel === "trueno" && state.truenoBatch) {
        return `目录：${state.truenoBatch.folders.length} 个算法 / ${state.truenoBatch.images} 张`;
    }
    const upload = state.selectedUploads[state.activeModel];
    if (!upload) {
        return "未选择任务文件";
    }
    if (state.activeModel === "offline") {
        const count = (upload.files && upload.files.length) || 1;
        const zipPart = count > 1 ? `${upload.name} 等 ${count} 个压缩包` : upload.name;
        return upload.deviceConfigName ? `${zipPart} + ${upload.deviceConfigName}` : zipPart;
    }
    return upload.name || "未选择任务文件";
}

function renderOfflineSelection() {
    const label = $("#selected-file-name");
    if (label) label.textContent = selectedUploadLabel();
}

function offlineConfigControl() {
    if (state.role !== "管理员") {
        state.currentConfigPath = "config-3.yaml";
        return `<span class="config-choice">配置：config.yaml</span>`;
    }
    const value = state.currentConfigPath || "config-1.yaml";
    state.currentConfigPath = value;
    return `
        <label>配置</label>
        <select id="offline-config">
            ${["config-1.yaml", "config-2.yaml", "config-3.yaml"].map(path => `
                <option value="${path}" ${path === value ? "selected" : ""}>${path}</option>
            `).join("")}
        </select>
    `;
}

function uploadHint(modelId) {
    if (modelId === "log") return "日志上传到 portal_inputs，转换后在 portal_outputs 下载。";
    // 离线包：不显示说明文字（多选/设备配置清单提示见上传按钮 title）
    if (modelId === "offline") return "";
    if (modelId === "annotation") {
        return windowsClient()
            ? "标注文件上传到 Work-txt，可点文件名下载。"
            : "标注文件上传到 Work-txt，可点文件名本机打开。";
    }
    return "";
}

function renderActions() {
    if (state.activeModel === "trueno") return;
    const model = activeModel();
    const actions = Array.isArray(model?.actions) ? model.actions : [];
    const grid = $("#action-grid");
    grid.innerHTML = "";
    grid.classList.toggle("generic-action-grid", Boolean(model?.generic));
    if (model?.generic) {
        grid.style.setProperty(
            "--generic-action-count",
            String(Math.max(actions.length, 1)),
        );
    } else {
        grid.style.removeProperty("--generic-action-count");
    }
    for (const action of actions) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "action-tile";
        button.disabled = !action.allowed;
        button.title = action.allowed ? action.name : "当前角色没有执行权限";
        button.innerHTML = `<strong>${action.name}</strong><span>${action.description}</span>`;
        if (action.allowed) {
            button.addEventListener("click", () => startAction(action.id));
        }
        grid.appendChild(button);
    }
}

/* 离线包模块的文件类型：zip = 待处理压缩包；xlsx/xlsm = 设备配置清单。
   一次可传多个 zip（多包合并），设备配置清单最多 1 个，其余类型直接拒绝。 */
function offlineFileKind(name) {
    const matched = String(name || "").toLowerCase().match(/\.([^.\\/]+)$/);
    const ext = matched ? matched[1] : "";
    if (ext === "zip") return "zip";
    if (ext === "xlsx" || ext === "xlsm") return "deviceConfig";
    return "";
}

function pickOfflineSelection(files) {
    const zips = [];
    const sheets = [];
    const unknown = [];
    for (const item of files) {
        const kind = offlineFileKind(item.name);
        if (kind === "zip") zips.push(item);
        else if (kind === "deviceConfig") sheets.push(item);
        else unknown.push(item.name);
    }
    if (unknown.length) {
        return { error: `离线包工具只支持 zip 与 xlsx：${unknown.join("、")}` };
    }
    if (sheets.length > 1) {
        return { error: `一次只能导入 1 个 xlsx 设备配置清单，当前选择了 ${sheets.length} 个。` };
    }
    if (!zips.length) {
        return { error: "请选择要处理的压缩包 zip（可一次选择多个）。" };
    }
    return { zips, sheet: sheets[0] || null };
}

async function uploadFile() {
    const input = $("#upload-file");
    if (!input || !input.files.length) {
        setStatus("请选择要上传的文件。");
        return;
    }
    let offlinePick = null;
    if (state.activeModel === "offline") {
        offlinePick = pickOfflineSelection([...input.files]);
        if (offlinePick.error) {
            setStatus(offlinePick.error);
            input.value = "";
            return;
        }
    }
    const file = offlinePick ? offlinePick.zips[0] : input.files[0];
    const slot = $("#upload-slot");
    const slotValue = slot ? slot.value : "";
    if (state.activeModel === "trueno") {
        // 单图模式优先：清掉已导入的目录批次，避免点「模型推理」走错分支
        state.truenoBatch = null;
        state.truenoImageDataUrl = await readFileAsDataUrl(file);
        state.truenoResult = null;
        state.truenoPointHelpers = [];
        state.truenoSavedPointHelpers = [];
        state.truenoPointPage = 0;
        state.truenoPointLastSaved = "";
        state.truenoCalibrationPoints = [];
        state.truenoCalibrationPolygon = null;
        state.truenoCalibrationDrawing = false;
        state.truenoCalibrationCursor = null;
        state.truenoCalibrationHoverClose = false;
        localStorage.removeItem("portal_trueno_points");
        state.truenoPointDrawing = false;
        state.truenoZoom = 1;
        state.truenoZoomOrigin = { x: 50, y: 50 };
        updateTruenoCalibrationButton();
        renderTruenoPointPanel();
        renderTruenoImage();
        renderTruenoResult();
    }
    let uploadResult = null;
    let reusedOfflineZip = null;
    const singleOfflineZip = Boolean(offlinePick && offlinePick.zips.length === 1);
    const localPath = typeof file.path === "string" ? file.path.trim() : "";
    // 本机复制一次只能搬一个文件；多包或选了 xlsx 时统一走 FormData 上传。
    if (isAbsoluteLocalPath(localPath) && !(offlinePick && (offlinePick.sheet || !singleOfflineZip))) {
        setStatus("正在从本机导入文件...");
        const response = await api("/api/files/local-import", {
            method: "POST",
            body: JSON.stringify({
                model: state.activeModel,
                source_path: localPath,
                slot: slotValue,
            }),
        }).catch(() => null);
        if (response?.ok) {
            uploadResult = {
                ok: true,
                result: await response.json().catch(() => ({})),
            };
        }
    }
    // 选了 xlsx 时不走客户端复用：让压缩包一起进本次上传，后端才能逐包核对站点
    //（后端对同目录同名 zip 会直接复用磁盘文件，不会重复写盘）。
    if (!uploadResult && state.activeModel === "offline" && singleOfflineZip && !offlinePick.sheet) {
        const checkResp = await api(
            `/api/files/check-upload?model=offline`
            + `&slot=${encodeURIComponent(slotValue)}`
            + `&filename=${encodeURIComponent(file.name)}`,
        ).catch(() => null);
        if (checkResp?.ok) {
            const check = await checkResp.json().catch(() => ({}));
            if (check.exists && check.path) {
                reusedOfflineZip = {
                    path: check.path,
                    name: file.name,
                    display_name: file.name,
                };
                setStatus(`检测到同名离线包，已复用本地文件：${file.name}`);
                showToast("已复用本地离线包", "success");
            }
        }
    }
    let pendingFiles = [];
    if (offlinePick) {
        if (!uploadResult) {
            // 逐个压缩包传输，xlsx 排在最后，后端据此区分「压缩包 / 设备配置清单」。
            pendingFiles = offlinePick.zips
                .filter(item => !(reusedOfflineZip && item.name === reusedOfflineZip.name));
            if (offlinePick.sheet) pendingFiles.push(offlinePick.sheet);
        }
    } else {
        pendingFiles = input.files.length > 1 ? [...input.files] : [file];
    }
    if (!uploadResult && !pendingFiles.length) {
        // zip 已复用且没有 xlsx：无需传输
        uploadResult = { ok: true, result: { files: [] } };
    }
    if (!uploadResult) {
        const data = new FormData();
        const filesToSend = pendingFiles;
        for (const f of filesToSend) {
            data.append("file", f);
        }
        if (slotValue) data.set("slot", slotValue);
        setStatus("正在上传文件... 0%");
        uploadResult = await uploadWithProgress(
            `/api/files/upload?model=${encodeURIComponent(state.activeModel)}`,
            data,
            percent => setStatus(`正在上传文件... ${percent}%`),
        ).catch(error => ({ ok: false, result: { message: error.message || "上传失败" } }));
    }
    const { ok, result } = uploadResult;
    if (!ok) {
        setStatus(result.message || "上传失败。");
        return;
    }
    const uploadedFiles = Array.isArray(result.files) && result.files.length
        ? result.files
        : (result.path
            ? [{ path: result.path, name: result.display_name || result.name || result.path }]
            : []);
    let filesList = uploadedFiles.map(f => ({
        path: f.path,
        name: f.display_name || f.name || f.path,
    }));
    if (reusedOfflineZip && !filesList.some(f => offlineFileKind(f.name) === "zip")) {
        filesList = [{ path: reusedOfflineZip.path, name: reusedOfflineZip.name }, ...filesList];
    }
    if (!filesList.length) {
        setStatus("上传结果为空，请重新选择文件。");
        input.value = "";
        return;
    }
    if (state.activeModel === "offline") {
        const zips = filesList.filter(f => offlineFileKind(f.name) === "zip");
        const sheets = filesList.filter(f => offlineFileKind(f.name) === "deviceConfig");
        if (!zips.length) {
            setStatus("未收到压缩包 zip，请重新选择文件。");
            input.value = "";
            return;
        }
        const sheet = sheets[0] || null;
        state.selectedUploads.offline = {
            path: zips[0].path,
            name: zips[0].name,
            files: zips,
            deviceConfig: sheet ? sheet.path : "",
            deviceConfigName: sheet ? sheet.name : "",
        };
        renderOfflineSelection();
        // 核对日志：后端已把「xlsx 变电站名称 ↔ 每个压缩包站点」整理成行，直接写进日志面板。
        const match = result.device_match || null;
        const matchLines = Array.isArray(match?.lines) ? match.lines : [];
        const logLines = [
            `[上传] 压缩包（${zips.length} 个）：${zips.map(item => item.name).join("、")}`,
            ...(sheet ? [`[上传] 设备配置清单：${sheet.name}`] : []),
            ...matchLines,
        ];
        await publishPortalLog(logLines.join("\n"));
        const stationText = match?.station_text ? `（变电站名称：${match.station_text}）` : "";
        setStatus(sheet
            ? `已导入 ${zips.length} 个压缩包 + 设备配置清单 ${sheet.name}${stationText}`
            : `已导入 ${zips.length} 个压缩包：${zips.map(item => item.name).join("、")}`);
        showToast(sheet ? "压缩包与设备配置清单已导入" : "上传完成", "success");
        input.value = "";
        return;
    }
    state.selectedUploads[state.activeModel] = {
        path: filesList[0].path,
        name: filesList[0].name,
        files: filesList,
    };
    const label = $("#selected-file-name");
    if (label) {
        label.textContent = filesList.length > 1
            ? `${filesList[0].name} 等 ${filesList.length} 个文件`
            : filesList[0].name;
    }
    setStatus(filesList.length > 1
        ? `已上传 ${filesList.length} 个文件：${filesList.map(f => f.name).join('、')}`
        : `已上传：${filesList[0].name}`);
    showToast(filesList.length > 1 ? `已上传 ${filesList.length} 个文件` : '上传完成', 'success');
    input.value = "";
}

async function uploadTruenoModels(event) {
    const input = event.currentTarget;
    const files = [...(input.files || [])];
    if (!files.length) return;
    const uploaded = [];
    const failed = [];
    for (const file of files) {
        let result = null;
        const localPath = typeof file.path === "string" ? file.path.trim() : "";
        if (isAbsoluteLocalPath(localPath)) {
            result = await api("/api/files/local-import", {
                method: "POST",
                body: JSON.stringify({
                    model: "trueno",
                    source_path: localPath,
                    slot: "model",
                }),
            }).then(async response => ({
                ok: response.ok,
                result: await response.json().catch(() => ({})),
            })).catch(() => null);
        }
        if (!result) {
            const data = new FormData();
            data.set("file", file);
            data.set("slot", "model");
            result = await uploadWithProgress(
                "/api/files/upload?model=trueno&slot=model",
                data,
                percent => setStatus(`正在上传模型 ${file.name}... ${percent}%`),
            ).catch(error => ({
                ok: false,
                result: { message: error.message || "上传失败" },
            }));
        }
        if (result.ok) uploaded.push(result.result.display_name || file.name);
        else failed.push(`${file.name}：${result.result.message || "上传失败"}`);
    }
    input.value = "";
    state.truenoCatalog = null;
    if (uploaded.length) {
        await loadTruenoCatalog();
        setStatus(`已导入 ${uploaded.length} 个模型，可切换到自动或本地模式使用。`);
    }
    if (failed.length) {
        setStatus(`模型导入完成，失败 ${failed.length} 个：${failed.join("；")}`);
    }
}

function isAbsoluteLocalPath(value) {
    return Boolean(value) &&
        !/fakepath/i.test(value) &&
        /^(?:[A-Za-z]:[\\/]|\\\\|\/)/.test(value);
}

function readFileAsDataUrl(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ""));
        reader.onerror = () => reject(new Error("读取图片预览失败"));
        reader.readAsDataURL(file);
    });
}

function uploadWithProgress(path, data, onProgress) {
    return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", path);
        xhr.setRequestHeader("Authorization", `Bearer ${state.token}`);
        xhr.upload.addEventListener("progress", event => {
            if (!event.lengthComputable || !event.total) return;
            const percent = Math.min(100, Math.round((event.loaded / event.total) * 100));
            onProgress(percent);
        });
        xhr.upload.addEventListener("load", () => {
            // 数据已全部发到服务器，等待落盘和响应
            onProgress(100);
        });
        xhr.addEventListener("load", () => {
            if (xhr.status === 401) {
                localStorage.removeItem("portal_token");
                window.location.assign("/");
                reject(new Error("未登录"));
                return;
            }
            let result = {};
            try {
                result = xhr.responseText ? JSON.parse(xhr.responseText) : {};
            } catch (_error) {
                result = { message: xhr.responseText || "上传失败" };
            }
            if (xhr.status >= 200 && xhr.status < 300) onProgress(100);
            resolve({ ok: xhr.status >= 200 && xhr.status < 300, result });
        });
        xhr.addEventListener("error", () => reject(new Error("上传网络失败")));
        xhr.addEventListener("abort", () => reject(new Error("上传已取消")));
        xhr.send(data);
    });
}

async function startAction(actionId) {
    if (state.startingAction) return;
    state.startingAction = true;
    const input = actionInput(actionId);
    if (input === null) {
        state.startingAction = false;
        return;
    }
    try {
        if (state.activeModel === "offline") {
            const reviewLink = $("#review-link");
            if (reviewLink) {
                delete reviewLink.dataset.opened;
                reviewLink.classList.remove("visible");
                reviewLink.removeAttribute("href");
            }
        }
        if (state.activeModel === "trueno") {
            state.jobProgress = null;
            state.truenoResult = null;
            /* patch-trueno-hide-calibration-v3:
               提交推理时恢复标定框可见，使原图仍显示用户绘制的框。 */
            state.truenoCalibrationVisible = true;
            renderTruenoImage();
            renderTruenoResult();
        }
        setStatus("任务已提交。");
        const response = await api("/api/model/run", {
            method: "POST",
            body: JSON.stringify({
                model: state.activeModel,
                action: actionId,
                input,
            }),
        });
        const result = await response.json().catch(() => ({}));
        if (!response.ok) {
            setStatus(result.message || "任务提交失败。");
            return;
        }
        state.currentJob = result.job_id;
        pollJob(result.job_id);
        await refreshRunningJobs();
    } catch (_error) {
        setStatus("任务提交失败，请检查服务连接。");
    } finally {
        state.startingAction = false;
    }
}

function setupStopControls() {
    const select = $("#running-job-select");
    const button = $("#stop-job-button");
    if (!select || !button) return;
    select.addEventListener("change", () => {
        state.currentJob = select.value;
        if (select.value) pollJob(select.value);
    });
    button.addEventListener("pointerdown", startStopHold);
    button.addEventListener("pointerup", clearStopHold);
    button.addEventListener("pointerleave", clearStopHold);
    button.addEventListener("pointercancel", clearStopHold);
    button.addEventListener("click", handleStopClick);
}

function startStopHold() {
    clearStopHold();
    if (!state.runningJobs.length) return;
    state.stopHoldFired = false;
    state.stopHoldTimer = window.setTimeout(() => {
        state.stopHoldTimer = null;
        state.stopAllArmed = true;
        state.stopHoldFired = true;
        updateStopButton();
        if (state.stopArmTimer) window.clearTimeout(state.stopArmTimer);
        state.stopArmTimer = window.setTimeout(resetStopAllMode, 5000);
    }, 700);
}

function clearStopHold() {
    if (state.stopHoldTimer) {
        window.clearTimeout(state.stopHoldTimer);
        state.stopHoldTimer = null;
    }
    if (state.stopHoldFired) {
        state.suppressStopClick = true;
        state.stopHoldFired = false;
        window.setTimeout(() => {
            state.suppressStopClick = false;
        }, 0);
    }
}

function resetStopAllMode() {
    state.stopAllArmed = false;
    state.stopHoldFired = false;
    state.suppressStopClick = false;
    if (state.stopArmTimer) {
        window.clearTimeout(state.stopArmTimer);
        state.stopArmTimer = null;
    }
    updateStopButton();
}

function updateStopButton() {
    const button = $("#stop-job-button");
    if (!button) return;
    button.textContent = state.stopAllArmed ? "全部终止" : "终止";
    button.classList.toggle("danger", state.stopAllArmed);
    button.title = state.stopAllArmed ? "再次点击将终止全部运行任务" : "长按切换为全部终止";
}

async function handleStopClick() {
    clearStopHold();
    if (state.suppressStopClick) {
        state.suppressStopClick = false;
        return;
    }
    const stopAll = state.stopAllArmed;
    if (stopAll) resetStopAllMode();
    await cancelRunningJob(stopAll);
}

async function cancelRunningJob(all) {
    const select = $("#running-job-select");
    const jobId = select ? select.value : state.currentJob;
    if (!all && !jobId) {
        setStatus("没有正在运行的任务可终止。");
        return;
    }
    const response = await api("/api/job-control/cancel", {
        method: "POST",
        body: JSON.stringify({ job_id: jobId || "", all: Boolean(all) }),
    });
    const result = await response.json().catch(() => ({ message: "终止请求已发送" }));
    setStatus(result.message || "终止请求已发送。");
    await refreshRunningJobs();
    if (!all && jobId) pollJob(jobId);
    if (all && state.currentJob) pollJob(state.currentJob);
}

function actionInput(actionId) {
    if (activeModel()?.generic) {
        return genericActionInput(actionId);
    }
    if (state.activeModel === "weekly" && actionId === "generate") {
        const site = $("#weekly-site").value.trim();
        if (!site) {
            setStatus("请输入站点关键字。");
            return null;
        }
        return JSON.stringify({
            site,
            clipboard: $("#weekly-clipboard").value,
            accuracy: $("#weekly-accuracy").value,
        });
    }
    if (state.activeModel === "log") {
        const upload = state.selectedUploads.log;
        if (!upload) {
            setStatus("请先上传 txt 日志文件。");
            return null;
        }
        return upload.path;
    }
    if (state.activeModel === "offline") {
        const upload = state.selectedUploads.offline;
        if (!upload) {
            setStatus("请先上传并选择离线包 zip 文件。");
            return null;
        }
        const configSelect = $("#offline-config");
        const files = (upload.files && upload.files.length
            ? upload.files
            : [{ path: upload.path, name: upload.name }]
        ).map(item => item.path).filter(Boolean);
        if (!files.length) {
            setStatus("请先上传并选择离线包 zip 文件。");
            return null;
        }
        return JSON.stringify({
            file: files[0],
            files,
            config: configSelect ? configSelect.value : "config-3.yaml",
            device_config: upload.deviceConfig || "",
        });
    }
    if (state.activeModel === "trueno" && actionId === "infer") {
        // 已导入目录 → 走批量链路（服务端按 batch 分流），否则按单图推理
        if (state.truenoBatch) {
            return JSON.stringify({
                batch: state.truenoBatch.batch || "",
                dir: state.truenoBatch.dir || "",
                folder: "",
                inference_mode: state.truenoInferenceMode || "local",
            });
        }
        const upload = state.selectedUploads.trueno;
        const ability = state.truenoSelection?.ability || "";
        const mode = state.truenoMode || "auto";
        const model = mode === "auto" ? "" : (state.truenoSelection?.model || "");
        if (!upload) {
            setStatus("请先导入图片。");
            return null;
        }
        if (mode === "import") {
            setStatus("导入模式用于上传模型，请切换到自动或本地模式后再推理。");
            return null;
        }
        if (!ability) {
            setStatus("请先点击“选择模型”登记能力和模型。");
            return null;
        }
        if (state.truenoNeedsPointHelpers && hasUnsavedTruenoPoints()) {
            setStatus("点绘制列表已修改，请先点击“保存”再推理。");
            return null;
        }
        if (state.truenoCalibrationPoints.length) {
            setStatus("当前标定框尚未闭合，请右键闭合后再推理。");
            return null;
        }
        return JSON.stringify({
            image: upload.path,
            ability,
            model,
            mode,
            inference_mode: state.truenoInferenceMode || "local",
            calibration: state.truenoCalibrationPolygon
                ? [state.truenoCalibrationPolygon]
                : null,
            helpers: state.truenoSavedPointHelpers.length
                ? { points: state.truenoSavedPointHelpers }
                : null,
        });
    }
    return "";
}

function genericActionInput(actionId) {
    const model = activeModel();
    const uploads = state.genericUploads[state.activeModel] || {};
    for (const item of model.imports || []) {
        if (item.required && !uploads[item.id]) {
            setStatus(`请先导入：${item.name}`);
            return null;
        }
    }
    const parameters = {};
    const parameterMap = new Map((model.parameters || []).map(parameter => [parameter.id, parameter]));
    for (const id of genericVisibleParameterIds(model)) {
        const parameter = parameterMap.get(id);
        const control = document.querySelector(`[data-generic-parameter="${cssEscape(id)}"]`);
        if (!parameter || !control) continue;
        const type = String(parameter.parameter_type || "text").toLowerCase();
        if (type === "checkbox") {
            parameters[id] = control.checked;
        } else if (type === "multi_select") {
            parameters[id] = [...control.selectedOptions].map(option => option.value);
        } else if (type === "number") {
            const value = control.value.trim();
            if (parameter.required && !value) {
                setStatus(`请填写：${parameter.name}`);
                return null;
            }
            parameters[id] = value === "" ? null : Number(value);
        } else {
            const value = control.value.trim();
            if (parameter.required && !value) {
                setStatus(`请填写：${parameter.name}`);
                return null;
            }
            parameters[id] = value;
        }
    }
    return JSON.stringify({
        uploads: Object.fromEntries(
            Object.entries(uploads).map(([id, upload]) => [id, upload.path]),
        ),
        parameters,
        parameter_combination: Number(state.genericParameterCombination[state.activeModel]) || 0,
    });
}

async function pollJob(jobId) {
    const response = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
    if (!response.ok) {
        setStatus("读取任务状态失败。");
        return;
    }
    const job = await response.json();
    const running = ["queued", "running", "cancelling"].includes(job.status);
    state.jobProgress = running ? (job.progress || null) : null;
    if (job.model === "trueno" && job.result) {
        state.truenoResult = job.result;
        /* patch-trueno-hide-calibration-v3:
           推理完成即隐藏标定框，只保留刻度点。 */
        state.truenoCalibrationVisible = false;
        if (state.activeModel === "trueno") {
            state.truenoPanelView = "result";
        }
        renderTruenoImage();
        configureConfigBox();
    }
    if (state.currentJob === jobId) {
        setStatus(`${job.label}：${job.status}`);
        detectReviewLink(job.opened_url || job.log || "");
        rememberGeneratedFiles(job);
        if (job.model === "log" && job.result?.output_dir) {
            const link = $("#review-link");
            if (link) {
                link.href = "#";
                link.textContent = windowsClient() ? "下载表计输出目录" : "打开表计输出目录";
                link.classList.add("visible");
                link.onclick = async event => {
                    event.preventDefault();
                    if (windowsClient()) {
                        downloadDirectory(job.result.output_dir, "log");
                        setStatus("开始下载表计输出目录。");
                        return;
                    }
                    const result = await api("/api/files/open-directory", {
                        method: "POST",
                        body: JSON.stringify({
                            model: "log",
                            path: job.result.output_dir,
                        }),
                    });
                    const message = await result.json().catch(() => ({}));
                    setStatus(message.message || "已请求打开输出目录。");
                };
            }
        }
    }
    if (running && state.currentJob === jobId) {
        setTimeout(() => pollJob(jobId), 1000);
    } else {
        await refreshRunningJobs();
        await refreshFiles();
    }
}

async function refreshRunningJobs() {
    try {
        const response = await api("/api/job-control/running");
        state.runningJobs = response.ok ? await response.json() : [];
    } catch (_error) {
        state.runningJobs = [];
    }
    renderJobControls();
}

function renderJobControls() {
    const control = $("#job-control");
    const select = $("#running-job-select");
    if (!control || !select) return;
    const jobs = Array.isArray(state.runningJobs) ? state.runningJobs : [];
    control.classList.toggle("hidden", jobs.length === 0);
    if (!jobs.length) {
        select.innerHTML = "";
        resetStopAllMode();
        return;
    }

    const previous = select.value || state.currentJob || "";
    const counters = new Map();
    select.innerHTML = "";
    for (const job of jobs) {
        const name = jobActionName(job);
        const count = (counters.get(name) || 0) + 1;
        counters.set(name, count);
        const option = document.createElement("option");
        option.value = job.id;
        option.textContent = `${name}·${String(count).padStart(2, "0")}`;
        option.title = job.label || job.id;
        select.appendChild(option);
    }
    if (jobs.some(job => job.id === previous)) {
        select.value = previous;
    } else {
        select.value = jobs[0].id;
    }
    if (!state.currentJob || !jobs.some(job => job.id === state.currentJob)) {
        state.currentJob = select.value;
    }
    updateStopButton();
}

function jobActionName(job) {
    const label = String(job.label || "");
    const action = label.split("/").pop().trim();
    return action || label || job.id || "任务";
}

function rememberGeneratedFiles(job) {
    const files = Array.isArray(job.generated_files) ? job.generated_files : [];
    if (job.model === "weekly") {
        for (const file of files) {
            if (file && file.path) state.latestWeeklyFiles[file.path] = file;
        }
    }
    const isReportPath = value => {
        const normalized = String(value || "").replace(/\\/g, "/");
        return /(^|\/)output\//i.test(normalized) && /\.(md|txt)$/i.test(normalized);
    };
    const latestReport = files
        .filter(file => isReportPath(file.path))
        .sort((left, right) => Number(right.modified || 0) - Number(left.modified || 0))[0];
    if (latestReport) {
        state.latestReportPath = latestReport.path;
    }
}

function detectReviewLink(log) {
    const link = $("#review-link");
    if (!link || !log) return;
    const text = String(log);
    const embedded = text.match(/\/offline-review\?api=[^\s"'<>]+/);
    let href = "";
    if (embedded) {
        href = embedded[0];
    } else {
        const match = text.match(/https?:\/\/(?:localhost|127\.0\.0\.1|(?:\d{1,3}\.){3}\d{1,3}):\d+\/?/i);
        if (!match) return;
        let api = match[0];
        if (!api.endsWith("/")) api += "/";
        href = `/offline-review?api=${encodeURIComponent(api)}`;
    }
    link.href = href;
    link.classList.add("visible");
    link.textContent = "打开标注界面";
    if (!link.dataset.opened) {
        link.dataset.opened = "1";
        window.open(href, "_blank", "noopener,noreferrer");
    }
}

async function refreshFiles() {
    if (state.activeModel === "auth") return;
    const modelId = state.activeModel;
    const response = await api(`/api/files?model=${encodeURIComponent(modelId)}`);
    if (state.activeModel !== modelId) {
        return;
    }
    if (!response.ok) {
        state.files = [];
    } else {
        state.files = await response.json();
    }
    renderFiles();
}

function renderConfigOptions() {
    const button = $("#config-menu-button");
    const menu = $("#config-menu");
    if (!button || !menu) return;
    menu.innerHTML = "";
    const configFiles = activeConfigFiles();
    if (!configFiles.includes(state.currentConfigPath)) {
        state.currentConfigPath = configFiles[0] || "";
    }
    button.disabled = !configFiles.length;
    button.title = state.currentConfigPath || "没有可用 YAML 配置";
    button.setAttribute("aria-expanded", "false");
    menu.classList.add("hidden");
    for (const file of configFiles) {
        const option = document.createElement("button");
        option.type = "button";
        option.className = file === state.currentConfigPath ? "active" : "";
        option.textContent = file;
        option.title = file;
        option.setAttribute("role", "menuitem");
        option.addEventListener("click", async event => {
            event.stopPropagation();
            state.currentConfigPath = file;
            closeConfigMenu();
            renderConfigOptions();
            await loadConfig(file);
        });
        menu.appendChild(option);
    }
}

function toggleConfigMenu(event) {
    event.stopPropagation();
    const button = $("#config-menu-button");
    const menu = $("#config-menu");
    if (!button || !menu || button.disabled) return;
    const open = menu.classList.toggle("hidden");
    button.setAttribute("aria-expanded", String(!open));
}

function closeConfigMenu() {
    const button = $("#config-menu-button");
    const menu = $("#config-menu");
    if (!button || !menu) return;
    menu.classList.add("hidden");
    button.setAttribute("aria-expanded", "false");
}

function closeTruenoModelMenu() {
    const menu = $("#trueno-model-menu");
    if (menu) menu.classList.add("hidden");
}

function activeConfigFiles() {
    return Array.isArray(activeModel()?.config_files) ? activeModel().config_files : [];
}

function renderFiles() {
    const list = $("#file-list");
    if (!list) return;
    list.innerHTML = "";
    
    const controls = $("#file-pagination-controls");
    if (controls) {
        controls.style.display = state.activeModel === "offline" ? "flex" : "none";
    }
    
    let visibleFiles = state.files.filter(file =>
        !(file.kind === "directory" && !state.isLocalAccess)
    );

    let files = [];
    if (state.activeModel === "offline") {
        if (state.fileSearchQuery) {
            const query = state.fileSearchQuery.toLowerCase();
            visibleFiles = visibleFiles.filter(file => {
                const name = (file.display_name || file.name || file.path).toLowerCase();
                return name.includes(query);
            });
        }
        const total = visibleFiles.length;
        const totalPages = Math.max(1, Math.ceil(total / FILE_LIST_LIMIT));
        state.filePage = Math.min(Math.max(state.filePage, 0), totalPages - 1);
        
        const start = state.filePage * FILE_LIST_LIMIT;
        files = visibleFiles.slice(start, start + FILE_LIST_LIMIT);
        
        const prevBtn = $("#file-prev-btn");
        const nextBtn = $("#file-next-btn");
        if (prevBtn) prevBtn.disabled = state.filePage <= 0;
        if (nextBtn) nextBtn.disabled = state.filePage >= totalPages - 1;
    } else {
        files = visibleFiles.slice(0, FILE_LIST_LIMIT);
    }

    if (!files.length) {
        return;
    }
    for (const file of files) {
        const row = document.importNode($("#file-row-template").content, true);
        const nameButton = row.querySelector(".file-name");
        nameButton.textContent = file.display_name || file.name || file.path;
        nameButton.title = file.path;
        row.querySelector(".file-size").textContent = formatSize(file.size);
        const downloadButton = row.querySelector(".download-button");
        const openOnServer = state.isLocalAccess && !windowsClient();
        if (file.kind === "directory") {
            nameButton.textContent = `文件夹：${file.display_name || file.name || file.path}`;
            if (windowsClient()) {
                nameButton.title = `${file.path}（点击下载压缩包）`;
                nameButton.addEventListener("click", () => downloadDirectory(file.path));
                downloadButton.title = "下载压缩包";
                downloadButton.addEventListener("click", () => downloadDirectory(file.path));
            } else {
                nameButton.title = openOnServer
                    ? `${file.path}（双击使用文件管理器打开）`
                    : `${file.path}（仅服务主机本机可打开）`;
                if (openOnServer) {
                    nameButton.addEventListener("dblclick", () => openLocal(file.path));
                }
                downloadButton.disabled = true;
                downloadButton.title = "文件夹不可直接下载";
            }
        } else {
            const originalHint = file.name && file.display_name && file.name !== file.display_name
                ? `\n原名：${file.name}`
                : "";
            if (windowsClient()) {
                nameButton.title = `${file.path}（点击下载）${originalHint}`;
                nameButton.addEventListener("click", () => downloadFile(file.path));
            } else {
                nameButton.title = openOnServer
                    ? `${file.path}（点击本机打开，可下载）${originalHint}`
                    : `${file.path}（仅可下载）${originalHint}`;
                if (openOnServer) {
                    nameButton.addEventListener("click", () => openLocal(file.path));
                }
            }
            downloadButton.addEventListener("click", () => downloadFile(file.path));
        }
        list.appendChild(row);
    }
}

function bindFileControls() {
    const searchInput = $("#file-search-input");
    if (searchInput) {
        searchInput.removeEventListener("blur", handleFileSearchBlur);
        searchInput.addEventListener("blur", handleFileSearchBlur);
        searchInput.removeEventListener("keydown", handleFileSearchKeydown);
        searchInput.addEventListener("keydown", handleFileSearchKeydown);
    }
    const prevBtn = $("#file-prev-btn");
    if (prevBtn) {
        prevBtn.removeEventListener("click", handleFilePrevClick);
        prevBtn.addEventListener("click", handleFilePrevClick);
    }
    const nextBtn = $("#file-next-btn");
    if (nextBtn) {
        nextBtn.removeEventListener("click", handleFileNextClick);
        nextBtn.addEventListener("click", handleFileNextClick);
    }
}
function handleFileSearchBlur(e) {
    state.fileSearchQuery = e.target.value.trim();
    state.filePage = 0;
    renderFiles();
}
function handleFileSearchKeydown(e) {
    if (e.key === "Enter") {
        state.fileSearchQuery = e.target.value.trim();
        state.filePage = 0;
        renderFiles();
        e.target.blur();
    }
}
function handleFilePrevClick() {
    if (state.filePage > 0) {
        state.filePage--;
        renderFiles();
    }
}
function handleFileNextClick() {
    state.filePage++;
    renderFiles();
}

function logLevelRank(level) {
    const index = LOG_LEVELS.indexOf(level);
    return index < 0 ? LOG_LEVELS.indexOf("info") : index;
}

function logModuleLabel(id) {
    const model = state.models.find(item => item.id === id);
    if (model && model.name) return model.name;
    return id || "系统";
}

function visibleLogRecords() {
    const min = logLevelRank(state.logLevel || "trace");
    return state.logRecords.filter(record => logLevelRank(record.level) >= min);
}

function formatLogRecord(record) {
    const level = LOG_LEVELS.includes(record.level) ? record.level : "info";
    return `${level}  ${logModuleLabel(record.module)}  ${record.message}`;
}

function logIsAtTail() {
    const pages = Math.max(1, buildLogPages().length);
    return state.logPage >= pages - 1;
}

async function publishPortalLog(message) {
    const text = String(message || "").trim();
    if (!text) return;
    const response = await api("/api/logs", {
        method: "POST",
        body: JSON.stringify({
            module: state.activeModel || "system",
            message: text,
        }),
    });
    if (response.ok) await pullPortalLog();
}

let portalLogPulling = false;
async function pullPortalLog() {
    if (portalLogPulling) return;
    portalLogPulling = true;
    try {
        const response = await api(`/api/logs?after=${state.logSeq}`);
        if (!response.ok) return;
        const body = await response.json();
        const entries = Array.isArray(body.entries) ? body.entries : [];
        if (!entries.length) return;
        const atTail = logIsAtTail();
        for (const entry of entries) {
            state.logRecords.push(entry);
            state.logSeq = Math.max(state.logSeq, Number(entry.seq) || 0);
        }
        if (state.logRecords.length > 2000) {
            state.logRecords = state.logRecords.slice(-2000);
        }
        if (atTail) state.logPage = Number.MAX_SAFE_INTEGER;
        renderLog();
    } catch (_error) {
        // 日志拉取失败时保留已显示的记录，下一轮再试。
    } finally {
        portalLogPulling = false;
    }
}

function startPortalLog() {
    pullPortalLog();
    if (state.portalLogTimer) window.clearInterval(state.portalLogTimer);
    state.portalLogTimer = window.setInterval(pullPortalLog, 1000);
}

function renderLog() {
    renderJobProgress();
    // 进度条出现/消失会改变可见行数，这里同步一次高度变量
    applyLogDisplaySettings();
    const logPages = buildLogPages();
    const pages = Math.max(1, logPages.length);
    state.logPage = Math.min(Math.max(state.logPage, 0), pages - 1);
    const log = $("#job-log");
    const page = logPages[state.logPage] || [];
    const visible = visibleLogRecords().length;
    log.replaceChildren();
    if (!page.length) {
        log.textContent = state.logRecords.length ? "当前级别没有日志。" : "等待任务运行。";
    } else {
        for (const item of page) {
            const row = document.createElement("div");
            row.className = `log-line log-${item.level || "info"}`;
            row.textContent = item.text;
            log.appendChild(row);
        }
    }
    $("#log-page").textContent = visible ? `${state.logPage + 1}/${pages}` : "0/0";
}

/* 批量推理进度条：进度来自任务的 progress 字段（@@PROGRESS 协议），不占日志行。 */
function renderJobProgress() {
    const anchor = $("#job-log");
    if (!anchor) return;
    let bar = $("#job-progress");
    const progress = state.jobProgress;
    const total = Number(progress?.total) || 0;
    if (!progress || total <= 0) {
        if (bar) bar.remove();
        return;
    }
    if (!bar) {
        bar = document.createElement("div");
        bar.id = "job-progress";
        bar.innerHTML = `
            <div class="job-progress-track"><div class="job-progress-fill"></div></div>
            <span class="job-progress-text"></span>
        `;
        anchor.parentNode.insertBefore(bar, anchor);
    }
    const done = Math.max(0, Number(progress.done) || 0);
    const percent = Math.min(100, Math.round((done * 100) / total));
    const fill = bar.querySelector(".job-progress-fill");
    if (fill) fill.style.width = `${percent}%`;
    const text = bar.querySelector(".job-progress-text");
    if (text) {
        text.textContent = `${progress.label || "推理中"} ${done}/${total}（${percent}%）`;
    }
}

function turnLog(delta) {
    const pages = Math.max(1, buildLogPages().length);
    state.logPage = Math.min(Math.max(state.logPage + delta, 0), pages - 1);
    renderLog();
}

function buildLogPages() {
    const perPage = effectiveLogVisualLines();
    const pages = [[]];
    let visualLines = 0;
    for (const record of visibleLogRecords()) {
        const level = LOG_LEVELS.includes(record.level) ? record.level : "info";
        for (const wrapped of wrapLogLine(formatLogRecord(record))) {
            if (visualLines >= perPage) {
                pages.push([]);
                visualLines = 0;
            }
            pages[pages.length - 1].push({ level, text: wrapped });
            visualLines += 1;
        }
    }
    return pages;
}

function wrapLogLine(line) {
    const text = String(line ?? "");
    if (!text) return [""];
    const maxWidth = estimateLogWrapWidth();
    const context = logMeasureContext();
    const chunks = [];
    let current = "";
    let width = 0;
    for (const char of text) {
        const charWidth = Math.max(1, context.measureText(char).width);
        if (current && width + charWidth > maxWidth) {
            chunks.push(current);
            current = "";
            width = 0;
        }
        current += char;
        width += charWidth;
    }
    if (current || !chunks.length) chunks.push(current);
    return chunks;
}

function estimateLogWrapWidth() {
    const log = $("#job-log");
    if (!log) return 80;
    const style = window.getComputedStyle(log);
    const padding = parseFloat(style.paddingLeft || "0") + parseFloat(style.paddingRight || "0");
    return Math.max(80, log.clientWidth - padding - 24);
}

function logMeasureContext() {
    const log = $("#job-log");
    const style = log ? window.getComputedStyle(log) : null;
    const canvas = logMeasureContext.canvas || (logMeasureContext.canvas = document.createElement("canvas"));
    const context = canvas.getContext("2d");
    context.font = style?.font || "12px Arial";
    return context;
}

function configureConfigBox() {
    const box = document.querySelector(".config-box");
    if (!box) return;
    const title = $("#config-title");
    const viewSelect = $("#config-view-select");
    const actions = $("#config-actions");
    const picker = $("#config-picker");
    const editor = $("#config-editor");
    const pointPanel = $("#trueno-point-panel");
    const pointPager = $("#trueno-point-pager");
    const resultPanel = $("#trueno-result-panel");
    const message = $("#config-message");
    const isTrueno = state.activeModel === "trueno";
    const pointsAvailable = isTrueno && state.truenoNeedsPointHelpers;
    const resultAvailable = isTrueno
        && state.truenoCatalog?.points?.show_result === true;
    const showYaml = !isTrueno && shouldShowConfigBox();

    box.classList.toggle("hidden", !(isTrueno || showYaml));

    if (isTrueno) {
        const bothAvailable = pointsAvailable && resultAvailable;
        const anyAvailable = pointsAvailable || resultAvailable;
        if (!anyAvailable) {
            // 无点绘制也无结果可用：整个 config-box 不显示
            box.classList.add("hidden");
            return;
        }
        box.classList.remove("hidden");
        // 解析当前视图
        let view = state.truenoPanelView;
        if (view !== "points" && view !== "result") {
            view = resultAvailable ? "result" : "points";
        }
        if (view === "points" && !pointsAvailable) view = "result";
        if (view === "result" && !resultAvailable) view = "points";
        state.truenoPanelView = view;

        const showPoints = view === "points" && pointsAvailable;
        const showResult = view === "result" && resultAvailable;

        if (title) {
            title.classList.toggle("hidden", bothAvailable);
            if (!bothAvailable) {
                title.textContent = showResult ? "推理结果" : "点绘制";
            }
        }
        if (viewSelect) {
            viewSelect.classList.toggle("hidden", !bothAvailable);
            if (bothAvailable) viewSelect.value = view;
        }
        if (actions) actions.classList.remove("hidden");
        if (picker) picker.classList.add("hidden");
        if ($("#config-save")) {
            $("#config-save").classList.toggle("hidden", !showPoints);
        }
        if (message) message.classList.add("hidden");

        if (editor) editor.classList.add("hidden");
        if (pointPanel) pointPanel.classList.toggle("hidden", !showPoints);
        if (pointPager) pointPager.classList.toggle("hidden", !showPoints);
        if (resultPanel) {
            resultPanel.classList.toggle(
                "hidden",
                !(showResult && state.truenoResult),
            );
        }
        if (showPoints) renderTruenoPointPanel();
        if (showResult) renderTruenoResult();
        return;
    }

    // 非 trueno
    if (title) {
        title.classList.remove("hidden");
        title.textContent = "YAML 配置";
    }
    if (viewSelect) viewSelect.classList.add("hidden");
    if (actions) actions.classList.remove("hidden");
    if (picker) picker.classList.remove("hidden");
    if ($("#config-save")) $("#config-save").classList.remove("hidden");
    if (message) message.classList.remove("hidden");
    if (editor) editor.classList.toggle("hidden", !showYaml);
    if (pointPanel) pointPanel.classList.add("hidden");
    if (pointPager) pointPager.classList.add("hidden");
    if (resultPanel) resultPanel.classList.add("hidden");

    if (showYaml) {
        renderConfigOptions();
    } else {
        if (editor) editor.value = "";
        if (message) message.textContent = "";
        state.currentConfigPath = "";
    }
}

function shouldShowConfigBox() {
    return state.role === "管理员"
        && state.activeModel !== "auth"
        && state.activeModel !== "trueno"
        && activeConfigFiles().length > 0;
}

function downloadByUrl(url, name) {
    const link = document.createElement("a");
    link.href = url;
    link.download = name || "download";
    document.body.appendChild(link);
    link.click();
    link.remove();
}

function downloadFile(path) {
    // 浏览器原生下载，避免大文件在 JS 内存中缓存。
    const url = `/api/files/download?model=${encodeURIComponent(state.activeModel)}`
        + `&path=${encodeURIComponent(path)}`
        + `&token=${encodeURIComponent(state.token)}`;
    downloadByUrl(url, path.split("/").pop() || "download");
}

function downloadDirectory(path, model) {
    const modelId = model || state.activeModel;
    const url = `/api/files/download?model=${encodeURIComponent(modelId)}`
        + `&path=${encodeURIComponent(path)}`
        + `&zip=1`
        + `&token=${encodeURIComponent(state.token)}`;
    const name = `${(path.split("/").pop() || "目录")}.zip`;
    downloadByUrl(url, name);
}

async function openLocal(path) {
    const response = await api("/api/files/open", {
        method: "POST",
        body: JSON.stringify({ model: state.activeModel, path }),
    });
    const result = await response.json().catch(() => ({ message: "打开请求已发送" }));
    setStatus(result.message || "打开请求已发送。");
}

async function loadConfig(selectedPath) {
    const modelId = state.activeModel;
    const selected = selectedPath || state.currentConfigPath || activeConfigFiles()[0] || "";
    if (!selected) {
        return;
    }
    const path = `&path=${encodeURIComponent(selected)}`;
    const response = await api(`/api/config?model=${encodeURIComponent(modelId)}${path}`);
    if (state.activeModel !== modelId) {
        return;
    }
    const editor = $("#config-editor");
    const message = $("#config-message");
    if (!response.ok) {
        editor.value = "";
        message.textContent = "该模型没有可在线编辑的 YAML 配置。";
        return;
    }
    const result = await response.json();
    state.currentConfigPath = result.path;
    editor.value = result.content;
    renderConfigOptions();
    message.textContent = `已载入：${result.path}`;
}

async function saveConfig() {
    if (!state.currentConfigPath) {
        const message = $("#config-message");
        if (message) message.textContent = "没有可保存的 YAML 配置。";
        return;
    }
    const response = await api("/api/config", {
        method: "PUT",
        body: JSON.stringify({
            model: state.activeModel,
            path: state.currentConfigPath,
            content: $("#config-editor").value,
        }),
    });
    const result = await response.json().catch(() => ({ message: "保存失败" }));
    const message = $("#config-message");
    if (message) message.textContent = result.message || "保存完成。";
}

async function copyLatestReport() {
    if (($("#weekly-clipboard")?.value || "text") === "image") {
        await copyLatestReportImage();
        return;
    }
    setStatus("正在准备图文周报...");

    // 1) 先刷新处理文件列表，从 state.files 里找周报正文。
    //    命中即返回，不再调后端扫盘接口。
    await refreshFiles().catch(() => {});
    const list = Array.isArray(state.files) ? state.files : [];
    const isReport = value => {
        const name = String(value || "").replace(/\\/g, "/").split("/").pop() || "";
        return /\.(md|txt)$/i.test(name);
    };
    const candidates = list
        .filter(file => isReport(file.path) || isReport(file.name))
        .sort((left, right) => Number(right.modified || 0) - Number(left.modified || 0));

    let markdown = "";
    let reportPath = "";
    for (const candidate of candidates) {
        const path = candidate.path || candidate.name;
        if (!path) continue;
        const response = await api(
            `/api/files/content?model=weekly&path=${encodeURIComponent(path)}`,
        ).catch(() => null);
        if (!response?.ok) continue;
        const data = await response.json().catch(() => ({}));
        if (data && data.content) {
            markdown = data.content;
            reportPath = path;
            break;
        }
    }

    // 2) 前端完全找不到时，才走后端扫盘兜底。
    if (!markdown) {
        const lookup = await api("/api/weekly/latest-report").catch(() => null);
        if (lookup?.ok) {
            const data = await lookup.json().catch(() => ({}));
            if (data && data.text) {
                markdown = data.text;
                reportPath = data.path || "周报.md";
                if (data.debug) {
                    console.log("[copyLatestReport] backend debug =", data.debug);
                }
            }
        }
    }

    if (!markdown) {
        setStatus("没有找到可复制的周报文本。");
        console.log("[copyLatestReport] state.files =",
            list.map(file => ({ name: file.name, path: file.path, kind: file.kind })));
        return;
    }
    state.latestReportPath = reportPath;
    const plainText = reportToPlainClipboardText(markdown);
    const html = await reportMarkdownToClipboardHtml(markdown, reportPath);
    const mode = await writeRichClipboard(html, plainText);
    setStatus(mode === "rich" ? "已复制图文周报，可粘贴到微信/企微。" : "已复制文字周报，图文复制被浏览器拦截。");
}

async function copyLatestReportImage() {
    const file = latestWeeklyFile(file => /_整页周报\.png$/i.test(file.path || file.name || ""));
    if (!file) {
        setStatus("没有找到整页周报图片，请先选择“整页图片”并生成周报。");
        return;
    }
    setStatus("正在准备整页周报图片...");
    const blob = await weeklyImageBlob(file.path);
    if (!blob) {
        setStatus("读取整页周报图片失败。");
        return;
    }
    const mode = await writeImageClipboard(blob, file.display_name || file.name || "整页周报图片");
    if (mode === "image") {
        setStatus("已复制整页周报图片，可粘贴到微信/企微。");
    } else if (mode === "rich") {
        setStatus("已复制整页图片内容，可粘贴到微信/企微。");
    } else {
        setStatus("浏览器未允许复制图片，请从处理文件中下载后发送。");
    }
}

function latestWeeklyFile(predicate) {
    return Object.values(state.latestWeeklyFiles)
        .filter(file => file && file.path && predicate(file))
        .sort((left, right) => Number(right.modified || 0) - Number(left.modified || 0))[0];
}

function reportToPlainClipboardText(markdown) {
    const imagePattern = /^!\[(.*?)\]\((.*?)\)\s*$/;
    return String(markdown || "")
        .split(/\r?\n/)
        .map(line => {
            const match = imagePattern.exec(line.trim());
            if (!match) return line;
            const alt = (match[1] || "整体准确率明细").trim() || "整体准确率明细";
            return `[${alt}图片]`;
        })
        .join("\n");
}

async function reportMarkdownToClipboardHtml(markdown, reportPath) {
    const parts = [];
    const imagePattern = /^!\[(.*?)\]\((.*?)\)\s*$/;
    for (const line of String(markdown || "").split(/\r?\n/)) {
        const trimmed = line.trim();
        const imageMatch = imagePattern.exec(trimmed);
        if (imageMatch) {
            const alt = (imageMatch[1] || "表格图片").trim() || "表格图片";
            const assetPath = resolveWeeklyAssetPath(reportPath, imageMatch[2]);
            const dataUri = assetPath ? await weeklyImageDataUri(assetPath) : "";
            if (dataUri) {
                parts.push(`<div style="margin:8px 0 14px;"><img alt="${escapeHtml(alt)}" src="${dataUri}" style="max-width:100%;height:auto;display:block;"></div>`);
            } else {
                parts.push(`<div style="margin:6px 0;color:#555;">[${escapeHtml(alt)}图片]</div>`);
            }
            continue;
        }
        if (!trimmed) {
            parts.push("<br>");
            continue;
        }
        if (trimmed.startsWith("#")) {
            const level = Math.min(3, trimmed.length - trimmed.replace(/^#+/, "").length);
            const text = trimmed.slice(level).trim() || trimmed;
            parts.push(`<h${level} style="margin:8px 0 6px;font-size:${level === 1 ? 18 : 16}px;line-height:1.45;">${escapeHtml(text)}</h${level}>`);
            continue;
        }
        parts.push(`<div style="margin:0 0 6px;white-space:pre-wrap;">${escapeHtml(line)}</div>`);
    }
    return `<div style="font-family:'Microsoft YaHei',Arial,sans-serif;font-size:14px;line-height:1.55;color:#000;background:#fff;">${parts.join("\n")}</div>`;
}

function resolveWeeklyAssetPath(reportPath, rawPath) {
    const value = String(rawPath || "").trim().replace(/^['"]|['"]$/g, "");
    if (!value || /^data:/i.test(value) || /^https?:\/\//i.test(value)) return value;
    const withoutQuery = value.split(/[?#]/)[0];
    const normalized = withoutQuery.replace(/\\/g, "/");
    if (/^[a-zA-Z]:\//.test(normalized) || normalized.startsWith("/")) {
        const name = basenameOfPath(normalized);
        return findWeeklyGeneratedPathByName(name);
    }
    return normalizePortalPath(`${dirnameOfPath(reportPath)}/${normalized}`);
}

function findWeeklyGeneratedPathByName(name) {
    if (!name) return "";
    const target = name.toLowerCase();
    return Object.keys(state.latestWeeklyFiles).find(path => basenameOfPath(path).toLowerCase() === target) || "";
}

function dirnameOfPath(path) {
    const normalized = String(path || "").replace(/\\/g, "/");
    const index = normalized.lastIndexOf("/");
    return index >= 0 ? normalized.slice(0, index) : "";
}

function basenameOfPath(path) {
    const normalized = String(path || "").replace(/\\/g, "/");
    const clean = normalized.split(/[?#]/)[0];
    const index = clean.lastIndexOf("/");
    return index >= 0 ? clean.slice(index + 1) : clean;
}

function normalizePortalPath(path) {
    const parts = [];
    for (const part of String(path || "").replace(/\\/g, "/").split("/")) {
        if (!part || part === ".") continue;
        if (part === "..") {
            parts.pop();
            continue;
        }
        parts.push(part);
    }
    return parts.join("/");
}

async function weeklyImageDataUri(path) {
    if (/^data:/i.test(path) || /^https?:\/\//i.test(path)) return path;
    const blob = await weeklyImageBlob(path);
    return blob ? blobToDataUri(blob) : "";
}

async function weeklyImageBlob(path) {
    const response = await api(`/api/files/download?model=weekly&path=${encodeURIComponent(path)}`);
    if (!response.ok) return null;
    const blob = await response.blob();
    if (!blob.type.startsWith("image/")) return null;
    return blob;
}

function blobToDataUri(blob) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ""));
        reader.onerror = () => reject(reader.error || new Error("图片编码失败"));
        reader.readAsDataURL(blob);
    });
}

async function writeRichClipboard(html, plainText) {
    if (navigator.clipboard && window.ClipboardItem) {
        try {
            const item = new ClipboardItem({
                "text/html": new Blob([html], { type: "text/html;charset=utf-8" }),
                "text/plain": new Blob([plainText], { type: "text/plain;charset=utf-8" }),
            });
            await navigator.clipboard.write([item]);
            return "rich";
        } catch (_error) {
            // LAN HTTP pages may not get async clipboard permission; fall back to selection copy.
        }
    }
    if (copyHtmlBySelection(html)) return "rich";
    if (navigator.clipboard) {
        await navigator.clipboard.writeText(plainText);
        return "text";
    }
    copyTextBySelection(plainText);
    return "text";
}

async function writeImageClipboard(blob, alt) {
    const imageType = blob.type || "image/png";
    if (navigator.clipboard && window.ClipboardItem) {
        try {
            await navigator.clipboard.write([new ClipboardItem({ [imageType]: blob })]);
            return "image";
        } catch (_error) {
            // Some browsers allow HTML copy but block direct image clipboard writes.
        }
    }
    const dataUri = await blobToDataUri(blob).catch(() => "");
    if (dataUri && copyHtmlBySelection(`<img alt="${escapeHtml(alt)}" src="${dataUri}" style="max-width:100%;height:auto;display:block;">`)) {
        return "rich";
    }
    return "none";
}

function copyHtmlBySelection(html) {
    const container = document.createElement("div");
    container.contentEditable = "true";
    container.style.position = "fixed";
    container.style.left = "-10000px";
    container.style.top = "0";
    container.style.width = "900px";
    container.innerHTML = html;
    document.body.appendChild(container);
    const range = document.createRange();
    range.selectNodeContents(container);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    let ok = false;
    try {
        ok = document.execCommand("copy");
    } catch (_error) {
        ok = false;
    }
    selection.removeAllRanges();
    container.remove();
    return ok;
}

function copyTextBySelection(text) {
    const textarea = document.createElement("textarea");
    textarea.value = text;
    textarea.style.position = "fixed";
    textarea.style.left = "-10000px";
    document.body.appendChild(textarea);
    textarea.focus();
    textarea.select();
    try {
        document.execCommand("copy");
    } catch (_error) {}
    textarea.remove();
}

function escapeHtml(value) {
    return String(value)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

async function createCode() {
    const role = $("#code-role").value;
    const response = await api("/api/admin/codes", {
        method: "POST",
        body: JSON.stringify({ role }),
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) {
        setStatus(result.message || "创建授权码失败。");
        return;
    }
    await navigator.clipboard.writeText(result.code).catch(() => {});
    setStatus(`已创建并复制授权码：${result.code}`);
    await loadCodes();
}

async function loadCodes() {
    if (state.activeModel !== "auth") return;
    const modelId = state.activeModel;
    const response = await api("/api/admin/codes");
    if (state.activeModel !== modelId) {
        return;
    }
    if (!response.ok) {
        const result = await response.json().catch(() => ({ message: "读取授权码失败" }));
        setStatus(result.message || "读取授权码失败。");
        return;
    }
    state.codes = await response.json();
    renderCodes();
}

function renderCodes() {
    const list = $("#code-list");
    if (!list) return;
    list.innerHTML = "";
    if (!state.codes.length) {
        list.textContent = "暂无授权码。";
        return;
    }
    for (const code of state.codes) {
        const row = document.createElement("div");
        row.className = "code-row";
        row.innerHTML = `
            <button type="button" class="code-value" title="点击复制">${code.code}</button>
            <span>${code.role}</span>
            <span>${code.used ? "已使用" : "未使用"}</span>
            <span>${code.created_at || ""}</span>
        `;
        row.querySelector(".code-value").addEventListener("click", async () => {
            await navigator.clipboard.writeText(code.code).catch(() => {});
            setStatus(`已复制授权码：${code.code}`);
        });
        list.appendChild(row);
    }
}

async function logout() {
    window.location.assign("/features");
}

function setStatus(text) {
    const line = $("#status-line");
    if (line) line.textContent = text;
}

function showToast(text, kind = "info", duration = 2600) {
    const node = document.createElement("div");
    node.className = `app-toast ${kind}`;
    node.textContent = text;
    document.body.appendChild(node);
    requestAnimationFrame(() => node.classList.add("show"));
    window.setTimeout(() => {
        node.classList.remove("show");
        window.setTimeout(() => node.remove(), 240);
    }, duration);
}

function formatSize(value) {
    if (value < 1024) return `${value} B`;
    if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
    return `${(value / 1024 / 1024).toFixed(1)} MB`;
}

// === appended by patch-auth-view-switch ===
const ADMIN_JOBS_VISIBLE_LIMIT = 5;
const ADMIN_JOBS_CANCEL_WINDOW_MS = 3000;

function stopAdminJobsPolling() {
    if (state.adminJobsTimer) {
        window.clearInterval(state.adminJobsTimer);
        state.adminJobsTimer = null;
    }
    state.adminPendingCancel = { jobId: "", deadline: 0 };
}

function scheduleAdminJobsPolling() {
    if (state.adminJobsTimer) {
        window.clearInterval(state.adminJobsTimer);
        state.adminJobsTimer = null;
    }
    if (state.activeModel !== "auth") return;
    if (state.authPanelView !== "jobs") return;
    const seconds = Number(state.adminJobsRefreshSeconds || 0);
    if (!Number.isFinite(seconds) || seconds <= 0) return;
    state.adminJobsTimer = window.setInterval(() => {
        loadAdminJobs().catch(() => {});
    }, seconds * 1000);
}

async function loadAdminJobs() {
    if (state.activeModel !== "auth") return;
    const response = await api("/api/admin/jobs");
    if (!response.ok) {
        state.adminJobs = [];
        renderAdminJobs();
        renderAuthHint();
        return;
    }
    const data = await response.json().catch(() => ({}));
    state.adminJobs = Array.isArray(data.jobs) ? data.jobs : [];
    state.adminJobsRefreshSeconds = Number(data.refresh_seconds || 0);
    renderAdminJobs();
    renderAuthHint();
    scheduleAdminJobsPolling();
}

function adminJobPriority(job) {
    const startedAt = Number(job.started_at || 0);
    const now = Date.now() / 1000;
    const durationMinutes = startedAt > 0 ? Math.max(0, (now - startedAt) / 60) : 0;
    // 排序公式：启动时间 + 运行时长 * 30 秒
    return startedAt + durationMinutes * 30;
}

function renderAuthHint() {
    const hint = document.getElementById("auth-hint");
    if (!hint) return;
    if (state.authPanelView === "jobs") {
        const jobs = Array.isArray(state.adminJobs) ? state.adminJobs : [];
        const total = jobs.length;
        const hidden = Math.max(0, total - ADMIN_JOBS_VISIBLE_LIMIT);
        if (total === 0) {
            hint.textContent = "后台任务：暂无运行中的任务";
        } else if (hidden > 0) {
            hint.textContent = `后台任务：显示 ${ADMIN_JOBS_VISIBLE_LIMIT} 个，另有 ${hidden} 个任务运行中已隐藏`;
        } else {
            hint.textContent = `后台任务：${total} 个运行中`;
        }
    } else {
        const codes = Array.isArray(state.codes) ? state.codes : [];
        hint.textContent = codes.length
            ? `授权码：${codes.length} 个可用`
            : "授权码：暂无";
    }
}

function renderAdminJobs() {
    const list = document.getElementById("admin-job-list");
    if (!list) return;
    const jobs = Array.isArray(state.adminJobs) ? [...state.adminJobs] : [];
    jobs.sort((a, b) => {
        const pa = adminJobPriority(a);
        const pb = adminJobPriority(b);
        if (pb !== pa) return pb - pa;
        return String(a.id).localeCompare(String(b.id));
    });
    const visible = jobs.slice(0, ADMIN_JOBS_VISIBLE_LIMIT);

    list.innerHTML = "";
    if (!visible.length) {
        list.innerHTML = '<p class="hint">暂无运行中的后台任务。</p>';
        return;
    }
    const now = Date.now() / 1000;
    const pendingJobId = state.adminPendingCancel.jobId;
    const pendingActive = pendingJobId && Date.now() < state.adminPendingCancel.deadline;

    for (const job of visible) {
        const row = document.createElement("div");
        row.className = "file-row admin-job-row";
        const startedAt = Number(job.started_at || 0);
        const durationMin = startedAt > 0
            ? Math.max(0, Math.floor((now - startedAt) / 60))
            : 0;
        const statusText = ({
            queued: "排队中",
            running: "运行中",
            cancelling: "终止中",
        }[job.status] || job.status);
        const durationText = durationMin < 1 ? "< 1 min" : `${durationMin} min`;
        const isPending = pendingActive && pendingJobId === job.id;
        row.innerHTML = `
            <button type="button" class="file-name" title="${escapeHtml(job.label || "")}">${escapeHtml(job.label || "-")}</button>
            <span class="file-size admin-job-meta">
                <span class="admin-job-cell admin-job-user" title="${escapeHtml(job.username || "未知")}">${escapeHtml(job.username || "未知")}</span>
                <span class="admin-job-cell admin-job-model" title="${escapeHtml(job.model || "")}">${escapeHtml(job.model || "")}</span>
                <span class="admin-job-cell admin-job-duration">${escapeHtml(durationText)}</span>
                <span class="admin-job-cell admin-job-status" title="${escapeHtml(job.waiting_reason || "")}">${escapeHtml(statusText)}</span>
            </span>
            <button type="button" class="download-button admin-job-cancel ${isPending ? "danger" : ""}" data-job-id="${escapeHtml(job.id)}">
                ${isPending ? "确认终止" : "终止"}
            </button>
        `;
        row.querySelector(".admin-job-cancel").addEventListener("click", () => {
            handleAdminJobCancel(job.id);
        });
        list.appendChild(row);
    }
}

function handleAdminJobCancel(jobId) {
    const now = Date.now();
    const pending = state.adminPendingCancel;
    if (pending.jobId === jobId && now < pending.deadline) {
        state.adminPendingCancel = { jobId: "", deadline: 0 };
        cancelAdminJob(jobId).catch(error => {
            const hint = document.getElementById("auth-hint");
            if (hint) hint.textContent = `终止失败：${error.message || "未知错误"}`;
        });
        return;
    }
    state.adminPendingCancel = {
        jobId,
        deadline: now + ADMIN_JOBS_CANCEL_WINDOW_MS,
    };
    renderAdminJobs();
    window.setTimeout(() => {
        const current = state.adminPendingCancel;
        if (current.jobId === jobId && Date.now() >= current.deadline) {
            state.adminPendingCancel = { jobId: "", deadline: 0 };
            renderAdminJobs();
        }
    }, ADMIN_JOBS_CANCEL_WINDOW_MS + 50);
}

async function cancelAdminJob(jobId) {
    const response = await api("/api/admin/jobs/cancel", {
        method: "POST",
        body: JSON.stringify({ job_id: jobId }),
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) {
        throw new Error(result.message || "终止失败");
    }
    await loadAdminJobs().catch(() => {});
}

// === AI MCP UI bridge ===
// 页面把只读状态快照上报给本机 MCP 服务，并消费语义动作队列；
// 不暴露像素级点击，系统原生目录选择仍保留用户手势要求。
let aiUiActionCursor = 0;

function setAgentBadge(active, text) {
    const badge = $("#agent-badge");
    if (!badge) return;
    badge.classList.remove("hidden");
    badge.classList.toggle("active", Boolean(active));
    const label = $("#agent-badge-text");
    if (label) label.textContent = text || "agent代理";
}

function collectAiUiState() {
    const model = activeModel();
    return {
        activeModel: state.activeModel,
        modelId: model ? model.id : "",
        modelName: model ? model.name || model.label || model.id : "",
        status: $("#status-line") ? $("#status-line").textContent : "",
        truenoMode: state.truenoMode,
        truenoInferenceMode: state.truenoInferenceMode,
        batchRoot: state.truenoBatch ? state.truenoBatch.rootPath || "" : "",
        batchFolders: state.truenoBatch && Array.isArray(state.truenoBatch.folders)
            ? state.truenoBatch.folders.map(folder => folder.folder || "")
            : [],
        currentJob: state.currentJob ? {
            id: state.currentJob.id,
            status: state.currentJob.status,
            label: state.currentJob.label,
        } : null,
        runningJobs: Array.isArray(state.runningJobs)
            ? state.runningJobs.map(job => ({
                id: job.id,
                status: job.status,
                label: job.label,
                model: job.model,
            }))
            : [],
        localAccess: state.isLocalAccess,
        at: Date.now(),
    };
}

async function postAiUiState() {
    try {
        const response = await api("/api/ai/ui-state", {
            method: "POST",
            body: JSON.stringify(collectAiUiState()),
        });
        if (!response.ok) return;
    } catch (error) {
        // 状态上报失败不影响页面主流程。
    }
}

async function executeAiUiAction(action) {
    const args = action.args && typeof action.args === "object" ? action.args : {};
    setAgentBadge(true, `agent代理 · ${action.action}`);
    try {
        switch (action.action) {
            case "setStatus":
                setStatus(String(args.text || args.status || ""));
                return;
            case "selectModel":
                await selectModel(String(args.modelId || args.model || ""));
                return;
            case "startAction":
                await startAction(String(args.actionId || args.id || "infer"));
                return;
            case "stopAllJobs": {
                const response = await api("/api/job-control/cancel", {
                    method: "POST",
                    body: JSON.stringify({ all: true }),
                });
                if (!response.ok) throw new Error("终止任务失败");
                await refreshRunningJobs();
                return;
            }
            case "openFolder": {
                const model = String(args.model || "log");
                const path = String(args.path || "");
                if (windowsClient()) {
                    downloadDirectory(path, model);
                    setStatus("开始下载目录压缩包。");
                    return;
                }
                const response = await api("/api/files/open-directory", {
                    method: "POST",
                    body: JSON.stringify({ model, path }),
                });
                if (!response.ok) throw new Error("打开目录失败");
                return;
            }
            case "pickTruenoDirectory":
                setStatus("AI 请求选择目录：请在系统对话框中确认目标目录。");
                await pickTruenoDirectory();
                return;
            case "openReviewLink": {
                // 正常按用户可见路径打开标注页面：点击「打开标注界面」链接。
                const link = $("#review-link");
                if (!link || !link.classList.contains("visible") || !link.href) {
                    throw new Error("标注界面尚未就绪，请先启动模式 1/2 任务");
                }
                state.reviewWindow = window.open(link.href, "algorithmweb-review");
                if (!state.reviewWindow) throw new Error("浏览器阻止了标注页面弹窗");
                setStatus("Agent 已打开标注界面，准备逐个检查。");
                return;
            }
            case "reviewStep": {
                // 通过 postMessage 驱动标注页的「上一张/下一张」，等同用户点击按钮。
                const win = state.reviewWindow || window.open("", "algorithmweb-review");
                if (!win) throw new Error("请先执行 openReviewLink");
                const direction = args.direction === "prev" ? "prev" : "next";
                const count = Math.max(1, Number(args.count || 1));
                win.postMessage({ type: "algorithmweb-agent-step", direction, count }, "*");
                setStatus(`Agent 逐个检查：${direction === "next" ? "下一张" : "上一张"} × ${count}`);
                return;
            }
            default:
                throw new Error(`未知的 AI 页面动作：${action.action}`);
        }
    } finally {
        window.setTimeout(() => setAgentBadge(false, "agent代理"), 5000);
    }
}

async function pollAiUiActions() {
    try {
        const response = await api(`/api/ai/ui-actions?after=${aiUiActionCursor}`);
        if (!response.ok) return;
        const result = await response.json();
        const actions = Array.isArray(result.actions) ? result.actions : [];
        for (const action of actions) {
            aiUiActionCursor = Math.max(aiUiActionCursor, Number(action.seq || 0));
            try {
                await executeAiUiAction(action);
                await postAiUiState();
            } catch (error) {
                setStatus(`AI 页面动作失败：${error.message || "未知错误"}`);
            }
        }
    } catch (error) {
        // 动作轮询失败不影响页面主流程。
    }
}

function startAiUiBridge() {
    if (window.__aiUiBridgeStarted) return;
    window.__aiUiBridgeStarted = true;
    window.__AI_UI_BRIDGE__ = {
        collectState: collectAiUiState,
        postState: postAiUiState,
        pollActions: pollAiUiActions,
        setAgentBadge,
    };
    setAgentBadge(false, "agent代理");
    postAiUiState();
    window.setInterval(postAiUiState, 1500);
    window.setInterval(pollAiUiActions, 800);
}
