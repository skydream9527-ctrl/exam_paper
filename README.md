# Exam Paper · 让 Agent 用一张试卷向你提问

复杂任务里，总有几件事 Agent 不能替你决定。exam-paper 是一个 Agent Skill：Agent 把这些事编成一张确认卷，按影响把 100 分分给各题，最重要的决定排在最前面。你在试卷样式的页面上点选或填写，点「提交试卷」或直接关闭页面，Agent 就拿到逐题的答案，接着干活。

出卷的是 Agent，答题的是你。它不是发给终端用户的问卷，也不是知识考试。

[看一张样卷](examples/blog-migration.md) · [设计说明](docs/superpowers/specs/2026-12-05-agent-question-paper-design.md)

## 为什么不直接在聊天里问

| 在聊天里问 | 用确认卷问 |
| --- | --- |
| 几个问题埋在一段长回复里，容易漏看、漏答 | 每题独立成块，必答题没答完不能交卷 |
| 看不出哪个问题最重要 | 整卷 100 分按影响分配，题目从高到低排列，卷首有分值总览 |
| 选项的含义和后果靠猜 | 每题写明背景和影响，选项写明代价，Agent 可以附上建议和理由 |
| 什么问题都要你打一段字 | 能列出选项的出选择题，要一个值的出填空题，只有规则和标准才让你写简答 |
| "第二个吧"要 Agent 去猜对应哪一题 | Agent 收到逐题的选项和原文，没答的题一目了然 |

## 一张确认卷长什么样

- **卷首**：卷名，"出卷：Agent　答题：你　交卷后：Agent 接下来做什么"，答题须知，本轮背景，分值总览。
- **题型**：单选点一项，多选勾几项，填空写一个值（可带单位），简答写几句话。选择题的选项用 A、B、C 标号，可以带「其他」，每题都能加补充说明。
- **分值**：整卷固定 100 分，每题的分值就是这个决定的分量占比。题目按分值从高到低排列，最高分只有一题。
- **必答**：标「必答」的题答完才能点提交。选答题可以留空，Agent 会当作待定。

## 从出卷到继续工作

1. **筛题**：Agent 先查需求、代码和你之前的答复，只把需要你判断、而且会改变下一步工作的事项出成题。只有一个简单问题时直接在聊天里问。
2. **定分、选题型**：Agent 按影响面、返工成本、依赖关系和分歧大小给每个决定打分，再按答案的形状选题型：几选一用单选，圈范围用多选，要一个值用填空，要规则或标准才用简答。
3. **出卷**：Agent 写一份题目定义，生成 Markdown 卷面 `paper.md`，并在后台启动答题页。分值合计不是 100、没有从高到低排列、最高分不止一题或内容超长时，生成会被拒绝。
4. **答题**：答题页会自动在浏览器里打开（宿主有内置面板时在面板里打开），不用复制链接。草稿自动保存，顶部显示"已答几题 · 已覆盖多少分"。
5. **交卷**，三种方式都可以：
   - 点页面底部的「提交试卷」；
   - 直接关闭页面，10 秒内没有重新打开就算交卷，没答完的必答题由 Agent 在聊天里追问；
   - 不方便打开页面时，按题号在聊天里回复，例如"1B 2AC"。

   想分几次答完，点「暂存并关闭」：草稿保存，试卷不交，之后用同一个链接回来接着答。
6. **继续**：后台答题服务结束时，宿主唤醒 Agent，你不用再发"继续"。Agent 先确认完成事件（同一份答卷只续作一次），用两三句话复述"根据你的答卷，我将……"，再按分值从高到低落实。试卷目录同时生成 `handoff.md`，换一个聊天也能接着做。

答题服务中断、电脑重启也不怕：Agent 运行 `resume` 恢复等待，原链接和草稿都还在。试卷可以设截止时间和提醒，也可以取消；到期或取消都不会被当作你已确认。

| 宿主 | 交卷后自动继续 |
| --- | --- |
| Claude Code | 支持：后台命令结束时唤醒 Agent |
| Codex | Agent 保持答题进程并读取它的输出 |
| 其他宿主 | 宿主能在后台命令结束时发起新回合，或提供回调命令（`--notify`）时支持；都不支持时，交卷后回到聊天说一声 |

## 安装

用仓库里的安装工具把 [skills/exam-paper](skills/exam-paper) 安装到 Agent 的技能目录：

```sh
python3 tools/package_skill.py install ~/.claude/skills/exam-paper
```

- Claude Code：`~/.claude/skills/exam-paper`，或项目内的 `.claude/skills/exam-paper`
- Codex：`~/.codex/skills/exam-paper`
- 其他宿主：安装到它的技能目录，例如 `.trae/skills/exam-paper`

安装时会记录文件清单。已安装的副本被直接改过、改动还没合并回源码时，安装会停下并列出这些文件，避免覆盖；确认可以丢弃再加 `--force`。`check` 比对已安装副本和源码，`build` 生成可复现的 `dist/exam-paper.zip`：

```sh
python3 tools/package_skill.py check ~/.claude/skills/exam-paper
python3 tools/package_skill.py build
```

在新会话里试试：

> 先看看项目里已有的约定，把需要我拍板的事项整理成一张确认卷，等我交卷后继续。

需要 Python 3.9 或更高版本，只用标准库。

## 自己体验一份试卷

在本仓库根目录执行。Windows 上可将 `python3` 换为 `py -3`。

```sh
python3 skills/exam-paper/scripts/paper.py create skills/exam-paper/references/example.json --out ./demo-paper
python3 skills/exam-paper/scripts/paper.py serve ./demo-paper
```

答题页会自动在浏览器中打开（加 `--no-open` 则只打印地址）。作答后点「提交试卷」或关闭页面，终端随后打印回执，`demo-paper` 目录里会有 `answers.json`、`handoff.md` 和完成事件 `event.json`。

等待中断时运行 `resume` 恢复，链接和草稿不变；`status` 随时查看状态；全部命令见 [命令参考](skills/exam-paper/references/commands.md)。

```sh
python3 skills/exam-paper/scripts/paper.py resume ./demo-paper
python3 skills/exam-paper/scripts/paper.py status ./demo-paper
```

在聊天里收到的答案，用 `record` 记录成同样的回执。记录前要先停止这一轮的 `serve`：

```sh
python3 skills/exam-paper/scripts/paper.py record ./demo-paper reply.json
```

`reply.json` 的格式见 [SKILL.md](skills/exam-paper/SKILL.md)。

## 云端 Agent 发卷到手机

先在云端环境配置一个你能访问的 HTTPS 入口，转发到运行 Agent 的环境，例如让 `https://papers.example.com/agent` 转发到 `127.0.0.1:8765`。再用相同的端口和入口启动等待：

```sh
python3 skills/exam-paper/scripts/paper.py serve ./demo-paper --port 8765 --public-url https://papers.example.com/agent
```

- 入口可以用宿主的端口转发或已有的反向代理。转发时保留公开的 `Host`，或把它设为 `127.0.0.1:8765`；路径前缀可以保留也可以去掉；浏览器发送的 `Origin` 要原样转发。
- 默认只监听回环地址。平台转发器必须从容器外连入时，在隔离环境里加 `--bind 0.0.0.0`。
- 完整链接本身就授予答题权限，Agent 只私发给你。`paper.md` 只注明链接已单独发送，可以放心分享。
- Agent 进程中断后运行 `resume`，原链接继续有效，草稿也会恢复。
- 链接可以设有效期（`--link-ttl 1d`）；泄露或过期时运行 `revoke` 换发新链接，旧链接立即失效。

## 开发

```sh
python3 -B -m unittest discover -s tests -v
```

GitHub Actions 在 macOS 和 Windows 上运行同样的测试。
