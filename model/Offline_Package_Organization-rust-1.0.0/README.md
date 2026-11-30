# 离线包工具（Rust 版）

由 algorithm-rust 工程的 offline_review 编译，用于替代原 Python 版审核服务。

## 启动

```
offline_review.exe <离线包.zip> --out <输出目录> --port 8000 --config config-1.yaml [--database <主库.sqlite>]
```

打开 `http://127.0.0.1:<port>` 进入审核页。

## 配置

- `config-1.yaml`：Package_Validation 校验规则、save_problem_images、export_keep_detail_zip。
- 主门户通过 authority.yaml 的 Offline_Engine.version 在 python / rust 之间切换。

## 能力边界

- 支持：单包导入、审核页、状态/标记/异常/改识别/检索/换图/明细、历史库与 detail 回填、导出审核包、下载。
- 不支持：多包合并、拆包（split_limit）、设备配置改名注入、标定/叠加图、result-2.xlsx 比对。
- 多包或设备配置场景请切回 python 版本。
