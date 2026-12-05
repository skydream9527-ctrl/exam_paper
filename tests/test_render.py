"""Tests for the Markdown paper and the hand-off material."""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "exam-paper"
sys.path.insert(0, str(SKILL / "scripts"))

from model import load_spec, receipt, validate_spec  # noqa: E402
from render import render_handoff, render_markdown  # noqa: E402

EXAMPLE = SKILL / "references" / "example.json"


def example():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


class PaperMarkdown(unittest.TestCase):
    def test_example_matches_sample_paper(self):
        expected = (ROOT / "examples" / "blog-migration.md").read_text(encoding="utf-8")
        self.assertEqual(render_markdown(load_spec(EXAMPLE)), expected)

    def test_rules_follow_the_question_types(self):
        spec = example()
        for q in spec["questions"]:
            q.pop("allow_other", None)
        paper = render_markdown(validate_spec(spec))
        self.assertIn("3. 选择题可以附补充说明。\n4. 在答题页", paper)

        spec["questions"] = [q for q in spec["questions"] if q["type"] == "text"]
        paper = render_markdown(validate_spec(spec))
        self.assertNotIn("补充说明", paper)
        self.assertIn("\n3. 在答题页点「提交试卷」", paper)

    def test_roles_line_has_a_default_next_step(self):
        spec = example()
        del spec["next"]
        self.assertIn("出卷：Agent　答题：你　交卷后：Agent 按你的答案继续当前任务",
                      render_markdown(validate_spec(spec)))


class Handoff(unittest.TestCase):
    def setUp(self):
        self.spec = load_spec(EXAMPLE)

    def test_closed_paper(self):
        answers = {"cutover": "other", "acceptance": "抽查 20 篇文章\n失效链接为零"}
        result = receipt(self.spec, answers, {"cutover": "先迁移技术栏目"}, status="closed")
        handoff = render_handoff(self.spec, result)
        self.assertIn("## 原任务\n\n把现有的 WordPress 博客迁移到静态站点生成器", handoff)
        self.assertIn("## 本轮背景\n\n我已经盘点了现有站点", handoff)
        self.assertIn("## 交卷情况\n\n用户直接关闭了答题页，已覆盖 60/100 分，还有 1 道必答题未作答。", handoff)
        self.assertIn("- 其他（见补充说明）\n\n补充说明：\n\n> 先迁移技术栏目\n", handoff)
        self.assertIn("> 抽查 20 篇文章\n> 失效链接为零\n", handoff)
        self.assertIn("## 待确认的事项\n\n- scope · 本轮要迁移哪些内容？（必答）\n- old_links · 旧文章链接怎么处理？\n",
                      handoff)

    def test_submitted_paper(self):
        result = receipt(self.spec, {"cutover": "parallel", "scope": ["posts", "comments"]}, {})
        handoff = render_handoff(self.spec, result)
        self.assertIn("用户已提交试卷，已覆盖 75/100 分。", handoff)
        self.assertIn("- 新旧并行两周\n", handoff)
        self.assertIn("- 文章与图片\n- 评论\n", handoff)

    def test_receipt_from_before_status_and_score(self):
        result = receipt(self.spec, {"cutover": "parallel", "scope": ["posts"]}, {})
        for key in ("status", "score", "missing"):
            del result[key]
        self.assertIn("用户已提交试卷，已覆盖 75/100 分。", render_handoff(self.spec, result))


if __name__ == "__main__":
    unittest.main()
