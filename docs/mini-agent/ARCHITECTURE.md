# MiniAgent 架构与运行概览

> 版本：v1.15 · 日期：2026-12-12
>
> 当前：M1–M8 本地实现已具备；M8 离线链路已验证，真实模型质量待人工验收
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
    cli -->|"原有 /interview 命令"| interview["面试任务执行器：草稿、版本、独立审批"]
    cli -->|"非管理命令"| intent["面试意图入口：明确规则或无工具识别"]
    intent -->|"出题且资料明确"| interview
    intent -->|"无关或明确否定"| agent
    intent -->|"歧义或缺资料"| clarify["询问意图及路径；取消或失败返回，不自动选文件"]
    clarify -->|"明确且合法"| interview
    interview --> generation["只读生成：分析考点、参考检索、编号题目"]
    generation --> knowledge["可选参考：本地知识与网络搜索"]
    generation --> delivery["逐题验收：保留合格题、一次集中修复、本地岗位模板兜底"]
    delivery -->|"草稿与脱敏降级说明"| interview
    generation <-->|"无工具请求"| imodel["面试模型或离线模板"]
    context -->|"必要证据预算"| generation
    memory -->|"可选背景，不写回"| generation
    interview --> istore["独立检查点与仅新增报告"]
    tasks --> checkpoint["共享有界读取与原子提交；业务状态分别校验"]
    istore --> checkpoint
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
| 知识库 | 授权资料只读分块、BM25 和版本核对 | [`knowledge.py`](../../mini_agent/mini_agent/knowledge.py) |
| 面试生成 | 固定考点 ID、可选参考、逐题引用核验、一次修复和本地模板兜底 | [`interview.py`](../../mini_agent/mini_agent/interview.py) |
| 网络参考 | 固定 Tavily 端点、有界摘要、白名单技术词与无重定向请求 | [`interview_search.py`](../../mini_agent/mini_agent/interview_search.py) |
| 面试执行器 | 独立检查点、草稿复用、审批新增报告和保守恢复 | [`interview_tasks.py`](../../mini_agent/mini_agent/interview_tasks.py) |
| 面试命令 | 创建、列举、查看与显式恢复，不进入聊天历史 | [`interview_cli.py`](../../mini_agent/mini_agent/interview_cli.py) |
| 面试意图 | 自然语言出题入口、歧义确认与缺失资料询问；不扫描文件或授予模型工具 | [`interview_intent.py`](../../mini_agent/mini_agent/interview_intent.py) |

离线对话使用固定演示逻辑，真实对话接入外部模型；`/memory` 和 `/task` 均只在本地执行，带 `--live` 也不会初始化 SDK。面试生成仅在 `--live` 下调用独立无工具模型；list/show/details 和已有草稿复用不调用模型或搜索。启动不输出路径，`/location` 仅在本地展示 workspace、当前归档、memory、tasks、interviews、reports 和 knowledge 位置，不创建存储或初始化 SDK。普通真实任务首次执行前提醒一次外发；面试生成前提示资料外发，歧义意图识别前单独提示仅外发当前输入。自然语言出题先经过意图入口，不进入普通聊天历史；原管理命令优先处理，不做意图识别。启动帮助以直接说需求为主，保留退出及路径查询提示。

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
    history["当前对话与工具结果"] --> cheap["大结果先归档；收缩时按变化消息差量计量"]
    cheap --> size{"含工具定义与 JSON 转义的精确预算合适？"}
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

预算按包含工具定义、JSON 结构和转义的实际字符数计算，不是 token 估计。上下文和记忆共用 [`json_utils.py`](../../mini_agent/mini_agent/json_utils.py) 的紧凑编码，记忆库与两类检查点共用重复键检查。大结果批量外置后若有变化则重算总量，后续预览收缩按正文差额和同一对象的出现次数计量。普通摘要失败且已归档时，先为系统约束及当前轮留足空间，再从新到旧保留能完整放下的连续旧轮次；必要内容超限则停止。记忆候选先完整校验，再按剩余预算整条装入，不跨请求缓存可变历史或工具定义。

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
- M7 与 M8 复用 TaskStore 内部有界读取和原子提交机制：读取前检查普通文件与元数据上限，最多读取上限加一字节，读取后重查路径，再拒绝重复字段并执行各自业务校验，最后核对文件名 ID。两套状态机、不可变证据与原错误文案分别保留；保存仍重新读取旧检查点，不用内存记录代替磁盘核验。
- 拒绝存储与任务文件路径中的 symlink/junction/解析重定向。这是应用边界，不是 OS 沙箱，也不是防同用户恶意修改检查点的签名机制。
- 同目录独占临时文件 → flush/fsync → 关闭 → os.replace；失败残留不自动删除。固定 `.lock` 文件使用 OS 非阻塞锁，进程结束自动释放，不删除锁文件；仅同任务互斥，不隔离不同任务或外部编辑者，不承诺网络文件系统或硬件断电持久性。
- M7 恢复不加载旧 messages、不继承审批、不恢复 M5 归档访问，仅支持这两个本地固定工具链。M8 使用独立面试检查点与生成/保存阶段，不改变 M7 模板。

## 6. 只需记住的边界

| 内容 | 保存位置与用途 |
|---|---|
| 当前对话 | 会话内存中，必要时压缩，不支持重启恢复 |
| 简历文件 | `workspace/`，工具执行实际读写 |
| 工具原文与历史快照 | `.mini_agent/sessions/`，只在原会话按 ID 读取 |
| 长期记忆 | `.mini_agent/memory.json`，显式保存与相关背景召回 |
| 固定任务检查点 | `.mini_agent/tasks/`，跨进程核对步骤与显式恢复，不等于恢复对话 |
| 面试草稿与证据 | `.mini_agent/interviews/`，完整草稿和所用资料版本 |
| 面试报告 | `workspace/reports/`，独立确认后仅新增，不覆盖原稿 |

文件均可能含隐私，明文持久化且不自动清理。真实普通对话会把输入、结果和相关记忆发送到配置端点；固定 `/task` 只在本地执行。

<a id="future-extensions"></a>

## 7. M8 固定面试链路与 RAG

`/interview start <resume> <jd>`、`list`、`show <id>`、`details <id>`、`resume <id>` 与普通聊天、M7 任务分开。模型仅分析和生成 JSON，不提供任何工具；宿主检索参考并审批保存，默认展示和报告只包含 `1、问题？` 格式的题目，来源及诊断移至 details。离线使用明确标记的固定模板且不联网；`--live` 才调用真实模型和可选搜索，题目质量仍需人工复核。

### 自然语言出题入口

输入「帮我出面试题」即可开始引导；明确的常见出题表达通过本地规则识别，非面试相关输入和明确否定不触发出题。含面试/出题等相关词但本地不确定的表达，真实模式使用独立无工具模型，只发送当前输入与固定识别提示；输出为严格有界 JSON，拒绝重复字段、未知字段、工具调用及不在原始输入中的路径。意图请求同样遵守完整 JSON 字符预算；模型不可用或回复非法就安全停止，不自动重试或降级执行。离线仅作常见表达引导，不宣称任意语义理解。

```mermaid
flowchart TD
    input["非管理命令的当前用户输入"] --> related{"面试相关且非明确否定？"}
    related -->|"否"| chat["返回原普通对话"]
    related -->|"是"| explicit{"本地明确出题表达？"}
    explicit -->|"是"| paths["提取明确路径角色；歧义留空"]
    explicit -->|"否，真实模式"| model["单次无工具识别；仅外发当前输入"]
    explicit -->|"否，离线出题询问"| clarify["相关出题询问：先确认意图"]
    explicit -->|"否，离线普通面试讨论"| chat
    model -->|"普通讨论"| chat
    model -->|"歧义"| clarify
    model -->|"明确出题"| paths
    model -->|"超预算、非法或调用失败"| stop["返回停止，不自动重放"]
    clarify -->|"明确同意"| paths
    clarify -->|"拒绝或中断"| stop
    paths --> missing{"简历和 JD 都明确？"}
    missing -->|"否"| ask["询问各自相对路径；不列目录或默认选择"]
    ask -->|"提供合法路径"| missing
    ask -->|"取消、中断或非法"| stop
    missing -->|"是，规范路径校验通过"| runner["复用原面试任务：生成、版本核验与独立保存审批"]
```

路径询问在同一次交互内完成，可输入「取消」；该输入框只接受单个路径，不重新识别整句请求，非法时明确显示简历/JD角色和具体路径规则错误。资料角色不明确或同角色有多个候选时不猜测，也不扫描目录。只在输入齐全后调用原 `/interview start` 的宿主处理入口，原命令继续兼容；新的出题入口不改变检查点格式、生成器权限或报告保存审批。网络参考仍仅在原真实生成阶段按配置启用，意图识别不初始化搜索服务。

### 只读资料和生成流程

默认唯一授权来源为 `参考文档/JavaGuide面试突击版5.0.pdf`；`--knowledge` 可显式替换为单文件或目录，单文件模式不扫描同级代码。本地资料支持 UTF-8 MD/TXT 和文本层 PDF，无 OCR 或 embedding；网络参考使用独立的可选搜索服务。惰性建立内存快照，按标题/段落切块，PDF 保留物理页码；英文词和中文双字 BM25，NFKC 仅用于检索分词，不修改引用原文。版本为原文件字节 SHA-256，chunk ID 绑定来源、版本与位置。

```mermaid
flowchart TD
    input["读取简历和 JD"] --> valid{"资料可读且有效？"}
    valid -->|"否"| stop["说明原因，停止；不伪装成功"]
    valid -->|"是"| plan["分析考点"]
    plan -->|"模型、JSON、格式或预算失败"| templates["真实 JD 片段的本地岗位模板；不预设经历"]
    plan -->|"通过"| local["检索可选本地参考"]
    local -->|"有候选参考"| generate["结合参考或模型知识生成问题"]
    local -->|"不足或不可用"| web["可选技术词搜索；失败则降级"]
    web --> generate
    generate -->|"整批非法、模型或预算失败"| templates
    generate -->|"合法题目列表"| verify["逐题验收；仅空白差异须唯一定位"]
    verify -->|"合格题保留"| merge["合并编号题目与脱敏交付说明"]
    verify -->|"有问题题目"| repair["集中修复至多一次；不重跑检索或已通过题"]
    repair -->|"修复通过"| merge
    repair -->|"请求或校验失败"| templates
    templates --> merge
    merge --> draft["交回执行器：保存草稿、复核版本、展示并独立审批"]
    draft -->|"存储或版本失败"| stop
```

- 知识上限：128 文件、单文件 16 MiB、总原始文件 64 MiB、800 万提取字符、1 万片段/目录条目、目录深度 16、PDF 2000 页；预览 300 字符、完整片段 2000 字符。拒绝链接/junction/重解析点和特殊文件。
- 每次 search 重新哈希快照内来源，每次 read 核对对应来源，不重复解析未变 PDF。读取失败或无命中允许无本地参考继续，已纳入草稿的本地版本仍在保存/恢复时复核。新文件需新实例才纳入，不持久化索引。
- BM25 只是候选召回；识别到白名单技术词时，本地片段至少包含其一才纳入。模型仍须忽略不相关参考，不把 Java 线程等内容强套到 Agent 设计；此词法检查不等于自动语义相关性验证。
- 本地无候选时可用 `TAVILY_API_KEY` 启用固定 HTTPS Tavily 搜索，每考点最多一次请求、两条摘要，15 秒超时、256 KiB 响应上限、无自动重试。只发送从固定白名单提取的至多四个规范技术词与宿主固定的面试词/年份；不发送原始 query、简历/JD 或记忆，无安全技术词则不联网。拒绝重定向，不抓取结果 URL，不把页面内容当成指令。
- 未配置、搜索失败或无结果时允许使用模型知识出题，详情记录降级原因，不回显端点错误。检索时间不是页面发布时间，不宣称最新真题或来源已核实。网络 URL、标题、摘要和 UTC 获取时间存为本地快照，恢复不重新联网；这不核验网页当前内容或事实正确性。
- 正常分析、生成各一次，必要时再集中修复一次，仅重生成未通过题目，不重跑检索。请求均包含必要输入，生成和修复含可用参考；修复只附宿主错误分类和原题序号，不附非法模型正文。复用 ContextManager 的总 JSON 字符预算与临时记忆注入，不归档/摘要输入；超预算改用本地模板而非裁掉必要证据。端点明确超限时，仍保留原有仅在带记忆的请求移除记忆重试一次的补救，不能视为无上限修复。
- 记忆按 JD 召回，只占剩余空间并保留确认标签；坏库告警后无记忆继续，不自动写回。简历是自述、JD 是要求、参考不是个人经历；模型题的简历/JD 引文精确匹配优先，仅空白差异且唯一定位时视为可还原，不做标点、字词改写或拼接。默认正文不显示引文。
- 宿主按分析顺序分配 `topic_id`，即使无参考也保留考点。采用参考时必须选择同一考点实际获取的 `reference_id`，并核验连续原文；仅空白差异须唯一定位，改写、拼接和歧义引用拒绝。未采用参考时 ID 和 quote 均为 null，不强制技术引文。
- 默认渲染一至五条单行问题，每题至多 300 字符，统一编号及问号；不生成岗位匹配、答案或来源段落。逐题保留合格结果，失败题集中修复一次，仍失败仅替换对应题。无法分析、整批非法或端点不可用时直接交付五道本地岗位模板题。模板以真实 JD 的有界片段作为讨论对象，明确标注 `【本地岗位模板】`，不假定候选人做过某项目，也不冒充智能定制题。
- 终端和 `audit.notes` 同步展示空白修正、题目序号、固定错误分类、修复结果与直接/修复/模板数量；不保存非法引文、模型回复或端点异常正文。资料不可读、空白、版本变化、存储失败与用户中断不伪装成功；已识别的不可降级校验错误以脱敏原因留在失败任务详情，通用状态码仍为 `generation_failed`。旧任务已丢失的失败细节不追溯重建。
- 原文存在性检查不能证明语义相关、技术正确或经历真实；不相关题目仍依赖模型约束与人工复核，不能声称自动语义验收已完成。

### 检查点、审批与恢复

```mermaid
flowchart TD
    entry["显式开始或恢复：加锁并校验状态、版本"] -->|"可继续"| draft["复用草稿；没有则只读生成并保存草稿"]
    entry -->|"已完成且证据有效"| done["返回 completed"]
    entry -->|"失效、未知或检查失败"| stop["返回状态或错误，不自动重放"]
    draft -->|"失败、中断或版本变化"| stop
    draft --> approval{"用户同意，证据有效且目标不存在？"}
    approval -->|"否"| stop
    approval -->|"是"| write["保存 writing，仅新增报告并核验"]
    write -->|"成功提交完成检查点"| done
    write -->|"失败或中断：保留待核查状态"| stop
```

- 独立 `.mini_agent/interviews/<id>.json`，严格字段/重复键/版本/状态/哈希校验；原子替换复用 M7 存储设施，同任务和工作区锁串行化面试任务；锁位于独立 interviews 目录，不与 M7 或普通聊天共享，也不隔离外部编辑者。
- 简历/JD 每份至多 1 MiB。检查点含输入路径/哈希、完整草稿、本地参考绝对路径/字节版本，并新增可选 `audit` 保存参考快照与受控降级说明；兼容无 audit 的旧 v1 检查点，不重写旧草稿。审计至多 20 条参考和 20 条说明；草稿最多 200,000 字符，检查点 2 MiB，列表最多 200 条。已生成草稿的审计不可变；网络参考只作快照，不当作本地文件复核。
- 读取→分析→检索→出题是一个可重跑的只读 `generating` 阶段，不逐子阶段持久化；中断后显式 resume 可能重复模型调用/费用。草稿保存后不可改，拒绝或重启恢复只重新审批，不重新生成或恢复聊天、旧归档、旧授权。
- 保存固定为 `workspace/reports/<id>.md`，排他新建，不覆盖；输入、资料和草稿审批后再次核验。先落 writing，再写入、fsync 和验证哈希，最后落 completed。任意未知副作用不自动重试或回滚；检查点失败立即停止，已执行写入不撤销。
- 面试常规进度日志、任务 ID 和目标绝对路径不再默认打印；终端显示简短外发提醒、脱敏交付/降级说明、题目、保存确认及结果，错误时可显示恢复 ID。list 查看 ID/状态，show 查看草稿，details 查看审计/版本/错误；这些内容和明文检查点可能含隐私，不等于脱敏。真实生成向模型发送完整输入、可用参考及相关记忆，不发送整本 PDF；管理命令和已有草稿复用不初始化 SDK 或搜索。

未来可选方向是经评测后改进召回与语义核验、扩大输入预算或增加子阶段检查点；这些不属于当前已实现能力。需求和验收见 [PRD](PRD.md#m8-rag) 与 [Roadmap](ROADMAP.md)。

<a id="verification"></a>

## 8. 验证与后续业务化

在 `mini_agent/` 运行 `python -m pytest` 和 `ruff check .`。M7 专项为 `tests/test_harness_tasks.py`、`tests/test_tasks.py`、`tests/test_task_runner.py`、`tests/test_task_edges.py`、`tests/test_task_cli.py`；覆盖跨进程只读恢复、写后进程直接退出、未知副作用不重放和进程锁。

M8 专项为 `tests/test_knowledge.py`、`tests/test_interview*.py`，覆盖中文/PDF 检索、固定考点 ID、可选引用拒伪造、编号输出、搜索隐私/响应上限/重定向、降级和详情恢复、审批与 unknown 不重放；`test_compact_cli.py` 覆盖 `/location` 与简短启动。历史真实端点排查验证过旧引用链路失败；本轮使用合成模型和模拟搜索，不请求真实端点，网络服务兼容性及出题语义质量仍待人工验收。

兜底回归为 `tests/test_interview_fallback.py`，覆盖部分通过、一次定向修复、空白还原、各阶段端点故障、非法整批题目、本地模板、空资料拒绝及中断；CLI 回归同时检查降级原因持久化和独立保存审批。

自然语言入口回归为 `tests/test_interview_intent.py`，覆盖直接出题、无路径补齐、带空格/中文路径、角色歧义、取消/中断、非法路径、路由预算及故障、非法 JSON/工具调用拒绝，以及原普通对话和管理命令兼容；真实模式仅使用合成模型，不请求外部服务。

本轮差量计量回归为 `tests/test_context_accounting.py`，对照完整 JSON 计量，覆盖空历史/转义/精确边界、可变嵌套消息和工具定义、重复消息对象、完整旧轮次和中间系统约束。共享存储回归为 `tests/test_checkpoint_storage.py`，对两套业务覆盖重复字段、有界读取、文件名 ID、临时文件冲突和 fsync/replace 故障原件保留。

本地性能脚本为 [`benchmarks/benchmark_context.py`](../../mini_agent/benchmarks/benchmark_context.py)，运行方法与修改前记录见 [`benchmarks/README.md`](../../mini_agent/benchmarks/README.md)。固定合成场景分别测短对话、记忆装箱压力、旧历史裁剪和工具结果收缩，输出中位数及范围；内存归档与固定模型不代表真实磁盘和模型端到端性能。本轮不改变知识检索版本校验，不据局部收益宣称 100 倍整体加速。

验收结果以本轮最终实际运行输出为准，不以历史测试数量代替。Mermaid 图本轮维护源码与分支一致性；未进行渲染器验证。

Phase 2 借鉴证据、权限和可测试状态设计，另行实现服务端鉴权、用户隔离与业务状态机，不将教学 CLI 当作生产架构。参见 [OfferLoop 架构](../offerloop/ARCHITECTURE.md)。
