# AlgorithmWeb 离线包 AI 审核 · Agent 使用说明

> 面向下一次接手审核的 AI Agent。读完即可直接执行，不需要翻历史对话。
> 适用范围：仅两个受控审核面（Rust 前端审核页、离线包工具模式 1/2 标注审核页）。
> 明确禁止：让 AI 直接 import/调用 `batch_infer.py`、`inference_onnx.py`、
> `rebuild_sources.py` 内部的推理/重建逻辑，或重命名脚本。它们只作为工具被启动，不作为 AI 可调用对象。

---

## 0. 一句话流程

```text
启动审核服务 → 逐条看图判定 → 写严格判定依据 → dryRun → confirm 提交 →
一键生成（处理后压缩包 + 清单.xlsx + orig_images-*.zip）→ 登记处理文件区 → 校验交付
```

关键原则（违反任一条都算审核无效）：

1. **判定必须有依据**，依据只能来自原始离线包 `detail.json`：`res_raw.results[].desc/value/conf/pos`、
   `areas` / `on_intersection_output.points`（标定框）、`targets[]`（小pt模型目标框与结果）。
   不能把 `recognition=ok` 或 `result_desc=ok` 直接当成"准确"。
2. **三项校验缺一不可**：① 识别框与标定框 map@50 重合；② 识别框内对象满足小pt模型给出的结果；
   ③ agent 判定与小pt模型结论一致。任一项失败都不得判"准确"；无独立参考判"待人工"。
3. **清单图片默认不压缩**，嵌入原始 jpg 字节；只有用户明确要求压缩才加 `--compress`。

---

## 1. 环境与固定路径

| 项 | 值 |
|---|---|
| Python | `C:\software\python311\python.exe` |
| 工具目录 | `C:\code\AlgorithmWeb\model\Offline_Package_Organization-tag-0.0.12+python` |
| 脚本目录 | `C:\code\AlgorithmWeb\tools` |
| 审核服务 | `http://127.0.0.1:8765`，人工页 `/`，MCP `/mcp` |
| 默认工作目录 | `C:\code\AlgorithmWeb\.mcp_review`（含 `output/`、`newwrap/`） |
| 交付目录 | `C:\code\AlgorithmWeb\output\ai_review_<日期>` |

**目标离线包当前实际位置**（原 `Downloads\` 路径已被移走）：

```
C:\Users\PANHO\Downloads\old\20261130143651_500kV门头沟变电站_algo_tool未审核离线包.zip
```

`ai_review_loop.py` 与 `dryrun_review.py` 已内置候选路径自动探测：
先查 `Downloads\`，再查 `Downloads\old\`。若换新包，先用 `--package` 显式传入或更新脚本顶部的候选列表。

配置文件：模式 2 用 `config-2.yaml`（mode2 清单），classic 用 `config-1.yaml`。
审核阶段用哪个配置只影响清单生成路径，不影响判定依据——判定依据始终读 `detail.json`。

---

## 2. 数据来源：判定依据到底在哪

这是最容易搞错的地方。**`accuracy.json` 只有 5 个字段**（`imageName`/`auditStatus`/`pointCode`/`pointName`/`recognition`），
其中 `recognition` 只有 `ok` 或空，不能作为判定依据。

真正的识别结果在原始离线包内的 `detail_*.zip/detail.json`，每条记录：

```json
{
  "algo_type": "meter_blq_xl",
  "point_name": "2号主变中压侧A相避雷器泄漏电流表读数",
  "res_raw": {
    "desc": "ok",
    "results": [{
      "type": "meter_blq_xl",
      "value": "0.0",
      "code": "2000",
      "desc": "避雷器泄漏电流表读数: 0.0",
      "conf": 0.93,
      "pos": [{"areas": [{"x": 1000, "y": 585}, {"x": 1036, "y": 623}]}]
    }]
  },
  "algo_points": [{"name":"line_l","x":925,"y":441}, ...]
}
```

索引键是 `algo_type|imageName`。`switch_fh_wz` 等 44 条 `res_raw=null`、`results=[]`，
但带 `algo_points` 定位点——这类是算法没返回结果，不是"准确"。

严格判定还依赖下面两类字段（旧版遗漏了它们，导致框跑偏仍判准确）：

```json
{
  "areas": [[[711,239],[1082,240],[1138,414],[1156,569],[1007,691]]],
  "targets": [{
    "idx":"1", "name":"003", "conf":0.7759,
    "box":[[810,480],[990,480],[990,526],[810,526]]
  }]
}
```

- `areas` / `req.parameter[algo].on_intersection_output[*].points` = **标定框**（多边形）。
  `marks` 是刻度点、`algo_points` 是定位点、`roi` 是搜索区域，均**不是**标定框。
- `targets[]` = **小pt模型**逐目标结果：`name` 是读数/类别，`box` 是小目标框，`conf` 是置信度。
- 门头沟包仅 9 条有标定框；标定框缺失时用小pt目标框作代理，并在依据中写明"代理"。

---

## 3. 判定规则（唯一口径，代码在 tools/strict_verdict.py）

| 校验 | 做法 | 失败后果 |
|---|---|---|
| ① map@50 | 识别框 `res_raw.results[].pos[].areas` 与标定框（缺失时小pt目标框代理）算标准 IoU，阈值 0.5 | `不准确` / `BOX_M50` |
| ② 小pt模型 | 选与识别框 IoU 最大的 `targets[]`；要求小框与识别框 IoU ≥ 0.5，且 `target.name` 归一化后等于 `value` 或 `desc` | `不准确` / `SMALL_PT_MISMATCH` |
| ③ 一致性 | 对比 agent 判定（accuracy 的 `auditStatus`）与小pt模型结论；**agent 原判是第一依据**：`2 不准确`/`3 问题图片` 不得被模型升级为准确，模型只作佐证 | 依据列写明「第一依据，优先保留」 |
| 置信度 | `conf < --low-conf`（默认 0.80） | `不准确` / `LOW_CONF` |
| 无结果 | `res_raw.results` 为空 | `问题图片` / `NO_RESULT` |
| 无独立参考 | 既无标定框也无 `targets[]` | `待人工 `(0)，不以"准确"交付 |

补充口径（坪上等新包）：
- 外观类 `desc=正常` 且识别框覆盖全图 → map@50 不适用，小pt按语义名称匹配即可。
- 标定框是宽松 ROI、识别框完整落在其中（覆盖率 ≥ 90%）→ 视为框重合有效，依据中注明包含比例。
- `desc=outer_rect`、value 是数字编码时，用 `result_text` 的语义标签与 `targets[].idx/name`
  解码编码后再比对；多目标按所有目标框的并集算框重合。

**准确**必须同时满足：有结果、置信度达标、①②均通过、③一致（或 agent 未预判且模型通过）。
外观类 `all_qxsb` / `sly_dmyw` 的小pt目标是全图框且 `name=正常`，与 `desc=正常` 匹配，可正常判准确。

真实反例：`meter_yzty_dw` 标定框 `(675,239)-(1156,696)`，识别框 `(242,9)-(273,33)`，
map@50 = 0.00，旧逻辑因 conf=0.86 判"准确"，严格逻辑改判"不准确"。

**严禁**：不看依据就全判准确。上一版 1283 条全判 A 是错误做法，已被两版修正：
初版 1221/18/44/0；严格版见第 9 节。

---

## 4. 路径 A：直接出审核产物（推荐，用户要"最终压缩包 + 清单"时用）

这条路不启动持久审核服务，直接用规则重算判定并生成产物，适合批量、可复现。

### 4.1 一条命令生成全部交付物（推荐）

```bash
PY="C:/software/python311/python.exe"
PKG="C:/Users/PANHO/Downloads/old/20261130143651_500kV门头沟变电站_algo_tool未审核离线包.zip"
ACC="C:/code/AlgorithmWeb/sources/produced/offline/u1_panjinping/job-1796022532-16/newwrap/500kV门头沟变电站_algo_tool离线包_m_20261130151758/accuracy_20261130143651.zip"
OUT="C:/code/AlgorithmWeb/output/ai_review_20261202_strict"

"$PY" "C:/code/AlgorithmWeb/tools/build_agent_deliverables.py" \
  --package "$PKG" --accuracy-zip "$ACC" --out-dir "$OUT" \
  --station "500kV门头沟变电站" --display-width 300 --register
```

产出三件（并自动登记到处理文件区 `_offline_files.json`）：

| 文件 | 说明 |
|---|---|
| `<站名>_algo_tool离线包.zip` | agent 处理后的离线包：仅含 `accuracy_*.zip`（严格判定后完整 zip 字节）+ `image_result_*.zip`，DEFLATE 6 |
| `<站名>_algo_tool离线包-清单.xlsx` | 13 列：原始 10 列 + `map@50` / `小pt结果` / `三方一致性`；1283 张原图 |
| `orig_images-<包名去未审核>.zip` | 不准确 + 问题图片的原图；detail 包缺失时用 `image_result` 平台图兜底 |

- **默认不压缩**：清单嵌入原始 jpg 字节，放大查看是原图质量，约 600MB，生成约 30 秒。
- 图片按 `--display-width` 等比例缩小显示（默认 300px，1920×1080 → 300×169），
  行高约 137pt、图片列宽约 45，锚点写入文件可持久化。
- 只有用户明确说"需要压缩"才给清单脚本加 `--compress --thumb-width 160`。
- `--register` 可省略；省略时产物不会出现在工作区"处理文件"列表。

### 4.2 需要单独重做某一步时

```bash
# 仅同步判定到 accuracy.zip（清单与包共用同一 decide()）
"$PY" tools/sync_accuracy_verdicts.py --package "$PKG" --accuracy-zip "$ACC" \
  --out "$OUT/accuracy_synced.zip"

# 仅生成清单.xlsx
"$PY" tools/build_checklist_evidence.py --package "$PKG" --accuracy-zip "$ACC" \
  --out "$OUT/<站名>-清单.xlsx" --display-width 300
```

注意：写进外层 zip 的必须是**完整 accuracy zip 字节**，不是里面的 `accuracy.json`——
写错过一次会导致内层包损坏。`build_agent_deliverables.py` 已封装该步骤。

### 4.3 校验（必须做）

```bash
"$PY" -c "
import zipfile,io,json,collections,openpyxl
z=zipfile.ZipFile(r'<外层包.zip>')
print('testzip',z.testzip() or 'OK')
inner=zipfile.ZipFile(io.BytesIO(z.read('accuracy_20261130143651.zip')))
rows=[i for s in json.loads(inner.read('accuracy.json'))['data']['statistic'] for i in s['imagesData']]
print('zip状态',dict(collections.Counter(i.get('auditStatus') for i in rows)))
wb=openpyxl.load_workbook(r'<清单.xlsx>',read_only=True,data_only=True)
ws=wb['审核报告']
print('清单判定',dict(collections.Counter(ws.cell(r,6).value for r in range(10,ws.max_row+1))))
print('嵌图数',len(openpyxl.load_workbook(r'<清单.xlsx>').active._images))
"
```

agent 优先版期望门头沟包分布：`1:1066 / 2:62 / 3:55 / 0:100`，嵌图数等于点位数，
表头第 8/9/10 列分别是 `map@50` / `小pt结果` / `三方一致性`，否则不算完成。
表中「三方一致性」若出现 `agent原判问题图片（第一依据，优先保留）` 是正确行为，
不得再写「已按模型结论修正」。

---

## 5. 路径 B：Agent 逐张看图审核（用户说"让你来审核"时用）

### 5.1 启动审核服务

```bash
mkdir -p "C:/code/AlgorithmWeb/.mcp_review/output" "C:/code/AlgorithmWeb/.mcp_review/newwrap"
"$PY" "C:/code/AlgorithmWeb/model/Offline_Package_Organization-tag-0.0.12+python/rebuild_sources.py" 1 \
  --package "$PKG" \
  --config "C:/code/AlgorithmWeb/model/Offline_Package_Organization-tag-0.0.12+python/config-2.yaml" \
  --output "C:/code/AlgorithmWeb/.mcp_review/output" \
  --newwrap "C:/code/AlgorithmWeb/.mcp_review/newwrap" \
  --interaction-mode local --host 127.0.0.1 --port 8765 --no-browser \
  --log "C:/code/AlgorithmWeb/.mcp_review/demo.log"
```

后台启动后轮询 `curl http://127.0.0.1:8765/api/state` 直到返回 JSON。
**启动失败先查日志，不要盲目重试**：常见原因是 `--output` 下残留了同名包副本，
或输入包路径不存在（见第 1 节候选路径）。

### 5.2 MCP 工具（`/mcp`，JSON-RPC 2.0）

```
review.list_items(onlyUnmarked, limit, offset)   # 拿 itemId/pointName/recognition/status/version
review.get_evidence(itemId, level=thumb|crop|full) # 返回 base64 图 + meta
review.submit_decisions(decisions, expectedVersion, dryRun, confirm, model, promptVersion, tokenUsed, durationMs)
review.undo_batch(batchId)
export.preview(kind) / export.execute(kind, confirmToken) / export.undo
audit.query / system.events
```

判定短 JSON（低 token）：

```json
{"decisions":[
  {"itemId":"0:0","v":"A","c":0.94,"basis":"框内为合闸红灯且分闸灯灭，与算法结果一致"},
  {"itemId":"0:1","v":"P","r":"BLUR","c":0.91,"basis":"画面模糊，表计读数不可辨"}
]}
```

`v`：`A` 准确 / `I` 不准确 / `P` 问题图片 / `U` 待人工确认；
`P` 必带 `r`：`OFFSET` / `BLUR` / `OCCLUSION` / `OTHER`。

### 5.3 编排器 `ai_review_loop.py`

```bash
# 拉证据图落盘（默认 480px 缩略图，带 ITEM 标签）
"$PY" tools/ai_review_loop.py fetch --limit 8

# Agent 逐张 ViewImage，写 decisions.json（必须带 basis）

# dryRun 预览 → 正式提交
"$PY" tools/ai_review_loop.py submit --batch <batch.json> --decisions <decisions.json>
"$PY" tools/ai_review_loop.py submit --batch <batch.json> --decisions <decisions.json> --confirm

"$PY" tools/ai_review_loop.py status
"$PY" tools/ai_review_loop.py undo --batchId <id>
```

- `submit` 不需要 `--no-start`（只有 `fetch` 会自动启动服务）。
- 每次正式提交记 `batchId`，批量误判立即 `undo_batch`。
- `expectedVersion` 每次启动都变，**不要硬编码**，用当前 `list_items` 返回值。
- `ai_review_loop.py` 所有子命令都支持 `--package <离线包.zip>`，不再硬编码门头沟包。

### 5.3.1 一条命令走完 MCP 审核（推荐给新包）

```bash
"$PY" tools/agent_mcp_review.py \
  --package "C:/Users/PANHO/Downloads/20261202102511_坪上风电场_algo_tool未审核离线包.zip" \
  --workdir "C:/code/AlgorithmWeb/.mcp_review_pingshang" \
  --out-dir "C:/code/AlgorithmWeb/output/ai_review_20261202_pingshang" \
  --station "坪上风电场" --port 8766 --confirm --register
```

流程：启动模式 1 服务 → MCP `review.list_items` 拉全量 → 严格判定生成 decisions
（落盘 `<workdir>/agent_decisions.json`）→ 每 100 条 `review.submit_decisions`
先 dryRun 再 confirm → MCP 复核剩余未审核 → `build_agent_deliverables.py` 出三件产物并登记。
去掉 `--confirm` 即只 dryRun；`U` 待人工不写入状态，会留在未审核列表。

### 5.4 批量复核辅助

```bash
# 空识别点位联系表
"$PY" tools/contact_sheet.py --rec-empty --limit 44 --out <sheet.jpg> --cols 4
# 全量质量预筛（清晰度/亮度），只把异常项送人工看
"$PY" tools/quality_prescreen.py --out <quality_report.json>
```

### 5.5 dryRun 一键冒烟（不写状态，可反复跑）

```bash
"$PY" tools/dryrun_review.py --limit 8
```

---

## 6. 导出清单.xlsx 的已知陷阱

审核工具 `workspace.export()` 在 1283 条规模下会长时间无响应：
`export.execute` 的 HTTP 连接约 50–60 秒断开，`workspace.exported` 不落定，
**zip 生成了但清单.xlsx 不生成**。这与 AI 审核逻辑无关，是工具在超大批次下的既有瓶颈
（openpyxl 嵌 1283 张图）。

处理方式：不要死等 export，直接用第 4 节路径 A 从导出的 accuracy 数据独立生成清单。
`ai_review_mcp.py` 已加异常落盘诊断（`<newwrap>/ai_mcp_export_error.log`），可辅助排查。

`config-1.yaml`（classic）用 PNG 无损 + `max_side 1600`，嵌图极重；
`config-2.yaml`（mode2）用 JPEG 480px，快得多。仅影响清单生成，不影响判定。

---

## 7. 其他必记的坑

1. **包路径会变**：`Downloads\` → `Downloads\old\`。启动前先 `ls` 确认，或用候选探测。
2. **大批量删除被拦截**：`rm -rf` 对几千文件会触发保护，导致整条命令链第一步就失败。
   清理用新目录（`.mcp_review2`/`3`）而不是删旧目录。
3. **端口占用**：换工作目录重启前先停旧服务；`netstat | grep 8765` 查监听。
4. **导出白名单**：产物只能落在 `--newwrap` / `--output` 目录，否则 `export.execute` 拒绝。
5. **导出 token 一次性、300 秒有效**，且要与 `expectedVersion` 匹配；失败就重新 preview。
6. **未标注数必须为 0** 才能导出：`export.preview` 返回 `canExport=false` 时不要 execute。

---

## 8. 判定输出模板（给审核报告用）

| 序号 | 点位名称 | 算法类型 | 识别结果 | AI判定 | 置信度 | map@50 | 小pt结果 | 三方一致性 | 判定依据 | 人工 | 图片 |
|---:|---|---|---|---|---:|---|---|---|---|---|---|
| 1 | 蔚门二线C相避雷器放电计数器读数 | meter_digital_blqgl | 避雷器滚轮计数器读数: 3 | 准确 | 0.88 | 1.00（小pt目标框代理） | 目标'3'；框重合 1.00；结果一致 | agent判定准确；与小pt模型一致 | ① 参考框(1037,529)-(1082,568) ② 小pt目标'3' ③ 一致；综合三项通过 | | 原图 |
| 2 | 1#主变C相机构箱档位读数 | meter_yzty_dw | 有载调压档位表读数: 12 | 不准确 | 0.86 | 0.00（标定框） | 无小pt目标 | agent原判准确；小pt模型判不准确 | 标定框(675,239)-(1156,696)，识别框(242,9)-(273,33)，map@50=0.00 | | 原图 |
| 3 | 5021A相动作计数器读数 | meter_digital_blqgl | 无分析结果 | 问题图片 | - | 不适用 | 无小pt目标 | 无结果可核对 | 算法未返回结果（res_raw 为空），无法确认框内对象是否符合点位要求 | | 原图 |

---

## 9. 基线结果

### 9.1 门头沟 1283 点（agent 优先版，2026-12-02）

- 判定分布：准确 **1066** / 不准确 **62** / 问题图片 **55** / 待人工 **100**
- 修正点：原判「不准确/问题图片」共 107 条全部保留，不再被小pt模型升级为准确；
  截图中的 `meter_digital_blqgl` 读数 7/10 误判已改为「问题图片/不准确」。
- 清单：1283 行 × 13 列，嵌入 1283 张原图（显示 300×169），约 600MB
- 交付目录：`C:\code\AlgorithmWeb\output\ai_review_20261202_agent_first\`

### 9.2 坪上风电场 1015 点（MCP 审核版，2026-12-02）

- 通过 `agent_mcp_review.py` 走 MCP：11 批 `review.submit_decisions`，全部 applied，复核剩余未审核 0
- 判定分布：准确 **991** / 不准确 **24** / 问题图片 **0** / 待人工 **0**
- 原因：`BOX_M50` 21、`BOX_OFFSET` 3；清单与 zip 内 accuracy 状态分布一致
- 产物：处理后包 284.6MB、清单 284.9MB（1015 张原图）、`orig_images-*.zip` 2.5MB / 24 张，`testzip=OK`
- 交付目录：`C:\code\AlgorithmWeb\output\ai_review_20261202_pingshang\`

两批三件产物均已登记进 `sources/produced/offline/u1_panjinping/_offline_files.json`，
可在 AlgorithmWeb 工作区右侧"处理文件"列表下载。

换新包时按第 4 节或 5.3.1 重跑，基线数字不适用，需重新统计。
`--allow-no-reference-accurate` 可退回旧口径（无参考也按置信度判准确），默认关闭。

---

## 10. Agent 接入 AlgorithmWeb 网页操作

前端已接入 AI 语义桥：Agent 不直接调用内部 Python 模块，而是通过页面本身操作。

1. 工作区顶栏显示 **agent代理** 小标识：AI 桥接建立后常驻，执行动作时高亮并显示动作名。
2. Rust MCP（`POST /mcp`）新增两个白名单动作：
   - `ui.run_action { "action":"openReviewLink" }`：模拟用户点击「打开标注界面」，打开模式 1/2 的标注页；
   - `ui.run_action { "action":"reviewStep", "args":{"direction":"next|prev","count":3} }`：
     通过 `postMessage` 驱动标注页的「上一张/下一张」按钮，逐个检查。
3. 标注页收到 `algorithmweb-agent-step` 后显示「agent代理 · 逐个检查」，并按 count 逐张移动；
   判定仍用标注页原有快捷键（0 准确 / ArrowDown 不准确 / ArrowUp 问题图片）或 MCP `review.submit_decisions`。
4. 现有 6 个动作保持不变：`setStatus` / `selectModel` / `startAction` / `stopAllJobs` /
   `openFolder` / `pickTruenoDirectory`。系统原生目录选择仍需用户手势。

操作顺序：模式 1/2 任务启动 → `openReviewLink` → `reviewStep` 逐张检查 →
`review.submit_decisions` 写判定 → 第 4 节生成交付物。
