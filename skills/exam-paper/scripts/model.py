"""Shared paper format, Markdown export and answer validation."""

import html
import json
from pathlib import Path
import re


def nonempty(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 需要非空文本")
    return value


def identifier(value, field):
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", nonempty(value, field)):
        raise ValueError(f"{field} 须以英文字母开头，其余可用字母、数字、下划线或连字符")
    return value


def records(value, field, minimum=1):
    if not isinstance(value, list) or len(value) < minimum:
        raise ValueError(f"{field} 至少需要 {minimum} 项")
    ids = set()
    for item in value:
        if not isinstance(item, dict):
            raise ValueError(f"{field} 每项须为对象")
        key = identifier(item.get("id"), f"{field}.id")
        if key in ids:
            raise ValueError(f"{field} 标识重复：{key}")
        ids.add(key)
    return value


def load_spec(path: Path) -> dict:
    spec = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(spec, dict):
        raise ValueError("试卷须为 JSON 对象")
    for key in ("title", "context"):
        nonempty(spec.get(key), key)
    if "task" in spec:
        nonempty(spec["task"], "task")
    for q in records(spec.get("questions"), "questions"):
        qid = q["id"]
        for key in ("prompt", "impact"):
            nonempty(q.get(key), f"{qid}.{key}")
        if type(q.get("weight")) is not int or q["weight"] < 1:
            raise ValueError(f"{qid}.weight 须为正整数")
        if type(q.get("required")) is not bool:
            raise ValueError(f"{qid}.required 须为布尔值")
        if q.get("type") in ("single", "multi"):
            for option in records(q.get("options"), f"{qid}.options", 2):
                nonempty(option.get("label"), f"{qid}.options.label")
        elif q.get("type") == "text":
            if "options" in q:
                raise ValueError(f"{qid} 简答题无需 options")
        else:
            raise ValueError(f"{qid}.type 须为 single、multi 或 text")
    return spec


def md(value):
    # Render authored text literally, including Markdown metacharacters.
    value = html.escape(" ".join(value.split()), quote=False)
    return re.sub(r"([\\`*_{}\[\]()#+.!|>~-])", r"\\\1", value)


TYPES = {"single": "单选", "multi": "多选", "text": "简答"}


def render_markdown(spec) -> str:
    questions = spec["questions"]
    total = sum(q["weight"] for q in questions)
    lines = [f'# {md(spec["title"])}', "", md(spec["context"]), "",
             f"共 {len(questions)} 题 · 决策权重合计 {total} 分", "",
             "在本地答题页填写并提交，也可按题号在聊天中回复。", ""]
    for index, q in enumerate(questions, 1):
        required = "必答" if q["required"] else "选答"
        lines.extend([f'## {index}. {md(q["prompt"])}', "",
                      f'`{q["id"]}` · {TYPES[q["type"]]} · {q["weight"]} 分 · {required}',
                      "", f'影响范围：{md(q["impact"])}', ""])
        for opt in q.get("options", []):
            lines.append(f'- [ ] `{opt["id"]}`　{md(opt["label"])}')
        if q.get("options"):
            lines.append("")
        lines.extend(["答：________________________________", ""])
    return "\n".join(lines)


def validate_answers(spec, answers, final: bool):
    if not isinstance(answers, dict):
        raise ValueError("answers 须为对象")
    if set(answers).difference(q["id"] for q in spec["questions"]):
        raise ValueError("答案含有卷面之外的题号")
    for q in spec["questions"]:
        qid = q["id"]
        if qid not in answers:
            if final and q["required"]:
                raise ValueError(f"请完成必答题 {qid}")
            continue
        value = answers[qid]
        choices = {opt["id"] for opt in q.get("options", [])}
        if q["type"] == "multi":
            if (not isinstance(value, list) or
                    any(not isinstance(v, str) or v not in choices for v in value) or
                    len(set(value)) != len(value)):
                raise ValueError(f"{qid} 需要不重复的有效选项列表")
            answered = bool(value)
        else:
            if not isinstance(value, str) or (q["type"] == "single" and value not in choices):
                raise ValueError(f"{qid} 答案格式或选项有误")
            answered = bool(value.strip())
        if final and q["required"] and not answered:
            raise ValueError(f"请完成必答题 {qid}")


def receipt(spec, answers) -> dict:
    validate_answers(spec, answers, final=True)
    decisions = []
    for q in spec["questions"]:
        value = answers.get(q["id"])
        if (isinstance(value, str) and not value.strip()) or value == []:
            value = None
        row = {key: q[key] for key in ("id", "prompt", "type", "impact", "weight", "required")}
        row["answer"] = value
        if q["type"] != "text" and value is not None:
            labels = {item["id"]: item["label"] for item in q["options"]}
            row["answer_labels"] = [labels[k] for k in value] if isinstance(value, list) else [labels[value]]
        decisions.append(row)
    return {"status": "submitted", "title": spec["title"], "context": spec["context"], "decisions": decisions}


def render_handoff(spec, result) -> str:
    lines = [
        f'# 交接 · {md(result["title"])}',
        "",
        "## 原任务",
        "",
        *(md(line) for line in spec.get("task", result["context"]).splitlines()),
        "",
    ]
    if "task" in spec and spec["task"] != result["context"]:
        lines.extend(["## 本轮背景", "", md(result["context"]), ""])
    confirmed = [row for row in result["decisions"] if row["answer"] is not None]
    pending = [row for row in result["decisions"] if row["answer"] is None]
    lines.extend(["## 已确认的决定", ""])
    if not confirmed:
        lines.extend(["本轮没有已确认的决定。", ""])
    for row in confirmed:
        lines.extend([f'### {row["id"]} · {md(row["prompt"])}', "", md(row["impact"]), ""])
        if row["type"] == "text":
            lines.extend("> " + md(line) for line in row["answer"].splitlines())
        else:
            lines.extend("- " + md(label) for label in row["answer_labels"])
        lines.append("")
    lines.extend(["## 待确认的事项", ""])
    if pending:
        lines.extend(f'- {row["id"]} · {md(row["prompt"])}' for row in pending)
    else:
        lines.append("本轮题目均已作答。")
    lines.extend(["", "[本轮卷面](paper.md) · [完整回执](answers.json)", ""])
    return "\n".join(lines)
