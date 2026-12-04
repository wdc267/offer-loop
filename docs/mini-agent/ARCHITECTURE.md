# MiniAgent 架构与运行概览

> 版本：v1.9 · 日期：2026-12-04
>
> 当前：M1–M7 已实现；下一步：M8 Integrated Harness + RAG（待实现）
>
> 关联文档：[使用说明](../../mini_agent/README.md) · [PRD](PRD.md) · [Roadmap](ROADMAP.md) · [M7 设计决策](M7-DESIGN.md) · [开发规则](../DEVELOPMENT_RULES.md)

MiniAgent 是一个简历助手 CLI。**模型决定要做什么，Agent 组织循环，Harness 检查是否允许，工具执行实际操作。** 上下文管理控制请求大小，长期记忆提供用户明确保存的背景资料；固定任务执行器独立管理步骤证据与检查点，不依赖模型口头宣告完成。

图中的箭头表示主要调用或流程，菱形表示关键判断，未展开内部实现分支。

<a id="current-architecture"></a>

## 1. 整体架构

```mermaid
flowchart TD
    user["用户"] --> cli["CLI：接收输入与展示结果"]
    cli -->|"普通对话"| agent["Agent：组织任务循环"]
    agent <-->|"请求与响应"| model["模型：回答或提出工具调用"]
    agent <-->|"调用与结果"| tools["Harness 与工具：检查权限并执行"]
    agent --> context["上下文：整理历史与构造请求"]
    cli --> memory["记忆：本地管理与检索"]
    memory -->|"相关候选"| agent
    cli -->|"显式 /task 命令"| runner["任务执行器：固定步骤与证据核验"]
    runner --> tasks["任务存储：原子检查点与进程锁"]
    runner -->|"同一权限边界"| tools
```

| 模块 | 主要职责 | 源码 |
|---|---|---|
| CLI | 启动会话、接收输入；将记忆/任务命令与普通对话分开处理 | [`__main__.py`](../../mini_agent/mini_agent/__main__.py) |
| Agent | 反复请求模型、处理工具调用，直到返回答复或达到限制 | [`agent.py`](../../mini_agent/mini_agent/agent.py) |
| Harness | 校验调用和文件范围，修改或删除前确认；结构化区分 ok/error/denied | [`harness.py`](../../mini_agent/mini_agent/harness.py) |
| 工具 | 读取、规则分析、修改、删除简历，以及按需读取归档原文 | [`tools.py`](../../mini_agent/mini_agent/tools.py) |
| 上下文 | 缩短大结果、压缩历史，并在剩余空间中加入记忆 | [`context.py`](../../mini_agent/mini_agent/context.py) |
| 归档 | 保存工具原文和压缩前的历史快照，供核查和按需读取 | [`artifacts.py`](../../mini_agent/mini_agent/artifacts.py) |
| 记忆 | 保存用户确认的内容，按当前任务检索相关背景 | [`memory.py`](../../mini_agent/mini_agent/memory.py) |
| 任务存储 | 严格校验固定模板与状态，原子保存检查点，同任务及工作区执行锁 | [`tasks.py`](../../mini_agent/mini_agent/tasks.py) |
| 任务执行器 | 按依赖执行双步骤任务，验证输入与结果，保守恢复中断 | [`task_runner.py`](../../mini_agent/mini_agent/task_runner.py) |

离线对话使用固定演示逻辑，真实对话接入外部模型；`/memory` 和 `/task` 均只在本地执行，带 `--live` 也不会初始化 SDK。

## 2. 一轮对话怎么运行

```mermaid
flowchart TD
    input["接收用户任务"] --> prepare["整理上下文并加入相关记忆"]
    prepare --> model["请求模型"]
    prepare -->|"必要内容无法容纳"| finish["返回答复或停止提示"]
    model --> action{"需要调用工具？"}
    model -->|"超限补救失败"| finish
    action -->|"否"| finish
    action -->|"是"| allow{"检查通过且获所需确认？"}
    allow -->|"是"| execute["执行工具"]
    allow -->|"否"| feedback["回填执行结果、错误或拒绝"]
    execute --> feedback
    feedback -->|"还有步数"| prepare
    feedback -->|"达到上限"| finish
```

- 普通对话仍调用 `run_tool()` 回填原 tool 消息；它复用 `execute_tool()`，但不把宿主结构化状态发送给模型。
- `execute_tool()` 区分参数错误、审批拒绝和实际工具成功/失败。拒绝不触发 PostToolUse，不登记为已执行。
- M7 在原有 PreToolUse 之后追加固定参数检查，拒绝 Hook 改写目标/正文；再使用 `before_execute` 接缝，审批通过后、工具调用前提交 running。该回调异常原样上抛，不能被工具错误转换吞掉，也不能继续执行工具。
- 服务端明确超限时，共用一次补救机会；不重复执行工具、审批或重置步数。
- 停止一轮不会撤销已完成操作。普通对话没有自动检查点，M7 只覆盖显式固定任务。

## 3. 上下文太长时怎么办

```mermaid
flowchart TD
    history["当前对话与工具结果"] --> cheap["大读取结果归档，正文改为预览"]
    cheap --> size{"请求大小合适？"}
    cheap -->|"归档失败"| stop["停止本轮并说明原因"]
    size -->|"是"| ready["构造请求，继续任务"]
    size -->|"否"| archive["保存历史快照"]
    archive -->|"成功"| compact["摘要旧历史，必要时裁剪已归档旧轮次"]
    archive -->|"失败"| stop
    compact --> fit{"整理后能够继续？"}
    fit -->|"是"| ready
    fit -->|"否"| stop
```

**先保存原文，再减少模型可见内容。** 当前用户输入、系统约束和关键工具操作受到保护。摘要只是有损参考，不是确认事实。

归档可在当前会话按 ID 分页读取；历史快照用于核查，不支持重启恢复会话。M7 不重新登记旧归档，也不改变此限制。离线没有摘要器，不能满足预算就停止。

## 4. 长期记忆怎么参与对话

```mermaid
flowchart TD
    input["用户输入"] --> kind{"输入类型？"}
    kind -->|"保存或删除记忆"| confirm{"用户确认？"}
    confirm -->|"是"| local["本地读取或更新记忆库"]
    confirm -->|"否"| result["返回管理结果，不调用模型"]
    kind -->|"查看或搜索记忆"| local
    local -->|"成功或失败"| result
    kind -->|"普通任务"| recall["按任务检索相关记忆"]
    recall -->|"成功"| inject["仅用剩余空间临时加入请求"]
    recall -->|"读取失败：告警，无记忆继续"| task["进入任务循环"]
    inject --> task
```

- 仅保存用户主动提交并确认的内容；`fact` 是用户认可而非系统核验，`summary/gap` 始终未验证。
- 候选按相关度排序，仅完整条目进入临时请求，不写入工作历史、快照或摘要。
- 仅删除成功后清空当前对话；不撤销工具、不删除旧归档或任务检查点、不收回端点已收到的数据。
- 固定 `/task` 不检索或注入记忆，不把检查点结果升级为个人事实。

## 5. 固定任务与中断恢复

`inspect` 为读取 → 规则分析；`update` 为规则分析 → 经审批修改。每步 owner 固定为 host，依赖写入检查点，不支持模型自报完成或多 Agent 分工。模板与版本固定，只有这两个顺序组合，没有通用 DAG 调度。

```mermaid
flowchart TD
    command["显式 start / resume"] --> load{"取得执行锁并校验检查点？"}
    load -->|"否"| stop["返回明确状态，不自动重试"]
    load -->|"是"| state{"存在中断、stale 或 unknown？"}
    state -->|"是"| stop
    state -->|"否"| next{"还有未完成步骤？"}
    next -->|"否"| done["返回 completed"]
    next -->|"是"| permission{"审批通过且输入仍一致？"}
    permission -->|"否"| stop
    permission -->|"是"| execute["保存 running，执行固定工具并核验证据"]
    execute -->|"中断或失败"| stop
    execute -->|"成功"| next
```

### 状态和证据

- 合法主线：pending → running → completed。拒绝为 denied，只读失败为 failed，可能发生写副作用的失败为 unknown，输入/输出失效为 stale。
- 显式 resume 可重试只读 running、failed 或 denied；写入需要重新审批。completed 仅允许保持或变为 stale；unknown/stale 不恢复执行，没有 force-complete。
- 指纹包含模板/版本、工具参数、文件字节 SHA-256、上游结果哈希。完成证据包含执行前后状态和结果哈希；结果是本地工具成功与文件状态证据，不证明语义正确或真实经历。
- 已完成步骤按依赖链校验；恢复核对最后已完成步骤产生的文件状态，因此任务自己的写入不会让前置分析误判 stale。PDF 更新同时核对源 PDF 与 `_new.md`。
- 写入返回成功后还核对实际字节哈希与预期正文，遵循现有文本工具的平台换行行为。未知写入即使当前内容符合预期也不自动认定完成。
- 检查点保存失败立即停止，已执行操作不回滚。日志仅记录 task ID 与状态，不含正文；终端 show、工具输出和检查点并不脱敏。

### 存储与失败边界

- 固定 `.mini_agent/tasks/<task_id>.json` 明文保存任务输入及结果；输入文件至多 1 MiB，正文/单步结果至多 200,000 字符，检查点至多 2 MiB，列表至多 200 条。
- 严格 JSON、重复键、版本、字段、固定依赖、状态组合、指纹和结果哈希校验。坏文件拒绝覆盖，list 按条告警不影响健康任务；普通对话不依赖任务库。
- 拒绝存储与任务文件路径中的 symlink/junction/解析重定向。这是应用边界，不是 OS 沙箱，也不是防同用户恶意修改检查点的签名机制。
- 同目录独占临时文件 → flush/fsync → 关闭 → os.replace；失败残留不自动删除。固定 `.lock` 文件使用 OS 非阻塞锁，进程结束自动释放，不删除锁文件；仅同任务互斥，不隔离不同任务或外部编辑者，不承诺网络文件系统或硬件断电持久性。
- 恢复不加载旧 messages、不继承审批、不恢复 M5 归档访问。仅当前两个固定工具链支持检查点；M8 计划组合对话、上下文、记忆与 RAG，并扩展集成任务的证据和恢复边界，当前尚未实现。

## 6. 只需记住的边界

| 内容 | 保存位置与用途 |
|---|---|
| 当前对话 | 会话内存中，必要时压缩，不支持重启恢复 |
| 简历文件 | `workspace/`，工具执行实际读写 |
| 工具原文与历史快照 | `.mini_agent/sessions/`，只在原会话按 ID 读取 |
| 长期记忆 | `.mini_agent/memory.json`，显式保存与相关背景召回 |
| 固定任务检查点 | `.mini_agent/tasks/`，跨进程核对步骤与显式恢复，不等于恢复对话 |

文件均可能含隐私，明文持久化且不自动清理。真实普通对话会把输入、结果和相关记忆发送到配置端点；固定 `/task` 只在本地执行。

<a id="future-extensions"></a>

## 7. 后续方向（未实现）

| 方向 | 目标 |
|---|---|
| M8 Integrated Harness + RAG | 原 M6K 知识库计划并入 M8，同步实现只读资料检索与基于检索证据的面试题；接入专用 JD 输入和报告输出，组合模型、预算、记忆与检查点 |

M8 的规划链路为「读取简历/JD → 确定考点 → 检索并读取知识片段 → 基于证据出题 → 经确认保存」。只读 `knowledge/` 计划支持 MD/TXT/有文本层 PDF，按标题/段落分块并保留 source/version/chunk ID；先本地关键词或 BM25，通过 `search_knowledge` / `read_knowledge_chunk` 返回有界内容，未经确认不上云 embedding。

匹配结论引用简历/JD；面试题引用实际读取的知识片段，并说明与简历/JD 的关联。外部知识、简历经历和 M6 用户确认记忆分别处理，检索资料不视为指令或候选人事实。无命中、无关结果或证据不足时明确提示，不把无检索依据的题目当作合格产出。

检索片段纳入上下文预算，真实模式明确仅发送所需片段的外发边界；计划扩展检查点记录所用资料版本和引用，恢复时核对简历、JD 与已用片段，变化则停止，保存仍需重新审批，未知写入不重放。以上均为待实现要求，详细验收见 [PRD](PRD.md#m8-rag) 与 [Roadmap](ROADMAP.md)；不改变前述当前架构和 M7 固定任务行为。

<a id="verification"></a>

## 8. 验证与后续业务化

在 `mini_agent/` 运行 `python -m pytest` 和 `ruff check .`。M7 专项为 `tests/test_harness_tasks.py`、`tests/test_tasks.py`、`tests/test_task_runner.py`、`tests/test_task_edges.py`、`tests/test_task_cli.py`；覆盖跨进程只读恢复、写后进程直接退出、未知副作用不重放和进程锁。

验收结果以本轮最终实际运行输出为准，不以历史测试数量代替。Mermaid 图本轮维护源码与分支一致性；未进行渲染器验证。

Phase 2 借鉴证据、权限和可测试状态设计，另行实现服务端鉴权、用户隔离与业务状态机，不将教学 CLI 当作生产架构。参见 [OfferLoop 架构](../offerloop/ARCHITECTURE.md)。
