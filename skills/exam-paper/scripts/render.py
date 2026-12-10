"""Markdown output: the paper and the hand-off material."""

import html
import re

from model import CHOICE_TYPES, OTHER

TYPES = {"single": "单选", "multi": "多选", "blank": "填空", "text": "简答"}
DEFAULT_NEXT = "Agent 按你的答案继续当前任务"
BLANK = "_" * 32
SHORT_BLANK = "_" * 16


def md(value):
    # Render authored text literally, including Markdown metacharacters.
    value = html.escape(" ".join(value.split()), quote=False)
    return re.sub(r"([\\`*_{}\[\]()#+.!|>~-])", r"\\\1", value)


def quoted(text):
    return ["> " + md(line) for line in text.splitlines()]


def letter(index):
    return chr(ord("A") + index)


def with_unit(value, q):
    return f'{value} {md(q["unit"])}' if q.get("unit") else value


def requirement(q):
    return "必答" if q["required"] else "选答"


def rules(questions):
    total = sum(q["weight"] for q in questions)
    items = [
        f"本卷共 {len(questions)} 题，满分 {total} 分。分值代表这个决定对项目的影响，分越高越值得细想。",
        "标「必答」的题答完才能交卷。选答题拿不准可以留空，Agent 会当作待定。",
    ]
    choices = [q for q in questions if q["type"] in CHOICE_TYPES]
    if choices:
        note = "选择题可以附补充说明。"
        if any(q.get("allow_other") for q in choices):
            note += "选项都不合适时，选「其他」并写明想法。"
        items.append(note)
    items.append("在答题页点「提交试卷」交卷，直接关闭页面默认也会交卷；想稍后再答，点「暂存并关闭」。"
                 "也可以按题号在聊天中回复，例如「1B 2AC」。")
    return [f"{number}. {text}" for number, text in enumerate(items, 1)]


def suggestion(q):
    if "suggest" not in q:
        return []
    answer = q["suggest"]["answer"]
    if q["type"] not in CHOICE_TYPES:
        shown = with_unit(md(answer), q)
    else:
        lettered = {option["id"]: f'{letter(i)}. {md(option["label"])}' for i, option in enumerate(q["options"])}
        shown = "、".join(lettered[key] for key in (answer if isinstance(answer, list) else [answer]))
    return [f"> **Agent 建议**：{shown}", ">", f'> 理由：{md(q["suggest"]["reason"])}', ""]


def question_markdown(number, q):
    lines = [f'## {number}. {md(q["prompt"])}（{q["weight"]} 分）', "", f'{TYPES[q["type"]]} · {requirement(q)}', ""]
    if "background" in q:
        lines += [f'**背景**：{md(q["background"])}', ""]
    lines += [f'**影响**：{md(q["impact"])}', ""]
    if q["type"] == "text":
        return lines + suggestion(q) + [f"答：{BLANK}", ""]
    if q["type"] == "blank":
        return lines + suggestion(q) + [f"答：{with_unit(SHORT_BLANK, q)}", ""]
    for index, option in enumerate(q["options"]):
        detail = f' —— {md(option["detail"])}' if "detail" in option else ""
        lines.append(f'- [ ] **{letter(index)}.** {md(option["label"])}{detail}')
    if q.get("allow_other"):
        lines.append(f'- [ ] **{letter(len(q["options"]))}.** 其他：{SHORT_BLANK}')
    return lines + [""] + suggestion(q) + [f"补充说明：{BLANK}", ""]


def render_markdown(spec) -> str:
    questions = spec["questions"]
    lines = [
        f'# {md(spec["title"])}', "",
        f'**项目决策确认卷**　出卷：Agent　答题：你　交卷后：{md(spec.get("next", DEFAULT_NEXT))}', "",
        "## 答题须知", "", *rules(questions), "",
        "## 本轮背景", "", md(spec["context"]), "",
        "## 分值总览", "", "| 题号 | 题目 | 题型 | 分值 | 要求 |", "| --- | --- | --- | --- | --- |",
    ]
    lines += [f'| {number} | {md(q["prompt"])} | {TYPES[q["type"]]} | {q["weight"]} | {requirement(q)} |'
              for number, q in enumerate(questions, 1)]
    lines += ["", "---", ""]
    for number, q in enumerate(questions, 1):
        lines += question_markdown(number, q)
    return "\n".join(lines)


def hand_in_summary(result):
    rows = result["decisions"]
    score = result.get("score") or {
        "total": sum(row["weight"] for row in rows),
        "answered": sum(row["weight"] for row in rows if row["answer"] is not None),
    }
    covered = f'已覆盖 {score["answered"]}/{score["total"]} 分'
    state = result.get("status", "submitted")
    if state == "submitted":
        return f"用户已提交试卷，{covered}。"
    if state == "cancelled":
        return f"本轮试卷已取消，不要按其中的答案继续原任务。取消时的草稿{covered}。"
    missing = len(result.get("missing", []))
    rest = f"还有 {missing} 道必答题未作答" if missing else "必答题均已作答"
    how = "试卷到截止时间仍未提交" if state == "expired" else "用户直接关闭了答题页"
    return f"{how}，{covered}，{rest}。"


def decision_markdown(row):
    lines = [f'### {row["id"]} · {md(row["prompt"])}', "", md(row["impact"]), ""]
    if row["type"] == "text":
        lines += quoted(row["answer"])
    elif row["type"] == "blank":
        lines.append("> " + with_unit(md(row["answer"]), row))
    else:
        keys = row["answer"] if isinstance(row["answer"], list) else [row["answer"]]
        lines += ["- " + ("其他（见补充说明）" if key == OTHER else md(label))
                  for key, label in zip(keys, row["answer_labels"])]
    lines.append("")
    if row.get("note"):
        lines += ["补充说明：", "", *quoted(row["note"]), ""]
    return lines


def continuation(event_id):
    if event_id is None:
        return []
    return ["## 续作提示", "",
            f"完成事件 `{event_id}`。续作前在试卷目录运行 `paper.py ack`；"
            "提示已确认过时，说明已有回合接手，不要重复执行后续任务。", ""]


def render_handoff(spec, result, event_id=None) -> str:
    lines = [f'# 交接 · {md(result["title"])}', "", "## 原任务", "",
             *(md(line) for line in spec.get("task", result["context"]).splitlines()), ""]
    if "task" in spec and spec["task"] != result["context"]:
        lines += ["## 本轮背景", "", md(result["context"]), ""]
    lines += ["## 交卷情况", "", hand_in_summary(result), "", "## 已确认的决定", ""]
    confirmed = [row for row in result["decisions"] if row["answer"] is not None]
    if not confirmed:
        lines += ["本轮没有已确认的决定。", ""]
    for row in confirmed:
        lines += decision_markdown(row)
    lines += ["## 待确认的事项", ""]
    pending = [row for row in result["decisions"] if row["answer"] is None]
    lines += [f'- {row["id"]} · {md(row["prompt"])}{"（必答）" if row["required"] else ""}' for row in pending]
    if not pending:
        lines.append("本轮题目均已作答。")
    lines += ["", *continuation(event_id), "[本轮卷面](paper.md) · [完整回执](answers.json)", ""]
    return "\n".join(lines)
