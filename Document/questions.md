Place the question asked by the agent here.


for instance:

Q1｜detail_*.zip 的读取范围

A. 本次一并放宽“外层包恰好 2 条目”的假设（is_complete_outer_zip、find_inner_zips、上传校验、prepare_package_for_review，以及 rebuild_sources.find_inner_pairs / merge_pairs / 重打包），让 detail_*.zip 能被解压读取并在导出时原样透传。

B. 本次只做“显示”：detail.json 已经能在现有包结构里定位（请给出确切路径，例如 outer 内某文件名，或 accuracy zip 内 detail.json）。

C. 只放宽 interactive_mode（M/H 审核），Y/N 合并流程暂不处理 detail（合并后 detail 可能丢失/不合并）。

回答：a ，detail_*.zip和accuracy_*.zip同压缩包位置。

Q2｜“标定框”和“推理框”分别取 detail.json 的哪个字段？（最关键）

候选①：标定框 = results[].pos[].areas（规范化的分析/标定区域），推理框 = targets[].box

候选②：标定框 = record.areas，推理框 = targets[].box

候选③：标定框 = 前端手画 calibrationBoxes（页面标定框），推理框 = detail.json 的 targets[].box

候选④：其他（请写明）
另：一条 record 有多个 results / 多个 targets 时如何配对——按 index、按数组顺序、取第一个，还是逐个算并显示最大值？

回答：标定框优先：record.req.parameter[algo_type].on_intersection_output[*].points；规范化副本：record.areas；推理结果区域record.results[*].pos[*].areas；原始响应：record.res_raw.results[*].pos[*].areas
{要注意：表盘标定点	record.marks / record.req.parameter[algo_type].marks	这是刻度点 {x,y,value}，不是框，不要当标定框用}

Q3｜重合度算法与显示文案

是否用 IoU（交并比），并沿用 mAP@50 语义：IoU ≥ 0.5 记为“命中/重合”，否则“不重合”？

显示形态：重合 87%（命中） / IoU 0.87 ✓ / 仅一个彩色小徽章？

多个框时：取平均值、最大值，还是逐个列出（袖珍面板空间有限）？

数据缺失（detail.json 无此点位 / 无 targets / 无标定框）时：显示 —、显示“无数据”，还是隐藏该组件？

回答：是，具体0.x可以在model\authority.yaml配置。逻辑上只有一个框；隐藏该组件

Q4｜放置位置与样式

放进右侧 #refPanel（当前空闲、带拖拽条），还是 info-panel 左侧新增一行？

“袖珍”的具体约束：单行文本？固定 24px 高的小条？是否随 --ref-width 自适应？

回答：拖拽条固定，不再允许拖拽；放进右侧，单行文本并默认固定 24px 高的小条，同时随 --ref-width 自适应

Q5｜点位与记录的匹配

用 records["<algoType>|<imageName>"] 直接查，还是遍历 Object.values(records) 按 algo_type + image_name 匹配？

同名 imageName 大小写/扩展名差异是否需要容错？

同一 key 有多条记录（不同 request_id）时取哪条：res_ts 最新、id 最大，还是第一条？

回答：如果 algoType 和 imageName 与 key 完全一致，直接 records["<algoType>|<imageName>"] 查最好；否则遍历 Object.values(records) 做规范化匹配。当前 records 是对象，同一 key 不可能保留多条，JSON 解析时后出现的会覆盖前面的。

Q6｜导出与快照

导出时 detail_*.zip 是否原样保留在输出外层包内？（建议保留）

.review_state 快照是否要缓存这份重合度？（建议不缓存，每次从 detail.json 现算）

回答：不保留。不缓存，每次从 detail.json 现算。

Q7｜无 detail_*.zip 的旧包

是否要求：没有 detail 数据时页面行为与现在完全一致（组件不渲染），不得报错？

回答：对，兼容该类压缩包格式，不存在时对应的组件不渲染。

回复方式建议
   
....

Then, the user provides a unified response.

user:
a b b .. Q2[need..]
