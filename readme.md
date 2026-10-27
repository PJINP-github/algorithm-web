# AlgorithmWeb

一个面向算法模型统一调度与结果管理的本地/局域网 Web 平台。Rust 负责登录、权限、上传、任务队列与结果展示，Python 模型目录保留自己的算法与运行时，二者通过受控的 `portal_entry.py` / `portal_bridge.py` 协议解耦。

---

## 1. 项目定位

AlgorithmWeb 把多个独立的算法/工具项目（日志转换、标注、离线包整理、周报生成、Trueno 单图推理等）收敛到同一个网页入口下：

- **Rust 服务**：只做鉴权、文件隔离、任务编排、日志过滤、结果聚合与前端渲染。
- **Python 模型目录**：每个业务模型独立存在于 `model/<name>-tag-x.y.z+python/`，保留自己的依赖、入口脚本和算法代码。
- **单一配置**：所有可见性、权限、模型注册、存储路径、日志规则集中在 `model/authority.yaml`。

测试目录是 `D:\Code\18.algorithm-web`，发布目录是 `D:\AlgorithmWeb`。发布端通过 `RUST_PORTAL_PROJECT_ROOT` 固定根目录，不回写测试目录。

---

## 2. 核心特性

| 模块 | 说明 |
| --- | --- |
| 认证与授权 | 用户名/密码登录、授权码注册、三种角色（管理员 / 普通一级 / 普通二级），权限键以 `model.<id>.<action>` 命名。 |
| 固定业务标签页 | 日志转换、标注任务、离线包工具、周报主流程、Trueno 模型推理。 |
| 通用模型标签页 | 通过 `Tab_content` 配置即可挂载新模型：声明导入项、动作、参数、参数组合即可。 |
| 任务队列 | 用户级 / 全局 / 浏览器 / Trueno 串行四层并发控制；支持排队原因、日志轮转、终止（含子进程 kill）、历史任务保留上限。 |
| 文件隔离 | 每个用户的上传、产出、临时文件落在 `sources/leaded/<model>/<user>/` 与 `sources/produced/<model>/<user>/<job>/`，删除只进 `.portal_recycle`。 |
| 文件说明区 | 管理员可见，按 `File_Description.roots` 通配扫描各模型产出，支持多选、批量回收、按时间 stale 提示、占用体积汇总。 |
| 依赖区 | 按 `Document_display` 展示可下载的工具包 / 算法补丁，支持本机一键打开，支持分页（`rows_downloaded_file_algorithm`）。 |
| 处理文件显示 | 按 `Feature_File_Display` 白名单和 `File_Display_Rules`（hide / rename）做最终过滤，目录不参与。 |
| 日志过滤 | 按 model 选择 profile（`allow_all` / `whitelist`），glob 模式匹配，含 URL 强制保留，防止无关输出污染界面。 |
| Trueno 推理 | 从 `storage/model_descriptor.yaml` 读取能力、`select_cls`、`trans_cls`，支持 `local` 与 `src` 两种推理链路和标定框（多边形）辅助。 |
| 主题 | 内置 `gray / slate / solarized / sepia / violet / deep`，按用户映射或运行时切换。 |
| 发布 | `tools/publish.ps1` 提供预览、备份、复制、SHA256 校验和失败回滚；`run.bat` 启动发布端。 |

---

## 3. 技术栈

- **后端**：Rust 2021、[Axum](https://github.com/tokio-rs/axum) 0.7、Tokio、`rusqlite`（SQLite WAL）、`Maud`（编译期模板）、`rust_xlsxwriter`、`serde_json` / `serde_yaml`。
- **前端**：原生 HTML / CSS / JavaScript，无构建步骤；静态资源在路由中通过 `include_str!` 内联并通过 ETag 做条件缓存。
- **模型侧**：Python 3，各模型目录自带 `requirements.txt` 或虚拟环境；通过 `--request-file` 协议与 Rust 通信。
- **数据**：SQLite（`sources/database/todo.db`）。
- **打包**：`cargo run --release` 或 `cargo build --release` 后由 `run.bat` 启动。

---

## 4. 目录结构

```
AlgorithmWeb/
├─ Cargo.toml
├─ run.bat                      # 启动脚本（默认端口 3000）
├─ sources/
│  ├─ database/todo.db         # SQLite 主库
│  ├─ leaded/                  # 导入（按 model/user/upload_id）
│  ├─ produced/                # 产出（按 model/user/job_id）
│  ├─ temp/                    # 文件说明区"移到临时目录"目标
│  ├─ icons/users/             # 角色图标
│  ├─ images/Image_missing.jpg # 图片缺失兜底
│  └─ tools/ codes/            # 依赖区展示内容
├─ model/
│  ├─ authority.yaml           # 权限、标签页、存储、日志、主题总配置
│  ├─ Log_Review-tag-0.0.1+python/
│  ├─ Model-Annotation-tag-0.1.1+python/
│  ├─ Offline_Package_Organization-tag-0.0.12+python/
│  ├─ Weekly-Report-Print-tag-0.0.8+python/
│  ├─ trueno3_src-master-0.0.10/
│  └─ <其他通用模型>/
├─ src/
│  ├─ main.rs                  # 入口、项目根探测、监听与开浏览器
│  ├─ routes.rs                # 路由注册 + 静态资源 ETag
│  ├─ state.rs                 # AppState / JobControl / 并发信号量
│  ├─ db.rs                    # SQLite 初始化、用户与授权码迁移
│  ├─ models.rs                # 请求/响应结构
│  ├─ authority.rs             # authority.yaml 反序列化与查询封装
│  ├─ log_converter.rs         # TXT 日志 → 多 Sheet XLSX
│  ├─ handlers/
│  │  ├─ auth.rs               # 注册 / 登录 / 登出 / 会话
│  │  ├─ workspace.rs          # 任务、文件、配置、权限、Trueno、发布区…
│  │  ├─ add.rs / list.rs      # 早期 Todo 示例
│  │  └─ mod.rs
│  └─ views/
│     ├─ index/                # 登录/注册页
│     ├─ workspace/            # 主工作区
│     ├─ features/             # 依赖区、主题按钮
│     ├─ dependencies/         # 依赖下载区
│     ├─ file_description/     # 文件说明区
│     └─ theme_loader.js
├─ Document/
│  ├─ VERSION                  # 版本号（发布唯一依据）
│  ├─ AGENTS.md                # AI 编程助手行为准则
│  ├─ DEPLOYMENT.md            # 发布与隔离
│  ├─ PATCH_GUIDE.md           # 补丁机制
│  ├─ Structural_Template.md   # 通用模型目录结构模板
│  ├─ model-structure.md       # 模型目录约定
│  ├─ delelopment.md           # 历史需求说明
│  └─ questions.md             # 发布前问题清单
└─ tools/
   ├─ upload/patch-all.py      # 补丁脚本（本项目不走 Git 直接改文件）
   ├─ upload/patch-*.py        # 增量补丁
   ├─ publish.ps1 / .bat       # 发布
   ├─ codeLook/                # 代码查看工具
   └─ protect/                 # 打包 pyd 辅助
```

---

## 5. 快速开始

### 5.1 环境要求

- Windows / Linux
- Rust stable（推荐 1.75+）
- Python 3（Trueno、离线包等模型目录各自需要，具体依赖见每个模型的 `requirements.txt`）
- SQLite 无需单独安装（由 `rusqlite` 内嵌）

### 5.2 首次运行

```powershell
# 1) 编译并启动（测试目录）
cargo run --release

# 2) 或直接双击
.\run.bat
```

启动后控制台会打印：

```
工作区已启动：http://127.0.0.1:3000
局域网访问：http://<LAN_IP>:3000     # lan_enabled=true 时
```

若端口被占用，会自动尝试向后 20 个端口。

### 5.3 数据库与管理员

- 默认数据库路径：`sources/database/todo.db`，可通过环境变量 `DB_PATH` 覆盖。
- 首次启动会创建 `users`、`authorization_codes` 等表。
- 授权码清理规则：**已使用**、**创建超过 3 天**、**超出最新 3 条** 均自动删除。
- 管理员初始密码可用环境变量注入：

```powershell
$env:ADMIN_USERNAME = "admin"
$env:ADMIN_PASSWORD = "your-password"
$env:ADMIN_AUTH_CODE = "YOUR-ADMIN-CODE"
```

未显式设置时，若没有任何管理员，会插入一条 `LOCAL-ADMIN-CHANGE-ME` 管理员授权码供首次注册。

### 5.4 常用环境变量

| 变量 | 用途 |
| --- | --- |
| `RUST_PORTAL_PROJECT_ROOT` | 固定项目根（发布端强烈建议设置）。 |
| `DB_PATH` | 覆盖默认 SQLite 路径（相对项目根解析）。 |
| `PORT` | 覆盖监听端口（默认 3000）。 |
| `OPEN_BROWSER=0` | 启动时不自动打开浏览器。 |
| `PYTHON` | 强制指定 Python 解释器。 |
| `RUST_PORTAL_HEADLESS` | 浏览器自动化是否无头；Linux 无显示器时自动为 1。 |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` / `ADMIN_AUTH_CODE` | 初始化管理员。 |

---

## 6. 配置：`model/authority.yaml`

这是唯一需要关注的运行时配置。主要区块：

| 区块 | 作用 |
| --- | --- |
| `Network.lan_enabled` | 是否监听 `0.0.0.0` 并展示局域网地址。 |
| `Feature_Tab_Visibility` | 每个角色能看到哪些标签页。 |
| `Administrator_Rights` / `Standard_Level_1_User_Privileges` / `Standard_Level_2_User_Privileges` | 权限键 → `true/false`。 |
| `Tab_content` | 通用模型注册：`id`、`name`、`model_dir`、`entry`、`imports`、`changes`、`parameters`、`parameter_combinations`、`Latest_temporal_display_file` 等。 |
| `Document_display` | 依赖区文件清单（`file` 相对项目根）。 |
| `Feature_File_Display` | 处理文件显示白名单（按模型）。 |
| `File_Description` | 文件说明区：`roots`（通配）、扩展名、stale 天数、回收站。 |
| `File_Display_Rules` | 隐藏 / 改名规则（common + models）。 |
| `Log_Display.max_visual_lines` | 单页日志可见行数。 |
| `Log_Filter` | 按 model 选择 profile；`allow_all` 或 `whitelist`。 |
| `Storage` | `import_root`、`output_root`、`import_layout`、`output_layout`。 |
| `Concurrency` | 每用户/全局任务数、上传是否多文件、Trueno 是否串行。 |
| `Session` / `Browser_Quota` / `Job_Retention` / `Artifact_Retention` | 会话、浏览器、任务与产出的保留上限。 |
| `Algorithm_Order` | 模型推理能力白名单及显示顺序。 |
| `Trueno_Points` | 推理画布覆盖层的半径、颜色、是否显示结果面板。 |
| `Theme` / `User_Theme_Map` / `Topbar_Fun` | 主题与顶栏动画。 |
| `Package_Validation` | 离线包 YAML 字段校验规则。 |
| `Offline_Algorithm_Config` | 离线包算法类别配置使用的 config 文件。 |
| `Workload_Record` | 离线包工作量记录（保留天数）。 |
| `Admin_Jobs.refresh_seconds` | 授权管理页后台任务轮询间隔。 |

修改后需重启服务生效。

---

## 7. 权限模型

三种角色：

- **管理员**：拥有全部页面、文件、配置、授权码和模型执行权限。
- **普通一级**：默认仅开放日志转换相关能力与部分业务标签页。
- **普通二级**：默认开放全部业务模型，但不开放配置与授权码管理。

权限判定链：

```
Feature_Tab_Visibility[role][feature]   # 标签页可见性
        ↓
*_User_Privileges[model.<id>.<action>]  # 动作可执行性
        ↓
文件级隔离：owner_id == user.id 且路径落在当前用户产出目录
```

通用模型的权限键可用 `permission` 字段覆盖，否则默认 `model.<tab-id>.<change-id>`。

---

## 8. 模型接入

### 8.1 固定模型 vs 通用模型

- **固定模型**（log / annotation / offline / weekly / trueno）：由 `workspace.rs` 内的 `model_actions` + `execute_action` 分支硬编码，适合与 Rust 强耦合的流程。
- **通用模型**：只在 `authority.yaml` 的 `Tab_content` 中声明，通过 `portal_entry.py --request-file` 协议接入，不需要改 Rust 代码。

### 8.2 通用模型最小结构

参考 `Document/Structural_Template.md`：

```
model/<业务目录>/
  portal_entry.py     # 必须支持 --request-file
  config.yaml         # 可选
  requirements.txt    # 可选
  src/ model/         # 算法代码与权重
```

入口约定：

1. 只读取请求中的导入副本，不访问其他用户目录。
2. 输入副本在 `sources/leaded/<model>/<user>/<upload_id>/`。
3. 结果写入 `output_dir`，成功时把 JSON 写入 `result_path`（至少包含 `status`、`summary`）。
4. 日志写 stdout/stderr，每行一条可读信息。
5. 成功退出码 0，失败非 0。

请求示例（由 Rust 写入 `.portal_tmp/request.json`）：

```json
{
  "model": "stable_ascii_id",
  "action": "mode_a",
  "parameters": { "threshold": 0.5 },
  "uploads": {
    "input_folder": "C:\\...\\sources\\leaded\\stable_ascii_id\\u1_admin\\upload-...",
    "input_file": "C:\\...\\sources\\leaded\\stable_ascii_id\\u1_admin\\upload-...\\x.xlsx"
  },
  "input_path": "第一个 uploads 路径",
  "output_dir": "C:\\...\\sources\\produced\\stable_ascii_id\\u1_admin\\job-...",
  "result_path": "C:\\...\\sources\\produced\\stable_ascii_id\\u1_admin\\job-...\\portal_result.json",
  "project_root": "C:\\...",
  "model_root": "C:\\...\\model\\stable_ascii_id",
  "user": { "id": 1, "username": "user", "role": "普通二级", "owner": "" }
}
```

### 8.3 Trueno 推理链路

- 能力清单来自 `model/trueno3_src-master-0.0.10/storage/model_descriptor.yaml`。
- Rust 只读取 `pipeline[*].base`、`pipeline[*].patch`、`select_cls`、`trans_cls`，把调用链交给 `portal_bridge.py`。
- `base` 会在 `src/base` 或 `src/algorithm/base` 下查找（`base_yolo_nv`、`base_ocr_nv`、`base_ppocr_nv` 等）。
- `patch` 是 `src/algorithm/<patch>.py` 的文件名，用于套用该能力特有的后处理（例如数显去前导数字、旋钮方向校正）。
- 推理链路支持 `local`（本地自推理）与 `src`（走 `src/algorithm` 真实样例调用）。
- `calibration`（标定框）支持一个或多个至少 4 点的多边形，替代原先的 ROI 功能，用于辅助原算法。

---

## 9. 任务执行与并发

`start_job` 创建 `JobInfo` 后，按固定顺序获取信号量：

```
用户任务槽位 → 全局任务槽位 → 浏览器用户槽位 → 浏览器全局槽位 → Trueno 串行槽位
```

- `execute_action` 按 `(model, action)` 分派到具体执行函数。
- 子进程通过 `run_python_with_env` 统一管理：设置 `TMPDIR`、`PYTHONUTF8`、`RUST_PORTAL_*`，并做输出过滤与 `taskkill` / `kill` 终止。
- 任务日志在 `append_job_log` 中按当前 model 的 `Log_Filter` 过滤后再入库。
- 任务结束会调用 `collect_generated_outputs` 收集产出并写入 `generated_files`。
- 历史任务数量由 `Job_Retention.per_user_finished_max` 控制；产出目录数量由 `Artifact_Retention` 控制，超出部分移入 `.portal_recycle`。

---

## 10. 文件与存储

### 10.1 路径约定

| 用途 | 默认路径 |
| --- | --- |
| 导入 | `sources/leaded/<model>/<user>/<upload_id>/` |
| 产出 | `sources/produced/<model>/<user>/<job_id>/` |
| 临时 | 系统 TEMP 下 `algorithm-web/<job_id>` |
| 回收站 | `.portal_recycle/` |
| 文件说明区移到临时目录 | `sources/temp/` |

`user_key` 形如 `u1_admin`，`job_id` 形如 `job-1712345678-42`。

### 10.2 文件说明区

- 仅管理员可见。
- `roots` 支持单层 `*` 通配目录名，递归扫描。
- 目录不参与扩展名过滤，文件需匹配 `display_extensions`。
- 支持多选、批量移入回收站或 `sources/temp`；超过 `stale_days` 的条目会提示。
- 删除只移动，不做物理删除。

### 10.3 依赖区

- 按 `Document_display` 展示，可下载 / 本机打开。
- 本机打开需请求来自服务主机本机 IP（`is_local_import_request`）。

---

## 11. 发布与部署

详见 `Document/DEPLOYMENT.md`。核心命令：

```powershell
# 首次发布并复制业务数据
powershell -ExecutionPolicy Bypass -NoProfile -File .\tools\publish.ps1 -IncludeData

# 后续只发布代码/配置/模型/运行文件
powershell -ExecutionPolicy Bypass -NoProfile -File .\tools\publish.ps1

# 预览范围
powershell -ExecutionPolicy Bypass -NoProfile -File .\tools\publish.ps1 -Preview
```

发布端启动：

```powershell
cd D:\AlgorithmWeb
.\run.bat
```

脚本默认使用 `cargo run --release`、端口 `3000`，并设置 `RUST_PORTAL_PROJECT_ROOT` 为当前目录。发布过程中若失败会自动回滚到发布前状态。

> ⚠️ 注意：`model/trueno3_src-master-0.0.10/portal_bridge.py` 被根目录 `.gitignore` 忽略，但推理功能依赖它，迁移时不能只复制 Git 已跟踪文件。

---

## 12. 开发规范

项目文档已明确约束，简要摘录：

- **先思考后编码**：不擅自假设；遇到分支或需要澄清的问题写入 `Document/questions.md`，得到确认后再实现。
- **简洁优先**：用最少代码解决问题，不做推测性设计。
- **精准改动**：只改必须改的地方，不顺手重构无关代码，不删除不理解的代码。
- **目标驱动**：把需求转成可验证目标（测试 / 基线指标 / 对比结果）。
- **补丁机制**：本项目**不走 Git 直接改文件**，改动通过 `tools/upload/patch-all.py` 或 `patch-<feature>.py` 完成；每个补丁必须幂等、`old` 字符串必须恰好命中 1 次。详见 `Document/PATCH_GUIDE.md`。
- **版本管理**：每次迭代更新 `Document/VERSION` 并简短说明。
- **验证**：Rust 侧至少 `cargo fmt`、`cargo check`、`cargo test`；前端做语法与人工交互验证。

---

## 13. 常见问题

**Q：启动后端口不是 3000？**
端口被占用时会自动向后尝试 20 个端口，控制台会打印实际地址。

**Q：Trueno 推理提示"模型目录不存在"？**
确认 `model/trueno3_src-master-0.0.10` 存在，且 `storage/model_descriptor.yaml` 与 `portal_bridge.py` 未被 `.gitignore` 漏掉。

**Q：上传后处理文件区不显示？**
检查 `Feature_File_Display` 白名单、`File_Display_Rules` 的 `hide` 规则，以及文件是否在当前用户 `sources/produced/<model>/<user>/<job>/` 下。

**Q：日志里看不到某行？**
`Log_Filter` 按 model 选择 profile；若 model 未配置且 `default_profile` 是 `whitelist`，只保留命中 glob 的行。临时可在对应 model 配置 `allow_all`。

**Q：普通用户看不到配置编辑？**
`config.view` / `config.edit` 默认只对管理员开放；标签页可见不代表按钮可执行，二者独立判断。

---

## 14. 相关文档

- `Document/AGENTS.md` — AI 编程助手行为准则
- `Document/DEPLOYMENT.md` — 发布与隔离
- `Document/PATCH_GUIDE.md` — 补丁机制
- `Document/Structural_Template.md` — 通用模型目录结构模板
- `Document/model-structure.md` — 模型目录约定
- `Document/questions.md` — 发布前问题清单
- `Document/VERSION` — 当前版本