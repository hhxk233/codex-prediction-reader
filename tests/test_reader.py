"""Synthetic checks only. No access to the desktop, real conversations or app logs."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import datetime as dt

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import read


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.strip = Image.new("RGB", (600, 55), "white")
        ImageDraw.Draw(self.strip).rectangle((16, 12, 120, 30), fill="#aaaaaa")

    def test_classification(self):
        for text, state in [("和Codex一起工作", "placeholder"), ("检查一下？", "candidate"),
                            ("检查一下？Ta b", "tab")]:
            with self.subTest(text=text), patch.object(read, "ocr", return_value=text):
                observed, value = read.classify(self.strip, 1.5)
                self.assertEqual(observed, state)
                if state == "tab":
                    self.assertEqual(value, "检查一下？")

    def test_draft_skips_ocr(self):
        ImageDraw.Draw(self.strip).rectangle((20, 20, 40, 25), fill="black")
        with patch.object(read, "ocr") as engine:
            self.assertEqual(read.classify(self.strip, 1.5), ("dark", ""))
            engine.assert_not_called()

    def test_only_this_turn(self):
        with tempfile.TemporaryDirectory() as d, patch.object(read, "LOGS", [Path(d)]):
            folder = Path(d) / dt.date.today().strftime("%Y/%m/%d")
            folder.mkdir(parents=True)
            log = folder / "sample.log"
            line = "[cumberbatch] cumberbatch_safety_decision sourceThreadId=a sourceTurnId=b suppressed="
            log.write_text(line+"false\n", encoding="ascii")
            self.assertIsNone(read.decision("other", "b", {}))
            self.assertIsNone(read.decision("a", "other", {}))
            self.assertTrue(read.decision("a", "b", {}))
            log.write_text(line+"true\n", encoding="ascii")
            self.assertFalse(read.decision("a", "b", {}))

    def test_safe_report(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "report.html"
            read.write_report(path, "测试", "<script>alert(1)</script>", self.strip)
            result = path.read_text(encoding="utf-8")
            self.assertIn("&lt;script&gt;", result)
            self.assertNotIn("<script>", result)
            self.assertIn("data:image/png;base64,", result)


if __name__ == "__main__":
    unittest.main()
