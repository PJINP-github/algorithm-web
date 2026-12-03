requirements:
---
1.修复所有缺失库报错：
info  离线包工具  return run_interactive_mode(
info  离线包工具  ^^^^^^^^^^^^^^^^^^^^^
info  离线包工具  File "/home/user/AlgorithmWeb/mode
l/Offline_Package_Organization-tag-0.0.12+python/in
teractive_mode.py", line 9016, in run_interactive_m
ode
info  离线包工具  solution_rules = load_solution_rul
es(config_path)
info  离线包工具  ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
info  离线包工具  File "/home/user/AlgorithmWeb/mode
l/Offline_Package_Organization-tag-0.0.12+python/in
teractive_mode.py", line 2023, in load_solution_rul
es
info  离线包工具  raise RuntimeError("读取解决方案配置
需要 PyYAML") from exc
error  离线包工具  RuntimeError: 读取解决方案配置需要 
PyYAML
error  离线包工具  Python 子流程结束，退出码 1


2.生成周报的图片 中文乱码
![alt text](5d2aa165-72a9-4bb6-aa9c-b9423b0bcf4f.png)

3.确定标注任务中 过滤逻辑和取页、取model逻辑等是否和原生的2.model.py 相同，尽量兼容。缺失文件要在日志直观显示而不是退步执行错误逻辑。

4.将python生成venv库放置于venv里，避免不兼容外部环境使用（所有python脚本走本地）

5.![](image.png)模型推理显示 选择目录 按钮失效 不全

请根据以上提示词，编写对应的 `patch.py` 补丁文件及 `run.bat`。

If you have never read Document\AGENTS.md, you should read it first.