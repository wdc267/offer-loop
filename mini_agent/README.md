# MiniAgent

**一个命令行简历助手，支持通过对话读取、分析和修改简历，并在修改或删除文件前请求用户确认。**

![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-blue)
![Project version 0.1.0](https://img.shields.io/badge/project_version-0.1.0-informational)

MiniAgent 是 [OfferLoop](../README.md) 的学习用演示项目，不是完整的求职产品。它不依赖 Agent 框架，通过简历操作展示模型调用工具、宿主程序检查权限并回传结果的过程。离线模式无需 API key，可直接体验；接入真实模型后支持自然语言对话。

## 目录

- [功能特性](#功能特性)
- [环境与安装](#环境与安装)
- [快速开始](#快速开始)
- [使用与配置](#使用与配置)
- [安全与限制](#安全与限制)
- [开发与贡献](#开发与贡献)
- [常见问题](#常见问题)
- [许可证](#许可证)

## 功能特性

- **简历读取**：支持 UTF-8 Markdown、TXT；安装可选依赖后可提取 PDF 文本层。
- **规则分析**：在本地检查常见中文章节、联系方式是否存在，以及量化表述数量。
- **简历修改**：覆盖 Markdown / TXT；PDF 则生成新的 `_new.md` 文件，保留原件。
- **操作审批**：修改和永久删除前请求确认；拒绝原因也会回传给模型。
- **多轮对话**：在当前会话内保留历史，可结合上一轮继续提问。
- **上下文管理**：大读取结果保存为归档并支持分页；真实模型模式可摘要较早的对话，控制请求大小。
- **显式长期记忆**：本地确认保存本人事实、参考摘要和待验证缺口，支持跨会话查看、关键词搜索与确认删除；相关条目仅在预算允许时进入模型的临时请求。
- **任务检查点**：固定双步骤任务记录依赖和完成证据；重启后显式恢复，输入变化或写入结果未知时停止核查，不盲目重放。
- **面试题生成**：结合简历/JD、可选本地 RAG 和网络参考，只输出编号题目；参考与诊断按需查看，保存前独立确认。
- **按需查看路径**：启动不刷屏输出存储位置，使用 `/location` 查询。

M1–M8 的本地实现已具备；M8 离线链路已验证，真实模型出题质量仍需用脱敏材料人工验收。离线面试模式使用真实检索和固定题目模板，不代表智能出题。

> 离线模型仅识别固定演示指令，不会理解任意自然语言、生成摘要或智能利用记忆回答问题。`/memory` 和 `/task` 是独立的本地命令，不依赖模型。

## 环境与安装

要求 Python 3.12+。

```bash
cd mini_agent

# 离线体验：无需任何额外依赖
python -m pip install -e .

# 接入真实模型 + 读取 PDF 资料（推荐）
python -m pip install -e ".[live,pdf]"
```

## 快速开始

```bash
# 离线演示（固定演示模型，不联网）
python -m mini_agent

# 接入真实模型的多轮会话
python -m mini_agent --live

# 单次指令，执行后退出
python -m mini_agent --live "分析简历"

# 指定知识库（面试题参考来源），可传文件或目录；路径按当前工作目录解析
python -m mini_agent --live --knowledge ../参考文档
```

启动后进入 REPL。输入 `/exit`、`exit` 或 `q` 退出，Ctrl+C / EOF 同样退出。

## 使用与配置

### 命令行参数

| 参数 | 说明 |
|---|---|
| `--live` | 调用 OpenAI 兼容模型；省略时使用离线演示模型 |
| `--knowledge <路径>` | 显式授权只读知识文件或目录，供面试题检索参考；默认使用 `参考文档/JavaGuide面试突击版5.0.pdf` |
| `--context-chars <N>` | 单次请求的 JSON 字符预算，默认 `50000`（是字符数，不是 token） |
| `[prompt]` | 可选单次指令；省略则进入多轮 REPL |

命令行参数与模型配置相互独立：`/memory`、`/task`、`/location` 以及面试的 `list/show/details` 只在本地执行，带 `--live` 也不会初始化 SDK。

### 会话内命令

| 命令 | 作用 |
|---|---|
| `/location` | 显示 workspace、归档、memory、tasks、interviews、reports、knowledge 的实际路径，不创建存储 |
| `/memory ...` | 管理跨会话长期记忆，见下表 |
| `/task ...` | 运行固定双步骤检查点任务，见下表 |
| `/interview ...` | 兼容的面试任务管理入口；出题可直接说需求，见下文 |
| `/exit` / `exit` / `q` | 退出当前会话 |

可以直接输入「帮我出面试题」，按提示提供简历和 JD，不必记 `/interview start`。其他普通输入交给对话模型；离线对话仍只识别「读简历、分析简历、修改简历、删除简历、上一条指令」五条固定演示指令。

### `/memory` 长期记忆

| 命令 | 作用 |
|---|---|
| `/memory add fact\|summary\|gap <正文>` | 添加一条记忆，需交互确认；`fact` 代表本人已确认经历，`summary`/`gap` 仍为未验证 |
| `/memory list [page]` | 分页列出记忆，默认第 1 页 |
| `/memory show <id>` | 查看单条记忆的完整 JSON |
| `/memory search <描述>` | 按关键词检索相关记忆 |
| `/memory forget <id>` | 删除一条记忆，需确认，成功后清空当前对话上下文 |

示例：

```text
/memory add fact 2025 年在某项目中用 asyncio 重写任务调度，耗时下降 30%
/memory list
/memory search 任务调度
/memory show 0123456789abcdef0123456789abcdef
/memory forget 0123456789abcdef0123456789abcdef
```

### `/task` 固定任务检查点

| 命令 | 作用 |
|---|---|
| `/task start inspect <path>` | 创建并执行「检查」任务，`<path>` 为工作区内简历路径，不含空白 |
| `/task start update <path> <完整正文>` | 创建并执行「更新」任务，正文为完整替换内容 |
| `/task list` | 列出本地任务及状态 |
| `/task show <task_id>` | 查看任务详情与完成证据 |
| `/task resume <task_id>` | 显式恢复未完成任务；输入变化或写入结果未知时停止，不自动重放 |

示例：

```text
/task start inspect demo_resume.md
/task start update demo_resume.md 我的完整简历内容
/task list
/task show task_882ed05744bd479381380677d0f5ab09
/task resume task_882ed05744bd479381380677d0f5ab09
```

任务 ID 固定为 `task_` 加 32 位十六进制，需完整复制，`/task list` 中可获取。REPL 按行读取输入，`update` 正文是 `<path>` 之后的剩余文本且按字面写入（不做 `\n` 转义），因此只能是一行；`update` 会覆盖原文件，执行前仍需确认。

### 面试题生成：直接说需求

在会话中输入：

```text
帮我出面试题
根据 resume.md 和 jd.txt 帮我出一套面试题
简历：“我的 简历.md”，JD：“后端 岗位.txt”，帮我出面试题
```

- 没提供简历或 JD 时会逐项询问工作区相对路径，输入「取消」可停止；不会扫描目录或默认选择文件。角色不明确或同一角色有多个候选时，也需要明确选择。
- 常见明确请求本地识别后直接复用原出题流程；不明确的出题询问先确认意图。真实模式可用独立无工具模型识别面试相关的其他表达，只发送本条输入，不附带简历、JD、聊天历史或目录清单；失败安全停止，不自动重试。非面试相关输入直接走原对话。
- 离线仅提供常见表达的规则引导，出题仍使用固定演示模板；它不具备任意自然语言理解能力。
- 选定资料不等于同意保存：生成后仍独立询问 `保存这些面试题？[y/N]`。路径校验、版本核对、拒绝及中断恢复沿用原流程。

下面的原有命令仍可用于管理和恢复，但出题无需记住它们：

| 命令 | 作用 |
|---|---|
| `/interview start <简历> <JD>` | 创建任务并生成草稿，两个路径都相对工作区；可加双引号处理空格 |
| `/interview list` | 列出面试任务 ID 与状态 |
| `/interview show <id>` | 查看已生成的编号题目 |
| `/interview details <id>` | 查看状态、输入与资料版本、参考快照及降级说明 |
| `/interview resume <id>` | 显式恢复该任务 |

示例：

```text
/interview start demo_resume.md jd.md
/interview list
/interview show task_49f98b805ca44d3298519aec239ef2bf
/interview details task_49f98b805ca44d3298519aec239ef2bf
/interview resume task_49f98b805ca44d3298519aec239ef2bf
```

`<简历>` 和 `<JD>` 都相对于 `workspace/`，例如 `demo_resume.md`、`jd.md`。

生成流程：读取简历与 JD → 模型分析 1–5 个考点 → 宿主任选检索本地知识库与可选网络参考 → 模型出题 → 宿主逐字核验引用 → 展示编号题目 → 询问 `保存这些面试题？[y/N]`。同意后写入 `workspace/reports/<id>.md`。

- 只有 `--live` 才会调用真实模型与网络搜索；离线使用明确标注的固定模板，不联网。
- 路径必须是工作区内规范的 `.md` / `.txt` / `.pdf` 相对路径，不接受绝对路径或 `..`。
- 保存为排他新建，不会覆盖已有报告；输入或资料版本变化会转为 `stale`，写入结果未知会转为 `unknown` 并停止，均需人工核查。

### 环境变量

真实模式从 `mini_agent/.env` 读取（UTF-8 编码）：

| 变量 | 说明 |
|---|---|
| `MINI_AGENT_API_KEY` | 必填，OpenAI 兼容端点密钥 |
| `MINI_AGENT_BASE_URL` | 端点地址，默认 `https://api.deepseek.com` |
| `MINI_AGENT_MODEL` | 模型名，默认 `deepseek-chat` |
| `TAVILY_API_KEY` | 可选，配置后启用网络参考搜索；只发送白名单技术词 |

`.env` 示例：

```dotenv
MINI_AGENT_API_KEY=sk-xxxxxxxx
MINI_AGENT_BASE_URL=https://api.deepseek.com
MINI_AGENT_MODEL=deepseek-chat
# TAVILY_API_KEY=tvly-xxxxxxxx
```

### 文件位置

| 内容 | 位置 |
|---|---|
| 简历与 JD | `workspace/`（项目根下） |
| 工具原文与历史归档 | `.mini_agent/sessions/` |
| 长期记忆 | `.mini_agent/memory.json` |
| 固定任务检查点 | `.mini_agent/tasks/` |
| 面试草稿与参考快照 | `.mini_agent/interviews/` |
| 面试报告 | `workspace/reports/` |

以上文件均为明文，可能包含隐私，不会自动清理。可用 `/location` 随时查询实际路径。

## 安全与限制

- **工作区边界**：文件工具只能访问项目下的 `workspace/`，路径不能是绝对路径、不能含 `..`，也不能通过链接指向外部。
- **写操作审批**：覆盖简历、永久删除简历前必须输入 `y` / `yes` / `是`；拒绝原因会作为工具结果回传模型。
- **模型无写权限**：面试题生成使用独立的无工具模型（`schemas=[]`），模型只返回 JSON；读文件、检索、校验和落盘全部由宿主完成。
- **引文核验**：面试题里声明的简历/JD 引文必须逐字存在于原文，参考资料引文必须在对应片段中唯一定位，否则整批拒绝，不保存报告。
- **写入不重放**：报告以排他新建方式写入，不覆盖已有文件；写入结果未知时状态转为 `unknown` 并停止，不会自动重试。
- **外发范围**：真实模式会把输入、工具结果和相关记忆发送到配置的模型端点；网络搜索只发送白名单技术关键词和固定年份，不发送简历、JD 或记忆原文。
- **明文存储**：记忆、任务检查点、面试草稿、报告都是明文，可能含隐私，不会自动清理，需要自行管理。
- **离线不等于智能**：离线模式只识别固定演示指令和固定出题模板，不代表真实的自然语言理解或出题质量。

## 开发与贡献

```bash
cd mini_agent

# 安装开发依赖
python -m pip install -e ".[dev]"

# 运行测试
python -m pytest

# 静态检查
ruff check .
```

测试覆盖在 `tests/`：`test_knowledge.py`、`test_interview*.py` 对应面试与 RAG 链路，`test_tasks.py`、`test_task_runner.py` 等对应任务检查点，其余覆盖上下文、记忆和 Harness。模块职责与数据流见 [架构文档](../docs/mini-agent/ARCHITECTURE.md)。

## 常见问题

### Windows Git Bash 下单次指令不生效

在 Git Bash（MSYS2 环境）里，以 `/` 开头的命令行参数会被自动转换成 Windows 路径：

```bash
# 传入的是 C:/Program Files/Git/location，不是 /location
python -m mini_agent "/location"
```

此时 `/location`、`/memory`、`/interview` 等命令前缀匹配失败，输入被当作普通自然语言，于是只得到离线演示回复。三种规避方式任选其一：

```bash
# 1. 关闭 MSYS 路径转换
MSYS_NO_PATHCONV=1 python -m mini_agent "/location"

# 2. 用 // 前缀，MSYS 会剥成单个 /
python -m mini_agent "//location"

# 3. 换用 PowerShell / cmd / Windows Terminal，参数原样传递
```

该问题只影响**单次指令模式**（把命令作为命令行参数传入）。进入 REPL 后，命令通过 `input()` 读取、不经过 shell，不受影响。

### 为什么离线模式的回答很机械？

离线使用固定演示逻辑，只识别「读简历、分析简历、修改简历、删除简历、上一条指令」五条指令，不做自然语言理解。需要用 `--live` 并配置 `MINI_AGENT_API_KEY` 才能接入真实模型。

### 面试题生成失败怎么办？

终端只显示脱敏分类，例如「模型没有返回完整 JSON 对象」「简历引用不在原文中」。用 `/interview details <id>` 查看状态、资料版本和降级说明；常见原因是输入路径写错、模型输出不合规或上下文预算不足（可调大 `--context-chars`）。失败不会自动重试，可用 `/interview resume <id>` 显式重跑。

### 报告保存提示已存在或状态变成 stale / unknown？

- `output_exists`：目标 `workspace/reports/<id>.md` 已存在，不覆盖，换一个任务重新生成。
- `stale`：简历、JD 或参考资料的字节版本在生成后发生了变化，需要重新生成。
- `unknown`：写入结果无法确认（例如落盘中途中断），需人工检查目标文件后再决定，系统不会自动重放。

## 许可证

本项目是 [OfferLoop](../README.md) 的教学演示子项目，仓库暂未声明开源许可证。
