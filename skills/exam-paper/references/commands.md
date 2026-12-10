# 命令参考

所有命令都是 `python3 "$SKILL_DIR/scripts/paper.py" <命令> ...`，只用 Python 3.9+ 标准库。

## 命令

| 命令 | 作用 | 输出 |
| --- | --- | --- |
| `create SPEC --out DIR` | 校验题目并生成卷面 | 标准输出：`paper.md` 路径 |
| `serve DIR [选项]` | 展示答题页并等待试卷结束 | 标准错误第一行：答题链接；结束时标准输出：回执 JSON |
| `resume DIR [选项]` | 按上次 `serve` 的选项恢复等待；已结束时读回回执 | 同 `serve` |
| `status DIR` | 查看状态，不做任何修改 | 标准输出：状态 JSON |
| `ack DIR [--event ID]` | 确认完成事件已处理 | 标准输出：确认信息 |
| `cancel DIR [--reason 文本]` | 取消试卷，生成 `cancelled` 回执 | 标准输出：确认信息 |
| `revoke DIR` | 撤销答题链接并换发新链接 | 服务运行时标准输出最后一行为新链接 |
| `record DIR REPLY` | 记录聊天中收到的答案 | 标准输出：回执 JSON |
| `list [ROOT]` | 列出 `ROOT`（默认 `.exam-paper`）下所有试卷 | 标准输出：JSON 数组 |
| `archive DIR --to ROOT` | 把已结束试卷的正式回执复制到 `ROOT/<task_id>/<轮次>` | 标准输出：归档目录 |

退出码：`0` 成功；`1` 操作失败，原因在标准错误；`2` 参数错误；`3` 完成事件已处理过或已被新事件取代，不要重复续作；`130` 等待被中断，可运行 `resume`。

## serve 与 resume 的选项

`resume` 未给出的选项沿用上次 `serve` 的设置；`serve` 未给出的选项用默认值。两者都沿用上次的答题链接和端口，原端口被占用时改用新端口并提示。

| 选项 | 默认 | 说明 |
| --- | --- | --- |
| `--no-open` | 自动打开 | 不用系统浏览器打开答题页。宿主有内置面板、无界面环境或自动化测试时使用。远程发卷从不自动打开 |
| `--close-action hand-in\|park` | `hand-in` | 直接关闭页面时：`hand-in` 生成 `closed` 回执；`park` 只保存草稿并继续等待 |
| `--close-grace 秒` | `10` | 页面关闭后多久仍未重新打开才收卷，用来区分刷新和关闭 |
| `--timeout 时长` | 不限 | 作答期限，例如 `30m`、`2h`、`1d`。到期生成 `expired` 回执。期限在恢复后保持不变，重新给出时从当前时间起算 |
| `--remind 时长` | 不提醒 | 每隔多久提醒一次。用户正在页面上作答时顺延。提醒写入标准错误，并在配置了 `--notify` 时触发 `paper.reminder` 事件 |
| `--remind-max N` | `3` | 最多提醒几次 |
| `--link-ttl 时长` | 不限 | 答题链接有效期。过期后页面显示提示，草稿保留；运行 `revoke` 换发新链接，并重新计算有效期 |
| `--notify 命令` | 无 | 在 shell 中运行的回调命令。事件 JSON 从标准输入传入，环境变量 `EXAM_PAPER_EVENT_TYPE` 是事件类型，`EXAM_PAPER_DIR` 是试卷目录。命令以 Agent 的权限运行，30 秒超时；失败只记录，不影响交卷 |
| `--port`、`--bind`、`--public-url` | 本机、自动端口 | 远程答题，见 SKILL.md |

## 状态

| 状态 | 含义 | 可以变为 |
| --- | --- | --- |
| `ready` | 已出卷，还没开始等待 | `waiting`、`submitted`、`cancelled` |
| `waiting` | 服务正在等待作答；`parked` 为真时用户已暂存离开 | 任一终态、`stopped`、`error` |
| `stopped` | 等待被中断，服务未运行 | `waiting`（`resume`）、`submitted`、`cancelled` |
| `error` | 服务启动失败，原因在 `last_error` | `waiting`、`submitted`、`cancelled` |
| `closed`、`expired` | 未交卷就结束，`missing` 列出缺的必答题 | `submitted`（`record`） |
| `submitted`、`cancelled` | 终态 | — |

`status` 中服务已经退出但记录仍是 `waiting` 时，会显示为 `stopped`。

## 完成事件

每份新回执产生一个完成事件，写在 `event.json`，同一份回执重复读回不会产生新事件：

```json
{
  "type": "paper.finished",
  "event_id": "e-3c1f0a9d2b7e4c51",
  "paper_id": "p-8a0b1c2d3e4f",
  "task_id": "blog-migration",
  "status": "submitted",
  "title": "博客迁移到静态站点 · 开工确认卷",
  "task": "把现有的 WordPress 博客迁移到静态站点生成器……",
  "missing": [],
  "paper_dir": "/path/.exam-paper/2026-12-10-blog/round-01",
  "answers_path": "/path/.exam-paper/2026-12-10-blog/round-01/answers.json",
  "handoff_path": "/path/.exam-paper/2026-12-10-blog/round-01/handoff.md",
  "created_at": "2026-12-10T08:30:00Z",
  "receipt_sha256": "…",
  "acked_at": null
}
```

宿主收到事件（后台命令结束或 `--notify` 回调）后发起新的 Agent 回合；Agent 先运行 `ack`。同一事件重复投递时，第二次 `ack` 返回退出码 3。

提醒事件 `paper.reminder` 含 `count`、`remind_max`、`deadline`、`parked` 和答题链接 `url`，不写入文件。

## 试卷目录

| 文件 | 内容 | 可以分享 |
| --- | --- | --- |
| `paper.md` | 卷面；远程发卷时不含链接 | 是 |
| `spec.json` | 校验后的题目 | 是 |
| `session.json` | 状态、端口、选项（含 `--notify` 命令）和时间，不含链接凭据；归档时只保留标识、状态和时间 | 归档副本可以 |
| `answers.json` | 回执 | 是 |
| `handoff.md` | 交接材料 | 是 |
| `event.json` | 完成事件 | 是 |
| `draft.json` | 草稿 | 否 |
| `run.log` | 结构化运行日志，每行一个 JSON，不含链接 | 否 |
| `.session-token` | 答题链接凭据 | 否，永远不要提交或分享 |

`create` 会在试卷目录写入 `.gitignore`，排除不能分享的文件。

## 运行日志的事件码

`run.log` 每行包含 `time`、`level`、`code`、`message`。常用事件码：

| 事件码 | 含义 |
| --- | --- |
| `SERVE_STARTED`、`SERVE_RESUMED`、`SERVE_STOPPED` | 开始、恢复、中断等待 |
| `SERVE_FAILED` | 启动或运行失败，同时写入 `session.json` 的 `last_error` |
| `PAGE_OPENED`、`OPEN_SKIPPED`、`OPEN_FAILED` | 自动打开答题页的结果 |
| `PAPER_PARKED`、`PAGE_RETURNED` | 用户暂存离开、重新打开 |
| `PAPER_FINISHED`、`PAPER_EXPIRED`、`PAPER_CANCELLED` | 试卷结束 |
| `RECEIPT_FAILED`、`HANDOFF_FAILED`、`PAPER_MD_FAILED` | 写入回执、交接材料或卷面失败 |
| `NOTIFY_SENT`、`NOTIFY_FAILED` | 回调命令的结果 |
| `REMINDER_SENT`、`LINK_REVOKED`、`EVENT_ACKED`、`PAPER_ARCHIVED` | 提醒、换发链接、确认事件、归档 |
| `WATCH_FAILED` | 后台检查出错，服务继续运行 |

## 长度限制

`create` 一次列出所有超限字段：最多 30 题；`title` 120 字，`context`、`task` 4000 字，`next` 200 字；`prompt` 300 字，`background`、`impact` 2000 字；选项 `label` 200 字、`detail` 1000 字；`unit` 20 字；`suggest.answer` 2000 字、`suggest.reason` 1000 字；标识最长 64 个字符；题目文件不超过 1 MiB。

作答时：填空 500 字，简答 20000 字，补充说明 4000 字。答题页和 `record` 都会检查，超限时指出题号。
