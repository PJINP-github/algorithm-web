```
# 项目补丁机制（patch-all + 一键更新.bat）

**本项目的代码更新通过 `tools/upload/patch-all.py` + `tools/upload/一键更新.bat` 完成，不走 Git，不由 agent 直接改文件。**

---

## 1. 目录约定
```



<项目根>/ # 与 todo.db、Cargo.toml 同级
├─ todo.db
├─ Cargo.toml
├─ tools/
│ └─ upload/
│ ├─ patch-all.py # 补丁脚本（本次改动的唯一入口）
│ ├─ 一键更新.bat # 双击入口
│ └─ .backup-all-<时间戳>/ # 每次运行的自动备份
├─ model/
│ ├─ authority.yaml
│ └─ Offline_Package_Organization-tag-0.0.12+python/
│ ├─ rebuild_sources.py
│ └─ interactive_mode.py
├─ src/
│ ├─ handlers/[workspace.rs](https://workspace.rs/)
│ └─ views/
│ ├─ theme_loader.js
│ ├─ features/{features.html,features.js,features.css}
│ ├─ file_description/{file_description.html,file_description.js}
│ └─ workspace/workspace.js
└─ sources/
└─ images/Image_missing.jpg # 图片缺失兜底图

text

```
**关键点：**

- `patch-all.py` 与 `todo.db`、`Cargo.toml` **不同级**，位于 `tools/upload/`。
- `Image_missing.jpg` 位于**项目根**的 `sources/images/`，与 `todo.db` 同级。
- 备份目录 `tools/upload/.backup-all-<YYYYMMDD-HHMMSS>/`，保留完整相对路径。

---

## 2. 使用方式

### 2.1 人工执行

双击 `tools/upload/一键更新.bat`。

- 运行一次补丁 → 停在 `Press ENTER to run again, or type Q to quit.`
- 直接回车 = 再跑一次（用于反复调试）
- 输入 `q` 或 `quit` = 退出

### 2.2 命令行执行
```



cd /d <项目根>\tools\upload
python patch-all.py # 正式执行
python patch-all.py --dry-run # 只检查匹配，不写入
python patch-all.py --root D:\AlgorithmWeb # 指定其他项目根

text

```
### 2.3 使用前提

- 已安装 Python 3
- `patch-all.py` 保存为 **UTF-8 无 BOM** 或 **ANSI**（与 `.bat` 一致）
- `一键更新.bat` 保存为 **ANSI**（避免中文乱码）

---

## 3. patch-all.py 的设计契约

### 3.1 幂等

- 每个补丁项先检查"目标内容是否已存在"，存在则 `[SKIP]`，不重复写入。
- 重复运行安全，适合"改一次→跑→再改→再跑"的迭代。

### 3.2 精确匹配

- 每个补丁用 `(label, old, new)` 三元组定义。
- `old` 必须在文件里**命中恰好 1 次**，否则抛错并指出 `[label]`。
- 匹配失败时**不写入**任何文件，防止半成品。

### 3.3 三种注入方式

| 场景 | 方式 | 示例 |
| --- | --- | --- |
| 替换一段确定文本 | `apply_patches` | `execute_offline` 主体替换 |
| 在某个 `<button id="xxx">` 前插入 HTML | `inject_before_button_id`（正则） | `theme-button`、`select-all-button` |
| 在文件末尾追加 CSS/JS 块 | `append_block`（带 marker 防重） | `theme-button v1` 样式 |

### 3.4 BOM 与行尾

- 自动检测并保留原始 BOM（UTF-8 BOM 或无 BOM）。
- 自动检测并保留 CRLF/LF 行尾。

### 3.5 备份

- 每次运行前在 `tools/upload/.backup-all-<时间戳>/` 下按**相对路径**备份所有将被修改的文件。
- 回滚命令：
```



xcopy /E /Y <项目根>\tools\upload.backup-all-<时间戳>* <项目根>\

text

```
---

## 4. 添加新补丁的规范

### 4.1 文件开头

在 `patch-all.py` 顶部添加目标路径常量：

​```python
NEW_TARGET = ROOT / "path" / "to" / "file.py"
```



### 4.2 内容

在对应的 `[N/8]` 段落中调用：

**字符串替换：**

python

```
apply_patches(NEW_TARGET, [
    (
        "描述性 label",
        "old 原文（必须 1 次命中）",
        "new 内容",
    ),
])
```



**HTML 按钮前插入：**

python

```
inject_before_button_id(
    HTML_FILE,
    "anchor-id",
    '<button id="new-id">新按钮</button>',
)
```



**追加块：**

python

```
append_block(CSS_FILE, "/* === marker === */", ".new-class { ... }")
```



### 4.3 验证顺序

1. `python patch-all.py --dry-run` 检查匹配
2. `python patch-all.py` 正式写入
3. `cargo check` 编译验证（Rust 侧）
4. 人工验证前端交互

### 4.4 大段代码的处理

不要手工拼字符串，用模块级常量：

python

```
NEW_HELPER = '''

def new_function():
    ...
'''

# 然后注入
marker = "SOME_ANCHOR = ...\n"
text = text.replace(marker, marker + NEW_HELPER, 1)
```



参考 `MISSING_IMAGE_HELPER`、`INTERACTIVE_HELPER`、`combine_helper`。

------

## 5. 已落地的补丁清单（截至 2026-09-22）

| 文件                                                         | 改动                                                         |
| :----------------------------------------------------------- | :----------------------------------------------------------- |
| `model/Offline_Package_Organization-.../rebuild_sources.py`  | 缺失图片兜底、`find_inner_pairs` 缺一方跳过、`mode c` 多包合并、`combine_outer_zips_to_single` |
| `model/Offline_Package_Organization-.../interactive_mode.py` | 缺失图片兜底、`imageName` 重复降级为 WARN、审核页主题注入、`load_missing_image_bytes` helper |
| `src/views/theme_loader.js`                                  | 暴露 `window.portalTheme.toggle()`、支持 `portal_theme_mode` 本地覆盖 |
| `src/views/features/features.html`                           | `#exit-button` 前注入圆形主题切换按钮                        |
| `src/views/features/features.js`                             | 绑定主题按钮 → `portalTheme.toggle()`                        |
| `src/views/features/features.css`                            | 追加 `.theme-button` 样式                                    |
| `src/views/file_description/file_description.html`           | `#select-page-button` 前注入 `#select-all-button`            |
| `src/views/file_description/file_description.js`             | `toggleSelectAll` + `updateDeleteButton` 双按钮逻辑          |
| `src/views/workspace/workspace.js`                           | offline `actionInput` 返回 `files` 数组                      |
| `src/handlers/workspace.rs`                                  | `ActionInput` 加 `files`、`execute_offline` 多包合并（调 `rebuild_sources.py c`） |
| `model/authority.yaml`                                       | `Theme.themes.sepia` 调为冷白                                |

------

## 6. 给 Agent 的明确指令

**当用户提出新的代码改动时：**

1. **不要**直接编辑项目源码。
2. 新建一个 `tools/upload/patch-<功能名>.py`，参照 `patch-all.py` 的结构：
   - 顶部定位 `ROOT`（向上找含 `Cargo.toml` 和 `model/` 的目录）
   - 定义 `backup()`、`read_text()`、`write_text()`、`apply_patches()` 等工具函数
   - 用 `(label, old, new)` 三元组或 `inject_before_button_id` 等模式精准插入
   - 每个补丁必须**幂等**（`new in text` → skip）
   - `old` 必须**恰好命中 1 次**
3. 同时给出一份可双击的 `.bat`（英文文案，避免 Windows GBK 乱码）。
4. 用户手动双击运行 → 反馈报错或成功 → 迭代 `old` 字符串。

**报错处理：**

- `RuntimeError: xxx: 未匹配 [label]` → 从用户处获取该文件**对应原文**，调整 `old` 字符串（如实际缩进、空格、CRLF 等）
- HTML 类插入失败 → 用 `inject_before_button_id` 正则匹配，不依赖精确文本

**禁止事项：**

- 不用 Git 提交/推送
- 不修改 `Document/VERSION`（除非用户明确要求）
- 不在 `patch` 脚本里跑 `cargo build` / 重启服务，留给用户手动