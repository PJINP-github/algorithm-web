Place the question asked by the agent here.


for instance:
Q1. 右侧栏（参考与预览区）放什么？
a. 仅当前图片元数据（pointCode / pointName / imageName / recognition / auditStatus / projectSN / stationSN / stationName）
b. 元数据 + 当前类别统计（总数、已完成、对/错/问题、准确率）
c. 元数据 + 类别统计 + 本类别问题图片点位列表（可点击跳转）
d. 以上 + 任务产出文件列表（清单 xlsx / 算法类别配置等，读取文本摘要）
回答：默认先留空对称区域，不放置任何内容（以后可能作为一个动画区域游玩或者整合清单.xlsx,不过这都是后话了）

Q2.「确认方案」具体指什么？
a. 就是现有「保存当前」按钮改名
b. 新增按钮：确认当前标定框和点，然后执行模型推理
c. 新增按钮：保存当前判定并自动跳到下一个未标注
d. 其他（请说明）
建议默认：确认方案是笔误，意思是 从搜索点位输入框开始，和下面的组件隔开点距离，美观

Q3.「框标定」的语义？
a. 作为 calibration 传给推理，用于过滤检测结果（与 Trueno 工作区标定框一致）
b. 作为 helpers.boxes（手动父框）传给推理，用于后续裁剪
c. 作为 roi 传给推理，用于 crop_by_roi
d. 仅页面显示，不参与推理
建议默认：a

Q4.「点标定」如何赋数值？
a. 点击图片后在点列表中输入数值（每点一个输入框）
b. 先输入数值，再点击图片生成带数值的点
c. 点击图片后弹窗输入数值
d. 点标定不赋数值（仅辅助点）
建议默认：a.但是默认输入从1到点击个数的int数值

Q5. 推理结果前端展示什么？
a. 仅 desc（如「mn屏柜大指示灯状态: 指示灯灭」）
b. categories 的 display_name 拼接
c. value（算法返回值）
d. desc + categories display_name
建议默认：d

Q6. 推理结果图是否覆盖原图？
a. 保持现状：覆盖原图（导出包会带推理标注）
b. 不覆盖：结果图存到 infer_images，前端显示推理图，导出用原图
建议默认：b

Q7. 标定框和点是否绘制到推理结果图？
a. 是：检测框 + 标定框 + 点+数值 + recognition 文字
b. 仅标定框和点，不绘制检测框
c. 仅检测框和 recognition，标定框/点只在列表显示
建议默认：a

Q8. 算法类别过滤范围？
a. 仅前端 build_state()
b. 仅 export_algorithm_config.py 的「本次标注」
c. 前端 + 算法类别配置文件
d. 前端 + 算法类别配置 + 清单文件
建议默认：c

Q9. pointTotal=0 判断依据？
a. stat.get("pointTotal") == 0
b. len(stat.get("imagesData", [])) == 0
c. 两者任一为 0
建议默认：b（原始 accuracy.json 可能未写 pointTotal）

Q10.「跳到问题图片」按钮位置与文案？
a. 放在「跳到标注为错」右侧，文案「跳到问题图片:当前/总数」，逻辑参考 wrongMarkedState 循环跳转
b. 同上但不显示计数
建议默认：a

Q11. 右侧栏宽度可调还是折叠？
a. 支持拖拽调宽（默认 280px，范围 200~600px）
b. 支持折叠/展开按钮（默认展开）
c. 两者都支持
：a

Q12. metadata 输入框（projectSN / stationSN / stationName）放哪？
a. 左侧原位
b. 右侧栏
：a

Q13. labels（当前/已确认状态）和 recognition-editor（修改识别结果）放哪？
a. 左侧
b. 右侧栏
c. labels 左、recognition-editor 右
：a

Q14. 实现方式？
a. 全部通过 tools/upload/patch-<功能名>.py 补丁（符合 PATCH_GUIDE）
b. 直接修改源码
c. 补丁 + HTML 大字符串重写
建议默认：a

Q15. 框标定形状？
a. 矩形（拖拽画）
b. 任意多边形
建议默认：a

Q16.「清空」按钮行为？
a. 同时清空点和框
b. 只清点，另加「清空框」
c. 只清框，另加「清空点」
建议默认：a

Q17. 点标定的 stage 和 value？
a. 默认 stage=3，value 选填
b. 用户下拉选 stage，value 必填
c. 不传 stage，value 选填
建议默认：a

Q18. 是否允许修改 Trueno 的 portal_bridge.py 来绘制标定框/点？
a. 不修改，在 interactive_mode.py 中叠加绘制
b. 允许修改 portal_bridge.py
建议默认：b

Q19.「模型推理」是否单独成行？
a. 是，与上方标定按钮分开
b. 否，仅加 margin-top
建议默认：a

Q20. 算法类别过滤是否影响「result-2独有 / 本次标注独有」子表？
a. 仅过滤「本次标注」，其他子表逻辑不变
b. 过滤「本次标注」和「本次标注独有」，result-2独有 保持原对比
c. 三个子表都不展示 pointTotal=0 的类别
建议默认：b
   
....

Then, the user provides a unified response.

user:
a b b .. Q2[need..]
