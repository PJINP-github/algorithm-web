Place the question asked by the agent here.


for instance:



....

Then, the user provides a unified response.

user:
a b b .. Q2[need..]

---

## 2026-11-17 工作量记录：mode2 清单是否要计入（已按 B 实现）

**背景**：`算法点位数量记录文件.xlsx` 出现过意外行，根因是 `workload_record.py` 只认「核算报告」结构，
而 `checklist_style: mode2`（config-2 / config-3 默认）产出的是「审核报告」结构（B2=任务名称、B6=统计概况、B7=审核结论），
误解析后写成了「项目=站点=任务名、点位数量 0、执行日期=统计概况前 10 个字符」的残缺行。

**已做**：
1. `workload_record.py` 按工作表识别清单类型，`核算报告` → classic 解析，`审核报告` → mode2 解析；两者都缺则跳过。
2. 历史残缺行仍由 `purge_junk_rows` 自动清理（判定要求执行日期不是 `YYYY-MM-DD`，mode2 正常行为合法日期，不会被误删）。
3. mode2 字段映射（用户 2026-11-17 确认「需要入记录，图片取原图列，随记三张」）：
   - 站点：B3（空则退 B2 任务名称）
   - 执行日期：B5 前 10 位（非法则取当天）
   - 点位数量：B6 `总任务数量 N 条` 的 N
   - 当前准确率：B6 `准确率 X%`
   - 情况说明：B7 审核结论原文（mode2 无「算法不准」关键词字段）
   - 图片：明细区「原图」列（G）的**嵌入图片**，按行序取前 3 张；「结果图」列（H）不取


