# ADR0085 · 按活跃任务调度原课续生成

2026-12-28 · PHASE-3-T159 修订版经用户确认，T161 独立复验通过。适用范围为有证据可启用的 v2 step 课堂，见 [PRD §9.1](../PRD.md#91-阶段路线图) 和[整课断点续生成](../design/phase-3-learning/course-continuation.md)。实际出站、原课接入和费用授权由 T169 另行确认。

## A · OpenMAIC 对照与 EduMind 接点

对照本机 OpenMAIC `959909c5e20f22c85b759312b29d53135a0c59c6`。下列路径与行号均以该提交为准。

| OpenMAIC | EduMind 映射 |
| --- | --- |
| `lib/server/generation/run/deadline.ts:7–24,43–67`，大纲 300 秒总预算，课件 300 秒、动作 60 秒单次预算，超时信号与失租中止分开。 `run/engine.ts:815–828` 包裹整次大纲，`steps/outline.ts:57,585–633,725–795` 在同模型流内最多重试两次，另有配置回退。 | [course_step_worker.py](../../backend/app/services/course_step_worker.py) 的 O 统一执行一个持久 300 秒窗口。EduMind 保留 ADR0084 冻结请求和原路线，既有大纲传输继续适用，无需复制 OM 的流或回退。 |
| `run/retry.ts:21–24,71–107` 和 `run/engine.ts:425–446,506–534,719–744`，首幕后分档计数，课件与动作各自重试。 `packages/@openmaic/generation/src/generation-retry.ts:21–24,130–175,181–235`，暂时失败分类及 1 秒起、16 秒封顶的指数抖动。 | [course_step_retry.py](../../backend/app/services/course_step_retry.py) 作为唯一重试入口，延续 T140 的显式拒绝分类、ADR0084 的可信截断修复。范围、授权和撤权规则在 EduMind 自己的 PG 事务执行。 |
| `run/config.ts:30–35,48–58`，每进程执行 4 个，同一所有者最多 2 个进行中的运行。 `run/runner.ts:60–106,116–175`，本地运行表、心跳、停机和结束释放。 `run/store.ts:814–959,1074–1140`，PG 领取、接管和写入围栏。 | [course_runtime.py](../../backend/app/services/course_runtime.py) 和 [course_step_recovery.py](../../backend/app/services/course_step_recovery.py) 使用现有任务和分支租约。每进程限 4，所有者跨进程限 2，默认每课一个课堂执行者。额外使用 PG 的部署级运行上限。 |
| `run/engine.ts:1658–1708,1779–1797`，暂停释放租约、首个缺口暂停、保留已保存进度。 `run/store.ts:1546–1589` 和 `app/api/generation-runs/[id]/retry/route.ts`，所有者授权、单条幂等命令、恢复原步骤。 | [course_step_commands.py](../../backend/app/services/course_step_commands.py) 复用 POST /resume，不另建确认路由。已有 W 保持公开，原课从首缺口走到 P。外部结算继续使用独立 [course_step_settlement.py](../../backend/app/services/course_step_settlement.py)。 |

现行 EduMind 在 Node 回调后由 Python 在 `_ask` 冻结 Provider 请求，按 [ADR0084](0084-generation-output-policy.md) 算出上限，PG 预留及提交唯一派发意图后调用固定网关，先结算再校验候选。当前未知租约恢复会将尝试置为 unknown，继续占槽且 `check_step_resume` 查询整笔 grant 的未决。改动落在 Python 的调度重试、执行权与结算门禁，Node 和 Gateway 不叠加重试，Node 不接凭据。实际在途的跨业务配额仍由同一 PG 层核对。

## B · 限时、重试与原课推进

| 责任步骤 | 时间与允许的自动追加 |
| --- | --- |
| O 大纲 | 从到期且容量、授权预检可过，取得该轮 O 第一次执行机会并开始准备请求时起算，整轮最多 300 秒，含引擎启动、冻结、发送、解析及轮内等待。同一绑定最多追加 2 次，按剩余总时间截短单次。只有明确可安全重试且有剩余总时间才发。首次只是排队、退避等待或容量预检未过时不启动时钟，也不持租等候。起算后含后续等待，整轮到期后零派发；用户再继续可开新轮。 |
| C 课件、A 讲解动作 | C 每次 300 秒，A 每次 60 秒。按原计划修订、幕、步骤和续做轮计数。首幕 C1、A1 各最多追加 2 次，后续每幕的 C、A 各最多追加 5 次，均不含首次。 |
| W 组装、P 发布 | 各 30 秒，先查既有收据，确认本地回滚时同输入本地重试最多 2 次。此路径零模型出站。 |
| H、备卷及其他业务 | 分支、授权、现行输出与重试规则独立。课堂超时策略不传播到 H、测验、讲解、加练或画像。 |

现有受管非流式 Responses 的单次连接上限 10 秒、读空闲上限 60 秒，均受剩余硬截止约束。60 秒限网络读取无进展的时间；课件的 300 秒覆盖整个尝试（准备、传输、解析等）。无数据的非流式请求可能先触发读超时，不能将课件硬截止当成允许静默等待 300 秒，也不改已有传输形态。只算一次真实或可能已提交的派发意图，确认未发的预留可回收。存首次开始、尝试次序、真实失败类别和 `next_at`。第 k 次追加本地等待为 `min(16, 2^(k-1) + U[0, 0.2×2^(k-1)])` 秒，取可信 Retry-After、下一节保护截止及其他有效门槛的较晚值。超过 300 秒的服务商冷却按原规则清晰暂停，保留最早可重试时间，不截短、不占执行租约。大纲的 300 秒是该轮硬上界，任何尚未到期的等待均不能延长它。重启、重放和换 worker 保留已消耗次数及下次时间。

- 传输层超时或步骤截止后中止本地等待并尽力取消。尚无可核实终态且已有派发意图时，记录可能仍在执行，按 C 节等待保护结束。在可重试、已告知并获本轮授权、目标和绑定仍一致的前提下，有限自动重试。已验证未派发或有供应商明确未受理凭证的暂时失败，可按退避恢复，不走未知保护。无法证实未送达的通用 5xx 同失联处理。
- T140 的已证实限流按退避恢复；未分类 429 暂停当前课，保留实际用量或未知预留。401/403 和明确余额拒绝暂停共用池，撤销、失权、无预算、能力缺失、硬大小、安全或不可修复的内容错误停止。区分运维恢复配置、供给方冷却和真实授权，普通点击不解除这些门槛。
- 可信截断采用 ADR0084 的扩窗、精简或已支持的安全分段，计入本步骤自动追加次数，保留语义纠错上限。无可行改动时暂停，不能原样反复重发。无进展接管连续 2 次而无新检查点时暂停。15 分钟可运行却无进展时由扫描器记录停滞并重查租约、授权与持久状态，识别已入队但无人领取等问题；合法长冷却和在限执行单列。只接受新检查点或有效发布重置进展计时，刷新和心跳不重置。
- 一次用户接受的续做打开一个有界的轮次。自动次数用尽时暂停并释放执行权，有有效恢复条件及授权时用户可再开一轮。轮次只重建当前失败步骤的自动预算和 O 时间窗，历史调用、预留、费用、冷却和相同无效输出判定跨轮保留。使用新修订和新键才可开新的轮。两次未知或前一轮耗尽均非永久封锁。

用原 `course_id`、`job_id`、所有者、原大纲版本和连续 W 确定可写前缀。核对保存的步骤摘要、依赖、播放引用和权限，可信候选先本地验证。缺画面补 C，已有 C 仅补 A，C/A 齐全只补 W，末幕 W 已存只补 P。一旦 O 被接受就不重新编纲。续做按原顺序自动推进剩余幕及发布，C/A/W 只追加原前缀之后。C/A 的旧代响应不补写，即使同一逻辑步骤仍缺失；仅可复用旧代失效前已保存且可重新绑定的候选。课堂默认串行，本轮改动不引入预取；需要重启原预取配置须单独审查并发。P 在同一事务提交校验后的正式原课、发布引用、唯一 P 收据及成功状态，重放只读已存在收据。旧纲或公开前缀损坏时暂停，不造替代课。书签、讲稿位置、作答、原版本证据和既有卷保持可读。R2 的讲义 CORE_MAPPING 用 H 的原大纲对应关系修复，缺可信草稿时用 H 的独立重试。课堂发布后仅按 ADR0073 的既有授权幂等检查缺失首卷，已有卷和讲义不重做。

## C · 三项独立门禁

1. **本地执行权。** PG 保证每课唯一课堂租约和跨进程每人最多 2 个活跃执行，进程本地最多 4，部署同时执行的额外默认上限为 4，可下调。公平领取到期可跑的工作，按所有者轮转。短暂或较长等待均持久化 `next_at` 后交回租约，队列待执行、退避、保护等待、暂停、取消和完成不占活跃执行名额，已有普通活跃课程的待运行项仍排队。暂停/完成/取消后立即释放，失租按 PG 时间 45 秒、10 秒心跳、唯一接管事务提升 epoch 和重查检查点；旧 executor 下一次续租或提交失败即停。退出停止领取。可运行课无须等待另一课的核账。
2. **可能在途保护与真实供给方配额。** 对已提交意图的课堂请求，只有可信终态或绑定有效的取消才能提前证明执行结束。无查询、无终态或取消未确认时，从首次持久记录失联起保守保护 **300 秒**，重启不得刷新。识别前沿同一步已有仍受保护的尝试时，零重叠派发。供给方实际共享账户/项目按同一现有池计算，用最严的已核实并发上限，默认本系统上限 2。槽数判定包含所有新鲜派发意图、正常实际在途、其他业务的原有槽和本策略尚未到期的保护。锁同一池与步骤后原子授予，池满候选公平等待，服务商真实限流或暂停照常生效。

   300 秒到期只移除本策略的**本地重叠防护占用**。没有旧请求查询能力、没有服务商硬并发或执行时长证明时，也按已确认范围重评并允许一次本池试跑。派发前检查当前已知在途、有效保护、可信满载、限流冷却、池启停、权限及费用预留。任一门槛未过则原队列等待或暂停，禁止把满载当作可探测。从公平队首取得同池唯一试跑权，实际发送原课下一步，按普通调用预约、计数和结算。新增旁路健康检查调用为零。

   试跑取得可信成功终态时恢复本池正常有界调度，旧请求仍单独留账；同池若又出现新失联，开启新的保护周期。可信未受理的限流拒绝结清这次试跑的可核实份额，继续遵守该次退避和 Retry-After，冷却后仍须竞争同池唯一试跑权。未分类 429 暂停当前课，鉴权或明确余额拒绝暂停共用池，沿用 T140。试跑再次失联，从此次首次持久失联起再保护 300 秒，同池此间零试跑且不因重启重置。绑定到该试跑的可信终态可提前结束其防护；旧请求的迟到回执只影响旧请求。解除重叠保护不改费用预留或结算状态。默认 2 是本地可纳入调度的已知在途与防护占用上界；已知服务商上限更严时取较严值。已过期的旧请求仍可能在上游执行和计费，用户接受这一风险，本地上界不能保证外部实际并发。禁止用多个凭据别名拆同一池。
3. **费用、授权和可写性。** 到期不准结零、退款或伪造终态。每次替换新建 attempt，按冻结请求重新预约，满足 `已用 + 全部未结预留 + 本次上界 ≤ 已授权上限` 的调用、字节、token 和适用费用要求。已批准的 v2 step 课堂可跳过整 grant 的一刀切未知否决，保留旧账并逐次核验费用。余额不足暂停，凭明确供应商证据核账或另行续授有界额度后可恢复，不借其他课或其他用途授权。迟到回执只按原尝试结算一次，释放尚在保护中的容量或已保守预留，重复零变更，冲突证据隔离。不明费用留账，即使业务已成功、删除或授权撤销；没有晚到结果能覆盖新代次或重建内容。

**旧未决过渡。** 排空旧 worker 并完成 5218 单课预检后启用。只接可证明归属、缺口和原尝试绑定、路由/批准一致、仍有独立结算记录的 v2 step 课堂。从可信的首次持久失联时间重建一次 300 秒保护，不改旧收据。日期不可可靠重建时，以首次启用时 PG 时间加 300 秒保守登记一次，继续按已保存原尝试或聚合证据保留授权。无足够证据证明原课缺口、旧请求作用域或其授权关联时，暂停该课写入并报告待查事实；已能证明作用域的历史超时不以人工回执作为恢复前提。池级账本不一致与未知真实授权另行停发核验。H 或其他用途占满时用其当前规则，不由课堂迁移回收。

### T169 补充决定 · 旧课仅对后续请求采用新配置

2026-12-28 用户确认对预检清单 R1、R2、R3 采用该设计。限定修订上段与 ADR0084 D 的旧路线证明要求。仅在缺失历史模型路线记录时，允许为尚未完成的步骤单独指定未来请求配置。历史端点、模型和账单账号仍记为未知。已记录且冲突的绑定不能按缺失处理。

- 按本人、原课程与版本、任务、分支、已接受大纲和连续检查点、缺口、原尝试及原授权和结算核验。范围必须逐课明确，代码不依赖样本名称或 ID。缺证、撤权、过期、配置不符或超预算均不发。普通旧课不自动加入。服务开关、当前默认配置或同意重复费用单独出现，均不能替代明确的后续请求授权。
- 仅在新路线、适用数据与费用范围明确获准，且本人从原课确认继续后，才可用该配置发送未来请求。新尝试独立冻结、预约并结算，沿用原 ID 和已保存内容。新配置不得倒填成旧尝试的事实。首页、进度、命令和实际派发使用相同授权条件，取消、刷新与重复命令不得重复出站。
- R1 保留第四幕画面，只从讲解与动作继续。保留旧未决预约并按可能仍在执行处理，不能根据账户未知认定互不影响。沿用本节 300 秒保护及共享池唯一试跑，过期后一次只允许一个正常请求试跑，新的失联再次保护。不得另开池规避。仍可能重叠计费。旧回执只结旧账。
- R2、R3 保留已结算截断证据，分别从第二、第五幕缺失的画面继续。未来请求按新配置计算有效输出空间。R2 讲义按原分支独立补齐。已有讲义、对照课及作答保持不变，首次备卷沿用单独的授权范围。

该决定仅确认兼容设计。真实接入、切换及费用仍须另行确认。没有新增公开字段、扩大既有数据读取范围或例外放行未知授权。

### 从 /resume 到唯一出站的门禁对照

以下分流只对启用策略且绑定校验通过的 v2 step **课堂**生效。整个链条用同一套资格事实和 PG 时钟，手动续做、自动重试、失租接管均复用；H、v1、limited 和练习等其他用途维持原业务与授权门禁。

| 现有闸口 | 后续实施需如何衔接 |
| --- | --- |
| [状态投影](../../backend/app/api/course_generation_jobs.py#L178) 和 [续做预检](../../backend/app/services/course_step_commands.py#L55) 的 `request_pending`、`resume_blocker`、分支必须 paused、同 grant 有 unsettled unknown | 从原分支、步骤与独立结算重建事实，不能直接把旧布尔清零。只有符合身份、策略、版本和作用域的已围栏课堂旧尝试，且没有阻断本次的未到期保护、真实容量与冷却等条件时才投影可继续。识别已围栏旧账后，允许 `unknown` 分支或已暂停分支续做，保持旧 grant 及其预留参与额度检查。未识别未知、当前活跃请求、其他分支和授权硬阻因仍按原门禁。 |
| [命令写入](../../backend/app/services/course_step_commands.py#L245) 只重排 paused 步骤，[begin_attempt](../../backend/app/services/course_step_store.py#L184) 要求 ready 且 [索引](../../backend/alembic/versions/0055_om_course_steps.py#L191) 每步骤至多一个业务未决 | 在同一短事务提 epoch、封存原课堂尝试写入权，保留其业务诊断和独立 unknown 结算，旧业务 attempt 结束为 `failed / UNKNOWN_RESULT` 以退出未决唯一索引。将当前可重做的 unknown 首缺口置为 ready 或按既有安全纠正策略开下一步骤修订；退避则写 retry_wait / next_at。只处理精确绑定的失效尝试，不迁动已接受步骤、正在执行的尝试或其他分支。合并旧回执与候选的可用事实后更新课堂当前轮投影，旧费用未决仍可核账。 |
| [领取与预留](../../backend/app/services/course_runtime.py#L353)、[reserve_dispatch](../../backend/app/services/course_step_settlement.py#L98) 对 om_run_slots 直接计数 | 领取前识别未到期等待及已知满载，交回执行名额。容量事务只排除该策略下有原始绑定且保护到期的课堂旧槽，其他在途、仍在防护的尝试与旧业务槽照数。保留旧结算行及额度预留，不能借行删除伪造释放凭证。共池各用途均计入实际新占用和试跑。旧路径依据独立结算兜底识别仍未核实的原尝试，避免因业务 attempt 转为 failed 意外解除其整任务门禁。每次发送用新的 attempt 原子申请四层槽和冻结请求预算；只有拿到有效执行名额且模型容量预检可过才开始 O 轮时钟；精确预算在请求准备后核验，如预检后发生竞争则立即交回租约，已启动的总时钟不重置。 |
| [_ask](../../backend/app/services/course_step_worker.py#L1372) 的任一分支 unknown、[enter_dispatch](../../backend/app/services/course_step_settlement.py#L154) 的整任务 unknown 查询及 [_pending](../../backend/app/services/course_step_worker.py#L1767) | 只把在第二行中识别并围栏的旧课堂尝试排除出本轮活跃/写入判断。历史费用未决由独立结算查询，当前在途和未识别 unknown 仍挡住出站，不重标其他分支。持同一锁序复核当前分支 epoch/持有人/修订、首次待发 attempt、步骤/输入摘要、试跑权、冷却、真实已知容量和已含旧预留的授权。失租、撤销或到期即放弃未发预留。通过才提交唯一 dispatch intent，随后网关只发一次。旧代迟到仅按原 attempt 核账，不恢复原步骤写入。 |

## D · 单一续做命令与 A/B 对齐

沿用 [OmJobStatus](../../backend/app/api/course_generation_jobs.py)、[命令去重](../../backend/app/services/course_protocol.py)、[Vue 客户端](../../web/src/api/courseGenerationJobs.ts)。GET job、GET /classroom 的 `job` 和 POST /resume 返回任务投影。启用策略的 v2 step 可加可选 `continuation`，结构为 `{next, reason, retry_at?, confirm_cost?}`。 `next` 为 `{kind, scene_order}` 或 null，kind 为 outline/content/actions/assemble/publish，非幕级序号为 null。公开 reason 枚举见样例。retry_at 为 UTC RFC 3339 最早时间，真实容量无确定空闲时间时省略。仅公开稳定原因，不含请求号、用量、内部错误或槽数。旧客户端继续看 `status`、`resume_available`、`auto_recovering`。Cache-Control no-store，Vary X-Course-Protocol。GET 零出站，只读刷新和在原路由重开。H、测验独立投影。

| 服务器阶段 | 学生侧 |
| --- | --- |
| 普通入队或实际执行 | 显示排队或生成中，`auto_recovering=false` |
| 已计划且仍可执行的有界自动重试 | 已排定退避/保护等待或尝试执行时 `auto_recovering=true`，显示下一步和必要时的预计最早时间 |
| 自动耗尽、有可解除门槛或配置问题 | 暂停，保留「继续生成」与原进度，具体原因和何时可重试；纯阻塞/等待配置时 `auto_recovering=false` |
| 普通续做可受理 | `resume_available=true`，点击提交一次；有附加费用风险须先确认时加 `confirm_cost=true` |
| 完成、未授权或换账号 | 完成零新出站；无权响应依现行策略，清除旧投影 |

- POST `/api/om-course-jobs/{course_id}/resume`，沿用 `X-Course-Protocol: 2`、`X-Course-Revision`、`Idempotency-Key`、同源和 CSRF。旧命令继续接受空正文。提议可选正文 `{"accept_duplicate_charge":true}`。初次生成或手动续做前说明已批准自动恢复可能再计费，记录授权版本及范围；历史授权未涵盖这类重复风险时，当前已派过或费用不明且无可信候选，使用同一对话确认，提示「上次请求可能已计费，继续可能再次计费」。取消不发 POST、不新预约。确认只适用于当前修订和本轮列明、已批准风险范围，正文中的 true 不能增加金额、批准路由或授权未批准的自动重试。无覆盖且已受理后遇新风险时暂停提示。
- 锁本人、课程和分支，权限及授权先于重放，键摘要包含修订和规范化风险参数。相同操作、键、原修订和参数返回当前状态 200；异参同键 409，第二窗口异键带过时修订 409。首次成功受理 202 并提升分支修订及轮次，`Location` 仍指原课。受理表示排队。缺风险确认用 409 和稳定原因提示，不创建运行或收费。真实权限、配额或批准在每次派发意图前重验，撤权时停止，GET 和复读相同键不多发。A 线给出状态与顺序；B 线 T160 同用 R1–R3、C1–C2 和无查询、二次失败、风险确认/取消分支，T165 渲染页面，不自行推测配额和内部状态。

## E · 差异、落盘和回退

| 现行条款 | 本提案的 v2 step 课堂变更 |
| --- | --- |
| [ADR0070 B](0070-course-step-scheduling.md#b--执行权授权与失败) 的动作 90 秒、按类固定追加两次及单次手动追加 | O 整轮 300 秒，C/A 单次 300/60 秒及首幕 2、后续 5，按责任步骤和轮次计算；一次受理推进到 P 或真实阻因。 |
| ADR0070 A/B 未决永久占执行槽、整授权阻塞，ADR0084 D.1/D.5 对未知换代限制 | 课堂活跃租约、限时重叠防护与晚到结算分开。保护后按已知上游限制、本地容量及有效授权决定同池单次试跑。独立账本、旧写入围栏和不明费用留账继续适用。 |
| [ADR0084 D](0084-generation-output-policy.md#d--截断恢复与历史兼容) 自动次数和既有手动边界 | 课堂用 B 节的计数与轮次，保留冻结上限、可信终态、纠错和安全分段规则。H 及其他用途继续按现行策略执行。 |
| ADR0070 C/D 现有协议与历史切换 | 上述可选正文、投影及兼容回退；接真实数据仍需逐课核对和授权，v1/limited 按旧读法，不批量迁移。 |

优先复用分支 epoch、lease_until、步骤修订、attempt 序列、命令回执和独立结算。拟定单头增量字段或小表保存策略版本、轮次/首次时钟、下次可运行时间、最后进展、风险授权版本、保护截止及同池探测围栏。恢复容量时由独立的调度保护记录标记「保护过期」，容量查询在同一池锁中按记录计数，不得用现有 `released_at/end_evidence` 假装已执行结束。继续让其他路径看到合并后的有效供给方槽数。既有费用字段及旧内容不回填。不迁移 v1，不写死模型或幕号。停用时先停领取、失效续做执行权，保留在途与未决记录，读旧状态与已发布课。旧 worker 只能在已停写并证实旧门禁与新保护记录兼容时恢复接管。新事件或账目存在时保留增量持久化及只读支持，拒绝删除历史或用备份回滚真实结算。

**T161 设计已放行。** 已确认首次持久失联起 300 秒保护、无查询无硬上限证明仍可同池单次正常试跑、上游和费用余留风险、全站 4/每人 2/每课串行、事先告知和必要时同命令确认，以及旧预留保留与增量持久化。T161 已离线核对续做条件及两线样例时钟。T167 做隔离联调，T168 独立核对；实际模型、原课环境和费用由 T169 另行确认。

[服务端合成样例](../api/course-continuation.examples.json)及下方离线复跑用于对账。实际并发控制、计费与原课播放在后续任务验证。

## F · 离线复跑与隔离验收接点

从仓库根运行。重试推演取零抖动，费用以合成 token 单位计，HTTP 为字段摘录。从合成时钟模拟的状态推导派发、费用、租约和写入，随后在 T167 用独立 PG、可控时钟与固定网关验证真正事务及浏览器；T168 独立复跑。R1–R3、C1–C2继续按原 ID 与首缺口对齐。B 线的硬截止案例用固定网关让网络读取保持进展，或直接注入步骤硬截止；另测 60 秒读空闲先触发的课件请求，从实际首次持久失联而非模拟硬截止开始保护。无需关闭网关保护来验证双超时。

```sh
sed -n '/^<!-- T159-OM:begin -->$/,/^<!-- T159-OM:end -->$/p' docs/ADR/0085-course-continuation.md \
  | sed '1,2d;$d' | sed '$d' | python3 -B -
python3 -B -m json.tool docs/api/course-continuation.examples.json >/dev/null
python3 -B scripts/check_catalog_workflow.py
git diff --check
```

<!-- T159-OM:begin -->
```python
import json
from pathlib import Path

samples = json.loads(Path("docs/api/course-continuation.examples.json").read_text())
policy = samples["parameters"]
for name, prefix, total, saved, first, model, local, _ in samples["classrooms"]:
    remaining = ["O"] if first == "O" else []
    for order in range(prefix + 1, total + 1):
        remaining += [f"{kind}{order}" for kind in "CAW" if f"{kind}{order}" not in saved]
    if "P" not in saved:
        remaining.append("P")
    assert next(iter(remaining), None) == first
    assert sum(step[0] in "OCA" for step in remaining) == model
    assert sum(step[0] in "WP" for step in remaining) == local
    assert not set(remaining).intersection(saved)
    assert sum(step.startswith("W") for step in remaining) + prefix == total
    print(name, f"{prefix}→{total}", first, model, local)

for step, scene, retries, elapsed, protected_until, retry_after, expected in samples["retry"]:
    limit = policy["outline_extra" if step == "O" else
                   "first_scene_extra" if scene == 1 else "later_scene_extra"]
    delay = min(policy["max_backoff"], policy["base_backoff"] * 2**retries)
    due = max(elapsed + delay, protected_until, retry_after)
    if (retries >= limit or retry_after > elapsed + 300
            or (step == "O" and due >= policy["outline_total"])):
        due = None
    assert due == expected, (step, scene, retries, due)
print(f'{len(samples["retry"])} retry fixtures (zero jitter)')

for case in samples["capacity"]:
    active, attempts, deadlines = {}, {}, {}
    writes, used, calls = [], 0, 0
    probe, probe_after, needs_probe = None, 0, bool(case["initial"])
    provider_full_until, provider_cooling_until = 0, 0
    last_time = 0

    for _, status, key, course, owner, hold, discovered in case["initial"]:
        assert status == "unknown"
        attempts[key] = dict(course=course, owner=owner, step=key.split("-")[1],
                             run=None, hold=hold,
                             expires=discovered + policy["unverified_protection"], billed=None)

    def gate(now, course, step, hold=0):
        open_rows = [row for row in attempts.values() if row["billed"] is None]
        protected = [row for row in open_rows
                     if row["expires"] is None or row["expires"] > now]
        if any(row["course"] == course and row["step"] == step for row in protected):
            return "protected_step"
        if now < provider_full_until:
            return "provider_full"
        if now < provider_cooling_until:
            return "provider_cooling"
        if len(protected) >= policy["provider_limit"]:
            return "capacity"
        if probe is not None:
            return "probe_busy"
        if now < probe_after:
            return "probe_cooling"
        if used + sum(row["hold"] for row in open_rows) + hold > case.get("limit", 9999):
            return "budget"
        return "probe" if needs_probe and len(protected) < len(open_rows) else "ready"

    for now, action, *args in case["events"]:
        assert now >= last_time, (case["id"], action, now)
        last_time = now
        if action == "wait":
            course, step, expected = args
            assert all(row[0] != course for row in active.values())
            assert gate(now, course, step) == expected, (case["id"], now, expected)
        elif action == "claim":
            key, course, owner, process, expected = args
            if any(row[0] == course for row in active.values()):
                actual = "course_busy"
            elif sum(row[1] == owner for row in active.values()) >= policy["owner_active_limit"]:
                actual = "owner_busy"
            elif len(active) >= policy["deployment_active_limit"] or sum(
                row[2] == process for row in active.values()
            ) >= policy["process_active_limit"]:
                actual = "busy"
            else:
                active[key] = (course, owner, process)
                actual = "claimed"
            assert actual == expected
        elif action in {"yield", "revoke"}:
            del active[args[0]]
        elif action == "restart":
            assert all(row[2] != args[0] for row in active.values())
        elif action == "provider_full_until":
            provider_full_until = args[0]
        elif action in {"timeout", "takeover"}:
            if action == "timeout":
                affected = [attempts[args[0]]]
                assert now <= affected[0]["deadline"]
            else:
                old, key, process = args
                course, owner, _ = active.pop(old)
                active[key] = (course, owner, process)
                affected = [row for row in attempts.values()
                            if row["run"] == old and row["billed"] is None]
            needs_probe = needs_probe or bool(affected)
            for row in affected:
                row["run"] = None
                row["expires"] = now + policy["unverified_protection"]
            if probe and attempts[probe] in affected:
                probe, probe_after = None, now + policy["unverified_protection"]
        elif action == "begin":
            run, step = args
            assert step == "O" and run not in deadlines
            assert gate(now, active[run][0], step) in {"ready", "probe"}
            deadlines[run] = now + policy["outline_total"]
        elif action == "send":
            run, key, step, hold, expected = args
            course, owner, _ = active[run]
            actual = gate(now, course, step, hold)
            if step == "O" and now >= deadlines.get(run, float("inf")):
                actual = "deadline"
            if actual in {"ready", "probe"}:
                if actual == "probe":
                    probe = key
                if step == "O":
                    deadline = deadlines.setdefault(run, now + policy["outline_total"])
                elif step.startswith("C"):
                    deadline = now + policy["content_attempt"]
                else:
                    deadline = now + policy["actions_attempt"]
                assert key not in attempts and now < deadline
                attempts[key] = dict(course=course, owner=owner, step=step,
                                     run=run, hold=hold, expires=None, billed=None,
                                     deadline=deadline)
                calls += 1
                actual = "sent"
            assert actual == expected, (case["id"], now, action, expected, actual)
        elif action == "rate_limit":
            key, retry_at = args
            row = attempts[key]
            assert key == probe and row["billed"] is None and now < row["deadline"]
            row["billed"] = 0  # Fixture has trusted nonacceptance and no fee.
            probe, provider_cooling_until = None, retry_at
        elif action == "receipt":
            key, usage, expected = args
            row = attempts[key]
            if row["billed"] is not None:
                assert usage == row["billed"] and expected == "duplicate"
                continue
            row["billed"] = usage
            used += usage
            if row["run"] in active and now < row["deadline"]:
                writes.append(key)
                actual = "changed"
            else:
                actual = "ledger_only"
            if probe == key:
                probe, probe_after, needs_probe = None, 0, False
            assert actual == expected
        else:
            raise AssertionError(action)

    pending = [row for row in attempts.values() if row["billed"] is None]
    actual = [calls, used, sum(row["hold"] for row in pending), len(active), writes]
    assert actual == case["expected"], (case["id"], actual)
    evidence = case.get("provider_evidence", {})
    print(case["id"], actual, evidence)

for case in samples["old_unknown_handoff"]:
    preflight_ok = (case["classroom_eligible"] and case["history_classroom_scoped"]
                    and not case["protected"] and case["has_budget"]
                    and not case["foreign_unknown"])
    step, old_business, old_settlement = "unknown", "unknown", "unknown"
    intents = 0
    if preflight_ok:
        step, old_business = "ready", "failed"
        preserved_slot = case["protected"]
        blocking_business_attempt = old_business == "unknown" or case["foreign_unknown"]
        intents = int(step == "ready" and not preserved_slot and not blocking_business_attempt)
    actual = [202 if preflight_ok else 409, step, old_business, old_settlement, intents,
              "original-ledger-only"]
    assert actual == case["expected"], actual
print(f'{len(samples["old_unknown_handoff"])} old-unknown handoff fixtures')


http = samples["http"]
server = Path("backend/app/api/course_generation_jobs.py").read_text()
for route in ("/resume", "/classroom", "/handout"):
    assert '"/{course_id}' + route + '"' in server
accepted = {}
for example in http["examples"]:
    method, path, revision, key, conf, code, state, latest, allowed, auto = example[:10]
    reason = example[10]
    if method in {"GET", "cancel"}:
        assert key is None and conf is None and method != "POST"
    if code == 202:
        assert method == "POST" and path == "/resume" and latest > revision and key not in accepted
        accepted[key] = (revision, conf)
    if method == "POST" and code == 200:
        assert accepted[key] == (revision, conf)
    if code == 409 and reason == "IDEMPOTENCY_CONFLICT":
        assert accepted[key] != (revision, conf)
    assert not auto or state in {"queued", "running"}
    assert not allowed or state == "failed"
read, resume = http["state_examples"]
read_job, resumed_job = read["body_excerpt"]["job"], resume["body_excerpt"]
for field in ("job_id", "course_id", "scheduler_version", "policy"):
    assert read_job[field] == resumed_job[field]
assert read_job["continuation"]["next"] == resumed_job["continuation"]["next"]
assert read_job["continuation"]["confirm_cost"] is True
assert resume["request"]["body"] == {"accept_duplicate_charge": True}
assert resumed_job["revision"] == read_job["revision"] + 1
print(f'{len(http["examples"])} HTTP/interaction excerpts and 2 wire shapes')
```
<!-- T159-OM:end -->
