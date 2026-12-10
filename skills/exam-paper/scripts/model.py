"""Paper definitions, answer validation and receipts."""

import json
import re
from pathlib import Path

OTHER = "other"
OTHER_LABEL = "其他"
MAX_OPTIONS = 25
CHOICE_TYPES = ("single", "multi")
WRITTEN_TYPES = ("blank", "text")
FULL_MARKS = 100
STATUSES = ("submitted", "closed", "expired", "cancelled")
MAX_QUESTIONS = 30
MAX_SPEC_BYTES = 1024 * 1024
# Authoring limits, checked by create: a paper that is short enough to read is short enough to answer.
TEXT_LIMITS = {"title": 120, "context": 4000, "task": 4000, "next": 200}
QUESTION_LIMITS = {"prompt": 300, "background": 2000, "impact": 2000, "unit": 20}
OPTION_LIMITS = {"label": 200, "detail": 1000}
SUGGEST_LIMITS = {"answer": 2000, "reason": 1000}
# Answer limits, checked on every save: they bound what the page can write to disk.
ANSWER_LIMITS = {"blank": 500, "text": 20000}
NOTE_LIMIT = 4000


def nonempty(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 需要非空文本")
    return value


def optional_text(container, key, field):
    if key in container:
        nonempty(container[key], field)


def identifier(value, field):
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", nonempty(value, field)):
        raise ValueError(f"{field} 须以英文字母开头，其余可用字母、数字、下划线或连字符，最长 64 个字符")
    return value


def too_long(text, limit, field):
    if isinstance(text, str) and len(text) > limit:
        # Field paths such as cutover.prompt read better with a space before Chinese text.
        space = " " if field[-1].isascii() else ""
        return f"{field}{space}最多 {limit} 字，当前 {len(text)} 字"
    return None


def records(value, field, minimum=1, maximum=None):
    if not isinstance(value, list) or len(value) < minimum:
        raise ValueError(f"{field} 至少需要 {minimum} 项")
    if maximum is not None and len(value) > maximum:
        raise ValueError(f"{field} 最多 {maximum} 项")
    ids = set()
    for item in value:
        if not isinstance(item, dict):
            raise ValueError(f"{field} 每项须为对象")
        key = identifier(item.get("id"), f"{field}.id")
        if key in ids:
            raise ValueError(f"{field} 标识重复：{key}")
        ids.add(key)
    return value


def one_line(value):
    return "\n" not in value and "\r" not in value


def validate_suggest(q, choices):
    qid, suggest = q["id"], q["suggest"]
    if not isinstance(suggest, dict):
        raise ValueError(f"{qid}.suggest 须为对象")
    nonempty(suggest.get("reason"), f"{qid}.suggest.reason")
    answer = suggest.get("answer")
    if q["type"] in WRITTEN_TYPES:
        nonempty(answer, f"{qid}.suggest.answer")
        if q["type"] == "blank" and not one_line(answer):
            raise ValueError(f"{qid}.suggest.answer 是填空题的建议值，只能写一行")
    elif q["type"] == "single":
        if not isinstance(answer, str) or answer not in choices:
            raise ValueError(f"{qid}.suggest.answer 须为本题的一个选项 id")
    elif not (isinstance(answer, list) and answer
              and all(isinstance(item, str) and item in choices for item in answer)
              and len(set(answer)) == len(answer)):
        raise ValueError(f"{qid}.suggest.answer 须为本题不重复的选项 id 列表")


def validate_choices(q):
    qid = q["id"]
    for option in records(q.get("options"), f"{qid}.options", 2, MAX_OPTIONS):
        if option["id"] == OTHER:
            raise ValueError(f"{qid}.options 不能使用保留标识 {OTHER}")
        nonempty(option.get("label"), f"{qid}.options.label")
        optional_text(option, "detail", f"{qid}.options.detail")
    if "allow_other" in q and type(q["allow_other"]) is not bool:
        raise ValueError(f"{qid}.allow_other 须为布尔值")


def validate_question(q):
    qid = q["id"]
    for key in ("prompt", "impact"):
        nonempty(q.get(key), f"{qid}.{key}")
    optional_text(q, "background", f"{qid}.background")
    if type(q.get("weight")) is not int or q["weight"] < 1:
        raise ValueError(f"{qid}.weight 须为正整数")
    if type(q.get("required")) is not bool:
        raise ValueError(f"{qid}.required 须为布尔值")
    if q.get("type") in CHOICE_TYPES:
        validate_choices(q)
    elif q.get("type") in WRITTEN_TYPES:
        for key in ("options", "allow_other"):
            if key in q:
                raise ValueError(f"{qid} 是{'填空' if q['type'] == 'blank' else '简答'}题，不能设置 {key}")
    else:
        raise ValueError(f"{qid}.type 须为 single、multi、blank 或 text")
    if "unit" in q:
        if q["type"] != "blank":
            raise ValueError(f"{qid} 不是填空题，不能设置 unit")
        nonempty(q["unit"], f"{qid}.unit")
    if "suggest" in q:
        validate_suggest(q, {option["id"] for option in q.get("options", [])})


def validate_spec(spec) -> dict:
    if not isinstance(spec, dict):
        raise ValueError("试卷须为 JSON 对象")
    for key in ("title", "context"):
        nonempty(spec.get(key), key)
    for key in ("task", "next"):
        optional_text(spec, key, key)
    if "task_id" in spec:
        identifier(spec["task_id"], "task_id")
    for q in records(spec.get("questions"), "questions"):
        validate_question(q)
    return spec


def check_weights(spec):
    """Authoring rule for new papers: the scores must rank the decisions.

    Kept apart from validate_spec so papers created before the rule still serve.
    """
    questions = spec["questions"]
    weights = [q["weight"] for q in questions]
    problems = []
    if sum(weights) != FULL_MARKS:
        problems.append(f"整卷分值须合计 {FULL_MARKS} 分，当前合计 {sum(weights)} 分。"
                        "每题的分值就是它在本轮决定中的占比，请按重要性重新分配。")
    climb = next((i for i in range(1, len(weights)) if weights[i] > weights[i - 1]), None)
    if climb is not None:
        ranked = sorted(questions, key=lambda q: -q["weight"])
        order = "、".join(f'{q["id"]}（{q["weight"]}）' for q in ranked)
        problems.append(f"题目须按分值从高到低排列：第 {climb + 1} 题（{weights[climb]} 分）"
                        f"高于第 {climb} 题（{weights[climb - 1]} 分）。建议顺序：{order}。")
    top = max(weights)
    leaders = [str(i) for i, weight in enumerate(weights, 1) if weight == top]
    if len(leaders) > 1:
        problems.append(f"第 {'、'.join(leaders)} 题都是最高分 {top} 分。"
                        "想清楚哪个决定最重要，只让一题拿最高分。")
    if problems:
        raise ValueError("分值需要调整：\n" + "\n".join(f"- {problem}" for problem in problems))


def check_limits(spec):
    """Authoring rule for new papers: report every field that is too long at once."""
    problems = []
    count = len(spec["questions"])
    if count > MAX_QUESTIONS:
        problems.append(f"questions 最多 {MAX_QUESTIONS} 题，当前 {count} 题。一轮只问当前能回答的决定。")
    problems += [too_long(spec.get(key), limit, key) for key, limit in TEXT_LIMITS.items()]
    for q in spec["questions"]:
        qid = q["id"]
        problems += [too_long(q.get(key), limit, f"{qid}.{key}") for key, limit in QUESTION_LIMITS.items()]
        for index, option in enumerate(q.get("options", []), 1):
            problems += [too_long(option.get(key), limit, f"{qid}.options[{index}].{key}")
                         for key, limit in OPTION_LIMITS.items()]
        suggest = q.get("suggest", {})
        problems += [too_long(suggest.get(key), limit, f"{qid}.suggest.{key}") for key, limit in SUGGEST_LIMITS.items()]
    problems = [problem for problem in problems if problem]
    if problems:
        raise ValueError("试卷内容超出长度限制：\n" + "\n".join(f"- {problem}" for problem in problems))


def load_spec(path: Path) -> dict:
    if path.stat().st_size > MAX_SPEC_BYTES:
        raise ValueError(f"{path.name} 超过 1 MiB，请精简题目内容。")
    return validate_spec(json.loads(path.read_text(encoding="utf-8")))


def has_answer(value):
    return bool(value.strip()) if isinstance(value, str) else bool(value)


def chose_other(value):
    return value == OTHER or (isinstance(value, list) and OTHER in value)


def check_value(q, value):
    choices = {option["id"] for option in q.get("options", [])}
    if q.get("allow_other"):
        choices.add(OTHER)
    if q["type"] == "multi":
        if (not isinstance(value, list) or
                any(not isinstance(v, str) or v not in choices for v in value) or
                len(set(value)) != len(value)):
            raise ValueError(f"{q['id']} 需要不重复的有效选项列表")
    elif not isinstance(value, str) or (q["type"] == "single" and value not in choices):
        raise ValueError(f"{q['id']} 答案格式或选项有误")
    elif q["type"] == "blank" and not one_line(value):
        raise ValueError(f"{q['id']} 是填空题，只填一个值，不能换行")
    if q["type"] in ANSWER_LIMITS:
        problem = too_long(value, ANSWER_LIMITS[q["type"]], f"{q['id']} 的回答")
        if problem:
            raise ValueError(problem)


def check_notes(spec, notes):
    if not isinstance(notes, dict):
        raise ValueError("notes 须为对象")
    choice_ids = {q["id"] for q in spec["questions"] if q["type"] in CHOICE_TYPES}
    for qid, note in notes.items():
        if qid not in choice_ids:
            raise ValueError(f"补充说明只适用于卷面上的选择题：{qid}")
        if not isinstance(note, str):
            raise ValueError(f"{qid} 的补充说明须为文本")
        problem = too_long(note, NOTE_LIMIT, f"{qid} 的补充说明")
        if problem:
            raise ValueError(problem)


def validate_answers(spec, answers, notes, final: bool):
    """Check answer shapes; a final hand-in also needs required answers and notes for 「其他」."""
    if not isinstance(answers, dict):
        raise ValueError("answers 须为对象")
    if set(answers).difference(q["id"] for q in spec["questions"]):
        raise ValueError("答案含有卷面之外的题号")
    check_notes(spec, notes)
    for q in spec["questions"]:
        qid = q["id"]
        if qid in answers:
            check_value(q, answers[qid])
        if not final:
            continue
        if q["required"] and not has_answer(answers.get(qid, "")):
            raise ValueError(f"请完成必答题 {qid}")
        if chose_other(answers.get(qid)) and not has_answer(notes.get(qid, "")):
            raise ValueError(f"{qid} 选了「其他」，请在补充说明里写明想法")


def decision(q, value, note):
    if value is not None and not has_answer(value):
        value = None
    row = {key: q[key] for key in ("id", "prompt", "type", "impact", "weight", "required")}
    if "unit" in q:
        row["unit"] = q["unit"]
    row["answer"] = value
    if q["type"] in CHOICE_TYPES and value is not None:
        labels = {option["id"]: option["label"] for option in q["options"]}
        labels[OTHER] = OTHER_LABEL
        row["answer_labels"] = [labels[key] for key in (value if isinstance(value, list) else [value])]
    if isinstance(note, str) and note.strip():
        row["note"] = note
    return row


def receipt(spec, answers, notes, status="submitted", reason=None) -> dict:
    """Build the hand-in record. Only a submitted paper must have every required answer."""
    if status not in STATUSES:
        raise ValueError(f"未知的交卷状态：{status}")
    validate_answers(spec, answers, notes, final=status == "submitted")
    decisions = [decision(q, answers.get(q["id"]), notes.get(q["id"])) for q in spec["questions"]]
    result = {"status": status, "title": spec["title"]}
    if reason:
        result["reason"] = reason
    if "task" in spec:
        result["task"] = spec["task"]
    result["context"] = spec["context"]
    result["score"] = {
        "total": sum(q["weight"] for q in spec["questions"]),
        "answered": sum(row["weight"] for row in decisions if row["answer"] is not None),
    }
    result["missing"] = [row["id"] for row in decisions if row["required"] and row["answer"] is None]
    result["decisions"] = decisions
    return result


def answers_from_receipt(result):
    """Recover the answers and notes recorded in a receipt."""
    rows = result.get("decisions") if isinstance(result, dict) else None
    if not isinstance(rows, list) or not all(isinstance(row, dict) and "id" in row for row in rows):
        raise ValueError("回执格式错误，无法补全。")
    answers = {row["id"]: row["answer"] for row in rows if row.get("answer") is not None}
    notes = {row["id"]: row["note"] for row in rows if row.get("note")}
    return answers, notes
