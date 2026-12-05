# Agent Question Paper Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the design in `docs/superpowers/specs/2026-12-05-agent-question-paper-design.md`: clearer exam-style papers, notes and an "other" option, receipts with status, score and missing answers, close-to-submit, and `record` completing closed receipts.

**Architecture:** Python 3.9+ standard library only. Split `scripts/` by responsibility: validation and receipts (`model.py`), Markdown output (`render.py`), file helpers (`files.py`), HTTP service (`server.py`), CLI (`paper.py`). The answer page stays a single static `assets/paper.html`.

**Tech Stack:** Python `unittest`, `http.server`, vanilla JS.

Test command used throughout: `python3 -B -m unittest discover -s tests -v` (run from the repository root).

---

### Task 1: Split modules without behavior change

**Files:**
- Create: `skills/exam-paper/scripts/files.py`: `write_atomic(path, content)`, `json_text(value)`, `serving_lock(directory, busy=...)`, `REMOTE_LINK_NOTE`, `links_markdown(*links)`, `set_paper_session(directory, body)`
- Create: `skills/exam-paper/scripts/render.py`: `md(value)`, `render_markdown(spec)`, `render_handoff(spec, result)` (moved from `model.py`)
- Create: `skills/exam-paper/scripts/server.py`: `PaperServer`, `PaperHandler`, `https_endpoint`, `session_token` (moved from `paper.py`)
- Modify: `skills/exam-paper/scripts/paper.py`: keeps `create`, `announce`, `deliver`, `serve`, `record`, `main`

- [ ] Move code verbatim; fix imports only.
- [ ] Run the test command. Expected: 4 tests OK.
- [ ] Commit `refactor: split exam-paper scripts by responsibility`.

### Task 2: Validate the new question fields

**Files:**
- Modify: `skills/exam-paper/scripts/model.py`: add `OTHER = "other"`, `MAX_OPTIONS = 25`, `validate_spec(spec) -> dict`; `load_spec(path)` reads the JSON and calls it
- Create: `tests/test_model.py` (adds `scripts/` to `sys.path`)

Tests (each invalid case is a `subTest` asserting `ValueError`):
- `references/example.json` passes `load_spec`.
- Rejected: empty `next`; empty `background`; option id `other`; empty `detail`; 26 options; `allow_other` on a text question; non-boolean `allow_other`; `suggest` without `reason`; single `suggest.answer` not an option; multi `suggest.answer` empty or duplicated; text `suggest.answer` empty.

- [ ] Write the tests and confirm they fail.
- [ ] Implement `validate_spec`. Keep existing rules and messages.
- [ ] Run the test command. Expected: all pass.
- [ ] Commit `feat: validate background, option details, other and suggestions`.

### Task 3: Answers with notes, receipts with status, score and missing

**Files:**
- Modify: `skills/exam-paper/scripts/model.py`:
  - `validate_answers(spec, answers, notes, final)`
  - `receipt(spec, answers, notes, status="submitted") -> dict`
  - `answers_from_receipt(result) -> (answers, notes)`
- Test: `tests/test_model.py`

Tests:
- `other` is rejected when `allow_other` is false. With `allow_other`, `other` plus an empty note passes as a draft and fails a final check.
- Notes on a text question or an unknown id are rejected; non-string notes are rejected.
- A submitted receipt has `score.total == 100`, `score.answered` equal to the answered weights, `missing == []`, `answer_labels == ["其他"]` with `note` for `other`, `answer: null` and no `answer_labels` for unanswered questions, and `task` copied from the spec.
- A closed receipt with an unanswered required question validates the format only and lists the question in `missing`.
- `answers_from_receipt(receipt(...))` returns the original answers and non-empty notes.

- [ ] Write the tests and confirm they fail.
- [ ] Implement. Callers in `server.py` and `paper.py` pass `notes` (empty dict until Task 5).
- [ ] Run the test command. Expected: all pass.
- [ ] Commit `feat: report status, score and missing answers in receipts`.

### Task 4: Render the new paper and hand-off

**Files:**
- Modify: `skills/exam-paper/scripts/render.py`
- Create: `tests/test_render.py`

Tests:
- `render_markdown(load_spec(example)) == examples/blog-migration.md` (exact text).
- With no `allow_other` anywhere, rule 3 of the instructions ends after "选择题可以附补充说明。". With no choice questions, rule 3 is omitted and the rules renumber.
- `render_handoff` for a closed receipt says the page was closed, shows coverage, lists `其他（见补充说明）` with the note quoted, and marks missing required questions `（必答）` under 待确认的事项.

- [ ] Write the tests and confirm they fail.
- [ ] Implement to match the golden file exactly.
- [ ] Run the test command. Expected: all pass.
- [ ] Commit `feat: render exam-style papers with roles, rules and score overview`.

### Task 5: Serve notes and migrate the round-trip tests

**Files:**
- Modify: `skills/exam-paper/scripts/server.py`: draft, submit and state carry `notes`; `draft.json` stores `notes` (older drafts default to `{}`); `form_spec` adds `next`
- Modify: `tests/test_round_trip.py`: use `references/example.json` and its ids
- Delete: `tests/fixtures/appointment.json`

- [ ] Rewrite the round-trip tests with the new example, including a submit with `other` and a note. Confirm the note test fails.
- [ ] Implement.
- [ ] Run the test command. Expected: all pass.
- [ ] Commit `feat: save notes with drafts and submissions`.

### Task 6: Close the paper when the page is left

**Files:**
- Modify: `skills/exam-paper/scripts/server.py`: `leave` route; `PaperServer(..., close_grace)`; any valid request cancels the pending close; when the countdown ends, write a `closed` receipt and shut down
- Modify: `skills/exam-paper/scripts/paper.py`: `serve --close-grace SECONDS` (integer ≥ 1, default 10)
- Test: `tests/test_round_trip.py`

Tests (serve with `--close-grace 1`):
- `leave` with answers at revision 0: within 5 s the process exits 0, the receipt has `status == "closed"`, `missing == ["scope"]` and the left answer.
- `leave`, then GET `state` at once: after 2 s the process is still running and there is no `answers.json`; a later submit succeeds.
- `leave` with a stale revision still starts the countdown but keeps the saved answers.

- [ ] Write the tests and confirm they fail.
- [ ] Implement with a `threading.Timer`. Check the timer's identity under `edit_lock` before finishing.
- [ ] Run the test command. Expected: all pass.
- [ ] Commit `feat: hand in the paper when the answer page is closed`.

### Task 7: Record structured chat replies and complete closed receipts

**Files:**
- Modify: `skills/exam-paper/scripts/paper.py`: `record` reads `{"answers": {...}, "notes": {...}}`; merges onto a `closed` receipt; rejects a `submitted` one
- Test: `tests/test_round_trip.py`

Tests:
- A flat reply (no `answers` key) is rejected with a message that shows the expected shape.
- After a closed receipt, recording `{"answers": {"scope": ["posts"]}}` produces `submitted`, keeps `cutover` and empties `missing`.
- Recording again after `submitted` fails.

- [ ] Write the tests and confirm they fail.
- [ ] Implement.
- [ ] Run the test command. Expected: all pass.
- [ ] Commit `feat: complete closed papers from chat replies`.

### Task 8: Answer page redesign

**Files:**
- Modify: `skills/exam-paper/assets/paper.html`

Behavior (verify in a browser against `serve` with the example):
- Header: role line, rules, background and score overview with jump links.
- Each question: number, prompt, prominent score, type and requirement, background, impact, lettered options with details, 「其他」 with a required note box, Agent suggestion (not pre-selected), collapsible note box.
- Progress: `已答 x/y 题 · 已覆盖 a/b 分`.
- A single 「提交试卷」 button. After hand-in, a summary of the answers.
- `pagehide` sends `leave` with `fetch(..., {keepalive: true})` unless the paper is submitted, submitting or in conflict.

- [ ] Implement.
- [ ] Browser check: fill in, use other and notes, reload (no hand-in), close the tab (the terminal prints a `closed` receipt), and submit in a second run (summary shown).
- [ ] Commit `feat: redesign the answer page as an exam paper`.

### Task 9: Final verification

- [ ] Run the test command on Python 3.9, 3.12 and 3.14.
- [ ] Run `ruff check`; there must be no new findings beyond the existing style notes.
- [ ] Confirm that README, SKILL.md and the spec match the behavior (commands, reply format, close grace).
- [ ] Commit any doc fixes.
