"""Markdown output: the paper and the hand-off material."""

import html
import re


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
