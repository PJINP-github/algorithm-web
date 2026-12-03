# 周报汇总

读取工作计划 xlsx，按「审核负责人」过滤，生成 Markdown。

## 动作

- **生成表述**（generate）：五小节结构化输出，含标题
- **粗略表述**（generate_brief）：综述段落 + 编号问题列表，无标题无标签

## 输入

支持两种：

1. 单表 `工作计划.xlsx`（子表名 `工作计划`）
2. 多 sheet 总表（如 `算法交付.xlsx`）——自动拆出 `工作计划` 子表

**自动拆子表**：`auto_split: true`（默认）时，会把 `工作计划` 子表
拆到 output 目录，命名 `工作计划.xlsx`，再读取。

## 输出

- `工作计划.xlsx`（若触发拆分）
- `会议表述_<审核负责人>_<YYYYMMDD>.md`
- `粗略表述_<审核负责人>_<YYYYMMDD>.md`

## 本地运行

Windows：`run.bat`
Linux：`./run.sh`
