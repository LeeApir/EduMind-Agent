# EduMind Agent

> 启智学伴 · 基于多智能体的个性化学习系统
> 独立产品 / 开源项目
> 以数据结构课程为首个垂直领域

`docs/PRD.md` v2.3 是产品范围、优先级和验收标准的唯一事实来源。实现与本文冲突时，以 PRD 和已通过的 ADR 为准。

当前开发从根账本、PRD 对应范围及已批准 ADR 开始；历史材料按需查阅。[旧课程方向](docs/phase-1.5-course-generation-direction.md)仅供追溯，不再是强制阅读前置。DeepTutor 提示词组织、MAIC-UI 交互要求与程序共享代码/轨迹方向由 PRD §0.5 承载；当前阶段与停止边界见 ADR0066 及根账本，精简交付统一遵守下节。

2026-11-09 后续路线图调整：新 Phase 2 专门承接三标签学习界面与 OpenMAIC 基础演示课堂迁移，先完成迁移设计；原 Phase 2／Phase 3 合并为新 Phase 3。见 [PRD §9.1](docs/PRD.md) 与 [ADR0056](docs/ADR/0056-phase-2-learning-ui-and-phase-3-consolidation.md)。该条为当时路线决定；当前阶段以以下收敛记录及根账本为准；历史文档中的旧阶段编号按此映射理解，不改冻结原件。P0/P1/P2 优先级标签与 Phase 编号分别解释。

2026-11-16 用户确认 [ADR0066](docs/ADR/0066-phase-1.5-contracted-closeout.md)：Phase 1.5 收敛归档，158项为141 done／13 blocked／4 todo，原质量与性能未通过。根账本仅 Phase 2 T001 todo；先归档及提 PR，再讨论重设计，不自动领取。旧路线停止，T102不修补，Provider授权0、catalog_only、H封存保持。后文旧阶段状态是历史记录。

## 精简交付与验收（2026-11-17，用户明确要求）

以下约束适用于后续开发与评估，避免 `docs/acceptance` 再次膨胀：

- 普通修复默认交付代码、必要测试和一段简短记录；重大接口或安全决策才写 ADR。记录优先写入现有交接、PR 或 `process_2.txt`，不为普通修复另建验收包、准备报告和评估报告。
- 同类试验复用入口和配置，不按任务号复制脚本；新批次通过参数和配置表达差异。
- 每项测试对应真实行为或已发现缺陷；按实际影响选择检查、复用适用证据，不以测试数量证明进度。
- 已结束的历史只按需查阅；日常入口只呈现当前范围和必要链接，不把通读旧包、重跑旧批次作为开发前置。
- 每次验收先展示页面和用户行为，再说明检查结果。涉及页面时给出实际入口、操作与可见结果；纯后端或文档改动先说明可观察的行为或交付结果，不为验收额外造页面，也不冒称未执行的浏览器检查通过。

仅当现有记录无法承载必要的独立证据时，才新增验收材料；在同一交接中简述新增理由，不另设审批流程。以上约束不取消任务状态、必要安全校验或原件保存，也不授权新模型调用。

## 产品主线

EduMind 将学生画像、知识图谱、学习单元、多角色互动课堂和学习评估连接成闭环：

```text
一句话目标 → 临时画像 → 首段讲解 → 代码/练习/按需动画
                  ↑                    ↓
                  └── 渐进画像与路径 ← 掌握度反馈
```

首发聚焦 Web 和数据结构课程，不以 iOS、PPTX、通用视频模型或全学科覆盖阻塞 MVP。

## 技术栈

| 层 | 选型 |
|---|---|
| 前端 | Vue 3 + Vite + TypeScript + Naive UI + Pinia；P0 使用轻量路径视图 |
| 后端 | Python 3.11 + FastAPI + SQLAlchemy 2.0 (async)；复杂子图再引入 LangGraph |
| P0 数据 | PostgreSQL + 版本化 YAML 知识结构 + 本地媒体缓存 |
| P1 数据 | 按需引入 Neo4j、Chroma/pgvector、Redis + Celery |
| 模型 | Provider Gateway；P0 仅接一个服务端 OpenAI-compatible Provider |
| P1 Provider | Ollama、BYOK、Anthropic、Google Gemini、讯飞星火、TTS/ASR |
| 视频 | P0 预渲染/参数化 Manim 模板；P1 动画 DSL + 隔离 Worker + 可选 TTS |
| iOS | SwiftUI（Phase 3，可选，不阻塞 Web MVP） |
| 部署 | Docker + docker-compose |
| 包管理 | pnpm（前端） |

依赖版本必须由锁文件固定；不要在实现文档中使用无法复现的 `latest` 作为实际版本。

## 目录结构

```text
EduMind-Agent/
├── docs/                    # PRD、架构、ADR、Provider、API、Prompt、路线图
│   └── tasks/              # 已结束阶段的只读任务账本快照
├── backend/
│   ├── app/
│   │   ├── api/             # FastAPI 路由
│   │   ├── agents/          # LangGraph Agent 与子图
│   │   ├── models/          # SQLAlchemy ORM
│   │   ├── services/        # 业务逻辑与 Provider Gateway
│   │   ├── core/            # 配置、鉴权、中间件、密钥保护
│   │   └── workers/         # P1 Celery + 完整 Manim Worker
│   ├── tests/
│   ├── alembic/
│   └── pyproject.toml
├── web/                     # Vue 3 Web 客户端
├── ios/                     # Phase 3 可选 SwiftUI 客户端
├── data/
│   ├── knowledge_graph.yaml # P0 8-10 节点种子结构
│   └── videos/cache/        # 预渲染动画（不提交生成媒体）
└── docker-compose.yml
```

## 核心架构

- **ProfileAgent**：从一句话建立临时画像，通过答题和反馈渐进更新；未知字段不得臆测。
- **LearningUnitGenerator**：P0 一次结构化生成讲解、单语言代码和约 3 道练习；内部计划不要求学生确认。
- **ReviewAgent**：审核正式学习资源、Manim DSL 和辩论总结；普通对话只使用轻量规则并按风险升级。
- **PathAgent**：组合版本化知识结构与 PostgreSQL 掌握度，输出当前、前置、下一节点及推荐理由。
- **TutorAgent**：默认专注模式只有启智导师；基础/进阶同学按需出现并可由学生关闭。
- **Debate**：P0 只做“数组 vs 链表”结构化演示；P1 再升级三视角真并行子图。
- **VideoAgent**：按“预渲染缓存 → 参数化模板 → P1 完整 DSL”选择 Manim 路径。
- **Provider Gateway**：业务模块不依赖厂商 SDK；P0 内部任务档位可以映射同一系统模型。

## 开发阶段

| 阶段 | 重点 |
|---|---|
| MVP 0.1 | 一句话开始、单 Provider、临时画像、讲解/代码/练习、流式首屏 |
| MVP 0.2 | 8-10 节点知识结构、渐进画像、掌握度与下一步推荐、正式资源审核 |
| MVP 0.3 | 2-3 个 Manim 模板、专注/互动模式、一个多视角演示、Markdown 笔记 |
| Phase 1 | Ollama/BYOK、多 Provider、完整 Manim DSL、持久化队列、扩展图谱 |
| Phase 1.5 | 已按 ADR0066 收敛归档；原质量／性能未通过，历史任务只读 |
| Phase 2 | 本地交付已验收，[归档账本](docs/tasks/phase-2.json)保留 167 项已完成任务和 3 项退役记录，见 PRD §9.1 |
| Phase 3 | 待规划，尚未启动。原 P2/P3 合并：画像增强与动态分级练习优先细化；辩论、角色策略、RAG、学习报告、更多课程、教师创作、iOS、高级导出及模板市场；扩展项按真实需求分批 |

阶段由 `docs/PRD.md` 的退出标准驱动，不绑定固定比赛日期。

## 实现约束

### 模型与凭据

- 不得把任何单一模型设为业务层硬依赖；讯飞星火只是可选 Provider。
- P0 只实现一个由服务端配置的 OpenAI-compatible Provider；Ollama、BYOK 和模型设置属于 P1。
- P0 API Key 只来自服务端环境变量/密钥管理；不得进入数据库、日志、错误响应、Git 或前端状态。
- 自定义 Base URL 必须防 SSRF；云端部署阻止回环、链路本地、私网和云元数据地址。本地模型只能通过显式白名单放行。
- Provider 切换和自动回退必须遵守用户设置；禁止静默把敏感上下文发送给另一个厂商。

### API 与异步任务

- 普通查询和修改使用 REST；模型生成、课堂和辩论输出使用统一 SSE 事件协议。
- POST 流式响应使用 `fetch` + `ReadableStream`；持久化 Job 事件使用 GET `EventSource`。
- 讲解、代码和练习直接流式生成；只有未命中缓存的 Manim 等长任务进入异步 Job。
- P0 Job 状态写入 PostgreSQL，不得只保存在进程内存；Redis/Celery 属于 P1。

### 生成与安全

- 所有正式生成资源必须经过 schema 校验和 ReviewAgent；审核失败内容不得发布。
- P0 只运行已审核的预渲染/参数化 Manim 模板；P1 模型输出必须是受约束动画 DSL。
- 模板编译后的代码仍须经过 AST/静态规则、容器隔离、CPU/内存/时间限制和禁网处理。
- 禁止生成或执行 `os.system()`、`eval()`、`exec()`、任意文件访问、网络访问和未授权导入。
- 前端 Markdown、HTML 和模型输出必须清洗并默认转义，防止 XSS。

### 数据与工程

- 数据库迁移统一使用 Alembic；禁止手工修改生产 schema。
- P0 公共知识结构存版本化 YAML/PostgreSQL，用户掌握度和路径版本存 PostgreSQL；P1 可迁移 Neo4j。
- Prompt、模型能力映射、动画 DSL 和 Review 规则必须版本化。
- 新功能必须包含与风险相称的测试；核心路径至少覆盖单元测试、Provider 失败、SSE 重连和关键 E2E。
- 变更产品范围、API、安全边界或持久化模型时，同步更新 PRD、ADR/OpenAPI 和相关文档。

## 任务驱动开发协议

### 文件与任务边界

- `docs/PRD.md` 定义产品范围；根目录 `task.json` 只保存当前阶段，是活动任务状态的唯一事实来源；`docs/tasks/*.json` 是已结束阶段的只读快照，不可领取或更新；`process_2.txt` 是只追加的执行日志，旧日志归档到 `docs/tasks/process.txt` 并只读保留。任务文件中的开发状态不是产品中的异步 Job 状态。
- 先细化当前阶段；后续阶段保留 PRD 目标，阶段验收后再拆任务。不得自行扩展产品范围或降低验收标准。
- 一个任务对应一个可独立验证、可审查的结果，包含 ID、依赖、范围、验收标准和验证步骤。复杂任务先拆分；实现、必要测试、迁移和相关文档应一起交付。
- 可执行任务使用 `MVP-0.2-T001` 这类“阶段 + 序号”格式。一个任务只交付一个明确行为，通常有 2–5 条验收条件；若出现多个独立行为、需要多个完成提交或无法一次验证，先拆分任务并更新依赖。
- 阶段退出验收完成后，先把最终根 `task.json` 原样归档为 `docs/tasks/<phase>.json`，再用下一阶段的细化任务替换根文件；归档与切换应在同一治理提交中完成。不得提前维护活动阶段的重复副本。
- `status` 只允许 `todo`、`in_progress`、`blocked`、`done`，不另维护容易失步的完成布尔值。验证步骤中的命令属于待建立的工程接口，任务完成前必须存在且实际执行。
- 当前阶段经用户确认收尾的失败试验、被替代的评审和延期事项移入根账本 `retired_tasks`。原任务、状态及验证证据随该条目保存，补充 `closeout` 说明决策和后续关联；`tasks` 为当前执行队列。延期事项经用户明确授权后核对现行依赖并恢复领取。阶段退出时两部分随根账本一并归档。

### 独立评审与交接（当前适用于 PHASE-2-T066 及 T097 后续批次）

- 开发对话负责实现、自测、提交与返工。用户指定的独立评审对话负责需求核对、设计和代码审查、独立复验及放行。开发者不得领取自己交付物的评审任务、代填评审结论或跳过评审依赖。
- 规划时将评审作为独立任务写入根账本，依赖本批交付；下一批首项依赖评审完成。开发对话到达评审节点即停止，交接任务号、提交范围、入口、验证结果和已知问题。评审对话接手后检查实际提交与证据，沿用单执行者规则。
- 评审按任务范围核对需求、架构、跨课程复用、学生实际操作和生成质量。界面改动用真实页面复验，设计任务核对方案和样例。区分真实模型、固定响应和离线回放，明确未验证项。将结论、问题位置、影响和复验结果追加到 `process_2.txt`。
- P0（核心功能不可用）和 P1（核心体验或通用性受损）阻止放行。评审任务记为 `blocked`，开发对话按原任务 ID 提交定向修复和回归证据，不重复写完成标记。修复交接后由评审对话恢复该评审并复验。P2 可记录后续处理。验收条件满足后，评审者提交评审任务的完成记录，后续任务按依赖和授权范围推进。

### 领取、执行与恢复

1. 开始前读取本文件、PRD、`task.json`、最近的 `process_2.txt` 和 Git 状态，确认分支及已有改动。恢复时优先处理遗留 `in_progress`，不得直接领取新任务或覆盖用户改动。
2. 每次只领取一个依赖全部完成的 `todo`，同一工作区仅一个执行者。按当前阶段、优先级和文件顺序选择，记录 `in_progress`、开始时间与 START 日志。
3. 在 `codex/<task-or-stage>` 功能分支开发，禁止自动向 main/master 提交或合并。
   - 同一执行者连续完成同一阶段或同一批次的串行任务时，可以复用一个功能分支，无需每个任务新建分支。
   - 复用分支不改变任务粒度：每个任务仍须独立领取、验证、更新 `task.json` 和 `process_2.txt`，并创建包含 `Task-Completed` 的完成提交。
   - 并行开发、需要独立评审或回滚、任务之间没有直接依赖时，为每个任务创建独立分支。
   - 多人协作时，先推送包含前置任务的共享基线；后续执行者从该远程分支创建自己的任务分支，不直接在 main/master 上开发。
   - 分支名可以使用任务、任务范围或阶段，例如 `codex/mvp-0.2-t006`、`codex/mvp-0.2-t001-t005`、`codex/mvp-0.2`。
4. 编码并执行验收检查、自查 diff。新行为有测试，缺陷有回归测试；按风险运行 lint、类型检查、构建和相关集成/E2E。纯文档改动检查内容、引用和格式即可。
5. 验证必须记录实际命令、结果和证据路径；未运行、跳过、环境不可用均不等于通过。不得削弱断言、删除失败测试或伪造数据来过关。真实 Provider 验证与 mock 测试分别记录。
6. 验证通过后，准备 `done` 状态、完成时间和 VERIFIED 日志，将代码、测试、必要文档、`task.json`、`process_2.txt` 一起提交。提交成功并检查提交内容后，才视为 DONE，才允许领取下一任务。
7. 若提交失败或中断，保留工作成果；工作区中的 `done` 不作为完成证据。恢复时检查 Git 历史：没有对应完成提交则恢复 `in_progress`（需要人工则 `blocked`），记录失败原因并重试或求助。

### 本地自动提交

- 用户已授权：每个通过验收的开发任务自动创建本地 commit，无需逐次询问。默认不 push、不 merge、不发布；这些操作需用户另行指示。权限审批仍遵循工具实际要求。
- 提交前检查 `git diff`、`git diff --check`、暂存区 diff 和状态，只使用明确文件路径暂存本任务改动，禁止 `git add .` / `git add -A`。已有无关暂存改动不得带入、撤销或覆盖；无法安全隔离时求助。
- 不提交密钥、真实 `.env`、缓存、生成媒体、日志中的敏感数据或无关改动。不使用 `--no-verify`、强制推送、破坏性 reset 或擅自 amend 历史提交。
- 提交标题为 `type(scope): description`，如 `feat(learning): stream reviewed learning resources`；正文增加当前任务 ID，例如 `Task-ID: MVP-0.1-T024`。同一任务若确需多个提交，只有最终完成提交包含 `Task-Completed: <id>`。
- `task.json` 以 `commit_lookup` 保存上述完成标记，可通过 `git log --fixed-strings --grep='Task-Completed: <id>'` 查找。不要把当前提交的哈希写进它自身的文件；最终回复报告实际 hash 与验证结果。
- 治理文件维护可使用 `chore(workflow)` 提交，不伪造业务任务完成。任务失败时可以保留日志及未提交修改，但不能创建冒充成功的完成提交。

### 日志与人工求助

- 从 MVP 0.2 开始，`process_2.txt` 使用统一格式：`[YYYY-MM-DDTHH:mm:ss] [Task ID] EVENT | executor=执行人 | branch=分支`，下一行写 `改动摘要 | 验证结果 | 遗留问题 | 下一步`。时间使用项目本地时间，不附加时区后缀。当前主执行人的稳定标识为 `Lee`；其他贡献者使用自己的稳定姓名，不冒用他人身份。
- `START` 必须记录 `executor` 和 `branch`；`RESUME` 也记录当前执行人和分支，用于换人、换分支或恢复任务。`BLOCKED`、`VERIFIED`、`COMMIT_FAILED` 记录 `executor`，分支未变化时不重复填写。`VERIFIED` 只有在代码评审已经完成时才增加 `| reviewer=姓名`，不得预填或把执行人自动视为评审人。
- 任务中途换人时不修改历史记录，追加 `RESUME`，填写新执行人、当前分支，并在正文说明交接原因、已有成果和剩余工作。人员信息只记录在日志、Git 提交和 PR 中，不写入每个 Task 对象。
- `process_2.txt` 按事件追加 START/VERIFIED/BLOCKED/RESUME/COMMIT_FAILED；正文固定为改动摘要、验证结果、遗留问题、下一步四段。历史错误通过新记录纠正，不覆盖历史；MVP 0.1 旧记录保留原格式，不回填人员字段。
- 每个任务提交前写好简短交接记录，与代码、状态一起提交。交接包含完成内容、关键决定、验证证据、遗留问题、下一任务及相关文件；提交后在回复中报告实际 hash。上下文压缩或开启新对话后，优先从这些文件及 Git 恢复，不依赖聊天记忆。
- 同一问题两轮有实质区别的修复仍失败、缺少凭据/权限、需付费或破坏性操作、验收含糊、PRD/ADR 冲突、涉及尚未批准的重大 API/数据/安全决策时，及时标记 `blocked` 并向用户求助。普通实现细节按已有约定自主决定。
- 求助必须给出具体问题、证据、已尝试方案、影响、建议及需要用户决定的事项；未获答案不得自行推测决策或继续依赖该任务的工作。
- `blocked` 只有在阻塞原因确实解除后才能恢复为 `in_progress`，并追加 RESUME。用户提出范围修改时先同步任务与必要的 PRD/ADR。
- 连续开发只推进用户授权的阶段/批次；阶段结束进行集成验收并报告，不自动跨阶段。用户要求暂停、预算耗尽或遇到人工阻塞时保存状态并停止。
- 任务文件用于断点恢复，本身不负责后台调度或自动唤醒；被中断后继续执行仍需运行中的会话或另行配置的调度机制。

## 当前状态（2026-10-21：Phase 1.5已细化任务，未实施）

用户已确认P1.5需求A—F，并授权继续需求文档同步：学生可直接学习AI生成草稿，目标驱动可变场景，节点辅助关联，先完成信息架构及主要页面设计再实施。当前方向以PRD§0.5、ADR-0023及docs/PRD-phase-1.5-draft.md为准。随后用户确认三页原型并要求“可以，准备task”，现已细化任务；本次仅规划，不领取任务或开发，不能据需求与任务规划批准自动启动实现。运行仍catalog_only，无新真实调用或部署授权。

用户明确批准P1收敛退出／原样归档／Phase 1.5治理切换，依据PRD§0.4及ADR-0022。最终P1为91项、89 done／T040和T041 blocked，归档docs/tasks/phase-1.json只读；88项原完成任务逐项核对完成提交／验证证据，T042仅收尾交接完成，不追认原动态质量或性能。最新交接见docs/acceptance/phase-1-closeout-20261021/README.md。

根task.json现为Phase 1.5唯一活动账本，共42项todo，未领取；规划说明见docs/phase-1.5-task-plan.md。后续获准执行后从PHASE-1.5-T001开始，按依赖串行推进；具体重大契约须批准，全部主要页面设计完成后才实施前端，真实验证另需准确执行包与预算授权。旧88/89完成数不作为新阶段任务或质量分子，旧预算／冻结包／人工标签不自动继承。

正式产品限已有签核课程，动态生成为待审草稿且暂不承诺自动发布；默认catalog_only。Ollama／Anthropic／Gemini／星火真实接入仍延期未验，空独立验证器不提供真实自动计划纠错保证。H01–H08继续封存，按新课程契约另评适用性，禁止用来调优。用户明确停止继续模型试错及真实Provider调用；本次不启动1.5开发、不开放动态、不部署、不push/merge。

2026-10-21后续：用户要求“领取T01”“开始开发”，已授权PHASE-1.5-T001具体契约设计，分支codex/phase-1.5-t001。ADR-0024及docs/acceptance/phase-1.5-course-contract-r01为待批准提案；具体数据/API/权限契约批准后才可完成T001，未授权自动推进其余任务。之前“未领取/本次不启动”描述规划时范围；当前状态以根task.json为准，Provider0/catalog_only及既有安全边界保持。

2026-10-21 T001后续：用户已批准d9bd7a6的ADR0024 A—D及准确附件；批准登记docs/ADR/0024-approval-20261021.json。冻结提案保持原字节，当前接受状态以批准登记为准。T001完成设计验收后独立提交；其余41项仍todo，下一T002待明确执行授权。

2026-10-21 T002：用户要求继续，已领取并准备ADR0025及docs/acceptance/phase-1.5-generation-contract-r01具体契约；待准确A—E批准，未实施。T001保持done且冻结文件不改；T002状态见根账本，其余40项todo，真实请求0/catalog_only。

2026-10-21 T002后续：用户已批准8f9f21f的ADR0025 A—E及6份准确附件，登记docs/ADR/0025-approval-20261021.json；冻结文件不变，当前接受状态以登记为准。T002完成设计验收后独立提交，其余40项todo，下一T003待执行授权。Provider实际调用0，预算数值不等于真实授权。

2026-10-22 T003：用户要求继续并在中断后恢复，已准备ADR0026及docs/acceptance/phase-1.5-quality-contract-r01具体质量/学习证据/导师契约，待准确A—E批准。T001/T002完成与冻结文件不变，T003活动状态见根账本，其余39项todo；Provider0/catalog_only/H封存，不自动推进T004。

2026-10-22 T003后续：用户已批准78c95ce的ADR0026 A—E及6份准确附件，登记docs/ADR/0026-approval-20261022.json；冻结文件不变，当前接受状态以登记为准。T003完成设计验收后独立提交，其余39项todo，下一T004待执行授权；不是实际题组核定或Provider调用批准。

2026-10-22 T004：用户要求继续，已复用原三页补齐七页静态设计、视觉/状态/移动端与键盘流程，准确包docs/acceptance/phase-1.5-ui-design-r01，待主要页面确认。T001–T003 done，T004状态见根账本，其余38项todo；未实施生产前端/后端/真实Provider，不自动推进T005。

2026-10-22 T004后续：用户已确认13b5dd7的七页主要页面设计及8份准确附件，登记docs/design/phase-1.5-ui-approval-20261022.json；冻结文件保持原字节，当前接受状态以登记为准。T004静态设计验收后独立提交，其余38项todo，下一T005待执行授权；Provider0/catalog_only，无生产前端实施。

2026-10-22 T005：用户要求继续，已准备ADR0027 A—E及docs/acceptance/phase-1.5-acceptance-contract-r01新链验收口径，具体阈值/样本/计时/停止与T038/T040门禁对象澄清待准确批准。T001–T004 done，T005状态见根账本，其余37项todo；Provider0/catalog_only/H封存，不自动推进T006。

2026-10-22 T005后续：用户已批准3102c15的ADR0027 A—E与5份准确规范文件（含ADR），登记docs/ADR/0027-approval-20261022.json；冻结文件不变，当前接受状态以登记为准。T005完成设计验收后独立提交，其余37项todo，下一T006待执行授权；不是实际样本签核或真实质量/性能通过，Provider0/catalog_only/H封存保持。

2026-10-22 T006：用户要求继续，已实现七个自由课程基础ORM与0034迁移，实际专用隔离PG新57项/旧回归16项共73 passed、0skip；空库升降、旧数据摘要一致、有数据拒绝回退及用户删除级联通过。交接docs/acceptance/phase-1.5-data-model-t006/README.md；下一T007仓储待执行授权。仅模型，不增加运行API或真实Provider，catalog_only/H封存保持。

2026-10-22 T007：用户要求继续，已实现私有快照仓储/规范摘要/持久幂等和操作写入围栏，0035前向修复0034节点名单及SAVEPOINT事务身份，原0034字节不改。实际隔离PG仓储44/迁移57/旧16共117 passed、0skip；交接docs/acceptance/phase-1.5-snapshot-repository-t007/README.md。操作表只建存储原语，无调度/出站/完整取消或对外API；下一T008待执行授权，Provider0/catalog_only/H封存保持。

2026-10-22 T008：用户要求继续，已实现原目标/准确画像证据驱动的可变场景私有规划、来源核对/澄清/失败及0036审计原子持久化，未接线API/Worker。Mock与实际隔离PG共182 passed/0skip，交接docs/acceptance/phase-1.5-free-planning-t008/README.md。真实预算/attempt/未知隔离留T014/T015；Provider0/catalog_only/H封存保持，下一T009待执行授权。

2026-10-22 T009：用户要求继续，已实现非阻塞节点提及建议、准确图谱/原文依据及新清单绑定，路径以独立建议返回，不替换原目标或产生评分资格。实际隔离PG及回归259 passed/0skip，交接docs/acceptance/phase-1.5-graph-links-t009/README.md。无新增迁移/API/Worker或真实Provider，catalog_only/H封存保持；下一T010待执行授权。

2026-10-22 T010：用户要求继续，已实现按准确可变大纲/原要求/共享约定/必要上游生成混合场景、生成epoch绑定及0037私有候选/失败审计；未写ready或切head。实际隔离PG/Mock及回归313 passed、0skip，交接docs/acceptance/phase-1.5-scene-generation-t010/README.md。完整准入/动作及可学习清单留T011–T013，预算/attempt留T014/T015；Provider0/catalog_only/H封存保持，下一T011待授权。

2026-10-22 T011：用户要求继续，已实现机械准入/准确绑定/引用及Markdown清洗，0038独立保存只追加准入事实，不改原候选或旧reject/pass/签核/评分。实际隔离PG及回归353 passed/0skip，交接docs/acceptance/phase-1.5-scene-validation-t011/README.md；渲染必须禁raw HTML/autolink/plugins并转义纯文本，未做浏览器或语义质量验收。无ready/API/运行开放，Provider0/catalog_only/H保持；下一T012待授权。

2026-10-22 T012：用户要求继续，已实现受约束动作/四类结构状态快照及纯播放状态切换、块级代码高亮与静态故障诊断，0039只追加持久化；不执行代码/媒体，不返回私有答案。实际PG及回归387 passed/0skip，交接docs/acceptance/phase-1.5-scene-actions-t012/README.md。未接线前端播放器/公开API/ready，Provider0/catalog_only/H保持；下一T013待授权。

2026-10-22 T013：用户要求继续，已实现大纲/正文/清单head/ready步骤与持久事件原子提交、course唯一首章里程碑、依赖失败及准确历史读取；0040新增步骤/事件。实际PG及回归406 passed/0skip，交接docs/acceptance/phase-1.5-scene-availability-t013/README.md。私有后端接线，无公开API/SSE/前端或实际调度；预算/操作终态留T014/T015，Provider0/catalog_only/H保持；下一T014待授权。

2026-10-22 T014：用户明确要求继续T14，已实现PG渐进调度、两槽租约、先预约后唯一dispatch出站、13/40累计及token/费用边界、分类重试和未知结果隔离；0041只追加审计，原收据兼容。实际PG/Mock及回归445 passed/0skip，交接docs/acceptance/phase-1.5-course-scheduler-t014/README.md。私有显式Worker循环，无生产Provider/HTTP/SSE/部署接线，Provider0/catalog_only/H保持；下一T015取消恢复待授权。

2026-10-23 T015：用户要求继续并在中断后恢复，已实现取消epoch围栏/扫描收尾、在途尽力中断与迟到仅结算、显式resume/clarify新操作及只读刷新，0042只追加来源关系，保留ready版本及失败历史。实际PG/Mock回归474 passed/0skip，交接docs/acceptance/phase-1.5-course-recovery-t015/README.md。Provider0/catalog_only/H及旧签核保持，无公开HTTP/CSRF/SSE/生产Worker或真实调用；下一T016局部修订待授权。

2026-10-23 T016：用户授权持续完成T016–T020。T016已实现结构影响确认、私有新计划/来源复制、完整替换集合原子发布、调整澄清/null基线及过期围栏，484 passed/0skip，交接docs/acceptance/phase-1.5-course-revision-t016/README.md。T019撤销接点尚空且API未开放，Provider0/catalog_only/H保持；完成提交后按既有授权领取T017，T020后停止。

### 以下为历史阶段上下文（状态以当前根账本及只读归档为准）

MVP 0.3 已按 ADR-0007 完成课程目录版退出，46 项最终账本原样归档于 `docs/tasks/mvp-0.3.json`：45 done、原动态验收 T033 blocked。归档任务不得重新领取或改分，历史累计 Provider 请求为2033/2500，额度不自动转为新阶段授权。

用户已选择 Phase 1 功能开发，根目录 `task.json` 细化42项任务，初始全部todo。本次仅归档和规划，首项为 `PHASE-1-T001` 范围与验收冻结；随后按依赖实施模型接入/BYOK、持久化队列、受约束动画DSL及约30节点图谱。API、凭据、队列和DSL安全边界先完成批准的ADR；Neo4j依实际查询需求决定。默认课程目录基线持续有效，动态能力恢复须通过新配置独立验收并获批准；T033失败不会因新阶段或新模型接入自动解除。

Phase 2/3保留路线图，不提前拆分。部署与试用未纳入此次Phase 1功能范围；真实Provider验证单独冻结预算与授权。教学正文首token P95≤2秒仍为非阻塞后续优化，不与HTTP首字节/完整首段混同。

2026-10-15用户要求参照OpenMAIC重构课程生成并重验，明确保留自动审核，无法可靠判断的部分交人工。根task.json追加PHASE-1-T043–T054（活动阶段共54项）：T043交付ADR-0015及验收提案，T044–T054在具体A–D及附件获准后串行实施；OM采用共享计划、逐场景内容和内容/动作分离，不移植完整通用编辑器。人工复核是明确待处理状态，不自动发布或伪造模型pass；人工通过不补自动质量分子。

T040旧r11路线已按最后一轮决定停止，新链路不恢复旧账本/余额/标签；T040依赖新增T054后以独立组合/预算重验，T041/T042仍受其门禁。默认catalog_only、既有课程签核和Manim隔离持续；本次方向选择不批准新数据/API/人工权限细则或真实调用，具体设计见docs/ADR/0015-shared-plan-and-hybrid-review.md。

2026-10-15后续：用户要求补齐最小数据契约与三个场景/旧功能兼容并明确批准更新后的ADR-0015 A–D；准确manifest及批准登记见docs/ADR/0015-approval-20261015.json。T044–T054仅零Provider串行实现获准，尚未领取；T040仍blocked，真实预算与dynamic开放未授权。

2026-10-19后续：用户采纳审核分工原则，并要求将审核职责/未知学情、目标/路径/课程绑定、固定C样本离线验收拆为任务，不开发。根task.json新增PHASE-1-T056–T070共15项，活动阶段70项；新增全部todo，不领取。先冻结并批准T056审核契约、T060教学节点选择/API/持久化契约、T065固定C样本准入/隔离/结果契约，再按后续明确授权实施。规划见docs/acceptance/phase-1-review-binding-offline-plan.md和PRD§0.3。T040仅增加T070前置，原blocked/停止账本/catalog_only保持；旧审核/原件/签核不改，新增真实预算0。此前持续授权不覆盖本次不开发限制，不启动T041/T042或Phase 2/3。
