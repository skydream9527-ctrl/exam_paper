# 自动开卷、交卷唤醒与异常恢复：开发计划

> 依据：`exam-paper-待开发事项_1.md`（另一台电脑上的实测结论）与本仓库 a8ce0fc 的代码。
> 原则：先补状态底座，再接主链路；每一步先写失败测试，再实现。只用 Python 标准库。

## 与实测文档的对照

| 文档编号 | 本仓库现状 | 本轮做法 |
| --- | --- | --- |
| P0-1 自动打开 | `announce()` 只打印链接 | 本机发卷默认用系统浏览器打开；`--no-open` 交给宿主面板；恢复时先等旧页重连，避免重复弹页 |
| P0-2 交卷唤醒 | 后台进程退出即结束 | 标准完成事件 `event.json`（含 `event_id`）、`ack` 幂等确认、`--notify` 宿主钩子、已处理回执重放时明确提示。宿主自动发起回合仍需宿主支持（Claude Code 后台命令结束会唤醒；TRAE 待在该机验证） |
| P0-3 持久状态 | 只有草稿、锁和远程 token | `session.json` 状态机；本机 token 与端口持久化，重启后原链接可用；`status`、`resume` 子命令；SIGTERM 记为 `stopped` |
| P1-4 提交/暂存/关闭 | 关闭即交卷 | 答题页增加「暂存并关闭」；`--close-action hand-in|park` 可配置关闭语义 |
| P1-5 取消/超时/提醒 | 只能等或杀进程 | `cancel` 命令、`--timeout` 生成 `expired` 回执、`--remind`/`--remind-max` 提醒（标准错误 + 钩子），提醒不交卷 |
| P1-6 回归测试 | 已有 35 个测试 | 为以上每条路径补单元与端到端测试；浏览器和宿主事件用测试替身 |
| P1-7 副本同步 | 无构建入口 | `tools/package_skill.py`：可复现的 zip 构建、带清单的安装、安装前检测未同步的本地修改、`check` 比对 |
| P2-8 多试卷归档 | 目录自管 | `paper_id`、可选 `task_id`；`list` 列出状态（含失联服务）；`archive` 按任务归档正式回执 |
| P2-9 链接有效期 | 远程链接长期有效 | `--link-ttl` 有效期、`revoke` 撤销并换发新链接；过期/撤销返回 410 和提示 |
| P2-10 限制与诊断 | 仅 8 MiB 总上限 | 题数、字段长度、答案长度上限并指明字段；`run.log` 结构化日志（稳定错误码，不含链接） |

## 实施顺序

1. 状态底座：`session.py`（状态迁移、完成事件、结构化日志、控制请求）。
2. P0-3：token/端口持久化，`status`、`resume`，重复启动提示原链接。
3. P0-1：`opener.py` 自动打开与降级。
4. P0-2：完成事件、`ack`、`--notify`、重放提示。
5. P1-4：暂存并关闭、关闭语义配置（服务端 + 答题页）。
6. P1-5：`cancel`、`--timeout`、提醒。
7. P2-9：链接有效期与撤销。
8. P2-8：`task_id`、`list`、`archive`。
9. P2-10：输入限制。
10. P1-7：打包与安装工具。
11. P1-6：第一轮端到端验收场景回归。
12. 文档：SKILL.md、命令参考、README；全量测试与浏览器实测。

## 状态与迁移

```
ready ──serve──▶ waiting ──提交──▶ submitted
  │                │ ├──关闭──▶ closed ──record──▶ submitted
  │                │ ├──超时──▶ expired ──record──▶ submitted
  │                │ ├──cancel─▶ cancelled
  │                │ └──中断──▶ stopped ──resume──▶ waiting
  └──record──▶ submitted        └──异常──▶ error ──resume──▶ waiting
```

`parked`（暂存）不是终态：服务继续等待，答题页重新打开即恢复。

## 不在本轮范围

- 宿主侧的自动发起 Agent 回合（TRAE 回调能力需宿主提供）。
- 推送渠道本身（短信、IM）：通过 `--notify` 钩子接入。
