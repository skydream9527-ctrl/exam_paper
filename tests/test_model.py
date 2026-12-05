"""Unit tests for paper definitions, answers and receipts."""

import json
import sys
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / "skills" / "exam-paper"
sys.path.insert(0, str(SKILL / "scripts"))

from model import answers_from_receipt, load_spec, receipt, validate_answers, validate_spec  # noqa: E402

EXAMPLE = SKILL / "references" / "example.json"


def example():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def question(spec, qid):
    return next(q for q in spec["questions"] if q["id"] == qid)


class SpecValidation(unittest.TestCase):
    def test_example_is_valid(self):
        self.assertEqual(load_spec(EXAMPLE)["title"], example()["title"])

    def test_accepts_suggestions_for_each_type(self):
        spec = example()
        question(spec, "scope")["suggest"] = {"answer": ["posts", "comments"], "reason": "两项都已有导出工具。"}
        question(spec, "acceptance")["suggest"] = {"answer": "抽查 20 篇文章", "reason": "覆盖各栏目。"}
        validate_spec(spec)

    def test_rejects_invalid_new_fields(self):
        cases = {
            "empty next": lambda s: s.update(next=" "),
            "empty background": lambda s: question(s, "cutover").update(background=""),
            "reserved option id": lambda s: question(s, "scope")["options"][0].update(id="other"),
            "empty detail": lambda s: question(s, "scope")["options"][1].update(detail=""),
            "too many options": lambda s: question(s, "scope").update(
                options=[{"id": f"o{i}", "label": str(i)} for i in range(26)]),
            "other on text": lambda s: question(s, "acceptance").update(allow_other=True),
            "non-boolean other": lambda s: question(s, "cutover").update(allow_other="yes"),
            "suggest not an object": lambda s: question(s, "cutover").update(suggest="parallel"),
            "suggest without reason": lambda s: question(s, "cutover").update(suggest={"answer": "parallel"}),
            "suggest unknown option": lambda s: question(s, "cutover")["suggest"].update(answer="later"),
            "suggest other": lambda s: question(s, "cutover")["suggest"].update(answer="other"),
            "single suggest list": lambda s: question(s, "cutover")["suggest"].update(answer=["parallel"]),
            "multi suggest empty": lambda s: question(s, "scope").update(suggest={"answer": [], "reason": "r"}),
            "multi suggest duplicate": lambda s: question(s, "scope").update(
                suggest={"answer": ["posts", "posts"], "reason": "r"}),
            "text suggest empty": lambda s: question(s, "acceptance").update(
                suggest={"answer": " ", "reason": "r"}),
        }
        for name, change in cases.items():
            with self.subTest(name):
                spec = example()
                change(spec)
                with self.assertRaises(ValueError):
                    validate_spec(spec)


class AnswersAndReceipts(unittest.TestCase):
    def setUp(self):
        self.spec = validate_spec(example())
        self.required = {"cutover": "parallel", "scope": ["posts"]}

    def test_other_needs_allow_other_and_a_note(self):
        with self.assertRaises(ValueError):
            validate_answers(self.spec, {"old_links": "other"}, {}, final=False)
        validate_answers(self.spec, {"cutover": "other"}, {}, final=False)
        with self.assertRaises(ValueError):
            validate_answers(self.spec, {**self.required, "cutover": "other"}, {"cutover": " "}, final=True)
        validate_answers(self.spec, {**self.required, "cutover": "other"}, {"cutover": "先迁移技术栏目"}, final=True)

    def test_rejects_invalid_notes(self):
        for notes in ({"acceptance": "x"}, {"unknown": "x"}, {"cutover": 1}, ["cutover"], None):
            with self.subTest(notes=notes):
                with self.assertRaises(ValueError):
                    validate_answers(self.spec, {}, notes, final=False)

    def test_submitted_receipt(self):
        answers = {"cutover": "other", "scope": ["posts", "comments"], "acceptance": "抽查 20 篇"}
        notes = {"cutover": "先迁移技术栏目", "scope": "  "}
        result = receipt(self.spec, answers, notes)
        self.assertEqual(result["status"], "submitted")
        self.assertEqual(result["task"], self.spec["task"])
        self.assertEqual(result["score"], {"total": 100, "answered": 90})
        self.assertEqual(result["missing"], [])
        cutover, scope, acceptance, old_links = result["decisions"]
        self.assertEqual(cutover["answer_labels"], ["其他"])
        self.assertEqual(cutover["note"], "先迁移技术栏目")
        self.assertEqual(scope["answer_labels"], ["文章与图片", "评论"])
        self.assertNotIn("note", scope)
        self.assertEqual(acceptance["answer"], "抽查 20 篇")
        self.assertIsNone(old_links["answer"])
        self.assertNotIn("answer_labels", old_links)

    def test_submitted_receipt_requires_required_answers(self):
        with self.assertRaises(ValueError):
            receipt(self.spec, {"cutover": "parallel"}, {})

    def test_receipt_omits_task_when_undefined(self):
        spec = example()
        del spec["task"]
        self.assertNotIn("task", receipt(validate_spec(spec), self.required, {}))

    def test_closed_receipt_lists_missing_required(self):
        result = receipt(self.spec, {"cutover": "parallel", "acceptance": " "}, {}, status="closed")
        self.assertEqual(result["status"], "closed")
        self.assertEqual(result["missing"], ["scope"])
        self.assertEqual(result["score"], {"total": 100, "answered": 45})

    def test_closed_receipt_still_checks_format(self):
        with self.assertRaises(ValueError):
            receipt(self.spec, {"cutover": "later"}, {}, status="closed")

    def test_answers_round_trip_through_receipt(self):
        answers = {"cutover": "other", "scope": ["posts"]}
        notes = {"cutover": "先迁移技术栏目"}
        closed = receipt(self.spec, answers, notes, status="closed")
        self.assertEqual(answers_from_receipt(closed), (answers, notes))
        with self.assertRaises(ValueError):
            answers_from_receipt({"decisions": "broken"})


if __name__ == "__main__":
    unittest.main()
