# 结项 PPT 生成（Project_Closing_PPT）

根据站点 xlsx（如 `result-2.xlsx`）或离线包导出的 `accuracy.json`，结合模板 `model-aiglrithm.pptx`，按站点自动生成结项 PPT。

`accuracy.json` 的数据映射：`stationName/stationSN` → 站点，`data.statistic[].algoType` → 算法小类（按离线包 `mapping_rules` 转中文名），`pointTotal/correct/blur` 与 `imagesData[].auditStatus`（1=正确、2=错误、3=问题图片）→ 数量与准确率。若 JSON 未审核（全部 `auditStatus=0`），汇总字段回退到 `statistic` 中的统计值。

站点名称支持留空：导入单个 `accuracy.json` 时自动读取其中的 `stationName`（缺省回退 `stationSN`），无需手动输入；导入 xlsx 时仍需填写站点名称。

## 目录结构
