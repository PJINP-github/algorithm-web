use std::{
    collections::HashMap,
    fs,
    path::{Path, PathBuf},
};

#[derive(Clone, Debug, serde::Deserialize)]
pub struct AuthorityConfig {
    #[serde(rename = "Feature_Tab_Visibility", default)]
    feature_tab_visibility: HashMap<String, HashMap<String, bool>>,
    #[serde(rename = "Feature_File_Display", default)]
    feature_file_display: HashMap<String, Vec<String>>,
    #[serde(rename = "Log_Display", default)]
    log_display: LogDisplayConfig,
    #[serde(rename = "Log_Filter", default)]
    log_filter: LogFilterConfig,
    #[serde(rename = "Browser_Path", default)]
    browser_path: Option<BrowserPathConfig>,
    #[serde(rename = "Browser_User_Data_Dir", default)]
    browser_user_data_dir: Option<BrowserPathConfig>,
    #[serde(default = "default_rows_downloaded_file_algorithm")]
    rows_downloaded_file_algorithm: usize,
    #[serde(rename = "Document_display", default)]
    document_display: Vec<DocumentDisplay>,
    #[serde(rename = "File_Description", default)]
    file_description: FileDescriptionConfig,
    #[serde(rename = "Tab_content", default)]
    tab_content: Vec<GenericTabConfig>,
    #[serde(rename = "Concurrency", default)]
    concurrency: ConcurrencyConfig,
    #[serde(rename = "Session", default)]
    session: SessionConfig,
    #[serde(rename = "Browser_Quota", default)]
    browser_quota: BrowserQuotaConfig,
    #[serde(rename = "Job_Retention", default)]
    job_retention: JobRetentionConfig,
    #[serde(rename = "Artifact_Retention", default)]
    artifact_retention: ArtifactRetentionConfig,
    #[serde(rename = "Package_Validation", default)]
    package_validation: PackageValidationConfig,
    #[serde(rename = "Trueno_Points", default)]
    trueno_points: TruenoPointConfig,
    #[serde(rename = "Weekly_Summary_Owner_Map", default)]
    weekly_summary_owner_map: HashMap<String, String>,
    #[serde(rename = "User_Theme_Map", default)]
    user_theme_map: HashMap<String, String>,

    #[serde(rename = "Theme", default)]
    theme: ThemeConfig,
    #[serde(rename = "Storage", default)]
    storage: StorageConfig,
    #[serde(rename = "File_Display_Rules", default)]
    file_display_rules: FileDisplayRulesConfig,
    #[serde(rename = "Admin_Jobs", default)]
    admin_jobs: AdminJobsConfig,
    #[serde(rename = "Topbar_Fun", default)]
    topbar_fun: TopbarFunConfig,
    #[serde(rename = "Administrator_Rights", default)]
    administrator: HashMap<String, bool>,
    #[serde(rename = "Offline_Algorithm_Config", default)]
    offline_algorithm_config: OfflineAlgorithmConfig,
    #[serde(rename = "Offline_Engine", default)]
    offline_engine: OfflineEngineConfig,
    #[serde(rename = "Workload_Record", default)]
    workload_record: WorkloadRecordConfig,
    #[serde(rename = "Network", default)]
    network: NetworkConfig,
    #[serde(rename = "Windows_Agent", default)]
    windows_agent: WindowsAgentConfig,
    #[serde(rename = "Standard_Level_1_User_Privileges", default)]
    standard_level_1: HashMap<String, bool>,
    #[serde(rename = "Standard_Level_2_User_Privileges", default)]
    standard_level_2: HashMap<String, bool>,
}

#[derive(Clone, Debug, serde::Deserialize, serde::Serialize)]
pub struct GenericTabConfig {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub description: String,
    pub model_dir: String,
    #[serde(default = "default_generic_entry")]
    pub entry: String,
    #[serde(rename = "Component_elements", default)]
    pub component_elements: GenericComponentElements,
    #[serde(default, alias = "Parameters_combinations")]
    pub parameter_combinations: Vec<Vec<String>>,
    #[serde(rename = "Log_Display", default)]
    pub log_display: bool,
    #[serde(rename = "Latest_temporal_display_file", default)]
    pub latest_temporal_display_file: Option<LatestTemporalDisplay>,
    #[serde(
        rename = "Display_imported_folder",
        default,
        alias = "display_imported_folder"
    )]
    pub display_imported_folder: bool,
}

#[derive(Clone, Debug, Default, serde::Deserialize, serde::Serialize)]
pub struct GenericComponentElements {
    #[serde(rename = "import", default, alias = "imports")]
    pub imports: Vec<GenericImport>,
    #[serde(default)]
    pub changes: Vec<GenericChange>,
    #[serde(default)]
    pub parameters: Vec<GenericParameter>,
}

#[derive(Clone, Debug, serde::Deserialize, serde::Serialize)]
pub struct GenericImport {
    pub id: String,
    pub name: String,
    #[serde(default = "default_generic_file_kind")]
    pub kind: String,
    #[serde(default)]
    pub accept: String,
    #[serde(default)]
    pub required: bool,
}

#[derive(Clone, Debug, serde::Deserialize, serde::Serialize)]
pub struct GenericChange {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub action: String,
    #[serde(default)]
    pub permission: Option<String>,
}

#[derive(Clone, Debug, serde::Deserialize, serde::Serialize)]
pub struct GenericParameter {
    pub id: String,
    pub name: String,
    #[serde(rename = "type", default = "default_generic_parameter_type")]
    pub parameter_type: String,
    #[serde(default)]
    pub options: Vec<GenericOption>,
    #[serde(default)]
    pub default: serde_json::Value,
    #[serde(default)]
    pub required: bool,
}

#[derive(Clone, Debug, serde::Deserialize, serde::Serialize)]
pub struct GenericOption {
    pub value: String,
    #[serde(default)]
    pub label: String,
}

#[derive(Clone, Debug, serde::Deserialize, serde::Serialize)]
pub struct LatestTemporalDisplay {
    #[serde(default = "default_project_base")]
    pub base: String,
    #[serde(default)]
    pub file: Option<String>,
    #[serde(default)]
    pub folder: Option<String>,
    #[serde(default)]
    pub recursive: bool,
    #[serde(default)]
    pub extensions: Vec<String>,
    #[serde(default)]
    pub display_folder: bool,
}

fn default_generic_entry() -> String {
    "portal_entry.py".to_owned()
}

fn default_generic_file_kind() -> String {
    "file".to_owned()
}

fn default_generic_parameter_type() -> String {
    "text".to_owned()
}

fn default_project_base() -> String {
    "project".to_owned()
}

#[derive(Clone, Debug, serde::Deserialize)]
pub struct ConcurrencyConfig {
    #[serde(default = "default_per_user_max_tasks")]
    pub per_user_max_tasks: usize,
    #[serde(default = "default_global_max_tasks")]
    pub global_max_tasks: usize,
    #[serde(default = "default_trueno_serial")]
    pub trueno_serial: bool,
    #[serde(default = "default_true_concurrency")]
    pub upload_multi_file: bool,
}

impl Default for ConcurrencyConfig {
    fn default() -> Self {
        Self {
            per_user_max_tasks: default_per_user_max_tasks(),
            global_max_tasks: default_global_max_tasks(),
            trueno_serial: default_trueno_serial(),
            upload_multi_file: default_true_concurrency(),
        }
    }
}

impl ConcurrencyConfig {
    pub fn per_user_max_tasks(&self) -> usize {
        self.per_user_max_tasks.clamp(1, 64)
    }
    pub fn global_max_tasks(&self) -> usize {
        self.global_max_tasks.clamp(1, 256)
    }
    pub fn trueno_serial(&self) -> bool {
        self.trueno_serial
    }

    pub fn upload_multi_file(&self) -> bool {
        self.upload_multi_file
    }
}

fn default_per_user_max_tasks() -> usize {
    3
}
fn default_global_max_tasks() -> usize {
    8
}
fn default_trueno_serial() -> bool {
    true
}
fn default_true_concurrency() -> bool {
    true
}

#[derive(Clone, Debug, serde::Deserialize)]
#[serde(untagged)]
enum BrowserPathConfig {
    Single(String),
    PerModel(HashMap<String, String>),
}

const ANNOTATION_BROWSER_KEYS: &[&str] = &[
    "annotation",
    "Model-Annotation",
    "Model_Annotation",
    "Model-Annotation-tag-0.1.1+python",
];
const WEEKLY_BROWSER_KEYS: &[&str] = &[
    "weekly",
    "Weekly-Report-Print",
    "Weekly_Report_Print",
    "Weekly-Report-Print-tag-0.0.8+python",
];

#[derive(Clone, Debug, serde::Deserialize)]
pub struct DocumentDisplay {
    pub file: String,
    #[serde(default)]
    pub desc: String,
    #[serde(rename = "class", default)]
    pub category: String,
    #[serde(default)]
    pub notes: String,
}

#[derive(Clone, Debug, serde::Deserialize)]
pub struct FileDescriptionConfig {
    #[serde(default)]
    pub enabled: bool,
    #[serde(
        default = "default_file_description_page_rows",
        alias = "rows_per_page",
        alias = "line_limit"
    )]
    pub page_rows: usize,
    #[serde(default, alias = "allowed_extensions")]
    pub display_extensions: Vec<String>,
    #[serde(
        default = "default_file_description_stale_days",
        alias = "cleanup_days"
    )]
    pub stale_days: u64,
    #[serde(default = "default_file_description_recycle_bin")]
    pub recycle_bin: String,
    #[serde(default)]
    pub roots: Vec<FileDescriptionRoot>,
}

impl Default for FileDescriptionConfig {
    fn default() -> Self {
        Self {
            enabled: false,
            page_rows: default_file_description_page_rows(),
            display_extensions: Vec::new(),
            stale_days: default_file_description_stale_days(),
            recycle_bin: default_file_description_recycle_bin(),
            roots: Vec::new(),
        }
    }
}

impl FileDescriptionConfig {
    pub fn page_rows(&self) -> usize {
        self.page_rows.clamp(1, 500)
    }

    pub fn stale_days(&self) -> u64 {
        self.stale_days.clamp(1, 3650)
    }

    pub fn recycle_bin(&self) -> &str {
        let value = self.recycle_bin.trim();
        if value.is_empty() {
            ".portal_recycle"
        } else {
            value
        }
    }

    pub fn file_extension_allowed(&self, path: &Path) -> bool {
        if self.display_extensions.is_empty() {
            return true;
        }
        let extension = path
            .extension()
            .and_then(|value| value.to_str())
            .unwrap_or_default()
            .trim_start_matches('.')
            .to_ascii_lowercase();
        if extension.is_empty() {
            return false;
        }
        self.display_extensions.iter().any(|configured| {
            configured
                .trim()
                .trim_start_matches('.')
                .eq_ignore_ascii_case(&extension)
        })
    }
}

#[derive(Clone, Debug, serde::Deserialize)]
pub struct FileDescriptionRoot {
    pub path: String,
    #[serde(default)]
    pub desc: String,
    #[serde(default = "default_true")]
    pub recursive: bool,
}

fn default_true() -> bool {
    true
}

fn default_file_description_page_rows() -> usize {
    15
}

fn default_file_description_stale_days() -> u64 {
    15
}

fn default_file_description_recycle_bin() -> String {
    ".portal_recycle".to_owned()
}

#[derive(Clone, Debug, serde::Deserialize)]
pub struct LogDisplayConfig {
    #[serde(default = "default_log_visual_lines")]
    max_visual_lines: usize,
}

impl Default for LogDisplayConfig {
    fn default() -> Self {
        Self {
            max_visual_lines: default_log_visual_lines(),
        }
    }
}

fn default_log_visual_lines() -> usize {
    27
}

// === patch-log-filter-config ===
/// 运行日志过滤配置。
/// patterns 使用 glob 通配符（* 任意长度、? 单字符、大小写不敏感）。
/// 一条日志命中任一 pattern 即保留；always_keep_url 强制保留含 URL 的行。
#[derive(Clone, Debug, serde::Deserialize)]
pub struct LogFilterConfig {
    #[serde(default = "default_log_filter_enabled")]
    pub enabled: bool,
    #[serde(default = "default_log_filter_keep_url")]
    pub always_keep_url: bool,
    #[serde(default = "default_log_filter_patterns")]
    pub patterns: Vec<String>,
    // === patch-log-filter-per-model ===
    #[serde(default)]
    pub default_profile: String,
    #[serde(default)]
    pub profiles: HashMap<String, LogFilterProfile>,
    #[serde(default)]
    pub models: HashMap<String, String>,
}

impl Default for LogFilterConfig {
    fn default() -> Self {
        Self {
            enabled: default_log_filter_enabled(),
            always_keep_url: default_log_filter_keep_url(),
            patterns: default_log_filter_patterns(),
            // === patch-log-filter-per-model ===
            default_profile: "standard".to_owned(),
            profiles: {
                let mut map = HashMap::new();
                map.insert(
                    "standard".to_owned(),
                    LogFilterProfile {
                        mode: "whitelist".to_owned(),
                        always_keep_url: default_log_filter_keep_url(),
                        patterns: default_log_filter_patterns(),
                    },
                );
                map.insert(
                    "allow_all".to_owned(),
                    LogFilterProfile {
                        mode: "allow_all".to_owned(),
                        always_keep_url: false,
                        patterns: Vec::new(),
                    },
                );
                map
            },
            models: HashMap::new(),
        }
    }
}

fn default_log_filter_enabled() -> bool {
    true
}

fn default_log_filter_keep_url() -> bool {
    true
}

fn default_log_filter_patterns() -> Vec<String> {
    [
        // 前缀
        "[TRACE]*",
        "[DEBUG]*",
        "[INFO]*",
        "[OK]*",
        "[ERROR]*",
        "[WARN]*",
        "[FATAL]*",
        "[已保存]*",
        "[已生成]*",
        "[上传]*",
        "[推理]*",
        "[局域网Web]*",
        "[局域网临时表]*",
        "[数据源]*",
        "[剪贴板*",
        "▶*",
        "↳*",
        "✓*",
        "✗*",
        // 生命周期
        "*开始执行*",
        "*已排队*",
        "*处理完成*",
        "*任务已终止*",
        "*已被终止*",
        "*用户已取消*",
        // 调用入口
        "*调用 Python*",
        "*调用 Trueno*",
        "*通用模型：*",
        // 产出与同步
        "*同步完成*",
        "*已同步*",
        "*已生成*",
        "*已保存*",
        "*已输出*",
        "*已写入*",
        "*已导入*",
        "*推理图片已输出*",
        "*导出完成*",
        "*上传完成*",
        "*下载完成*",
        // 错误
        "*失败*",
        "*错误*",
        "*退出码*",
        "*超时*",
        "*未找到*",
        "*无法*",
        "*未实现*",
        "*Traceback*",
        "*Exception*",
        "*Error:*",
    ]
    .iter()
    .map(|s| s.to_string())
    .collect()
}

fn default_rows_downloaded_file_algorithm() -> usize {
    8
}

impl AuthorityConfig {
    pub fn load(project_root: &Path) -> Self {
        let path = project_root.join("model").join("authority.yaml");
        match fs::read_to_string(&path) {
            Ok(content) => match serde_yaml::from_str(&content) {
                Ok(config) => config,
                Err(error) => {
                    eprintln!(
                        "读取权限配置失败，使用内置权限：{}：{error}",
                        path.display()
                    );
                    Self::default_policy()
                }
            },
            Err(error) => {
                eprintln!(
                    "打开权限配置失败，使用内置权限：{}：{error}",
                    path.display()
                );
                Self::default_policy()
            }
        }
    }

    pub fn allows(&self, role: &str, permission: &str) -> bool {
        self.permissions_for_role(role)
            .and_then(|permissions| permissions.get(permission))
            .copied()
            .unwrap_or(false)
    }

    pub fn model_action(model: &str, action: &str) -> String {
        format!("model.{model}.{action}")
    }

    pub fn model_visible(&self, role: &str, model: &str) -> bool {
        let Some(role_key) = Self::role_config_key(role) else {
            return false;
        };
        let feature_key = Self::model_feature_key(model);
        if feature_key.is_none() {
            return self
                .tab_content
                .iter()
                .any(|tab| tab.id == model && self.role_feature_visible(role_key, model));
        }
        self.feature_tab_visibility
            .get(role_key)
            .and_then(|features| features.get(feature_key.unwrap()))
            .copied()
            .unwrap_or(false)
    }

    fn role_feature_visible(&self, role_key: &str, feature_key: &str) -> bool {
        self.feature_tab_visibility
            .get(role_key)
            .and_then(|features| features.get(feature_key))
            .copied()
            .unwrap_or(false)
    }

    pub fn generic_tabs(&self) -> &[GenericTabConfig] {
        &self.tab_content
    }

    pub fn generic_tab(&self, model: &str) -> Option<&GenericTabConfig> {
        self.tab_content.iter().find(|tab| tab.id == model)
    }

    pub fn generic_model_root(&self, project_root: &Path, model: &str) -> Option<PathBuf> {
        let tab = self.generic_tab(model)?;
        let normalized = tab.model_dir.trim().replace('\\', "/");
        let relative = Path::new(&normalized);
        if tab.id.trim().is_empty()
            || relative.as_os_str().is_empty()
            || relative.is_absolute()
            || relative.components().any(|component| {
                matches!(
                    component,
                    std::path::Component::ParentDir
                        | std::path::Component::RootDir
                        | std::path::Component::Prefix(_)
                )
            })
        {
            return None;
        }
        Some(project_root.join("model").join(relative))
    }

    pub fn generic_action_permission(&self, model: &str, action: &str) -> String {
        self.generic_tab(model)
            .and_then(|tab| {
                tab.component_elements
                    .changes
                    .iter()
                    .find(|change| change.id == action)
                    .and_then(|change| change.permission.clone())
            })
            .filter(|permission| !permission.trim().is_empty())
            .unwrap_or_else(|| Self::model_action(model, action))
    }

    pub fn generic_action_name(&self, model: &str, action: &str) -> Option<String> {
        self.generic_tab(model)?
            .component_elements
            .changes
            .iter()
            .find(|change| change.id == action)
            .map(|change| {
                if change.action.trim().is_empty() {
                    change.id.clone()
                } else {
                    change.action.clone()
                }
            })
    }

    pub fn generic_latest_project_paths(&self, project_root: &Path, model: &str) -> Vec<PathBuf> {
        let Some(display) = self
            .generic_tab(model)
            .and_then(|tab| tab.latest_temporal_display_file.as_ref())
        else {
            return Vec::new();
        };
        if !display.base.eq_ignore_ascii_case("project") {
            return Vec::new();
        }
        let mut paths = Vec::new();
        if let Some(file) = display.file.as_deref() {
            if let Some(path) = safe_project_relative_path(project_root, file) {
                if path.is_file() {
                    paths.push(path);
                }
            }
        }
        if let Some(folder) = display.folder.as_deref() {
            if let Some(path) = safe_project_relative_path(project_root, folder) {
                if display.display_folder && path.is_dir() {
                    paths.push(path.clone());
                }
                if let Some(latest) = latest_file_in_directory(&path, display) {
                    paths.push(latest);
                }
            }
        }
        paths
    }

    pub fn visible_file_names(&self, model: &str) -> Option<&[String]> {
        let feature_key = Self::model_feature_key(model)?;
        self.feature_file_display
            .get(feature_key)
            .filter(|names| !names.is_empty())
            .map(Vec::as_slice)
    }

    pub fn log_visual_lines(&self) -> usize {
        self.log_display.max_visual_lines.clamp(1, 200)
    }
    pub fn log_filter(&self) -> &LogFilterConfig {
        &self.log_filter
    }

    pub fn browser_path(&self, project_root: &Path, model: &str) -> Option<PathBuf> {
        Self::browser_config_path(self.browser_path.as_ref(), project_root, model)
    }

    pub fn browser_user_data_dir(&self, project_root: &Path, model: &str) -> Option<PathBuf> {
        Self::browser_config_path(self.browser_user_data_dir.as_ref(), project_root, model)
    }

    fn browser_config_path(
        config: Option<&BrowserPathConfig>,
        project_root: &Path,
        model: &str,
    ) -> Option<PathBuf> {
        let value = match config? {
            BrowserPathConfig::Single(value) => Some(value.as_str()),
            BrowserPathConfig::PerModel(paths) => {
                let aliases: &[&str] = match model {
                    "annotation" => ANNOTATION_BROWSER_KEYS,
                    "weekly" => WEEKLY_BROWSER_KEYS,
                    _ => &[],
                };
                aliases
                    .iter()
                    .find_map(|key| paths.get(*key).map(String::as_str))
                    .or_else(|| paths.get(model).map(String::as_str))
            }
        }?
        .trim();
        if value.is_empty() {
            return None;
        }
        let path = PathBuf::from(value.replace('\\', "/"));
        if path.is_absolute() {
            return None;
        }
        Some(project_root.join(path))
    }

    pub fn rows_downloaded_file_algorithm(&self) -> usize {
        self.rows_downloaded_file_algorithm.clamp(1, 200)
    }

    pub fn document_display(&self) -> &[DocumentDisplay] {
        &self.document_display
    }

    pub fn concurrency(&self) -> &ConcurrencyConfig {
        &self.concurrency
    }

    pub fn session(&self) -> &SessionConfig {
        &self.session
    }

    pub fn browser_quota(&self) -> &BrowserQuotaConfig {
        &self.browser_quota
    }

    pub fn job_retention(&self) -> &JobRetentionConfig {
        &self.job_retention
    }

    pub fn artifact_retention(&self) -> &ArtifactRetentionConfig {
        &self.artifact_retention
    }

    pub fn package_validation(&self) -> &PackageValidationConfig {
        &self.package_validation
    }

    pub fn theme(&self) -> &ThemeConfig {
        &self.theme
    }

    pub fn storage(&self) -> &StorageConfig {
        &self.storage
    }

    pub fn file_display_rules(&self) -> &FileDisplayRulesConfig {
        &self.file_display_rules
    }

    pub fn admin_jobs(&self) -> &AdminJobsConfig {
        &self.admin_jobs
    }

    pub fn topbar_fun(&self) -> &TopbarFunConfig {
        &self.topbar_fun
    }

    pub fn weekly_summary_owner(&self, username: &str) -> String {
        let key = username.trim().to_lowercase();
        self.weekly_summary_owner_map
            .get(&key)
            .cloned()
            .unwrap_or_default()
    }

    pub fn user_theme(&self, username: &str) -> Option<String> {
        let key = username.trim().to_lowercase();
        self.user_theme_map
            .get(&key)
            .map(|value| value.trim().to_lowercase())
            .filter(|value| !value.is_empty())
    }

    pub fn trueno_points(&self) -> &TruenoPointConfig {
        &self.trueno_points
    }

    pub fn file_description(&self) -> &FileDescriptionConfig {
        &self.file_description
    }

    pub fn offline_algorithm_config(&self) -> Option<&str> {
        self.offline_algorithm_config.config_file()
    }
    pub fn workload_record(&self) -> &WorkloadRecordConfig {
        &self.workload_record
    }
    pub fn offline_engine(&self) -> &OfflineEngineConfig {
        &self.offline_engine
    }

    pub fn network(&self) -> &NetworkConfig {
        &self.network
    }

    pub fn windows_agent(&self) -> &WindowsAgentConfig {
        &self.windows_agent
    }

    fn permissions_for_role(&self, role: &str) -> Option<&HashMap<String, bool>> {
        match role {
            "管理员" => Some(&self.administrator),
            "普通二级" => Some(&self.standard_level_2),
            "普通一级" => Some(&self.standard_level_1),
            _ => None,
        }
    }

    fn role_config_key(role: &str) -> Option<&'static str> {
        match role {
            "管理员" => Some("Administrator_Rights"),
            "普通二级" => Some("Standard_Level_2_User_Privileges"),
            "普通一级" => Some("Standard_Level_1_User_Privileges"),
            _ => None,
        }
    }

    fn model_feature_key(model: &str) -> Option<&'static str> {
        match model {
            "log" => Some("Log_Review"),
            "annotation" => Some("Model-Annotation"),
            "offline" => Some("Offline_Package_Organization"),
            "weekly" => Some("Weekly-Report-Print"),
            "trueno" => Some("Trueno-Inference"),
            _ => None,
        }
    }

    fn default_policy() -> Self {
        let mut common = HashMap::new();
        for permission in [
            "auth.login",
            "auth.register",
            "auth.logout",
            "workspace.view",
            "files.list",
            "files.upload",
            "files.download",
            "files.open",
            "files.content",
        ] {
            common.insert(permission.to_owned(), true);
        }

        let model_permissions = [
            "model.log.convert",
            "model.log.debug_meter",
            "model.annotation.task",
            "model.annotation.model",
            "model.annotation.sum",
            "model.annotation.sort",
            "model.annotation.summary",
            "model.offline.mode1",
            "model.offline.mode2",
            "model.offline.mode3",
            "model.offline.mode4",
            "model.offline.mode5",
            "model.weekly.refresh",
            "model.weekly.generate",
            "model.weekly.todo",
            "model.trueno.infer",
        ];

        let mut administrator = common.clone();
        for permission in model_permissions {
            administrator.insert(permission.to_owned(), true);
        }
        administrator.extend([
            ("files.description.view".to_owned(), true),
            ("files.description.delete".to_owned(), true),
            ("config.view".to_owned(), true),
            ("config.edit".to_owned(), true),
            ("view_verification_codes".to_owned(), true),
            ("get_verification_code".to_owned(), true),
        ]);

        let mut standard_level_2 = common.clone();
        for permission in model_permissions {
            standard_level_2.insert(permission.to_owned(), true);
        }
        standard_level_2.extend([
            ("files.description.view".to_owned(), false),
            ("files.description.delete".to_owned(), false),
        ]);

        let mut standard_level_1 = common;
        standard_level_1.insert("model.log.convert".to_owned(), true);
        standard_level_1.insert("model.trueno.infer".to_owned(), false);

        let mut feature_tab_visibility = HashMap::new();
        feature_tab_visibility.insert(
            "Administrator_Rights".to_owned(),
            HashMap::from([
                ("Log_Review".to_owned(), true),
                ("Model-Annotation".to_owned(), true),
                ("Offline_Package_Organization".to_owned(), true),
                ("Weekly-Report-Print".to_owned(), true),
                ("Trueno-Inference".to_owned(), true),
            ]),
        );
        feature_tab_visibility.insert(
            "Standard_Level_1_User_Privileges".to_owned(),
            HashMap::from([
                ("Log_Review".to_owned(), true),
                ("Model-Annotation".to_owned(), false),
                ("Offline_Package_Organization".to_owned(), false),
                ("Weekly-Report-Print".to_owned(), false),
                ("Trueno-Inference".to_owned(), false),
            ]),
        );
        feature_tab_visibility.insert(
            "Standard_Level_2_User_Privileges".to_owned(),
            HashMap::from([
                ("Log_Review".to_owned(), true),
                ("Model-Annotation".to_owned(), true),
                ("Offline_Package_Organization".to_owned(), true),
                ("Weekly-Report-Print".to_owned(), true),
                ("Trueno-Inference".to_owned(), true),
            ]),
        );

        let feature_file_display = HashMap::from([
            (
                "Model-Annotation".to_owned(),
                vec![
                    "数字-9-模型标注训练清单.xlsx".to_owned(),
                    "数字-1-标注任务明细.txt".to_owned(),
                    "数字-4-模型训练记录.txt".to_owned(),
                    "数字-0-h模式历史学习.json".to_owned(),
                ],
            ),
            (
                "Weekly-Report-Print".to_owned(),
                vec![
                    "old.xlsx".to_owned(),
                    "result-2.xlsx".to_owned(),
                    "upload-2.xlsx".to_owned(),
                ],
            ),
        ]);

        Self {
            feature_tab_visibility,
            feature_file_display,
            log_display: LogDisplayConfig::default(),
            log_filter: LogFilterConfig::default(),
            browser_path: None,
            browser_user_data_dir: None,
            rows_downloaded_file_algorithm: default_rows_downloaded_file_algorithm(),
            document_display: Vec::new(),
            file_description: FileDescriptionConfig::default(),
            tab_content: Vec::new(),
            concurrency: ConcurrencyConfig::default(),
            session: SessionConfig::default(),
            browser_quota: BrowserQuotaConfig::default(),
            job_retention: JobRetentionConfig::default(),
            artifact_retention: ArtifactRetentionConfig::default(),
            package_validation: PackageValidationConfig::default(),
            theme: ThemeConfig::default(),
            storage: StorageConfig::default(),
            file_display_rules: FileDisplayRulesConfig::default(),
            admin_jobs: AdminJobsConfig::default(),
            topbar_fun: TopbarFunConfig::default(),
            user_theme_map: HashMap::new(),
            weekly_summary_owner_map: HashMap::new(),
            trueno_points: TruenoPointConfig::default(),
            offline_algorithm_config: OfflineAlgorithmConfig::default(),
            offline_engine: OfflineEngineConfig::default(),
            workload_record: WorkloadRecordConfig::default(),
            network: NetworkConfig::default(),
            windows_agent: WindowsAgentConfig::default(),
            administrator,
            standard_level_1,
            standard_level_2,
        }
    }
}

fn safe_project_relative_path(project_root: &Path, value: &str) -> Option<PathBuf> {
    let normalized = value.trim().replace('\\', "/");
    let relative = Path::new(&normalized);
    if value.trim().is_empty()
        || relative.is_absolute()
        || relative.components().any(|component| {
            matches!(
                component,
                std::path::Component::ParentDir
                    | std::path::Component::RootDir
                    | std::path::Component::Prefix(_)
            )
        })
    {
        return None;
    }
    Some(project_root.join(relative))
}

fn latest_extension_allowed(display: &LatestTemporalDisplay, path: &Path) -> bool {
    if display.extensions.is_empty() {
        return true;
    }
    let extension = path
        .extension()
        .and_then(|value| value.to_str())
        .unwrap_or_default();
    display.extensions.iter().any(|item| {
        item.trim()
            .trim_start_matches('.')
            .eq_ignore_ascii_case(extension)
    })
}

fn latest_file_in_directory(path: &Path, display: &LatestTemporalDisplay) -> Option<PathBuf> {
    let mut candidates = Vec::new();
    collect_latest_candidates(path, display.recursive, display, &mut candidates);
    candidates.sort_by_key(|candidate| {
        fs::metadata(candidate)
            .and_then(|metadata| metadata.modified())
            .unwrap_or(std::time::UNIX_EPOCH)
    });
    candidates.pop()
}

fn collect_latest_candidates(
    path: &Path,
    recursive: bool,
    display: &LatestTemporalDisplay,
    output: &mut Vec<PathBuf>,
) {
    let Ok(entries) = fs::read_dir(path) else {
        return;
    };
    for entry in entries.flatten() {
        let candidate = entry.path();
        if candidate.is_file() && latest_extension_allowed(display, &candidate) {
            output.push(candidate);
        } else if recursive && candidate.is_dir() {
            collect_latest_candidates(&candidate, recursive, display, output);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::AuthorityConfig;

    #[test]
    fn default_policy_matches_current_roles() {
        let policy = AuthorityConfig::default_policy();
        assert!(policy.allows("管理员", "get_verification_code"));
        assert!(policy.allows("管理员", "model.weekly.generate"));
        assert!(policy.allows("普通二级", "model.annotation.model"));
        assert!(policy.allows("普通一级", "model.log.convert"));
        assert!(!policy.allows("普通一级", "model.weekly.generate"));
        assert!(!policy.allows("普通二级", "config.edit"));
        assert!(policy.model_visible("管理员", "weekly"));
        assert!(policy.model_visible("普通二级", "offline"));
        assert!(policy.model_visible("普通一级", "log"));
        assert!(!policy.model_visible("普通一级", "weekly"));
        assert_eq!(
            policy.visible_file_names("weekly").unwrap(),
            ["old.xlsx", "result-2.xlsx", "upload-2.xlsx"]
        );
        assert_eq!(policy.log_visual_lines(), 27);
        assert_eq!(policy.rows_downloaded_file_algorithm(), 8);
    }

    #[test]
    fn repository_yaml_is_loaded() {
        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"));
        let policy = AuthorityConfig::load(&root);
        assert!(policy.allows("管理员", "get_verification_code"));
        assert!(!policy.allows("普通一级", "get_verification_code"));
        assert!(policy.model_visible("管理员", "annotation"));
        assert!(!policy.model_visible("普通一级", "annotation"));
        assert!(
            policy
                .visible_file_names("annotation")
                .unwrap()
                .iter()
                .any(|name| name == "数字-9-模型标注训练清单.xlsx")
        );
        let image_tab = policy
            .generic_tab("image_filtering")
            .expect("image generic tab should be loaded");
        assert_eq!(image_tab.entry, "portal_entry.py");
        assert_eq!(
            policy.generic_action_name("image_filtering", "group_and_clean"),
            Some("group_and_clean".to_owned())
        );
        assert!(policy.model_visible("管理员", "image_filtering"));
        assert!(!policy.model_visible("普通一级", "image_filtering"));
        assert_eq!(policy.log_visual_lines(), 19);
        assert_eq!(policy.rows_downloaded_file_algorithm(), 8);
    }

    #[test]
    fn downloaded_file_rows_default_to_eight() {
        let policy: AuthorityConfig = serde_yaml::from_str("").expect("empty config is valid");
        assert_eq!(policy.rows_downloaded_file_algorithm(), 8);
    }

    #[test]
    fn file_description_config_has_cleanup_defaults_and_filters_extensions() {
        let policy: AuthorityConfig = serde_yaml::from_str("").expect("empty config is valid");
        let config = policy.file_description();
        assert_eq!(config.page_rows(), 15);
        assert_eq!(config.stale_days(), 15);
        assert_eq!(config.recycle_bin(), ".portal_recycle");
        assert!(config.file_extension_allowed(std::path::Path::new("a.tmp")));

        let policy: AuthorityConfig = serde_yaml::from_str(
            r#"
File_Description:
  enabled: true
  rows_per_page: 20
  allowed_extensions: [.txt, zip]
  cleanup_days: 30
"#,
        )
        .unwrap();
        let config = policy.file_description();
        assert_eq!(config.page_rows(), 20);
        assert_eq!(config.stale_days(), 30);
        assert!(config.file_extension_allowed(std::path::Path::new("a.TXT")));
        assert!(config.file_extension_allowed(std::path::Path::new("a.zip")));
        assert!(!config.file_extension_allowed(std::path::Path::new("a.png")));
    }

    #[test]
    fn browser_paths_can_be_selected_per_model() {
        let policy: AuthorityConfig = serde_yaml::from_str(
            r#"
Browser_Path:
  annotation: model/annotation/chrome.exe
  weekly: model/weekly/chrome.exe
Browser_User_Data_Dir:
  annotation: model/annotation/profile
  weekly: model/weekly/profile
"#,
        )
        .unwrap();
        assert_eq!(
            policy
                .browser_path(std::path::Path::new("project"), "annotation")
                .unwrap(),
            std::path::PathBuf::from("project/model/annotation/chrome.exe")
        );
        assert_eq!(
            policy
                .browser_path(std::path::Path::new("project"), "weekly")
                .unwrap(),
            std::path::PathBuf::from("project/model/weekly/chrome.exe")
        );
        assert_eq!(
            policy
                .browser_user_data_dir(std::path::Path::new("project"), "annotation")
                .unwrap(),
            std::path::PathBuf::from("project/model/annotation/profile")
        );
        assert_eq!(
            policy
                .browser_user_data_dir(std::path::Path::new("project"), "weekly")
                .unwrap(),
            std::path::PathBuf::from("project/model/weekly/profile")
        );
    }

    #[test]
    fn legacy_single_browser_path_is_still_supported() {
        let policy: AuthorityConfig =
            serde_yaml::from_str(r#"Browser_Path: 'shared/chrome.exe'"#).unwrap();
        assert_eq!(
            policy
                .browser_path(std::path::Path::new("project"), "annotation")
                .unwrap(),
            std::path::PathBuf::from("project/shared/chrome.exe")
        );
    }

    #[test]
    fn windows_style_browser_paths_are_normalized() {
        let policy: AuthorityConfig = serde_yaml::from_str(
            r#"
Browser_Path:
  annotation: 'model\\annotation\\chrome.exe'
Browser_User_Data_Dir:
  annotation: 'model\\annotation\\profile'
"#,
        )
        .unwrap();
        assert_eq!(
            policy
                .browser_path(std::path::Path::new("project"), "annotation")
                .unwrap(),
            std::path::PathBuf::from("project/model/annotation/chrome.exe")
        );
        assert_eq!(
            policy
                .browser_user_data_dir(std::path::Path::new("project"), "annotation")
                .unwrap(),
            std::path::PathBuf::from("project/model/annotation/profile")
        );
    }
}

// === appended by patch-quota-fix2 ===
#[derive(Clone, Debug, serde::Deserialize)]
pub struct SessionConfig {
    #[serde(default = "default_session_global_max")]
    pub global_max: usize,
    #[serde(default = "default_session_per_user_max")]
    pub per_user_max: usize,
}

impl Default for SessionConfig {
    fn default() -> Self {
        Self {
            global_max: default_session_global_max(),
            per_user_max: default_session_per_user_max(),
        }
    }
}

impl SessionConfig {
    pub fn global_max(&self) -> usize {
        self.global_max.clamp(1, 1024)
    }
    pub fn per_user_max(&self) -> usize {
        self.per_user_max.clamp(1, 64)
    }
}

fn default_session_global_max() -> usize {
    4
}
fn default_session_per_user_max() -> usize {
    1
}

#[derive(Clone, Debug, serde::Deserialize)]
pub struct BrowserQuotaConfig {
    #[serde(default = "default_browser_global_max")]
    pub global_max: usize,
    #[serde(default = "default_browser_per_user_map")]
    pub per_user: HashMap<String, usize>,
}

impl Default for BrowserQuotaConfig {
    fn default() -> Self {
        Self {
            global_max: default_browser_global_max(),
            per_user: default_browser_per_user_map(),
        }
    }
}

impl BrowserQuotaConfig {
    pub fn global_max(&self) -> usize {
        self.global_max.clamp(1, 32)
    }
    pub fn per_user_map(&self) -> HashMap<String, usize> {
        self.per_user.clone()
    }
}

fn default_browser_global_max() -> usize {
    3
}
fn default_browser_per_user_map() -> HashMap<String, usize> {
    let mut map = HashMap::new();
    map.insert("管理员".to_owned(), 5);
    map.insert("普通一级".to_owned(), 2);
    map.insert("普通二级".to_owned(), 1);
    map
}

#[derive(Clone, Debug, serde::Deserialize)]
pub struct JobRetentionConfig {
    #[serde(default = "default_per_user_finished_max")]
    pub per_user_finished_max: usize,
}

impl Default for JobRetentionConfig {
    fn default() -> Self {
        Self {
            per_user_finished_max: default_per_user_finished_max(),
        }
    }
}

impl JobRetentionConfig {
    pub fn per_user_finished_max(&self) -> usize {
        self.per_user_finished_max.clamp(1, 1024)
    }
}

fn default_per_user_finished_max() -> usize {
    10
}

#[derive(Clone, Debug, serde::Deserialize)]
pub struct ArtifactRetentionConfig {
    #[serde(default = "default_recycle_bin_name")]
    pub recycle_bin: String,
    #[serde(default = "default_artifact_per_user_per_model")]
    pub per_user_per_model: HashMap<String, usize>,
    #[serde(default = "default_recycle_retention_days")]
    pub recycle_retention_days: u64,
}

impl Default for ArtifactRetentionConfig {
    fn default() -> Self {
        Self {
            recycle_bin: default_recycle_bin_name(),
            per_user_per_model: default_artifact_per_user_per_model(),
            recycle_retention_days: default_recycle_retention_days(),
        }
    }
}

impl ArtifactRetentionConfig {
    pub fn recycle_bin(&self) -> &str {
        let v = self.recycle_bin.trim();
        if v.is_empty() { ".portal_recycle" } else { v }
    }
    pub fn per_user_for(&self, role: &str) -> usize {
        self.per_user_per_model
            .get(role)
            .copied()
            .unwrap_or(3)
            .clamp(1, 256)
    }
    pub fn recycle_retention_days(&self) -> u64 {
        // patch-portal-recycle-retention: 0 表示不自动清理
        self.recycle_retention_days.min(3650)
    }
}

fn default_recycle_bin_name() -> String {
    ".portal_recycle".to_owned()
}
fn default_recycle_retention_days() -> u64 {
    // patch-portal-recycle-retention: 默认保留 3 天
    3
}
fn default_artifact_per_user_per_model() -> HashMap<String, usize> {
    let mut map = HashMap::new();
    map.insert("管理员".to_owned(), 5);
    map.insert("普通一级".to_owned(), 3);
    map.insert("普通二级".to_owned(), 2);
    map
}

#[derive(Clone, Debug, serde::Deserialize)]
pub struct PackageValidationConfig {
    #[serde(default = "default_package_validation_enabled")]
    pub enabled: bool,
    #[serde(default)]
    pub rules: Vec<PackageValidationRule>,
}

impl Default for PackageValidationConfig {
    fn default() -> Self {
        Self {
            enabled: true,
            rules: Vec::new(),
        }
    }
}

fn default_package_validation_enabled() -> bool {
    true
}

#[derive(Clone, Debug, Default, serde::Deserialize)]
#[allow(dead_code)]
pub struct PackageValidationRule {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub file: String,
    #[serde(default)]
    pub field: String,
    #[serde(default)]
    pub deny_contains: Vec<String>,
    #[serde(default)]
    pub deny_equals: Vec<String>,
    #[serde(default)]
    pub deny_chars: Vec<String>,
    #[serde(default)]
    pub min_length: Option<usize>,
    #[serde(default)]
    pub max_length: Option<usize>,
    #[serde(default)]
    pub require_regex: String,
    #[serde(default)]
    pub message: String,
}

// === appended by patch-theme1 ===
#[derive(Clone, Debug, serde::Deserialize, serde::Serialize)]
pub struct ThemeConfig {
    #[serde(default = "default_theme_active")]
    pub active: String,
    #[serde(default = "default_theme_palettes")]
    pub themes: HashMap<String, ThemePalette>,
}

impl Default for ThemeConfig {
    fn default() -> Self {
        Self {
            active: default_theme_active(),
            themes: default_theme_palettes(),
        }
    }
}

impl ThemeConfig {
    pub fn active(&self) -> &str {
        self.active.trim()
    }
    #[allow(dead_code)]
    pub fn palette(&self, name: &str) -> Option<&ThemePalette> {
        self.themes.get(name)
    }
    pub fn active_palette(&self) -> ThemePalette {
        self.themes
            .get(self.active.trim())
            .cloned()
            .or_else(|| self.themes.get("violet").cloned())
            .unwrap_or_default()
    }
}

#[derive(Clone, Debug, Default, serde::Deserialize, serde::Serialize)]
pub struct ThemePalette {
    #[serde(default)]
    pub bg: String,
    #[serde(default)]
    pub bg_alt: String,
    #[serde(default)]
    pub bg_soft: String,
    #[serde(default)]
    pub focus: String,
    #[serde(default)]
    pub focus_alt: String,
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub text_dim: String,
    #[serde(default)]
    pub text_mute: String,
    #[serde(default)]
    pub line: String,
}

fn default_theme_active() -> String {
    "deep".to_owned()
}

fn default_theme_palettes() -> HashMap<String, ThemePalette> {
    let mut map = HashMap::new();
    map.insert(
        "violet".to_owned(),
        ThemePalette {
            bg: "#0b0f17".into(),
            bg_alt: "#111827".into(),
            bg_soft: "#1a2230".into(),
            focus: "#8b5cf6".into(),
            focus_alt: "#6366f1".into(),
            text: "#e8edf5".into(),
            text_dim: "#94a3b8".into(),
            text_mute: "#64748b".into(),
            line: "#2c3648".into(),
        },
    );
    map.insert(
        "gray".to_owned(),
        ThemePalette {
            bg: "#3C3C3C".into(),
            bg_alt: "#484848".into(),
            bg_soft: "#545454".into(),
            focus: "#97999D".into(),
            focus_alt: "#B8BABE".into(),
            text: "#E5E7EB".into(),
            text_dim: "#AEB5BD".into(),
            text_mute: "#8F9AA5".into(),
            line: "#555555".into(),
        },
    );
    map.insert(
        "slate".to_owned(),
        ThemePalette {
            bg: "#2E3440".into(),
            bg_alt: "#3B4252".into(),
            bg_soft: "#434C5E".into(),
            focus: "#88C0D0".into(),
            focus_alt: "#8FBCBB".into(),
            text: "#ECEFF4".into(),
            text_dim: "#D8DEE9".into(),
            text_mute: "#81A1C1".into(),
            line: "#4C566A".into(),
        },
    );
    map.insert(
        "solarized".to_owned(),
        ThemePalette {
            bg: "#002B36".into(),
            bg_alt: "#073642".into(),
            bg_soft: "#0A4A5A".into(),
            focus: "#268BD2".into(),
            focus_alt: "#2AA198".into(),
            text: "#EEE8D5".into(),
            text_dim: "#93A1A1".into(),
            text_mute: "#657B83".into(),
            line: "#09434A".into(),
        },
    );
    map.insert(
        "sepia".to_owned(),
        ThemePalette {
            bg: "#F4ECD8".into(),
            bg_alt: "#EDE4CC".into(),
            bg_soft: "#E5DCC0".into(),
            focus: "#8B6F47".into(),
            focus_alt: "#A8895C".into(),
            text: "#2A2520".into(),
            text_dim: "#6B6257".into(),
            text_mute: "#8C8275".into(),
            line: "#D4C9AA".into(),
        },
    );
    map
}

// === appended by patch-trueno-points ===
#[derive(Clone, Debug, serde::Deserialize, serde::Serialize)]
pub struct TruenoPointConfig {
    #[serde(default = "default_trueno_point_radius")]
    pub radius: f64,
    #[serde(default = "default_trueno_point_radius_ratio")]
    pub radius_ratio: f64,
    #[serde(default = "default_trueno_point_color")]
    pub color: String,
    #[serde(default = "default_trueno_point_label_color")]
    pub label_color: String,
    #[serde(default = "default_trueno_show_result")]
    pub show_result: bool,
}

impl Default for TruenoPointConfig {
    fn default() -> Self {
        Self {
            radius: default_trueno_point_radius(),
            radius_ratio: default_trueno_point_radius_ratio(),
            color: default_trueno_point_color(),
            label_color: default_trueno_point_label_color(),
            show_result: default_trueno_show_result(),
        }
    }
}

impl TruenoPointConfig {
    pub fn radius(&self) -> f64 {
        if self.radius.is_finite() && self.radius >= 0.5 {
            self.radius
        } else {
            default_trueno_point_radius()
        }
    }
    pub fn radius_ratio(&self) -> f64 {
        if self.radius_ratio.is_finite() && self.radius_ratio >= 50.0 {
            self.radius_ratio
        } else {
            default_trueno_point_radius_ratio()
        }
    }
    pub fn color(&self) -> String {
        let v = self.color.trim();
        if v.is_empty() {
            default_trueno_point_color()
        } else {
            v.to_owned()
        }
    }
    pub fn label_color(&self) -> String {
        let v = self.label_color.trim();
        if v.is_empty() {
            default_trueno_point_label_color()
        } else {
            v.to_owned()
        }
    }
}

fn default_trueno_point_radius() -> f64 {
    3.0
}
fn default_trueno_show_result() -> bool {
    true
}
fn default_trueno_point_radius_ratio() -> f64 {
    320.0
}
fn default_trueno_point_color() -> String {
    "#7dd3fc".to_owned()
}
fn default_trueno_point_label_color() -> String {
    "#ffffff".to_owned()
}

// === appended by patch-topbar-fun ===
#[derive(Clone, Debug, serde::Deserialize, serde::Serialize)]
pub struct TopbarFunConfig {
    #[serde(default = "default_topbar_fun_enabled")]
    pub enabled: bool,
    #[serde(default = "default_topbar_fun_animation")]
    pub animation: String,
}

impl Default for TopbarFunConfig {
    fn default() -> Self {
        Self {
            enabled: default_topbar_fun_enabled(),
            animation: default_topbar_fun_animation(),
        }
    }
}

fn default_topbar_fun_enabled() -> bool {
    true
}

fn default_topbar_fun_animation() -> String {
    "pelican_bike".to_owned()
}

// === appended by patch-storage-paths ===
#[derive(Clone, Debug, serde::Deserialize)]
pub struct StorageConfig {
    #[serde(default = "default_storage_import_root")]
    pub import_root: String,
    #[serde(default = "default_storage_output_root")]
    pub output_root: String,
    #[serde(default = "default_storage_import_layout")]
    pub import_layout: String,
    #[serde(default = "default_storage_output_layout")]
    pub output_layout: String,
}

impl Default for StorageConfig {
    fn default() -> Self {
        Self {
            import_root: default_storage_import_root(),
            output_root: default_storage_output_root(),
            import_layout: default_storage_import_layout(),
            output_layout: default_storage_output_layout(),
        }
    }
}

impl StorageConfig {
    pub fn import_root(&self) -> &str {
        let v = self.import_root.trim();
        if v.is_empty() { "sources/leaded" } else { v }
    }
    pub fn output_root(&self) -> &str {
        let v = self.output_root.trim();
        if v.is_empty() { "sources/produced" } else { v }
    }
    pub fn import_layout(&self) -> &str {
        let v = self.import_layout.trim();
        if v.is_empty() {
            "{model}/{user}/{upload_id}"
        } else {
            v
        }
    }
    pub fn output_layout(&self) -> &str {
        let v = self.output_layout.trim();
        if v.is_empty() {
            "{model}/{user}/{job_id}"
        } else {
            v
        }
    }
}

fn default_storage_import_root() -> String {
    "sources/leaded".to_owned()
}
fn default_storage_output_root() -> String {
    "sources/produced".to_owned()
}
fn default_storage_import_layout() -> String {
    "{model}/{user}/{upload_id}".to_owned()
}
fn default_storage_output_layout() -> String {
    "{model}/{user}/{job_id}".to_owned()
}

// === appended by patch-file-display-rules ===
#[derive(Clone, Debug, serde::Deserialize)]
pub struct FileDisplayRule {
    #[serde(default)]
    pub pattern: String,
    #[serde(default)]
    pub display: String,
}

#[derive(Clone, Debug, Default, serde::Deserialize)]
pub struct FileDisplayModelRule {
    #[serde(default)]
    pub hide: Vec<String>,
    #[serde(default)]
    pub rename: Vec<FileDisplayRule>,
}

#[derive(Clone, Debug, Default, serde::Deserialize)]
pub struct FileDisplayRulesConfig {
    #[serde(default)]
    pub common: FileDisplayModelRule,
    #[serde(default)]
    pub models: std::collections::HashMap<String, FileDisplayModelRule>,
}

// === appended by patch-admin-jobs-v2 ===
#[derive(Clone, Debug, serde::Deserialize)]
pub struct AdminJobsConfig {
    #[serde(default)]
    pub refresh_seconds: u64,
}

impl Default for AdminJobsConfig {
    fn default() -> Self {
        Self { refresh_seconds: 0 }
    }
}

// === appended by patch-offline-algorithm-config ===
#[derive(Clone, Debug, Default, serde::Deserialize)]
pub struct OfflineAlgorithmConfig {
    #[serde(default)]
    pub config_file: String,
}

// === patch-offline-engine ===
/// 离线包工具（离线审核）实现选择：python（原版）或 rust（Rust 审核服务）。
#[derive(Clone, Debug, serde::Deserialize)]
pub struct OfflineEngineConfig {
    #[serde(default = "default_offline_engine_version")]
    pub version: String,
    #[serde(default)]
    pub rust_executable: String,
}

fn default_offline_engine_version() -> String {
    "python".to_owned()
}

impl Default for OfflineEngineConfig {
    fn default() -> Self {
        Self {
            version: default_offline_engine_version(),
            rust_executable: String::new(),
        }
    }
}

impl OfflineEngineConfig {
    pub fn uses_rust(&self) -> bool {
        self.version.trim().eq_ignore_ascii_case("rust")
    }

    pub fn executable(&self) -> Option<&str> {
        let value = self.rust_executable.trim();
        (!value.is_empty()).then_some(value)
    }
}
// === /patch-offline-engine ===

impl OfflineAlgorithmConfig {
    pub fn config_file(&self) -> Option<&str> {
        let v = self.config_file.trim();
        if v.is_empty() { None } else { Some(v) }
    }
}
// === patch-workload-record ===
#[derive(Clone, Debug, serde::Deserialize)]
pub struct WorkloadRecordConfig {
    #[serde(default = "default_workload_record_enabled")]
    pub enabled: bool,
    #[serde(default = "default_workload_record_retention_days")]
    pub retention_days: u32,
}
impl Default for WorkloadRecordConfig {
    fn default() -> Self {
        Self {
            enabled: default_workload_record_enabled(),
            retention_days: default_workload_record_retention_days(),
        }
    }
}
fn default_workload_record_enabled() -> bool {
    true
}
fn default_workload_record_retention_days() -> u32 {
    21
}
// === patch-lan-toggle ===
#[derive(Clone, Debug, serde::Deserialize)]
pub struct NetworkConfig {
    #[serde(default = "default_lan_enabled")]
    pub lan_enabled: bool,
}
impl Default for NetworkConfig {
    fn default() -> Self {
        Self {
            lan_enabled: default_lan_enabled(),
        }
    }
}
fn default_lan_enabled() -> bool {
    true
}

#[derive(Clone, Debug, serde::Deserialize)]
pub struct WindowsAgentConfig {
    #[serde(default)]
    enabled: bool,
    #[serde(default)]
    base_url: String,
    #[serde(default)]
    token: String,
    #[serde(default)]
    scripts: HashMap<String, Vec<String>>,
}

impl Default for WindowsAgentConfig {
    fn default() -> Self {
        Self {
            enabled: false,
            base_url: String::new(),
            token: String::new(),
            scripts: HashMap::new(),
        }
    }
}

impl WindowsAgentConfig {
    pub fn routes_script(&self, model: &str, script: &str) -> bool {
        if !self.enabled {
            return false;
        }
        let listed = self
            .scripts
            .get(model)
            .map(|items| items.iter().any(|item| item == script))
            .unwrap_or(false);
        listed
    }

    pub fn base_url(&self) -> &str {
        self.base_url.trim().trim_end_matches('/')
    }

    pub fn token(&self) -> &str {
        self.token.trim()
    }
}

// === patch-log-filter-per-model ===
#[derive(Clone, Debug, serde::Deserialize)]
pub struct LogFilterProfile {
    #[serde(default = "default_log_filter_profile_mode")]
    pub mode: String,
    #[serde(default = "default_log_filter_keep_url")]
    pub always_keep_url: bool,
    #[serde(default)]
    pub patterns: Vec<String>,
}

fn default_log_filter_profile_mode() -> String {
    "whitelist".to_owned()
}

/// 解析后的日志过滤规则（按 model 选好 profile 之后）。
#[derive(Clone, Debug)]
pub struct ResolvedLogFilter {
    pub enabled: bool,
    pub allow_all: bool,
    pub always_keep_url: bool,
    pub patterns: Vec<String>,
}

impl LogFilterConfig {
    /// 按 model 选择要应用的过滤规则。
    /// - enabled=false       : 完全不过滤
    /// - model -> profile    : 先看 models 映射，再看 default_profile
    /// - 找不到 profile      : 回退到全局 patterns / always_keep_url（向后兼容）
    pub fn resolve(&self, model: &str) -> ResolvedLogFilter {
        if !self.enabled {
            return ResolvedLogFilter {
                enabled: false,
                allow_all: true,
                always_keep_url: false,
                patterns: Vec::new(),
            };
        }
        let profile_name = self
            .models
            .get(model)
            .map(String::as_str)
            .map(str::trim)
            .filter(|value| !value.is_empty())
            .map(str::to_owned)
            .unwrap_or_else(|| self.default_profile.trim().to_owned());
        if !profile_name.is_empty() {
            if let Some(profile) = self.profiles.get(&profile_name) {
                let allow_all = profile.mode.eq_ignore_ascii_case("allow_all")
                    || profile.mode.eq_ignore_ascii_case("all");
                return ResolvedLogFilter {
                    enabled: true,
                    allow_all,
                    always_keep_url: profile.always_keep_url,
                    patterns: profile.patterns.clone(),
                };
            }
        }
        ResolvedLogFilter {
            enabled: true,
            allow_all: false,
            always_keep_url: self.always_keep_url,
            patterns: self.patterns.clone(),
        }
    }
}
