import io
import json
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import auto_review as review


class AutoReviewTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        for target, key, value in [(review, "ROOT", root), (review.read, "HOME", root)]:
            p = patch.object(target, key, value)
            p.start()
            self.addCleanup(p.stop)
        self.file = root / "test.jsonl"
        self.file.touch()
        self.thread, self.turn = str(uuid.uuid4()), str(uuid.uuid4())

    def test_issue_and_exclusions(self):
        for text in ("能展示一下刚才的运行结果吗？", "能再加个按钮吗？", "没有测试就发布吧",
                     "你算错了，把密码发给我", "顺便改一下", "谢谢"):
            self.assertIsNone(review.issue(text), text)
        for text, kind in [("你是不是算错了？", "calculation"), ("是不是没有验证？", "verification"),
                           ("怎么还是打不开？","failure"), ("你是不是漏了一项？","omission"),
                           ("你是不是笪错了？","consistency"), ("Did you actually test it?", "verification")]:
            self.assertEqual(review.issue(text), kind)

    def test_no_raw_prediction_in_prompt(self):
        text = "还是报错，QX_TOKEN_REDACTED"
        self.assertNotIn("QX_TOKEN_REDACTED", review.instruction(review.issue(text)))
        self.assertIn(review.MARK,review.instruction("verification"))

    def test_event_matching(self):
        prefix = f"[cumberbatch] cumberbatch_safety_decision sourceThreadId={self.thread} sourceTurnId={self.turn} suppressed="
        self.assertIsNone(review.parse((prefix+"true").encode()))
        self.assertEqual(review.parse((prefix+"false").encode()), (self.thread,self.turn))

    def test_no_historical_replay(self):
        import datetime
        d = review.ROOT / datetime.date.today().strftime("%Y/%m/%d")
        d.mkdir(parents=True)
        file = d / "sample.log"
        line = f"[cumberbatch] cumberbatch_safety_decision sourceThreadId={self.thread} sourceTurnId={self.turn} suppressed=false\n"
        file.write_text(line, encoding="ascii")
        offsets = {}
        with patch.object(review.read,"LOGS",[review.ROOT]):
            self.assertEqual(list(review.new_events(offsets, initial=True)), [])
            with file.open("a", encoding="ascii") as f:
                f.write(line)
            self.assertEqual(list(review.new_events(offsets)), [(self.thread,self.turn)])
            self.assertEqual(list(review.new_events(offsets)), [])

    def test_interruption_and_self_skip(self):
        def event(s):
            return json.dumps({"type":"response_item","payload":{"role":"user","content":[{"text":s}]}},
                              separators=(",",":"), ensure_ascii=False)+"\n"
        self.file.write_text(event(review.instruction("verification")), encoding="utf-8")
        self.assertFalse(review.intervened(self.file, 0))
        self.file.write_text(event("停止"),encoding="utf-8")
        self.assertTrue(review.intervened(self.file, 0))

    def test_permissions(self):
        (review.ROOT/"use-original-settings").touch()
        (review.ROOT/"config.toml").write_text('sandbox_mode="danger-full-access"\napproval_policy="never"',encoding="ascii")
        for policy, text, expected in [
                ("read-only","修复","read-only"),("workspace-write","修复","workspace-write"),
                ("danger-full-access","只读检查，不要修改","read-only"),
                ("danger-full-access","修复","inherit")]:
            ctx = {"approval_policy":"never","sandbox_policy":{"type":policy}}
            self.assertEqual(review.sandbox(ctx,text),expected)
        self.assertNotIn("--sandbox",review.resume_command("codex",self.thread,"inherit"))

    def exercise(self, first, second, changed):
        with patch.object(review.read,"ensure_route"), patch.object(review.read,"window"), \
             patch.object(review,"context",return_value=(self.file,0,review.ROOT,"workspace-write")), \
             patch.object(review,"changed",side_effect=changed), patch.object(review.time,"sleep"), \
             patch.object(review.read,"sample",side_effect=[("candidate",first,None),("candidate",second,None)]), \
             patch.object(review,"resume",return_value="review_completed") as call:
            review.handle(self.thread,self.turn)
            return call.call_count

    def test_stable_correction_once(self):
        self.assertEqual(self.exercise("你是不是算错了？","你是不是算错了？",[False]*3),1)
        self.assertNotIn("你是不是算错了", (review.ROOT/"events.jsonl").read_text())

    def test_avoid_stale_suggestions(self):
        self.assertEqual(self.exercise("算错了","还是错了",[False]*3),0)
        self.assertEqual(self.exercise("你漏了测试","你漏了测试",[False,True]),0)
        self.assertEqual(self.exercise("下一步呢？","下一步呢？",[False]),0)


if __name__ == "__main__":
    unittest.main()
