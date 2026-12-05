# Exam Paper · 项目决策确认卷

当一个项目有几件事必须由人拍板，Agent 可以把它们整理成一份带权重的 Markdown 试卷。用户在本地答题页点选或输入答案，提交后，正在等待的 Agent 读到逐题决定，继续原来的任务。

[阅读一份 Markdown 样卷](examples/appointment.md)

## 从需求到行动

以一个预约系统为例。仓库已经记录了营业时间，Agent 可以自己查；“首版允许谁预约”由业务负责人决定，它会影响账户模型和验收范围。这样的分歧才值得出题。

| 环节 | 设计 |
| --- | --- |
| 筛题 | 先查已有需求、代码与之前的答复。只问会改变下一步工作且需要用户判断的事项。一个小疑点直接在聊天中问。 |
| 编排 | 每题聚焦一个决定，说明背景和答案会影响的工作。同一轮放可独立作答的问题。依赖前一题的细节留到结果明确后再问。 |
| 赋权 | 分值表示该决定在本卷中的相对重要性。按影响范围和返工成本分配，建议整卷 100 分，允许其他总分。必答单独标记。 |
| 作答 | 互斥方案用单选，可组合范围用多选，需要用户给出边界、例外或验收示例时用简答。选项写明实际含义，初始留空。 |
| 交卷 | 单份题目定义生成可分享的 Markdown 和有相同题号、分值的本地答题页。页面自动保存草稿，必答项完整后可提交。 |
| 回传 | 提交后生成带题目、权重和答案的 JSON 回执。等待命令返回给当前 Agent，Agent 将决定落实到原任务，对未答的可选项保留未定状态。 |

## 一张卷子如何推进开发

示例卷把 100 分分给三个决定。**45 分的单选题**确定哪些顾客可以预约，答案会改变身份验证方案。**35 分的多选题**确定通知环节，勾选“到店前一天提醒”就需要安排定时任务。**20 分的简答题**请用户给出一个取消预约的实例，用于形成验收用例。如果用户跳过这道选答题，Agent 可以先做预约入口和通知，取消时限仍待确认。

分值帮助用户安排注意力，也让 Agent 看见遗漏决定可能带来的返工。只有“必答”控制能否交卷。若两项决定存在先后依赖，例如只有向公众开放预约才需要讨论访客注册，应在确定首版入口后再发下一轮。

## 实现与交互约定

每次发卷使用一个独立目录。题目定义、Markdown 卷面和答题页使用同一组稳定题号。Markdown 阅读器可以直接展示整卷。本机模式下，等待服务启动后，卷末的链接可打开支持点击与输入的本地页面。远程模式不把答题链接写入卷面，卷面可以放心分享。

| 时机 | 用户与 Agent 能看到什么 |
| --- | --- |
| 出卷 | `spec.json` 保存本轮题目定义，`paper.md` 是可阅读、可分享的卷面。 |
| 填写或离开 | 页面显示已答题数与保存状态。`draft.json` 只存草稿，同一轮可恢复。两个标签页编辑同一卷时，过期版本会提示重新载入。 |
| 交卷成功 | 服务校验必答项和选项，生成一次 `answers.json` 并结束等待。试卷目录同时生成 `handoff.md`，可交给另一个聊天。 |
| 接着工作 | 回执含题号、题干、影响、权重、选项含义或简答原文。Agent 据此更新实施或验收计划，发现冲突时只追问相关事项。 |

本机模式通过回环地址连接浏览器和 Agent。远程模式使用宿主提供的 HTTPS 端口转发，用户可从手机等设备打开答题链接。草稿和回执保存在 Agent 运行命令时使用的试卷目录。

## 体验一份试卷

需要 Python 3.9 或更高版本和浏览器。在本仓库根目录执行以下命令，选择一个尚未使用的输出目录。Windows 上可将 `python3` 换为 `py -3`。

```sh
python3 skills/exam-paper/scripts/paper.py create skills/exam-paper/references/example.json --out ./demo-paper
python3 skills/exam-paper/scripts/paper.py serve ./demo-paper
```

打开终端显示的本机地址。试卷目录中的 `paper.md` 可直接用 Markdown 阅读器打开；浏览器页面负责勾选、输入、保存与交卷。「提交试卷」和「完成并关闭」都会先确认提交成功。直接关闭浏览器标签页会保留已保存的草稿，重新打开可继续。浏览器可能要求手动关闭普通标签页。

终端在交卷后输出回执。等待进程中断时，可对同一目录重新运行 `serve`。

没有可用答题链接时，可以分享 Markdown，由用户按题号在聊天里明确交卷。Agent 把答复写成以题号为键的 JSON，例如 `{"Q1": "public", "Q2": ["created", "reminder"]}`，再用 `record` 记录。它与答题页使用相同的校验，同样生成 `answers.json` 和 `handoff.md`。记录前需先停止这一轮的 `serve`。

```sh
python3 skills/exam-paper/scripts/paper.py record ./demo-paper reply.json
```

## 云端 Agent 发卷到手机

先在云端环境配置一个答题人可访问的 HTTPS 入口，将请求转发到运行 Agent 的环境。例如让 `https://papers.example.com/agent` 转发到 `127.0.0.1:8765`。用相同的监听端口和 HTTPS 入口启动等待。

```sh
python3 skills/exam-paper/scripts/paper.py serve ./demo-paper --port 8765 --public-url https://papers.example.com/agent
```

HTTPS 入口可以使用宿主的端口转发或已有反向代理。转发应保留公开的 `Host`，或将其设为 `127.0.0.1:8765`。有路径前缀的入口可以保留或移除前缀，浏览器发送的 `Origin` 应原样转发。默认监听回环地址。若平台转发器需要从容器外连入，可在隔离环境内加 `--bind 0.0.0.0`，由 HTTPS 入口负责对外访问。

Agent 将终端输出的完整 HTTPS 链接私发给答题人。`paper.md` 只注明链接已单独发送，不含链接本身。手机可以直接打开，填写时顶部会显示进度与草稿保存状态。持有完整链接即可填写和交卷。Agent 进程中断时，可用同一试卷目录和 HTTPS 入口恢复草稿，原链接可继续使用。交卷后，等待命令结束并回传决定。

## 换一个聊天继续

把 `handoff.md` 的路径发给可以读取同一工作区的新聊天。如果两个聊天使用不同工作区，可附上文件。交接材料包含原任务目标、已确认的决定和仍待确认的事项。组卷时可通过 JSON 的 `task` 字段记录原任务。已有试卷可以再次运行 `serve`，从已保存的回执补生成交接材料。

## 运行验收测试

在 macOS 上用 `python3 -B -m unittest discover -s tests -v`。Windows 可用 `py -3 -B -m unittest discover -s tests -v`。GitHub Actions 配置了 macOS 和 Windows 的测试。

## 让 Agent 使用

将 [exam-paper](skills/exam-paper) 整个目录放入支持 Skill 的 Agent 的技能目录。例如在 Codex 中可放入 `~/.codex/skills/exam-paper`。在新会话中试试：

> 用 $exam-paper 帮我梳理预约系统首版需求。先看项目中已有的约定，把影响开发且需要我决定的事项整理成一张卷子，等我交卷后继续。

[Skill 使用说明](skills/exam-paper/SKILL.md) · [示例题目](skills/exam-paper/references/example.json)

仓库还收录了用于知识考试出题与批改的 [exam-output-constraints](skills/exam-output-constraints/SKILL.md)。
