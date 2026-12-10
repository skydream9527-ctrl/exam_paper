"""Unit tests for paper definitions, answers and receipts."""

import json
import sys
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1] / "skills" / "exam-paper"
sys.path.insert(0, str(SKILL / "scripts"))

from model import (  # noqa: E402
    MAX_QUESTIONS,
    answers_from_receipt,
    check_limits,
    check_weights,
    load_spec,
    receipt,
    validate_answers,
    validate_spec,
)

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
        question(spec, "budget")["suggest"] = {"answer": "0", "reason": "访问量小，免费托管够用。"}
        validate_spec(spec)

    def test_blank_question_without_unit(self):
        spec = example()
        del question(spec, "budget")["unit"]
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
            "unknown type": lambda s: question(s, "budget").update(type="fill"),
            "options on blank": lambda s: question(s, "budget").update(
                options=[{"id": "a", "label": "a"}, {"id": "b", "label": "b"}]),
            "other on blank": lambda s: question(s, "budget").update(allow_other=True),
            "empty unit": lambda s: question(s, "budget").update(unit=" "),
            "unit on choice": lambda s: question(s, "cutover").update(unit="天"),
            "unit on text": lambda s: question(s, "acceptance").update(unit="条"),
            "blank suggest list": lambda s: question(s, "budget").update(suggest={"answer": ["0"], "reason": "r"}),
            "blank suggest two lines": lambda s: question(s, "budget").update(
                suggest={"answer": "0\n50", "reason": "r"}),
        }
        for name, change in cases.items():
            spec = example()
            change(spec)
            with self.subTest(name), self.assertRaises(ValueError):
                validate_spec(spec)


class WeightPlan(unittest.TestCase):
    """create checks that the scores rank the decisions; serve and record do not."""

    @staticmethod
    def weighted(*weights):
        spec = example()
        spec["questions"] = spec["questions"][:len(weights)]
        for q, weight in zip(spec["questions"], weights):
            q["weight"] = weight
        # Structure stays valid, so papers made before the rule can still be served.
        return validate_spec(spec)

    def problems(self, *weights):
        with self.assertRaises(ValueError) as caught:
            check_weights(self.weighted(*weights))
        return str(caught.exception)

    def test_example_ranks_its_decisions(self):
        check_weights(load_spec(EXAMPLE))

    def test_a_single_question_takes_every_point(self):
        check_weights(self.weighted(100))

    def test_scores_add_up_to_100(self):
        self.assertIn("当前合计 95 分", self.problems(50, 30, 15))
        self.assertIn("当前合计 105 分", self.problems(50, 30, 25))

    def test_questions_run_from_high_to_low(self):
        message = self.problems(40, 20, 30, 10)
        self.assertIn("从高到低", message)
        self.assertIn("第 3 题", message)
        self.assertIn("cutover（40）、acceptance（30）、scope（20）、budget（10）", message)
        check_weights(self.weighted(50, 20, 20, 10))

    def test_one_question_has_the_top_score(self):
        message = self.problems(40, 40, 20)
        self.assertIn("第 1、2 题都是最高分 40 分", message)

    def test_reports_every_problem_at_once(self):
        message = self.problems(30, 40, 40)
        for part in ("当前合计 110 分", "从高到低", "都是最高分 40 分"):
            self.assertIn(part, message)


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
        for notes in ({"acceptance": "x"}, {"budget": "x"}, {"unknown": "x"}, {"cutover": 1}, ["cutover"], None):
            with self.subTest(notes=notes), self.assertRaises(ValueError):
                validate_answers(self.spec, {}, notes, final=False)

    def test_blank_takes_one_line_of_text(self):
        validate_answers(self.spec, {"budget": "50 左右"}, {}, final=False)
        for value in ("50\n80", 50, ["50"]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_answers(self.spec, {"budget": value}, {}, final=False)

    def test_submitted_receipt(self):
        answers = {"cutover": "other", "scope": ["posts", "comments"], "acceptance": "抽查 20 篇", "budget": "50"}
        notes = {"cutover": "先迁移技术栏目", "scope": "  "}
        result = receipt(self.spec, answers, notes)
        self.assertEqual(result["status"], "submitted")
        self.assertEqual(result["task"], self.spec["task"])
        self.assertEqual(result["score"], {"total": 100, "answered": 92})
        self.assertEqual(result["missing"], [])
        cutover, scope, acceptance, budget, old_links = result["decisions"]
        self.assertEqual(cutover["answer_labels"], ["其他"])
        self.assertEqual(cutover["note"], "先迁移技术栏目")
        self.assertEqual(scope["answer_labels"], ["文章与图片", "评论"])
        self.assertNotIn("note", scope)
        self.assertEqual(acceptance["answer"], "抽查 20 篇")
        self.assertNotIn("unit", acceptance)
        self.assertEqual((budget["answer"], budget["unit"]), ("50", "元/月"))
        self.assertNotIn("answer_labels", budget)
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
        self.assertEqual(result["score"], {"total": 100, "answered": 40})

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


class Limits(unittest.TestCase):
    def problems(self, change):
        spec = example()
        change(spec)
        with self.assertRaises(ValueError) as caught:
            check_limits(validate_spec(spec))
        return str(caught.exception)

    def test_example_is_within_limits(self):
        check_limits(load_spec(EXAMPLE))

    def test_question_count(self):
        def many(spec):
            template = question(spec, "acceptance")
            spec["questions"] = [{**template, "id": f"q{i}"} for i in range(MAX_QUESTIONS + 1)]
        self.assertIn(f"最多 {MAX_QUESTIONS} 题，当前 {MAX_QUESTIONS + 1} 题", self.problems(many))

    def test_every_long_field_is_named_at_once(self):
        def long(spec):
            spec["title"] = "卷" * 121
            question(spec, "cutover")["prompt"] = "问" * 301
            question(spec, "scope")["options"][0]["label"] = "项" * 201
        message = self.problems(long)
        for part in ("title 最多 120 字，当前 121 字", "cutover.prompt 最多 300 字，当前 301 字",
                     "scope.options[1].label 最多 200 字"):
            self.assertIn(part, message)

    def test_long_identifiers_are_invalid(self):
        spec = example()
        question(spec, "budget")["id"] = "b" * 65
        with self.assertRaises(ValueError):
            validate_spec(spec)

    def test_answer_lengths(self):
        spec = validate_spec(example())
        validate_answers(spec, {"budget": "5" * 500, "acceptance": "字" * 20000}, {"cutover": "注" * 4000}, final=False)
        cases = [({"budget": "5" * 501}, {}, "budget"), ({"acceptance": "字" * 20001}, {}, "acceptance"),
                 ({}, {"cutover": "注" * 4001}, "cutover")]
        for answers, notes, field in cases:
            with self.subTest(field=field), self.assertRaises(ValueError) as caught:
                validate_answers(spec, answers, notes, final=False)
            self.assertIn(field, str(caught.exception))
            self.assertIn("最多", str(caught.exception))

    def test_oversized_spec_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "big.json"
            spec = example()
            spec["context"] = "x" * (1024 * 1024)
            path.write_text(json.dumps(spec), encoding="utf-8")
            with self.assertRaises(ValueError) as caught:
                load_spec(path)
            self.assertIn("1 MiB", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
