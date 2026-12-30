# ADR0084 · 统一模型输出上限与截断恢复

2026-12-28 · T130 独立评审通过，依据 T128 修订 8b4504a1 与 T129 修订 53ea0b44。依据 [PRD §9.1](../PRD.md#91-阶段路线图) 和[统一输出策略交接](../design/phase-3-learning/parallel-work.md#统一输出策略)。EduMind 对照基线为 3f1238cf，OpenMAIC 对照版本为 959909c5e20f22c85b759312b29d53135a0c59c6。文中能力样例为合成数据。实际渠道能力、价格、额度与日常环境启用状态需单独核实。

课堂在第八幕明确截断时，学生可继续学习已经保存的前七幕。系统按同一模型的可用上限和原重试规则恢复第八幕。若自动恢复停止，学生看到可继续的操作或具体阻因。讲义独立就绪。练习只展示系统已完整校验且通过独立审核的题目。画像保留仍可读的上一版评价。

## A · 能力来源和选取

| 对照 | 固定版本的证据 | EduMind 的提案 |
| --- | --- | --- |
| OpenMAIC 目录 | [providers.ts](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/ai/providers.ts#L940) 的 direct DeepSeek Flash 行登记 contextWindow 1048576、outputWindow 393216，另有 thinking、tools、streaming、vision。getModelInfo 先找本服务商和套餐专用模型，最后只按[别名表](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/ai/model-aliases.ts)借约定的目录行。 | 可引用目录作线索。同名中转线路、套餐、账号组和 API 协议须各自核实。目录值没有证明 EduMind 适配器能发送对应参数，也没有证明该线路会接受或返回相应上限。 |
| OpenMAIC 整课执行 | [路由解析](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/resolve-model.ts)结合受管或用户路由、模型目录、协议和鉴权。[slot](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/model-config/resolve-slot.ts#L422)可声明 api、thinking 和 contextWindow。[大纲](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/steps/outline.ts#L572)、[课件](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/steps/scene-content.ts#L108)、[讲稿动作](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/steps/scene-actions.ts#L98)都将 modelInfo?.outputWindow 传给 SDK。未知时传 undefined。普通课件和视觉分支共用来源。 | 共用能力查找与调用绑定。EduMind 另行计算输入余量、专项授权、预留、持久化与恢复。OM 的可选字段、SDK 行为和 fallback 无法替代本项目的授权与恢复契约。 |
| 当前 EduMind | [provider_factory.py](../../backend/app/core/provider_factory.py)用服务端配置选 Responses 或 DeepSeek 官方 beta tools。[provider_model_catalog.py](../../backend/app/services/provider_model_catalog.py)按连接和配置版本读取模型快照，支持能力布尔值，不提供已核实 token 上限。3f1238cf 仅把 v2 仿真 content 从 4096 提到 8192，并让特定已暂停仿真可手动续做。要求 scene-content 为下一幕、已保存幕数与前缀吻合、原纲无问题、无本地候选与未决请求、同版本 content 步骤为 paused。手动资格用 1 字节 + 8192 作近似预检，真正出站使用完整输入大小。 | 用服务端版本化能力表统一处理所有用途。保留现有型号绑定、网关和授权。连接快照、诊断脚本和联网探测不承担产品授权。 |

能力主键为受管路由 ID、精确模型 ID、传输协议与版本。路由 ID 绑定 Provider、规范端点及路径、服务渠道/套餐/账号分组和凭据配置版本。登记项标注来源、证据日期、能力版本与适用范围。字段至少含输入上限、总上下文、输出上限及各窗口是否重叠，支持的输出参数、推理模式及计量单位，结构化模式、工具、流式、多模态支持，预算使用的价格版本，以及已知传输约束。模型响应自报别名只在该线路登记的允许集合内匹配。请求端只用授权绑定的线上 ID。禁止跨主机、跨协议、跨凭据或按模型名前缀自动套用别名。

按以下优先级收敛：

1. 服务端既有路由、部署开关、用途授权和外发资格决定能否调用。解析精确路由后才挑能力记录。环境变量给定的端点和模型只参与路由选择。
2. 以可追溯且适用于确切路由的服务商声明或已核准的渠道实测录入版本化能力。官方直连文档仅适用于其对应路径，模型列表的布尔能力和一次短请求只证明其观察范围。OM 目录、浏览器字段、服务商响应中自报的其他型号均不能填补缺失上界。较窄的已核准线路限制与模型声明取交集。冲突、证据过期或关键单位不明时停止该能力的使用。
3. 部署与用途覆盖项可收紧能力、章节粒度、预算和时限。放宽须提交同路由新证据、审批并升能力版本。已知的 true 也不能覆盖更窄层的 false。无结构化能力时该结构化路线暂停，不能转为普通 JSON 提示后绕过校验。Responses、Chat、工具和流式兼容分别记录。
4. 未知模型没有新策略默认大窗口。新策略关键能力缺失时记录能力缺失并零派发，待精确配置后按原命令资格继续。已明确获准的旧任务可继续使用冻结的旧约束，旧值属于兼容执行约束，不能倒推模型容量。安全撤权与现行运行开关仍实时生效。

推理项显式固定。输出参数若含推理 token，则预留和上界含可见输出与推理总量，上下文也按该路线的计量口径扣减。若协议分开计量，则独立约束各部分并合计最坏成本与上下文。无法给隐藏推理确定有界计量时，只可选择该路线已核准且可证实的关闭模式，否则暂停。给定请求使用的结构、模式和参数前置验证，探测成功不推导其他参数也可用。

## B · 单次计算、预约与协议

用完整即将派发的请求建不可变尝试描述，包含最终消息、角色封装、系统指令、schema 或 tools、必要附件估值、模板版本与正规化输入摘要。按路线选择版本化 tokenizer 与封装计数规则。只有已证明是该路线保守上界的估计才可替代精确计数，旧的 UTF-8 字节估值保留在授权已经按旧单位核准的路径。预算字节与上下文 token 独立计量，不能用字符长度直接代替上下文 token。输入超过单独输入上限，或者无法界定上下文/价格的，提前拒绝该次出站。

- I 为该请求输入 token 上界。对「输入与输出共享上下文」线路，C 为 max(0, 总上下文 − I − 适配余量)。如果线路确证使用独立输入/输出窗口，先查输入窗，输出侧取该线路公布的独立上界，不重复扣输入。适配余量计系统开销的未计入部分，已计入 I 的不重复扣减。
- O 为线路与模型的输出上界，P 为当前适配器可接受的输出参数上界，S 为部署/专项明确规定的 token 上限。字节、schema、保存能力及截止是独立门禁。只有可证明的最坏转换上界才能将其转成额外 token 限制。分段也不得绕过累计产物门禁。
- A 由本次可用授权计算。先检查用途、剩余次数、输入字节、时间/价格表、归属和槽位。共享 token 余额扣已使用、其他预留以及本次输入预留。费用可换算为给定输入和推理模式下可负担的最大整数输出数，向下取整，对最坏调用费和单价按既有结算单位核算。额度无上限只允许源自明确批准的产品规则，缺配置不视为无上限。专项审核预留、讲义与课堂调度分支、用户/全局费用窗口继续单独检查。
- 可用上界 U = min(O, C, P, S, A)。每次派发值 L 为 min(U, 本次策略提出的输出值)，必须能容纳该方案完整且有意义的最小结构。没有阶段需求估计的普通生成首次取 U，已有较严专项上限从 U 中收紧。只有经核准的兼容尝试沿用旧 L。U 不足则尝试在本地选择合规精简方案或停发。固定 4096 和按幕型补 8192 从新策略中移除。
- 最终冻结身份、模型/协议/能力版本、策略版本、具体步骤和修订、输入与 schema 摘要、I/字节、U、L、限制来源、预留上界及截止。发送前核对快照未变。若最终编码或能力/路由变化，应先释放可证明未派发的预约，再重新核算，按同一 L 写请求和预约。常规共享 token 预约是输入预留加 L，费用按同一输入及输出上界。画像小额成稿/审核保留政策规定的整份费用/限额预留，需要保证该上界覆盖冻结请求，不能以实际请求小而提前释放双阶段费用保护。继续预检用相同的请求计划器和授权计算，POST 与派发再次在持锁或原子预约下求值。无法重建完整输入的 GET 只能报告未确定的可用性，不以 1 字节估值装作已预留。

| 传输 | 出站和返回 |
| --- | --- |
| 服务端 Responses | [deepseek_responses.py](../../backend/app/services/deepseek_responses.py)的 /responses 发送 max_output_tokens 与适用的 reasoning。结构化使用 text.format=json_schema。保留结构验证、对话系统消息和目标守卫。仅在状态 incomplete 且原因 max_output_tokens 时认定明确截断。SSE 只在受支持路线使用，需有同一请求的可信终态和用量，未收尾不作截断。 |
| Chat Completions | [provider_connection_dispatch.py](../../backend/app/services/provider_connection_dispatch.py)和[openai_compatible.py](../../backend/app/services/openai_compatible.py)由能力声明决定 max_tokens 或 max_completion_tokens，只有一个字段。按已登记结构化能力指定 response_format。finish_reason=length 为明确截断，普通完成仍须 schema 和业务校验。现有 message_parameters 限 1…32768、64 条消息、请求 1 MiB、响应 2 MiB。该连接适配器并非现有服务端课堂的运行开关。 |
| DeepSeek beta tools | [deepseek_beta_tools.py](../../backend/app/services/deepseek_beta_tools.py)在官方同主机使用 /beta/chat/completions，将同一 L 写 max_tokens。普通文本仍委托 Responses，能力绑定须按实际选中的子传输。结构化走指定工具且仅接受完整单一调用，length 不采用残片。当前工具错误分支应在 T132 核对可信 usage 是否随终态保留。此适配器的非推理限制沿用。 |

T132 对两种出站线路使用同一整数 L、同一绑定快照和同一前置验证。禁止适配器默默补默认值、二次缩限或自动切换协议。响应 2 MiB 等当前适用限制按线路检查。若需支持大于 32768 的已核实线路，先证明该适配器与请求校验完全匹配，并单列变更。没有证据的全局放宽不属于批准范围。

预约、唯一派发意图、收据、未知隔离继续使用 [course_step_settlement.py](../../backend/app/services/course_step_settlement.py)和各用途已落地的队列。分别记录「预约上界」「实发一次」「可信实际用量」「执行和费用未知」。拒绝且证明未受理时才按原规则回退未消耗的预留。已确认终态缺用量时冻结相应额度，不按零补，不为下一次恢复借用。实际用量越出预留时保留可信异常记录，按现有池级保护核实，不能按 L 截平费用或发布该结果。日志记录版本、计数、约束代码等可核实元数据。保留正文、原始响应、密钥、凭据配置和真实学习记录的现有隔离与保留期限。

## C · 现行调用链与接入位置

以下事实来自 EduMind 3f1238cf。O、C、A、W、P、H 采用 [ADR0070 A](0070-course-step-scheduling.md#a--步骤和存储) 的命名。普通结构化行的 4096 来自 [Provider 默认](../../backend/app/services/provider_gateway.py)与适配器。预约的字节估值存在两种来源，不合并解读为精确 token。

| 用途与现行路径 | 当前出站、预留与时限 | 接入后的完整性与保留规则 |
| --- | --- | --- |
| O 大纲，C 全幕型，A 讲稿与动作。新课 [course_step_worker.py](../../backend/app/services/course_step_worker.py) 加 [course_engine.py](../../backend/app/services/course_engine.py) 与 [engine.mjs](../../backend/course-engine/engine.mjs) | 经 default gateway 发送 TextRequest。O、C、A 基线 4096，只有仿真 C 为 8192。v2 以 system/user UTF-8 字节和实际单次上限预约，硬截止 O/C/A 为 300/300/90 秒，含本地阶段。Gateway 读取空闲为至多 60 秒并受剩余时间约束。 | 课堂**所有已准入幕型**含普通幻灯、表格图表、测验、互动/仿真、代码和操作练习，适用同一模型计算。O 保存完整连续且类型与能力相符的大纲。C 保存已准入课件、元素、资源与批准源码，A 只以该 C 及前幕讲稿摘要生成并重核动作目标。W/P 无模型请求，硬截止各 30 秒。仅匹配同版 C/A 的连续 W 才能播放，P 是完成标记。预取 C 与串行 C 同一规则，后幕无法越过未就绪前缀。 |
| v1、v2 limited、历史数据与切换 [course_generation_jobs.py](../../backend/app/services/course_generation_jobs.py)、[course_runtime.py](../../backend/app/services/course_runtime.py)、[course_history.py](../../backend/app/services/course_history.py) | v1 default gateway 为 4096，整轮 900 秒，旧课堂与讲义经 reserve_legacy 保留旧额度。v2 limited 限额推导仍有 calls × 4096 加字节估值，迁移推断仍使用历史 4096。 | 冻结历史预留算式，按现行证据对账，绝不按新 L 重算旧用量或扩大原批准额度。新扩大输出仍须在已核实的旧余额内，未知旧余额暂停。普通产品 grant 现有无固定每课总量规则沿用。 |
| H 讲义 [course_handouts.py](../../backend/app/services/course_handouts.py)、[handout_json.py](../../backend/app/services/handout_json.py) | 独立 TextRequest，v1 经 reserve_legacy，v2 同 O/C/A 的预约，4096，v2 硬截止 180 秒。 | 讲义只取允许的目标、有效大纲、语言和允许来源。UTF-8 JSON 65536 字节、无损格式修复、核心及案例映射仍验。已知截断直接走恢复，禁止补括号当完整。旧解析代码的意外 EOF 只作为格式诊断，无模型终态时不是扩窗证据。H 与课堂各自可读、继续和结算。 |
| 备卷知识点、首次出题、逐题审、补题 [course_topics.py](../../backend/app/services/course_topics.py)、[basic_quiz_generation.py](../../backend/app/services/basic_quiz_generation.py)、[basic_quiz_item_review.py](../../backend/app/agents/basic_quiz_item_review.py)、[basic_quiz_repair.py](../../backend/app/agents/basic_quiz_repair.py)、[basic_quiz_worker.py](../../backend/app/services/basic_quiz_worker.py) | 共用 StructuredRequest，messages+schema 的规范字节加 4096 估算，40 秒租限/执行限。topics、questions、review 各自 grant，预约时原子扣账。 | **知识点提取（topics）没有题位**，保留知识点来源核对。按 [ADR0073](0073-basic-quiz.md)，确认截断且结算已核实、当前权限、版本、代次和专项预算均允许时，由本人点击「继续生成」才恢复。点击前零补发。同键重放、刷新或重复点击不增加出站。该步骤独立计量，不使用 ADR0076 的每题三次额度。**出题与修题**保留客观答案域和四维、最多 32 题及组合安全。按原题位、摘要、修订号检查每道审核，只合并独立通过项。每题每轮最多三次含首次，明确计费的截断和迟到结算计入所发题位。达到上界按未通过题位缩小下一批，不能覆盖有效题或通过分组刷新单题次数。零合格题且可安全时沿用主动继续。技审失败只恢复审核，禁止补出新题替代漏审。见 [ADR0076](0076-quiz-candidate-recovery.md)。 |
| AI 讲解与独立审核 [quiz_followup_explanation.py](../../backend/app/services/quiz_followup_explanation.py)、[quiz_followup_explanation_review.py](../../backend/app/agents/quiz_followup_explanation_review.py)、[quiz_followup_worker.py](../../backend/app/services/quiz_followup_worker.py) | 延用 StructuredRequest 与规范字节加 4096，40 秒租限/执行限。按 Q、生成/审核步骤及产品配置独立计量。 | 生成可以在下一次已获准主动继续时使用更可行的窗口或精简同一讲解。维持 ADR0074 的讲解不自动模型重试。审核只读完整已保存候选，独立审核通过才发布。原反馈、原解及出处绑定不被覆盖，输入只用必要内容。 |
| 单题变式与独立审核 [quiz_followup_variant_generation.py](../../backend/app/services/quiz_followup_variant_generation.py)、[quiz_followup_variant_review.py](../../backend/app/agents/quiz_followup_variant_review.py)、[quiz_followup_worker.py](../../backend/app/services/quiz_followup_worker.py) | 同讲解默认、计数方式和 40 秒，变式与审核各自授权及用量，重用修题检查点。 | 原题判错、同 Q、同目标客观单题，不递归。每轮最多三次含首次，第三次沿用换情境或题型。截断无可发布候选时只在原纠错资格内生成，保留无题时主动继续。审核仍验证等价、新情境、答案和防泄漏。不能切换到另一道原题或替换已有合格题。 |
| 个性化单题与独立审核 [personalized_worker.py](../../backend/app/services/personalized_worker.py)、[personalized_jobs.py](../../backend/app/services/personalized_jobs.py) | StructuredRequest，规范字节加 4096，40 秒，生成与审核政策及 grant 独立计量。当前输出故障的分支仅标 safe retryable，不能假定所有三次自动纠错已实现。 | 维持冻结知识点/目标和四维、零或一道。[ADR0077](0077-personalized-practice.md)已规定每轮最多三次含首次。用原任务/T137 核对可自动的纠错入口和上限，余量不足时主动继续。审核故障保留候选，审核通过才供作答。GET、交卷、入本、重做均零模型调用。 |
| 自动画像评价成稿/审核 [evaluation_worker.py](../../backend/app/services/evaluation_worker.py)、[learning_evaluation_policy.py](../../backend/app/services/learning_evaluation_policy.py)、[evaluation_result.py](../../backend/app/services/evaluation_result.py) | 固定已批准 provider/model，StructuredRequest 的 L 为 min(768, 专项 token 预约 − 规范输入估值)，调用 30 秒，租期 40 秒。独立费用策略含 owner/实例日月限，成稿前查审核费用。 | 768、30 秒、最多 12 条精简证据、每机会成稿与独立审核各一次、同意与版本绑定及旧评价保留继续生效。计算可因模型能力再降低 L，发送后截断不追加任何尝试。已核实成稿失败也不能借此刷新一次评价机会。参照 [ADR0081](0081-learning-profile-and-evaluation.md)。 |

W/P 与 Vue 播放的验收条件不随 L 增大。现行 [course_engine.py](../../backend/app/services/course_engine.py) 单行 1 MiB，模型文本上限 512 KiB，[generated_classrooms.py](../../backend/app/services/generated_classrooms.py) 单幕含源码 512 KiB、整课含源码 8 MiB，仿真 HTML、互动数据、表格、动作、讲稿及播放器还有各自的限值。T134 用实际序列化 UTF-8 逐层测量，含 JSON 转义和信封开销。HTTP 解码、Node 管道、候选、持久化、正式读取及播放器任一超界应报对应层诊断，禁止静默截字节、丢元素或拼接未经准入的 HTML。适配器读空闲、尝试硬截止、租约三者区分，时限到达不推定上游终止。默认保留 ADR0070 时限与旧入口实际更严限制。若需分块传输，必须先证明每块绑定、总量、排序及唯一终帧，完整重组后走原 admission 和保存门禁。

## D · 截断恢复与历史兼容

1. **接收和分类。** 同一绑定的可验 Responses incomplete/max_output_tokens 或 Chat length 是截断终态，任何解析出的半成品不得进入候选、动作或发布。先持久结算并保存必要诊断，再持锁决定恢复。JSON 解析错误、空输出、过滤、安全失败、请求参数过宽、数据大小超限分别沿用原规则。单独用量接近上限、短响应、非终止 SSE、网络断开、超时或取消均不足以判定截断。未知按 ADR0070、[ADR0071](0071-course-failure-diagnostics.md)冻结，不允许新键、重启、换协议或换模型重发。
2. **可扩窗。** 在此前终态可信、同版本同目的且额度、权限、冷却、运行开关、场景能力与租期均允许时重算 U。若 U 大于上次 L，下一次可直接取 U，并保留当前已批准的任务范围。没有再增长则不原样重发。记一次新的已预约尝试，计入该业务既有自动/手动和纠错次数。O/C/A 最多两次自动追加，H 至多一次，截断恢复与既有自动次数共用，同时遵循既有纠错限额。单次手动授权只做一次额外尝试，当前已有手动尝试时不连锁自动补发。新策略不会把原先只允许主动继续的业务改成自动模式。
3. **上界内改变请求形状。** 上界已达或完整请求装不下时，优先精简非必要表达和重复上下文。保留知识点、教学约束、动作语义、安全规则、必审项、引用及已保存前缀。只有已有独立范围、可验证接缝和原子校验的产物可分段，例如未通过题位的后续批、讲义按冻结大纲分组的完整章节。课堂用既有幕和 C/A 边界优先，暂停步骤不重排大纲。一个步骤需新增段件时，先定义固定段清单、局部 schema、全局顺序/ID/引用、原子合并和剩余用量证明。每个段本身须完整并各自预约，复用现有总调用预算，任何段失败时不能发布半成品。不能把一个被切断的 JSON、脚本、仿真 HTML 或单题多次文本输出直接拼起来。缺少安全分段实现时，真实状态应为可继续的精简方案或有原因的暂停。
4. **暂停和继续。** 有一个可执行的恢复方案且允许本人主动续做时，使用现有 GET 可用性字段和 POST，并保持当前版本、CSRF 和幂等。课堂 X-Course-Protocol、X-Course-Revision、讲义自己的分支修订，练习已有生成/修订与回执规则继续适用。重放同键返回当前状态，刷新/查看/重复点击不发新请求。用户能区分「自动恢复中」「可以继续」「等待核实」「当前无法继续」。内部记录 OUTPUT_TRUNCATED 与停止原因、上次/本次 L、限制来源和修订。公开错误只映射既有安全值。若现有状态字段无法承载，按 E 节确认扩展。旧资源的可读性由当前权限决定，新任务不可以消耗其他用途额度。
5. **迟到与本地中断。** 失租、换代、撤权后的返回仅按确切尝试结算，不能作为当轮内容发布。补题此前独立审核通过的子集可在确认结算后重新核查并由当前执行者提交。未派出的预留可按可信状态取消，已返回且完整候选已保存时优先本地重放或续审核。结算到持久检查点之间丢失结果时只恢复已保存状态，未核实结果先等核实或暂停。撤权检查先于幂等业务重放和恢复提交。

### 对 ADR0070 的定向修订

- **B 节**「4096 与模型窗口取较严」替换为 B 节统一能力、一次计算并预约。同一节把「截断一律暂停」定向替换为 D 节的可信终态有限恢复。其他故障的拒绝、未知、撤权、冷却、自动次数、硬时限与池占用，继续以现行规则为准。
- **A/C 节**继续使用 O/C/A/W/P/H、PG 步骤与绑定、唯一派发、现有学生命令。子进程内不解析真实 Provider 配置、不扩大 L、不自行重试。新增传输和诊断只使用约定的明确版本。保持已确认的内容安全、正式发布及播放顺序。
- **D 节**历史 ADR 原文保留。新任务固定策略版本，旧正式课和记录继续按原件读取，旧尝试、额度、回执、修订和前缀不重算。3f1238cf 的 v2 手动恢复桥接只对有精确证据的既有旧路径保留，待已获准切换的任务经过统一分支后替代。显式切换在本人、课与版、分支、已准入纲和检查点、原 grant、冷却、无未决且无活跃租约核实后，使用原事务与命令机制。仅有旧错误文本的记录不足以恢复。若旧尝试没有有效 L、线路或终态证据，沿用旧规则或先核实，不能用新目录猜测。按分支切换，已发布课堂不重启，讲义独立。
- **迁移与回退**。T128 没有 schema 变更。T131/T132 先用版本化配置和现有结构化元数据承载新尝试事实，历史行无填充值。只有现有列不足且影响跨重启对账时提出增量单头迁移，支持先双读再新写，不用迁移脚本扫描真实学习内容。回退先停止新派发、核清未决并恢复只读/兼容读，已新写的尝试纪实不能覆盖或删除。数据库回退继续遵守现有事实保护。

## E · 合成复算与评审交接

A 路线假定 Responses，模型输出上限 24576、共享上下文 64000、余量 1024、适配上限 32768。B 路线假定 Chat，模型输出上限 8192、共享上下文 16000、余量 512、适配上限 32768。整数单位为 token。合成模型名称不映射实际服务商。费用例以输入/输出各每 token 2/3 个抽象计价单位，已扣除其他预留。下表使用同一计算覆盖不同幕型和其他生成用途。词元下界和调用额度用于拒绝上界内不存在有效方案的情况。

| 情形 | 输入 I | 用途 / 额度限制 | 预期 U / L 和行为 |
| --- | ---: | --- | --- |
| A，前七幕已存，v2 仿真 C8 原 L=8192 后确认截断 | 4800 | 专项≤20000，剩余共享 token 24800 | 20000 / 20000，预约 24800，保留前七幕，仅恢复 C8 |
| A，普通幻灯 C | 4800 | 与 C8 相同 | 20000 / 20000，与幕型无关 |
| B，讲稿 | 10800 | 专项≤3000，剩余 token 20000 | C=4688，U/L=3000，预约 13800 |
| B，讲义的当前单段 | 10800 | 专项≤8000，剩余 token 18000 | U/L=4688。上次已用 4688 时只能精简、合法分段或暂停 |
| A，练习审核 | 2000 | 专项≤4000，费用余额 7000 | 金额允许 1000 输出，U/L=1000，token 预约 3000 |
| A，画像审核 | 3000 | 单次输出≤768，审核阶段策略的 token 上限为 10000 | U/L=768，请求的输入与输出上界合计 3768。按 [专项预约](../../backend/app/services/learning_evaluation_policy.py#L137)整段预留 10000 token，按既有政策检查并保留专项费用保护。截断后该阶段无第二次调用 |
| B，输入装不下，或可用输出少于该请求的最小完整结构 | 15600 / 10800 | 其余门槛够用 / 只剩 11100 token，至少需 512 输出 | 零出站，分别是上下文不足和授权不足 |
| 未知、撤权、无调用余额、在途未决 | 任意 | 各自门禁生效 | 零出站，原状态分别保持可核实的暂停、拒绝或未知 |

从仓库根复制下列代码到 python3 -B 的标准输入，可独立复算整数边界。该算例限定共享 token 与含推理的单一输出参数，完整多窗口和费用规则见 B。

~~~python
models = {
    "A": (64000, 1024, 24576, 32768),
    "B": (16000, 512, 8192, 32768),
}


def resolve(model, input_tokens, stage_cap, available, *,
            money=None, minimum=1, calls=1, permitted=True, pending=False):
    if model not in models or not permitted or calls < 1 or pending:
        return None
    context, margin, output, protocol = models[model]
    finance = available - input_tokens
    if money is not None:
        finance = min(finance, (money - 2 * input_tokens) // 3)
    limit = min(output, max(0, context - margin - input_tokens),
                protocol, stage_cap, finance)
    return (limit, input_tokens + limit) if limit >= minimum else None


assert resolve("A", 4800, 20000, 24800) == (20000, 24800)
assert resolve("B", 10800, 3000, 20000) == (3000, 13800)
assert resolve("B", 10800, 8000, 18000) == (4688, 15488)
assert resolve("A", 2000, 4000, 10000, money=7000) == (1000, 3000)
# Profile audit retains the whole-stage reservation and separate cost checks.
profile_input, profile_output_cap, profile_stage_tokens = 3000, 768, 10000
profile_output, profile_request_tokens = resolve(
    "A", profile_input, profile_output_cap, profile_stage_tokens,
)
profile_reserved_tokens = profile_stage_tokens
assert profile_output == 768
assert profile_request_tokens == 3768
assert profile_reserved_tokens == 10000
assert profile_request_tokens < profile_reserved_tokens
assert resolve("B", 15600, 8000, 25000) is None
assert resolve("B", 10800, 8000, 11100, minimum=512) is None
assert resolve("unknown", 4800, 20000, 24800) is None
for denied in (dict(calls=0), dict(permitted=False), dict(pending=True)):
    assert resolve("A", 4800, 20000, 24800, **denied) is None
print("ADR0084 checks passed")
~~~

T130 核对本提案与 T129 固定样例里旧行为、可见状态、调用数和不得发布的残片。T131–132 确认一个冻结计算入口及 wire/预约/可信终态。T133–135 核对 O/C/A/H、正常与预取、用合成 Unicode 和 JSON 转义用例核对序列化边界，验证 8192 以上的普通课件、明确截断、硬大小、退避时限和已完成前缀。T136–137 单独核对题位/审核恢复、计费迟到及画像专项。T138–140 验证 Vue、隔离 PG、接口、渲染和独立发布行为。至少断言同一 L 出现在 wire 与预约事实、得到未知时零重派、发布后的场景/讲义/题目均有完整证据、并发最后一个预约只允许一次。

### T130 放行的实现边界

- 统一能力和仅对确认截断恢复已获采纳。服务端按 A 节登记精确路线、能力证据和别名。未核实的新路线暂停派发，已批准的旧任务按原约束兼容。普通生成首次无需求估计时取 U，专项上限继续生效。本提案中的两种虚拟线路仅供复算。
- 若需新增步骤分段存储、超出现有 32768 参数校验或 1/2 MiB 传输边界、提高硬截止、增加学生可见枚举或调整库结构，应列出必要性、兼容和回退再确认。现提案默认复用已存在的授权/状态契约，不批准普遍扩额、额外调用次数和独立审核降级。
- 真实渠道参数支持、实测输出窗口、费用估算、真实教学质量和浏览器长课件渲染均留实施与另行授权验证。

### T138 · 自动恢复提示（2026-12-28 用户确认）

普通排队与自动重试共用公开状态，学生刷新页面后无法区分。课堂、讲义和练习的既有进度响应可在对应分支或作业的状态旁增加可选布尔字段 `auto_recovering`。仅当服务端能确认当前自动恢复已排队或正在执行时返回 true，页面显示「自动恢复中」。不同分支分别判断，未决、可手动继续、已停止和已完成的任务均不显示此提示。

字段缺失或为 false 时沿用原状态，普通生成显示「生成中」。客户端不按轮询次数、耗时或上次错误推断。回退时可停止返回该字段，保留现有状态枚举、命令可用性与权限检查。不修改数据库、重试规则、额度或授权，不向学生暴露内部计量与诊断。
