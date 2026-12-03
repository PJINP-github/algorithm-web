"""mode2 清单嵌图的极限压缩策略守卫测试。

背景：mode2（审核报告）清单里图片只作缩略图查看，此前按无损 PNG 嵌入，
大图站点的清单可到 1.8 GB。现在 mode2 走 checklist_image_compress.mode2 子块：
JPEG + 低质量 + 小边长 + 4:2:0 抽样，classic 样式保持原策略不受影响。
"""

import tempfile
import unittest
from pathlib import Path

from PIL import Image

import interactive_mode as im

CONFIG_DIR = Path(__file__).resolve().parent


class ChecklistImageCompressTest(unittest.TestCase):
    def test_mode2_block_overrides_generic_settings(self) -> None:
        for name in ("config-1.yaml", "config-2.yaml", "config-3.yaml"):
            cfg = im.load_checklist_image_compress(CONFIG_DIR / name)
            mode2 = im.checklist_compress_for_style(cfg, "mode2")
            self.assertEqual(mode2["format"], "jpeg", name)
            # 各份配置允许按站点微调，只约束在“缩略图”区间内
            self.assertLessEqual(mode2["quality"], 60, name)
            self.assertGreaterEqual(mode2["quality"], 1, name)
            self.assertLessEqual(mode2["max_side"], 800, name)
        # 默认（标准用户）配置固定为 45 / 480
        default_cfg = im.load_checklist_image_compress(CONFIG_DIR / "config-3.yaml")
        default_mode2 = im.checklist_compress_for_style(default_cfg, "mode2")
        self.assertEqual(default_mode2["quality"], 45)
        self.assertEqual(default_mode2["max_side"], 480)

    def test_classic_keeps_generic_settings(self) -> None:
        cfg = im.load_checklist_image_compress(CONFIG_DIR / "config-3.yaml")
        classic = im.checklist_compress_for_style(cfg, "classic")
        self.assertEqual(classic["format"], "png")
        self.assertEqual(classic["compress_level"], 6)
        self.assertEqual(classic["max_side"], 1600)

    def test_mode2_values_are_clamped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cfg.yaml"
            path.write_text(
                "checklist_image_compress:\n"
                "  enabled: true\n"
                "  format: png\n"
                "  max_side: 1600\n"
                "  mode2:\n"
                "    enabled: true\n"
                "    format: png\n"
                "    quality: 0\n"
                "    max_side: 10\n",
                encoding="utf-8",
            )
            cfg = im.load_checklist_image_compress(path)
            self.assertEqual(cfg["mode2"]["quality"], 1)
            self.assertEqual(cfg["mode2"]["max_side"], 64)
            self.assertEqual(cfg["max_side"], 1600)

    def test_mode2_embed_is_smaller_thumbnail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "big.jpg"
            # 噪声图模拟现场照片：PNG 压不动、JPEG 缩略图收益明显
            Image.effect_noise((1600, 900), 48).convert("RGB").save(src, quality=92)

            cfg = im.load_checklist_image_compress(CONFIG_DIR / "config-3.yaml")
            classic = im.checklist_embed_image_path(
                src, "classic", im.checklist_compress_for_style(cfg, "classic"), root / "c"
            )
            mode2 = im.checklist_embed_image_path(
                src, "mode2", im.checklist_compress_for_style(cfg, "mode2"), root / "m"
            )
            self.assertEqual(mode2.suffix.lower(), ".jpg")
            self.assertLessEqual(max(Image.open(mode2).size), 480)
            self.assertEqual(classic.suffix.lower(), ".png")
            self.assertLess(mode2.stat().st_size, classic.stat().st_size / 10)


if __name__ == "__main__":
    unittest.main()
