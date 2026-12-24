# OM 与 EduMind 的整课调度差异

2026-12-23 · 规划盘点。对照 OpenMAIC 固定提交 [959909c5](https://github.com/THU-MAIC/OpenMAIC/tree/959909c5e20f22c85b759312b29d53135a0c59c6) 的经典生成流程与 EduMind `bc918828`。范围为私有课堂和讲义。下文将现有行为、已确认方向和建议分开。没有启动迁移或真实生成。

**结论**　课程是否完成取决于大纲中每一幕是否通过检查并保存。请求次数只能说明已发生的工作量。用户已采纳按步骤推进、保存与恢复，取消每课固定 25 次请求和累计 800 KiB 提示词限制，采用分步超时、有限重试与受控并行。学生只看学习进度，用量留给后台。具体数据结构、调度参数、历史任务迁移和接口变更仍需设计。

**优先解决的依赖**　要让第 9 幕讲稿可单独重试，必须先能保存第 9 幕课件。要允许第 10 幕提前生成，就要把后台完成的课件和学生已经能播放的幕分开计数。两者都依赖可单独执行的步骤和持久检查点。

## 一次失败会带来什么差别

| 情况 | OM 固定版本 | EduMind 现有行为 | 目标 |
|---|---|---|---|
| 第 9 幕课件已通过，讲稿失败 | 课件有检查点，重试动作时读取它 | 第 9 幕还没整体入库，续做从课件开始 | 只重做第 9 幕讲稿与动作，保留原件及控件目标 ID |
| 第 9 幕课件失败，第 10 幕可独立准备 | 并行模式可先做第 10 幕，留缺口后暂停 | 串行停在第 9 幕 | 可预做第 10 幕课件，讲稿等第 9 幕通过，学生先学前八幕 |
| 大纲完成，操作练习共 14 幕 | 按大纲展开工作，未发现按全课调用总数拒绝的规则 | 余 24 次，小于课堂最低 28 次，未进入首幕 | 按实际进展持续执行，讲义独立完成 |
| 服务重启，前一请求结果不明 | 从已提交步骤恢复，租约阻止旧执行者提交 | 课堂在特定中断路径阻止重发 | 保留对未知结果的保护，不能将接管视为上游未收费的证明 |

**银行家算法历史副本**　对 T126 冻结副本调用当前 `resume_blocker` 返回 `CALL_BUDGET`。课堂已用 21 次，讲义 1 次，剩余 3 次，既有恢复路径要重做两幕共至少 4 次。还剩 407,231 字节提示词空间。这解释了现在为什么不能续做。第 9 幕最初未通过播放检查的具体原因仍未知，不能假设讲稿失败，也不能凭空补出课件检查点。若将来允许这门旧课切换策略，沿用同一课程和任务，验证原大纲与前八幕后从第 9 幕课件开始。原件未修改。[历史证据](om-compatibility.md#L215)

## 实际复用了哪一层

- **OM** 的网页入口和无界面入口共用 [startGenerationRun](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/start.ts#L92)。[plan.ts](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/plan.ts#L56) 从大纲生成步骤，[engine.ts](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/engine.ts#L1772) 执行，[store.ts](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/store.ts#L1074) 持久化，[runner.ts](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/runner.ts#L61) 负责执行权。浏览器订阅进度并发送命令。
- **EduMind** 使用 [内置包与本地模板](../../../backend/course-engine/README.md#L3)，[Node 入口](../../../backend/course-engine/engine.mjs#L92) 调用上游生成函数，[Python 子进程协议](../../../backend/app/services/course_engine.py#L76) 依次接收模型请求，[FastAPI 任务服务](../../../backend/app/services/course_generation_jobs.py#L487) 管理实际出站、保存与发布。OM 应用层的调度、租约、事件和课程文档服务未随 npm 包一起接入。
- **建议沿用现有部署**。以 OM 的步骤和恢复行为为参照，保留 EduMind 的 FastAPI、PostgreSQL、Provider Gateway、沙箱和 Vue。Python 统一决定是否执行、重试、保存及发布，Node 接收指定步骤并产出结果。无需独立 OM 服务，也无需改原版提示词。两侧都自动重试会放大实际调用。

## 26 项调度差异对照

### 1. 建课、规划和步骤

| 环节 | OM | EduMind | 处理建议 |
|---|---|---|---|
| 开始与身份 | [启动检查](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/start.ts#L92)校验模型权限、材料与角色，可接宿主授权。按所有者锁定活跃任务数 | [建课](../../../backend/app/services/course_generation_jobs.py#L94)已绑定用户和幂等键，提前获得课程 ID，另有动态开关、CSRF 与操作练习双开关 | 保留现有身份、开关、同键重放和同 ID 路由。并发准入与累计用量分开 |
| 输入及大纲 | [流式大纲](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/steps/outline.ts#L632)逐项发事件，支持自动、倒计时、人工确认。上游[大纲保护](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/outline-schema.ts#L20)为 100 幕、512 KiB JSON | [现有协议](../../../backend/app/services/course_engine.py#L177)一次收到完整计划。普通课按实际大纲，操作练习仍有 10–14 幕及首幕说明要求 | 保留自动进入和全纲校验。单项进度可后做，不移入大纲编辑器，不静默截断。上游数值不自动成为本项目约束 |
| 能力预检 | [内容步骤](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/steps/scene-content.ts#L145)会应用类型回退并产生有效大纲 | [预检](../../../backend/course-engine/capabilities.mjs#L19)与[版本绑定](../../../backend/course-engine/engine.mjs#L126)覆盖六类互动、语言、依赖及模式。相同预检版本被拒的大纲可能无法再评估 | 保留显式拒绝与旧语义。能力升级时核对版本及重检入口，禁止换题型、换语言、删幕 |
| 步骤计划 | [advanceRun](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/plan.ts#L86)选择首个未完成步骤，内容、动作、配音与写入有各自位置。无配音时仍有提交步骤 | [生成循环](../../../backend/course-engine/engine.mjs#L179)固定逐幕出内容与动作，整幕一次发送。无单步骤执行接口 | 大纲通过后确定稳定步骤标识。对本期采用「课件、讲稿与动作、校验写入」，另设最终发布。校验写入与最终发布不需要新模型调用 |
| 教学上下文 | [动作输入](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/engine.ts#L715)带课件、全纲、角色、画像、语言和前序讲稿。首幕内容带完整要求 | [动作生成](../../../backend/course-engine/engine.mjs#L281)传递页码、课名列表、语言和前一幕讲稿。普通角色及画像能力范围不同 | 保持现有教学输入与模板，检查点保存稳定元素、依赖版本和上下文摘要，避免恢复后讲稿指向另一版课件 |
| 扩展步骤 | 支持材料、研究、角色、语音和[并行媒体](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/media.ts#L252)。媒体失败有独立状态 | 本批聚焦三类课堂场景、六类互动及文字讲义，无对应完整链路 | 留出扩展位置。材料、配音、外部媒体、PBL、角色体系继续按原范围延期。必需教学内容缺失仍阻止整课就绪 |

### 2. 调用、限制和失败

| 环节 | OM | EduMind | 处理建议 |
|---|---|---|---|
| 课程总量 | 所查经典路径未发现按预计或累计请求总数截停整课。可配置宿主策略和服务商配额 | [有效上限](../../../backend/app/services/course_generation_jobs.py#L191)取持久配置与进程上限较小值，再扣讲义。环境变量只能下调，单改常量不会解除旧记录 | 取消按课程总次数、总提示词字节及剩余幕数预估拒绝。后台记录实际出站、已报告用量与未知用量。单独授权的测试上限、服务商限制仍生效 |
| 单次边界 | [阶段时限](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/deadline.ts#L8)为大纲含重试 300 秒，内容每次 300 秒、动作每次 60 秒，输出参考模型窗口 | 每轮课堂执行总时限为 [900 秒](../../../backend/app/services/course_generation_jobs.py#L663)，默认适配器另有 [HTTP 读取 60 秒](../../../backend/app/services/deepseek_responses.py#L39)，课堂和讲义请求设置 4096 输出 token | 分开传输读超时、步骤时限、执行权过期。按模型能力校准单次输出。长仿真反复截断时诊断单次限制，不盲目原样重发 |
| 大纲失败 | [同模型最多重试 2 次](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/steps/outline.ts#L764)，满足配置和错误条件可走备用模型 | 无完整大纲时 [resume_blocker](../../../backend/app/services/course_generation_jobs.py#L242) 无法构造现有续做点 | 允许明确失败的大纲按原目标、原 ID 重试。大纲已确认后不自动重排 |
| 内容及动作失败 | [重试配置](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/retry.ts#L21)首幕每步骤最多重试 2 次，后续最多 5 次，均不含首次。按错误分类，[指数退避带抖动](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation/src/generation-retry.ts#L167) | [实际请求](../../../backend/app/services/course_generation_jobs.py#L529)使用 `retry_safe=False`。已有仿真、表格和动作定向纠正，主要靠手动续做 | 只由调度器计次，校验失败把脱敏纠正信息交给对应步骤。重试数跨进程保留，重复同因无改善时暂停。上游默认值供比较 |
| 限流与余额 | [明确额度拒绝](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/llm-error-response.ts#L55)不对同一失败盲重试。[受管模型](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/llm-fallback.ts#L2)在满足条件且已配置时可尝试备用 | [当前适配器](../../../backend/app/services/deepseek_responses.py#L116)将 HTTP 429 映为限流，可解析 Retry-After。没有同等的余额细分 | 区分临时限流、余额、认证和未知结果。仅对明确可安全重试的错误退避。遵守用户模型选择，禁止静默更换服务商 |
| 讲义 | 经典生成步骤中没有 EduMind 的整课讲义分支 | [讲义](../../../backend/app/services/course_handouts.py#L133)已独立排队、生成、重试和校验，但[派发](../../../backend/app/services/course_handouts.py#L223)还先为剩余课堂预留次数。早期 BUDGET 错误也阻断重试 | 保持大纲后并行、课堂优先。解绑总量准入及历史预算错误，按讲义自身结果决定重试，失败不回滚课堂 |
| 用量与日志 | [LLM 用量](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/ai/llm.ts#L295)及[已提交事件通知](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/hook-events.ts#L24)分离 | 已在出站前记请求与字节，成功时清 pending，分别累计讲义和课堂。缺少逐次可对账的步骤记录 | 记录获准、派发、返回、校验与落库各状态，未报告 token 记未知，拒绝和幂等重放不重复计入实际调用。日志不含课程正文、学生源码、密钥或原始响应 |

### 3. 调度、并发和恢复

| 环节 | OM | EduMind | 处理建议 |
|---|---|---|---|
| 后台任务 | [运行状态](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/types.ts#L17)区分准备、大纲、等待、执行、暂停、完成和结束 | [数据模型](../../../backend/app/models/course_generation_job.py#L26)限定 queued、running、succeeded、failed，进度存 JSONB。未完成任务按用户查询最新 20 条 | 区分可恢复暂停、任务终止和上游结果未知。若增加数据库状态需同步约束、迁移、API 和前端。列表 20 条是展示限制 |
| 调度容量 | [默认](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/config.ts#L48)单进程同时 4 个任务、每人 2 个活跃、10 个待确认 | [FastAPI 生命周期](../../../backend/app/main.py#L54)每进程启动课堂和讲义各一个循环，课堂按建课时间领取并等待整次执行结束 | 先保证单课正确。引入并发前按部署和用户控制在途数量，避免长课占满执行资源，讲义和课件共同考虑服务商限流 |
| 执行权 | [心跳](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/runner.ts#L61)、[租约与接管](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/store.ts#L814)，持有者更换后旧执行者不能提交。连续接管有上限 | [领取](../../../backend/app/services/course_generation_jobs.py#L404)已有跳过锁行和截止时间比对，过期标记中断。无心跳和从持久步骤自动接管 | 独立保存执行代次和租约，每次写入核对代次。关机、抢占及迟到响应不能推进旧任务。接管先核对在途模型请求 |
| 持久化 | [每步事务](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/store.ts#L1074)同时写检查点、下一状态和事件 | 计划、连续场景和私有代码已有持久化。模型返回后先清 pending，再由 Node 解析和组装，期间退出可能丢失已返回内容 | 对每次尝试区分未发、已发未确认、已返回、已验证和已提交。先保存可安全恢复的结果或明确标记缺失，校验与进度原子推进，临时数据不能进入课堂响应 |
| 步骤隔离 | 单幕内容和动作分开，重试动作读已提交课件 | [Python 循环](../../../backend/app/services/course_engine.py#L209)依序等模型请求、动作请求和场景，Node 共享可变的 `stage`、`sceneOrder` 与同一输入流。任务只保存一个当前幕次和在途标记 | 先做单步执行与步骤级状态。直接在 Node 循环中并发会混淆响应。建议一次执行一个明确步骤，结果绑定任务、幕、阶段、尝试和依赖版本 |
| 并行与顺序 | [默认串行](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/provider-config.ts#L1098)。并发值大于 1 时，首幕后可[提前生成内容](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/engine.ts#L543)，按序消费。局部内容失败可先做后续，最终[暂停在最早缺口](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/engine.ts#L1790) | [课堂前缀](../../../backend/app/services/generated_classrooms.py#L688)要求第 i 个已存场景对应第 i 条大纲。Vue 用数组下标取幕，还逐个比对已展示内容 | 首版并行仅提前做后续课件，内部乱序保存。讲稿按相邻幕衔接，播放器只追加连续合格的幕。若要直接播放缺口之后的幕，须另改定位、讲稿依赖和书签契约 |
| 恢复与幂等 | [命令去重](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/store.ts#L1338)与[按暂停步骤恢复](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/store.ts#L1546)，媒体重试独立 | [续做](../../../backend/app/services/course_generation_jobs.py#L355)有用户、行锁、幂等键和前缀复核，按 `len(scenes)+1` 推进。课堂和讲义分别限制 32 个手动键 | 保留去重。将命令历史与失败重试次数分开，明确过期旧键的重放语义，不能简单清空键数组。安全暂停时允许按原任务重试 |
| 结果未知 | 本次确认了检查点接管和防旧写，不能据此保证外部模型只收费一次 | [课堂](../../../backend/app/services/course_generation_jobs.py#L242)已检查部分未知请求，讲义过期可显示 UNKNOWN_RESULT。讲义的手动重试条件与课堂不同 | 对两分支统一处理。可核实的先对账，有可靠上游幂等保证才可复用。否则暂停并明确告知，不自动重发。数据库防旧写与外部调用去重分别验收 |
| 中止与清理 | [删除课程联动结束](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/store.ts#L1211)、无课程时可丢弃任务，完成后有[日志压缩](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/store.ts#L344) | 存在进程取消和外键级联。当前私有生成 API 无对应的主动暂停、丢弃及完整的步骤产物清理流程 | 先定义关机和删除时的失效规则，清理临时检查点，不删历史依据。用户主动取消及保留期需另定产品边界 |

### 4. 发布、页面和兼容

| 环节 | OM | EduMind | 处理建议 |
|---|---|---|---|
| 课堂可读 | [首幕建文档、后续追加、末尾标记](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/document.ts#L58) | [前缀可读](../../../backend/app/services/course_generation_jobs.py#L150)，[整课原子保存](../../../backend/app/services/course_generation_jobs.py#L675)。完成后读取正式课程。已有只发布路径 | 保留同一课程 ID。只发布步骤失败时只重试本地提交，不重新请求模型。课堂已就绪须全部计划幕通过，讲义状态单列 |
| 进度与刷新 | [快照加可重放 SSE](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/generation-run-client/follower.ts#L1)，断流按序号补读，历史压缩后重拉快照，关页不结束任务 | [课堂轮询](../../../web/src/components/ProgressiveClassroom.vue#L146)和[讲义轮询](../../../web/src/components/CourseHandout.vue#L81)独立。课堂停止轮询后讲义仍能变化 | 先修复按钮反馈和状态读回。若引入持久事件，使用统一 SSE、游标和快照兜底，刷新、监听与重连绝不触发生成 |
| 旧课及升级 | 依赖其运行表、文档、事件和资源体系 | [恢复校验](../../../backend/app/services/course_generation_jobs.py#L297)依赖原始大纲、旧互动格式、模板与资源版本、前一幕讲稿。成功历史课可能没有任务大纲 | 已完成旧课原样可读。旧未完成任务按来源与授权区分，验证检查点后再显式采用新策略。不能把历史测试限额自动解释成可继续付费 |
| 隔离与大小 | OM 有大纲、媒体、材料和模型窗口等局部边界 | [单幕 512 KiB、整课 8 MiB](../../../backend/app/services/generated_classrooms.py#L26)，[进程通信单行限制](../../../backend/app/services/course_engine.py#L17)，私有源码与课堂投影分离 | 保留内容和资源安全边界。单个课件过大与全课累计输入应分别诊断。大纲、上下文或整课超出真实承载能力时明确暂停，不删幕伪装完成 |

## 改造时容易遗漏的关联点

1. **接口与前端一起改。** [任务响应](../../../backend/app/api/course_generation_jobs.py#L106)依赖 `call_limit` 是否存在来返回整个 progress。[Vue 校验](../../../web/src/api/courseGenerationJobs.ts#L60)要求已用量小于等于上限，并验证余额算式。后端直接删字段会丢进度，保留 25 又可能导致第 26 次后被前端拒绝。应先定义新旧响应判别并让读取端兼容，再切写端。不要填虚假的极大上限。
2. **预算判断有多处。** [课堂服务](../../../backend/app/services/course_generation_jobs.py#L191)包括领取时固化配置、操作练习预检、逐次出站、续做、状态投影。[讲义服务](../../../backend/app/services/course_handouts.py#L133)另有派发、失败状态和手动重试。[旧环境变量](../../../backend/app/services/course_generation_jobs.py#L85)只允许下调，超过配置位数的值还会变成 0。迁移时区分旧环境变量、显式测试限额与历史任务。取消产品固定总量后仍须尊重独立测试的显式授权范围。
3. **任务信息不能只靠一行当前状态。** 并行时需能分别回答「第 10 幕课件是否已保存」「第 9 幕动作是否已返回」「学生从开头能连续学到哪一幕」。用一个 `scene_order` 或已完成总数回答三者会误报。具体用独立步骤表还是版本化 JSONB，需结合原子写入、并发和体积评估。
4. **失败分类决定重做范围。** 课件不合格时重做课件并使依赖它的动作失效。动作目标或讲稿错误时只重做动作。组装或发布中断先复用已有产物。没有证据的历史拒绝不得硬套今天的具体原因。服务商明确拒绝余额、无权限或能力不支持时暂停，普通读取、刷新和后台轮询不重试。
5. **重试不能替代准入。** 原版 OM 的回退、并行缺口和可选媒体处理各有用途。EduMind 继续核对题型、图表、代码、仿真原件、教师动作和安全隔离。失败必须可追踪，所有必需幕完整才允许发布。

## 迁移任务与验收顺序

[分步调度契约 r2](../../ADR/0070-course-step-scheduling.md)列出 26 项归属及六条时序。T146 设计复验通过，用户已确认提交 `41f26b5a` 的 A–D。原盘点保留为迁移前对照。

T142–T144 先按现有接口处理后台日志、学生提示和继续生成的反馈。T144 独立复验后，按下表推进。任务状态与逐项验收以[Phase 2 归档账本](../../tasks/phase-2.json)为准。每批开发提交后停在评审前，交由用户指定的独立评审对话复验，放行后才能按授权进入下一批。

| 阶段 | 开发交付 | 独立评审 | 必须验证的结果 |
|---|---|---|---|
| 设计 | T145 | T146 | 将 26 项对照映射到实施或延期范围。明确数据、接口、故障恢复、旧课兼容与回滚方案，重大契约经用户确认 |
| 一、双读与串行恢复 | T147 → T148 → T156 → T149 → T150 | T151 | 课件、讲稿与动作分步保存。第 9 幕动作失败只补动作，仅缺发布时不再请求模型 |
| 二、重试和时限 | T152–T154 | T155 | 临时错误有限退避，结果未知先对账。长课跨越原总时限，失去执行权后不能提交 |
| 三、取消整课固定上限 | T157–T159 | T160 | 先兼容进度读取，再切换课堂与讲义策略。第 26 次以后仍可刷新，旧任务按授权处理 |
| 四、受控并行 | T161–T163 | T164 | 首幕优先，后续课件可提前生成。讲稿衔接相邻幕，播放器按序追加 |
| 五、重启与跨课验收 | T165–T167 | T168 | 服务重启安全接管，断线后进度可恢复。从首页学到末幕并同 ID 重开 |

T154 先保护长任务的执行权，T165 再接通服务重启后的自动接管。T156 前移，只交付协议和读写适配，T151、T155 用真实 Vue 验证有限策略下的分步任务。T157 仍依赖 T155 放行，T160 复核跨限与只切讲义。全批使用隔离库、固定响应和只读历史副本，真实生成、原课续写、实际成本和部署不在本次授权内。

| 重点用例 | 新方案通过条件 |
|---|---|
| 12、14 幕操作课，20 幕普通课，累计输入超过 800 KiB | 在单次及产物合法的情况下，全部场景和讲义各自完成。第 26 次以后刷新仍能读取进度 |
| 第 9 幕动作失败后重启 | 原课件摘要和元素 ID 不变，唯一新增的第 9 幕模型工作是讲稿与动作 |
| 第 9 幕内容失败，第 10 幕先返回 | 第 10 幕课件可复用，学生先看前八幕。补齐后按 9、10 顺序发布，讲稿上下文正确 |
| 总时长超过 900 秒且持续有进展，另设单步挂起 | 正常任务不因总时长失败。挂起步骤按风险暂停或重试，旧执行者晚到不能覆盖新结果 |
| 人为注入限流、余额不足、未知结果、重复回执 | 有界退避，明确拒绝与不确定请求不盲重发。实际调用和后台记录可核对，学生看不到技术计数 |
| 讲义先完成、晚完成、失败后独立重试 | 课堂不回滚，讲义不因预留课堂请求而停发。无重复请求、无临时源码或参考解泄漏 |
| 银行家历史副本、旧成功课、发布事务中断 | 原始副本只读。单独构造获准切换样例，验证同 ID、前八幕、大纲及历史用量不变。仅缺发布时新增模型调用为零 |

## 本次验证

- **OM** 在独立测试 PostgreSQL 中运行 `node_modules/.bin/vitest run --maxWorkers=1 tests/server/generation-runs.pg.test.ts tests/server/generation-run/plan.test.ts tests/server/generation-run/deadline.test.ts tests/server/generation-retry.test.ts tests/generation-run-client/follower.test.ts`，5 文件共 113 项通过。其中 [79 项服务器测试](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/tests/server/generation-runs.pg.test.ts#L1)用替代步骤服务，真实执行存储、租约、API 和事件。重点核对[仅重做动作](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/tests/server/generation-runs.pg.test.ts#L977)、[旧执行者失效](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/tests/server/generation-runs.pg.test.ts#L1042)及[并行补缺](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/tests/server/generation-runs.pg.test.ts#L1470)。
- **EduMind** 在另一隔离库运行 `python -m alembic upgrade head` 和 `python -m pytest -q --tb=short -ra tests/test_course_generation_jobs.py`，53 项通过，1 条 Starlette 弃用警告。覆盖[当前动作失败重做整幕及共享额度](../../../backend/tests/test_course_generation_jobs.py#L1185)、中断、身份、讲义及旧检查点。通过说明现有行为得到复现。
- **对照实验**　分别将 10、12、14、20 幕交给 OM 的 `generationSteps`。大纲确认后的逻辑步骤数为 31、37、43、61，含角色步骤及各幕三步。模拟只缺 `scene:8:actions` 时，四次 `advanceRun` 都返回第 9 幕动作。EduMind 在仅有一次大纲调用时的 `shared_budget` 返回余 24 次，最低课堂需求分别为 20、24、28、40 次，讲义另计一次。此为函数级对照，逻辑步骤数不会直接等于模型调用数。
- 本次真实模型调用为零，未续写原课，未启动网页或修改产品实现。没有实测真实生成成功率、成本、并发吞吐或新调度器。
