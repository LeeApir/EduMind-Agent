# ADR0083 · 首页课程清单、个人整理与第一幕封面

2026-12-27 · T110 独立评审通过。用户确认下列三项设计，依据 T108 `4859f26e` 和 T109 `65bf11d1`。本次仅批准设计，接口与迁移尚未实施。

依据：[PRD §9.1](../PRD.md#91-阶段路线图)、[首页决策 29、36、45–48](../design/phase-3-learning/home.md)、[课程管理](../design/phase-3-learning/my-courses.md)、[ADR0072](0072-unified-accounts.md)、[ADR0080](0080-learning-activity-and-overview.md)。

两线共用：[课程清单固定样例](../api/course-library.examples.json)。样例使用隔离账号、固定时间与合成课件。

## A · 来源与合并

| 来源 | 已有行为 | 首页采用的事实 |
| --- | --- | --- |
| [个人课读取](../../backend/app/api/free_courses.py) 与 [FreeCourse](../../backend/app/models/free_course.py) | `GET /api/free-courses` 按成立时间及 ID 分页，含 `head_version` 或 OM 标题。历史版本由 `/versions` 和对应场景读接口提供 | 使用同 owner 的课程主键、原目标、核实的最新完整发布及其建立时间。旧版保留原 ID、版本和链接。已绑定但缺可读成品的本人记录保留在清单中，标出暂不可打开 |
| [OM 任务与可学前缀](../../backend/app/api/course_generation_jobs.py) 与 [任务存储](../../backend/app/services/course_generation_jobs.py) | 未完成列表上限 20。按课程 ID 的任务详情有调度版本与状态；课堂读取提供完整发布或已提交的连续前缀 | 直接按 `om_course_jobs.user_id,course_id` 读取可见任务全量，合并 `free_courses.user_id,id`。不可把 job ID、幂等键、标题或旧任务顺序当合并键 |
| [位置](../../backend/app/services/learning_positions.py)、[活动索引](../../backend/app/services/learning_history.py) 与 [本机书签](../../web/src/lessons/bookmark.ts) | 已接受位置保存在 `learning_positions`；活动索引提供本人真实播放、阅读及已提交练习；本机书签可缺日期或仅存在当前设备 | 最新可核实学习时间取仍可读原件的活动时间与当前仍获准位置的已接受时间的最大值。续学定位单独取当前可读课件可验证的最新位置。本机书签只用于既有播放器恢复 |
| [基础测验](../../backend/app/api/basic_quiz.py) | 同 owner、课、版本有准备、定稿卷和原答；准备失败、未决与已发布互相区分 | 复用同版读策略做轻量投影。只查状态、可重试资格及已交卷标识，省去卷题、草稿、答案和解析 |
| [公开目录](../../backend/app/api/catalog.py) 与 [测试目录](../../scripts/live_demo_courses.py) | 前者只读已批准发布，后者需要正式会话及配置的指定账号，支持历史深链 | 共享卡以 `(release_id,node_id)` 唯一识别一个已审核节点；复用发布与节点准入。测试目录走既有独立入口，卡片来源不参与首页清单 |

先鉴权并按来源排除共享/测试标识（指定账号也保持独立视图），再对本人课和任务取并集，每个规范课程 UUID 一行。跨来源同 UUID 异主或材料作用域冲突时不返回该记录，记录脱敏诊断。已核实的完整发布优先决定课堂就绪，关联任务只佐证同一发布及生成时间。仍在任务中的课只展示经契约核对的连续已保存前缀：v2 的 `prefix_count` 与检查点一致，旧调度以保存的 plan/scenes 及原前缀读规则核对。完整发布与旧 head 的版本使用各自现行原件；旧 head 整体可学但无法验证幕数时计数为 null。只有任务但缺大纲仍有卡，保存幕数为 0，计划总数为 null。原件缺失、坏投影或无法辨认的旧记录以 `unavailable` 和本课可验证的最小元数据呈现，保留其他课程，避免构造可学片段。

显示名取本人覆盖名 → 当前有效发布标题 → 可读任务计划标题 → 原始目标 → 「未命名课程」。任务创建与关联已发布课的建立时刻取较晚值作为 `generated_at`，旧课无任务用课建立时刻；不使用任务 `updated_at`、迁移时钟、讲义更新时间、改名和移动时刻。排序的 `recent_at=max(last_studied_at, generated_at)` 忽略空值，缺两类时间时为 null。只用有授权的事实，且排序不依赖概览的 7/30/90 日窗口。位置与课件版本、原锚点匹配才返回；已知事件可保留原版时间，但失效锚点给 `position:null`，回到正常课程入口。只在本机存在的位置仍由原播放器处理。部分课跨设备无服务端定位时从已保存前缀入口打开，已有本机位置仍走原校验。

## B · 列表、分页与动作

- `scope=personal` 覆盖本人全部课程；指定 `folder_id` 只看该夹；首页全量保留已归类课程。文件夹独立返回，默认首页文件夹在课程前。文件夹数基于完整、当前可见的归类，包含仅有任务的课，不随课程列表搜索、状态或页长改变。首页搜索按当前列表作用域查询课程，同时可对已返回的全部文件夹标题按同一规则本地过滤。夹内不递归。
- 课程标题用 NFC、首尾去空白、折叠 ASCII 大写字母得到键；`q` 用相同规则做字面子串（`%`、`_` 无通配作用）。搜索词上限 120 个码点，先合并、分域、按目录/状态/名称过滤，再分页，服务端完成全量匹配。标题同名合法。个人 recent 按 `recent_at DESC NULLS LAST, course_id ASC`，name 按 `名称键 UTF-8 字节 ASC, course_id ASC`，不依赖部署区域设置。共享 recent 以批准时间为时间键，name 用已批准节点名；末位键为 `release_id ASC,node_id ASC`。默认 recent，页长 20，允许 1–100。
- 页内用只读一致快照，游标绑定账号与会话（共享仅绑定公开作用域）、标准查询和页长。按全量匹配结果的有序主键与排序键计算集合指纹，游标关联该指纹和末位键，个人游标沿用会话绑定签名。公开游标只携带公开结果的键摘要，不作为授权凭据，服务端复算查询绑定、集合指纹，并检查末位键属于当前已批准集合。两者都不编码课名或课程明文，服务端在已授权键集中重找末位。逐页复查权限；排序、筛选结果或成员变化返回 `409 CURSOR_STALE`，保留当前合法查询，自动从第一页替换旧结果，丢弃旧游标与迟到页，避免实时顺序变化导致跨页漏项或重复。状态变化但仍属同一过滤集合、顺序未变时可返回最新卡片字段。改查询、换账号、失效会话或无效游标返回通用 `422 INVALID_INPUT` 或会话错误。列表对照键只涉及轻量投影，候选源各按 owner 索引，整课和卷面不随页加载。T111 在隔离库核对执行计划，尤其是账号课量、排序键计算与全量候选摘要的成本。
- 个人行 `classroom.state` 为 `queued|running|failed|ready|unavailable`；`saved_scenes/planned_scenes` 允许 null，`playable` 依据可读的已提交内容，课堂就绪与测验成功独立。测验 `state` 为 `unavailable|not_started|preparing|unknown|failed|ready|submitted`，`generation/retryable` 在信息可核实的场景才取实值；投影异常只令该卡测验不可用。后端给出类型化动作，前端根据这些动作与既有路由组装，不接收任意 URL。

| 动作 | 来源与边界 |
| --- | --- |
| `open_course` / `view_progress` | 有可读材料以原课路由打开；有效位置优先，或按原版本入口打开。有任务但无课堂也可进大纲看进度。生成暂停时仍读。历史深链由原入口鉴权 |
| `resume_generation` | 只有暂停分支可继续、检查点一致、授权未撤且未过期、无未知请求、冷却/功能开关/额度准入通过才给出。抽出现有 `queue_step_command` / 旧 `resume_job` 的可共用只读判定，不能仅用 `failed` 或旧 `_status.resume_available`。无资格时给学生可说明的粗粒度原因。点击先用现有任务详情读取当前调度协议与 v2 修订，沿用 `POST /api/om-course-jobs/{course_id}/resume`，传现有幂等键、`X-Course-Protocol` 及 v2 的 `X-Course-Revision`，写锁下再核。被拒则重读同课状态，不在新 ID 重做 |
| `open_practice` | 同版已完成课堂且练习入口可用才显示，失败状态可进入练习区看详情。准备或继续准备沿用基础测验本人命令，再校验同版与 `generation`，列表读不提交 |
| `rename` / `move` | 本人授予管理的规范课 ID（含本人仅任务）才显示，生成开关不影响整理 |
| `open_shared` | 以 release、node 及发布摘要绑定访问现有目录内容，沿用课程/节点或可读学习位置深链。不自动创建个人课程 |

身份改变时前端取消未决请求、撤销封面 URL、清空个人列表/文件夹/游标/选中状态，随后按新身份取默认列表。用身份代次拒绝迟到旧响应。会话仍有效但生成暂停，个人列表、历史和整理照常读写，暂停的动作改为查看进度或打开已保存内容。首页生成沿用已有命令与操作练习服务端策略，不新增开关或借用授权。退出、点开列表、读取封面或从学习分析返回均不触发出题或恢复生成。

## C · 个人整理与并发

- 拟新增 `course_library_folders(owner_id,id,name,name_key,color,icon,revision)` 和 `course_library_settings(owner_id,course_id,display_title,folder_id,revision)`。主键均含 owner，文件夹外键 `(owner_id,folder_id)` 只匹配本人，owner 删除走已有级联。设置按需创建，缺行等同原始标题、未归类、revision 0。课程来源是二选一，不能用只引用 `free_courses` 的外键挡住仅任务；写入事务需锁住并复核本人来源和范围。发布保持同个课程 ID，改名及归类自然连续，无复制或双写。当前已归属其他账号的元数据不得随旧 ID 读出。历史绑定独立办理，未来若要求迁移本批整理数据需另立决策。
- 名称 NFC、去首尾空白，1–120 个码点，拒绝控制字符；标题只作为文本显示。文件夹名称键在同 owner 下唯一，跨账号允许同名。颜色存小写 `#rrggbb`（8 个预设也存 RGB），图标存定稿 12 个枚举或 null，允许自由组合。预设与枚举见 [原型 art.js](../design/prototypes/phase-3/home/art.js) 和共用样例。旧课程无整理字段，默认原名及未归类；原型 localStorage 仅演示。编辑外观只写文件夹，不影响所属课程。
- 更新课程或文件夹必须给当前修订。事务采用会话→账号（已有 owner 串行锁）→目标资源顺序；源与文件夹用同一锁序二次校验权限、版本及目标。课设置与文件夹编辑各自维护修订，原值重放在当前修订下返回原结果不加一；旧修订返回 `409 STALE_REVISION`，重新读后由客户端核对已发生的变更，不自动覆盖。创建文件夹幂等键绑定 owner、操作与规范载荷摘要，重复同载荷回读原 ID（若已删则 404），改载荷报 `409 KEY_REUSED`。创建和保留最小回执同事务，回执保留至账号清理，避免迟到重放重建已删夹。
- 删除文件夹事务中把其所属行的 `folder_id` 置空、修订加一，再删夹，返回解除归类的门数。不同文件夹并发移动与删除按同一串行次序，找不到的目标报 404，已有移动留在其合法目标。计数现算，读取与行数据一致。只修改整理事实，课程、完整发布、生成任务、原目标、旧链接、原答、错题、掌握度、位置、历史和画像均继续沿用原件。无课程删除、归档或回收站命令。改名只影响首页清单、搜索和重开课程的外层标题，课堂课件标题及冻结原件保持教材原名。

## D · 第一幕、分享与缓存

- 私有完整 OM 课取当前有效发布的第一幕，未完成用已准入且持久化的连续前缀首幕，旧 head 用其获准且可学的第一幕原件。公开内容只有同 release/node 的已批准预设有明确首幕来源时使用图，否则默认。测试目录封面若在其页面使用，只取经既有测试读入口批准的首幕，复用同一指定正式账号校验。发布材料与首幕确认必须一起核对；不能用计划标题当成功生成的幕，也不能用后续幕代替。后续失败和未决不撤下仍有效的首幕。
- 建议本地固定模板输出小幅 PNG（如 320×180，字节/像素有上限）。从首幕已准入结构提取有界纯文本标题及可安全表示的原生底图元素，按本地允许类型重绘；首幕为互动、代码或测验且无合适静态教学元素时使用品牌和当前课程名的默认封面。排除 HTML、SVG 原串、视频、动作/脚本、数据 URL、任意路径、远程 URL、答案、原答/讲稿和网络取材。固定渲染器不启动浏览器或执行课件，未能安全解析或渲染时降级，且不影响卡片打开。列表只投影首幕摘要和同源封面键；可见卡片按需读取小图，请求中不会批量加载完整课堂或调用模型。
- 键按作用域、课程或 release/node、发布/前缀版本、首幕内容摘要、模板版本；前缀转完整发布重新核验，可复用同首幕生成的字节。缓存的只是有界静态 PNG，不保存授权结论。每次取图先核对现行权限、来源、版本与首幕摘要（缓存命中也一样），再返回当前匹配的字节。失权或旧键 404，获准但封面暂不可用 204。所有响应 `Cache-Control: no-store`、`X-Content-Type-Options: nosniff`；私有和测试禁止公共 CDN/Service Worker 缓存，无长期可用的签名公开地址。客户端在身份、课程撤权信号（如原题读 404 或目录重读失效）、版本变更或卸载时中止加载并撤销旧 Blob，只挂载与当前账号代次、卡片和键均匹配的响应。错误回显无作者、路径或内容。图片获取失败立即显示默认封面。

## E · 最小接口差异

下列新接口与既有接口并存。现有生成、测验、课堂、共享目录、专属目录及历史链接继续沿用原语义。公共/个人由服务器判定，会话决定 owner。新接口均 no-store。写统一正式会话、同源、CSRF，再校验对象归属。

| 方法和路径 | 读写形状 |
| --- | --- |
| `GET /api/course-library?scope=personal\|shared` | 选填 `sort=recent\|name,q,limit,cursor`，个人另选 `state=all\|ready\|running\|failed\|unavailable,folder_id`（running 同时查 queued）。回 `{scope,items,next_cursor}`。个人行 `{course_id,display_title,generated_at,last_studied_at,recent_at,course_version,position,classroom,quiz,actions,resume_reason,folder_id,revision,cover}`。共享行 `{release_id,node_id,course_version,display_title,approved_at,actions,cover}` |
| `GET /api/course-library/courses/{course_id}` | 本人单条，同列表个人行，供深链重开显示外层标题。未找到或无权 404 |
| `PATCH /api/course-library/courses/{course_id}` | `{revision,display_title?,folder_id?}`，至少一个字段；`folder_id:null` 移出，`display_title:null` 恢复原名。200 返回更新后的个人行 |
| `GET /api/course-library/folders` | `{items:[{id,name,color,icon,revision,course_count}]}`，按名称键、UUID；空夹为 0 |
| `POST /api/course-library/folders` | `{name,color,icon}`，请求头 `Idempotency-Key`。201 或重放 200，返回文件夹 |
| `PATCH /api/course-library/folders/{folder_id}` | `{revision,name?,color?,icon?}` 至少一个修改字段，200 返回文件夹 |
| `DELETE /api/course-library/folders/{folder_id}?revision=N` | 200 `{folder_id,detached_count}`；同一目标再次删除 404。并发缺失时重读 |
| `GET /api/course-library/covers/{scope}/{id}?key=…` | scope 为 `personal\|shared\|test`，shared 必填 node，ID 依范围为课或 release。封面描述 `{kind:"default"}` 或 `{kind:"first_scene",key}`。200 PNG，204 默认，404 不可读或过期 |

私人位置沿用 ADR0080 的 `{locator,course_version,accepted_at}`；完整课程 version 用发布版本（OM 摘要或旧 head 既有版本），未发布 version 为 null，旧链接继续携带其原版本类型。动作字符串只按表枚举，`resume_reason` 为 `paused|not_safe|null`，预算、请求次数和内部失败诊断不进入首页。匿名 personal 列表 401、访客 403 `LOGIN_REQUIRED`；越权 ID、测试入口及封面按现行范围隐藏或返回 404。无权命令不揭示修订。空列表 200。统一 `{code}` 错误，形状非法或范围参数互斥 422 `INVALID_INPUT`，文件夹名称重复 409 `NAME_TAKEN`，同源和 CSRF 按 ADR0072。

## F · 迁移、回退与 T110 确认记录

A 线按 T112/T113/T114 的实现边界推进单头前向迁移，从实施时的实际 head 出发（提案基线 0073）。T111 的清单可以先用默认整理投影，T112 加本人设置和改名，T113 追加文件夹/创建回执，T114 接属主外键和归类索引。阶段顺序保持单头，可分必要的增量 revision，避免回写已发布迁移。候选索引含任务 `(user_id,course_id)`，复用课程 owner 索引与活动 owner/course 时间索引。旧库升级不扫描真实历史、不生成封面、不补写课程和作答，查询时默认回读。发布导入、历史账号绑定或旧身份书签迁移无新增。应用回退可关闭新增路由并保留增量表；空库允许 schema 往返，有持久化设置、文件夹或幂等回执的库拒绝丢数据的 downgrade。隔离验证同名两课、仅任务转完整发布、回退前后课程及证据摘要相同，再交独立验收。

T110 用户已确认以下三项。

1. 统一个人清单和公开节点投影在同一路由分区，最近时间采用已核实学习及生成时点的较大值，匹配集合变化时游标失效并自动从第一页重读。
2. 本人改名和归类按账号跨版本沿用，也支持仅有任务的课。同账号文件夹名唯一。并发修改遇修订冲突时提示刷新，创建防重复回执保留至账号清理。删夹在同一事务解除归类，保留原课程。
3. 第一幕只走权限复查后的有界静态 PNG；首幕无法安全重绘、没有明确首幕或读取失败时显示品牌默认图。采用按版本重验及浏览器 no-store。

查询执行计划、撤权并发、两课首幕可用率、缓存压力及新旧库迁移往返待实施后用隔离环境验证。
