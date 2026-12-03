"""审核页三状态回显与提示的页面级守卫测试。

背景：不带 detail_*.zip / orig_images 的包没有 detail_iou，旧版 renderDetailIou()
在缺少 detail_iou 时提前 return，跳过了三状态按钮的 active 回显；而 CSS 的
`display:flex` 又盖掉了 `[hidden]`，按钮仍然可见 —— 表现为“点了没痕迹、切图后
不知道有没有给过状态”。这里锁住三处关键实现，避免回退。
"""

import unittest

from interactive_mode import HTML_PAGE


class AbnormalPendingUiTest(unittest.TestCase):
    def test_container_hidden_is_effective(self) -> None:
        """display:flex 会盖掉 UA 的 [hidden]，必须显式补一条。"""
        self.assertIn(".detail-iou-container[hidden] { display: none; }", HTML_PAGE)

    def test_pending_border_class_exists(self) -> None:
        self.assertIn(".detail-iou-container.abnormal-pending {", HTML_PAGE)
        self.assertIn("box-shadow: inset 0 0 0 1px #f2bf67;", HTML_PAGE)

    def test_abnormal_group_not_gated_by_detail_iou(self) -> None:
        """三状态回显不能依赖 detail_iou 存在。"""
        self.assertNotIn('typeof item.detail_iou !== "number") {\n        container.hidden = true', HTML_PAGE)
        self.assertIn('container.classList.toggle("abnormal-pending", abnormalPending(item));', HTML_PAGE)
        self.assertIn('btn.classList.toggle("active", btn.dataset.type === current);', HTML_PAGE)

    def test_pending_warn_is_toast_without_countdown(self) -> None:
        """提示只弹一次、无倒计时；带倒计时的是导出确认那一处（seconds: 3）。"""
        self.assertIn("function warnUnprocessedAbnormal(item) {", HTML_PAGE)
        self.assertIn('showNotice("[WARN:存在异常点位]", false, {tone: "warn"});', HTML_PAGE)
        # 进入点位时触发
        self.assertIn("renderDetailIou(item);\n      warnUnprocessedAbnormal(item);", HTML_PAGE)

    def test_abnormal_pending_definition(self) -> None:
        self.assertIn(
            "return !!item && statusValue(item.auditStatus) === 3 && !item.abnormal_type;",
            HTML_PAGE,
        )

    def test_abnormal_jump_does_not_pop_warn(self) -> None:
        """「异常点位跳转」是逐张巡查，跳过去时不再弹这条提示。"""
        self.assertIn("suppressAbnormalWarnUntil = Date.now() + 3000;", HTML_PAGE)
        self.assertIn("if (Date.now() < suppressAbnormalWarnUntil) {", HTML_PAGE)
        jump_index = HTML_PAGE.index('$("abnormalJumpButton").addEventListener("click"')
        set_index = HTML_PAGE.index("suppressAbnormalWarnUntil = Date.now() + 3000;", jump_index)
        self.assertLess(jump_index, set_index)

    def test_map_badge_and_calib_hidden_without_detail(self) -> None:
        """无 detail_*.zip（不含 orig_images）的包：右上区域整体隐藏。"""
        self.assertIn("const detailAvailable = app.detailAvailable === true;", HTML_PAGE)
        self.assertIn("const rawAvailable = app.detailRawAvailable === true;", HTML_PAGE)
        # 标定入口必须以 rawAvailable 为前提；后续新增的其它入口（如 overlayBtn）可继续追加
        self.assertIn("if (btn && rawAvailable && (item.has_calib || app.drawCalibByDefault", HTML_PAGE)


if __name__ == "__main__":
    unittest.main()
