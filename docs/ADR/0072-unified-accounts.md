# ADR 0072 · 统一账号与本机固定身份退出

2026-12-25 · PHASE-3-T002 独立复验通过，用户确认 e16371c2 的 A–D。仅在批准并完成切换后替代 [ADR0068](0068-loopback-single-user-workspace.md) 的免登录规则，保留原归并事实和审计。依据 [PRD §9.1](../PRD.md)、[需求 §1](../design/phase-3-single-topic.md) 及决策 [28、31](../design/phase-3-learning/account.md)、[29](../design/phase-3-learning/home.md)、[30](../design/phase-3-learning/my-courses.md)。

本次批准设计，涵盖 A 身份与存储、B 接口与会话、C 权限矩阵和 D 绑定与切换顺序。T003 起仅隔离环境，T012 后仍需单独授权 T013。禁止用新镜像启动日常库、读取本机身份文件做试验或发起真实模型请求。

## 现有入口与改造落点

| 核对位置（相对仓库根目录） | 当前行为与拟改动 |
|---|---|
| backend/app/models/auth.py、api/auth.py、core/auth.py | users 已有 UUID、is_guest、可空唯一 email 和 password_hash。auth_sessions 按摘要关联用户，目前仅 POST guest 和 GET session，两小时持久 Cookie。两个路径都依赖 local_workspace_owner，创建时可复用固定用户，读取时匹配固定 ID。移除两处分支，统一按 A、B 处理。 |
| README 普通 uvicorn、backend/Dockerfile、backend/app/main.py | 普通 app.main:app 无固定身份，容器入口会先执行 Alembic。禁止混跑旧进程和新 schema。/api/runtime 现按全局开关返回 test_course_catalog，移到会话能力。 |
| scripts/run_local_workspace.py、scripts/local_om_workspace.py、web/vite.config.ts | 启动器取 Compose 学习库和 Provider 配置，开启 dynamic，依赖 OWNER_FILE 和 enable_on_loopback。5217 经保留 Host 的 /api 代理到 8197。拆开回环检查与身份，取消文件依赖及旧归并写入口。隔离演练须替换库发现与 Provider 配置，关真实出站。 |
| scripts/live_demo_courses.py、scripts/generated_course_catalog.py | 主启动器和 serve_saved_courses 都挂载无会话依赖的 demo 路由。ready_courses 跨用户扫描版本，详情先读文件再查库，列表混合两者。统一在路由和资源查询执行 C，禁用 Provider 的备用服务也须鉴权。 |
| scripts/run_head_course_goal_dev.py、serve_five_hour_results.py、serve_stored_acceptance.py | 存在按历史 owner 建会话或注入 Cookie 的路径。仅允许隔离测试库和合成用户，拒绝学习库，旧脚本不得签发新版会话。head_course_replay.py 的导入及 8177 服务、acceptance_support/serve_*.py 和直接写会话的探针同样隔离，不能作为日常入口。 |
| web/src/main.ts → router.ts → ProductApp.vue | /、/history、/catalog、/courses/:courseId 及子页、/legacy 共用工作区。api/catalog.ts 和 api/profile.ts 的访客恢复收敛到同一会话管理器。api/demoCourses.ts 在私人读取 403/404 后调用 readDemoCourse，改为明确分流且每次独立鉴权。 |

## A · 身份与存储

- 保留 users.id 作唯一归属键。Alembic 增加身份类型 legacy、guest、account，与 is_guest 保持约束一致（前两者为真）。旧访客全部先隔离为 legacy，禁止在线签发、登录、升级或按文件 ID 认领。迁移预检若有既有正式记录或凭据不一致，停止并逐条核实。旧匿名会话将失效，数据原位保留，未核实者无法在线找回，须在切换前告知。新访客只能由服务生成新 UUID。
- 一次只注册一个标识。去首尾空白后含 @ 按邮箱解析，限 ASCII 常规点分本地段和域名，单个 @、本地段最多 64、全长最多 254，整串小写，不折叠点或加号。否则为用户名，NFKC 后限 3–32 个 Unicode 字母、十进制数字、下划线或连字符，casefold 后再 NFKC，拒绝规范化后越界或含 @。保留展示值，新增 identifier_key 用类型前缀和规范值，数据库唯一索引兜底。邮箱仅作标识，未验证，无找回、跨账号关联或授权含义。
- account 要求标识、摘要非空，邮箱型同步 users.email，用户名型 email 为空。其他类型均无凭据。锁定用户与会话后复核有效性，升级原 UUID、撤销该用户全部访客会话、签发新会话在同一事务提交。冲突回滚，原访客仍可用。并发同一访客至多成功一次。请求禁止指定 user_id、权限和历史来源。
- 密码原样 15–128 个 Unicode 码点，允许空格，不截断。通过锁定版本的库使用 [Argon2id](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)，每次随机盐，最低 19 MiB、2 次、并行度 1，存 PHC 串，成功登录按需更新参数。未知账号做等成本虚拟校验。登录和注册按来源及标识分别限流，建议 15 分钟内每来源 60 次、每标识 10 次失败，超限 429。禁止请求体、密码、摘要、Cookie、CSRF 或完整标识进入日志、诊断、校验错误及 URL。

## B · 接口草案与会话

均在 /api/auth 下，同源 JSON，响应含错误均 no-store。S 表示 `{user:{id,is_guest,identifier},csrf_token,expires_at,remember_me,capabilities:{test_course_catalog}}`，访客 identifier 为 null，时间为 UTC。沿用现有错误结构，禁止回显输入。

| 方法与路径 | 输入与前置 | 成功及失败 |
|---|---|---|
| POST /guest | 无有效会话，空对象，校验来源 | 201 S，新访客。已有有效会话 409，调用方重读 session，禁止覆盖 |
| GET /session、GET /me | 当前 Cookie | 200 S 或仅 S.user（me），无效 401，无副作用 |
| POST /register | 有效新访客，identifier、password、可选 remember_me 默认 false | 201 S，原位升级。标识冲突 409，字段非法 422 |
| POST /login | 有效新访客，同注册字段。无会话先建访客 | 200 S。错误统一 401 INVALID_CREDENTIALS，保留原会话。成功仅撤销当前访客会话并新建目标账号会话，访客记录留原 UUID，禁止合并。已登录时两接口均 409，先退出 |
| POST /logout | 空对象 | 当前会话撤销提交后清 Cookie，204。已失效或缺失时校验来源后清 Cookie 并返回 204，不影响其他设备 |

1. 所有写请求严格匹配配置的 scheme、Host、端口和 Origin，拒绝缺失或 null Origin、跨站及非同源浏览器请求，不信任转发头。有效会话写入另须 X-CSRF-Token，沿用 verify_csrf 的独立域派生和恒时比较，失败 403，无变更。首次 guest 和无有效会话的幂等退出仅豁免令牌。GET session 恢复令牌，仅存内存。认证缺失或过期 401，库异常 503 提示重试，禁止自动换人。
2. auth_sessions 增加版本、会话类型、remember_me、revoked_at，保留 created_at、expires_at、user_id。服务端生成 32 随机字节，数据库只存新版按环境分域摘要。每次校验版本、类型与用户一致、撤销和绝对期限。访客及普通账号 2 小时，无 Max-Age 的浏览器会话 Cookie。保持登录 30 天，Max-Age 为剩余秒数。无滑动续期，届满重新认证。重开、重启、更新均不得重置有效记录。退出只撤当前设备会话，绑定撤销双方全部会话。轮换后旧 CSRF 同步失效。
3. [Cookie 策略](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie) 为 HttpOnly、SameSite=Lax、Path=/、无 Domain。普通 HTTPS 用 Secure 和 __Host-edumind-v2。仅显式开发模式允许 HTTP 回环，5217 用 edumind_workspace_v2，普通回环用 edumind_dev_v2，均省略 Secure，禁止外部监听。保留 127.0.0.1:8197、proxy_headers=False、回环对端与 Host 白名单，拒绝转发头。5217 固定使用同一主机名，localhost 与 127.0.0.1 不共享登录。Cookie 不隔离端口，本机其他同主机服务可能收到凭据，仅限可信开发机，建议独立浏览器配置。清除时匹配原作用域。
4. Vue 首次 401 才可进入新访客流程，过期提示重新登录。登录失败不可触发访客回退。换号、退出、跨标签通知、后退恢复时先遮蔽私有视图，停止 SSE 和请求，清 Pinia、缓存、sessionStorage 及旧选择状态，以会话代次丢弃迟到响应，重读身份再展示。退出失败保持遮蔽并允许重试。访客关闭弹窗保留原题位置和作答，登录后不重放受限操作。

## C · 权限矩阵

| 资源或动作 | 新访客 | 普通账号 | 指定账号 |
|---|---|---|---|
| 明确发布的共享教材、固定课堂和讲义 | 可读 | 可读 | 可读 |
| 固定练习提交后查看预存答案 | 仅本人 | 仅本人 | 仅本人 |
| 我的课程、私有课程、画像、记录、任务与事件 | 提示登录，仅保留本人访客学习状态 | 仅本人 | 仅本人 |
| 生成、重试、续作、AI 讲解、模型连接测试 | 拒绝，零派发 | 另查归属和运行授权 | 同普通账号 |
| 测试目录、样本及其专用资源 | 拒绝 | 拒绝 | 仅已列入测试清单的只读内容 |

- 无凭据先建立访客。所有私人查询以服务端 user_id 联合资源 ID 过滤，包括子资源、下载、版本、作答、Job、SSE 首连和重连。流发送前复核会话和归属，失效即断。越权对象统一 404。访客受限动作 403 LOGIN_REQUIRED，在排队、重试及 Provider 调用前拦截，后台派发复核。固定内容缺失显示不可用。账号不改变 catalog_only、预算或发布权限。
- 公开教材采用现有签核目录及显式发布清单，精确绑定课程、版本和允许的资源。文件存在、review 字段、ready 状态、历史别名均不构成发布。公开读取走 /api/catalog 及拟新增的 GET /api/shared-courses 与 /api/shared-courses/{id}（仅返回发布清单内的固定教材投影，未发布返回 404），禁止返回私有记录。测试清单单独列出已核实的样本 ID、版本、资源和别名，排除任意用户课程，分类冲突拒绝并报告。禁止静态目录绕过鉴权。
- 服务端单一配置 test_catalog_user_id 必须匹配有效正式 UUID，缺失、无效或未挂载均关闭。GET /api/demo-courses 和 /api/demo-courses/{topic} 在列表、head、stack、queue、binary-search、UUID、文件及数据库读取前统一检查，资源和其他投影沿用同一策略。专属权限不授予原作者私人数据。旧书签经同一解析器定位，禁止失败后回退到未授权数据源。
- 仅在「我的课程」显示测试入口，WorkspaceShell、LearningHome 移除独立入口，LearningHistory 和 TestCourseCatalog 按当前能力展示。/catalog 保留公开教材，旧课程直链重新鉴权。能力标记仅供展示。

## D · 绑定与切换顺序

T010–T011 仅用隔离测试库与合成浏览器数据，T012 独立复验后停止。以下日常操作仅属 T013，须另获授权。预览、进入维护窗口、绑定和正式开放分别确认，任一步都不能从上一步推定授权。

用户在 T002 后补充 D，A–C 保持不变。将本人在本机各旧身份下的全部历史个人课程统一绑定到一个正式账号，覆盖已完成、失败和未完成记录。D1–D5 的源 UUID 按已核实的来源集合处理，逐源核对课程 ID 并对全部来源的并集验收。归属不明或缺项须列明并暂停，不得把其他用户数据并入。公开教材保留共享属性，测试目录单独授权给该账号。

### D1 · 停写前只读预览

获准只读核对后，在旧服务仍可用时，交叉核实源 UUID、已确认课程 ID、任务关联和历史 om_course_owner_transfers。旧文件只作线索。已有账号记录已核实的目标 UUID 和标识，首次注册只记录本人指定的规范化标识及「待创建」，目标 UUID 留空。禁止预占账号、升级 schema、撤销会话、改归属或启动带自动迁移的容器。

离线工具默认只预览，列出源、目标、每门课及版本、讲义、进度、关联任务和步骤、事件、状态、用量、冲突及排除项，生成清单摘要。检查 free_courses、om_course_jobs、版本与学习记录的直接和间接归属。不迁移其他用户、无关画像、模型偏好、Provider 凭据或会话。来源不明、共享引用无法拆分、目标键冲突、活动租约或数据漂移均停止，重新核对并确认清单。
初步清单同时列出 D2 的浏览器来源、可恢复项和缺失项。先用独立备份异库试恢复，核对库、文件、配置及代码版本。本人确认来源、目标标识、初步清单、备份可恢复和维护窗口后才可停写。取消则保留原服务和原数据，初步摘要永远不能用于 apply。

### D2 · 清缓存前保全续学数据

本人在原浏览器配置、原来源和每个仍打开的标签页内主动预览。分别处理 localhost 与 127.0.0.1、协议及端口。暂停播放和滚动，完成位置保存，在关页、刷新、退出、换号或 B 节清理之前逐页导出。按核实的旧 UUID 和清单内课程精确选键，只保留下表字段。

| 存储与源码（web/src 下） | 可恢复内容 |
|---|---|
| localStorage，lessons/bookmark.ts 的 edumind:free:classroom-bookmark:{owner} | 单个课堂书签，核对 course、demo、schema、version、scene、sceneVersion、edition、round、cue |
| localStorage，ProgressiveClassroom.vue 使用的 edumind:classroom:position:{owner}:{course} | job 与 scene，后缀 :{job}:speech:{scene} 的 id、elapsed 和 :{job}:reading 的 anchor、offset |
| sessionStorage，CourseWorkspace.vue 经 api/freeCourses.ts 写入的 edumind:free:reading:{owner}:{course} | version、scene、following、scroll、visited，按标签页区分，不复制 tutorQuestion |

排除会话、凭据、待发命令（含 classroom:resume）、其他用户和未授权课程。快照带格式版本、来源、标签页代号、旧 UUID、课程与任务映射、条数和摘要，由本人在浏览器外本地加密保管，不上传、不入 Git 或日志。回读验证后才可清理，原键先保留到可回退。无法读取、仅存内存、已关页或快照损坏时明确提示「本机续学位置未保存」，列出影响，可重试或取消。确实缺失须本人逐项确认跳过，不宣称已恢复。

### D3 · 停写后取得正式 UUID

冻结所有旧标签页写入并复核 D2，停旧 Web/API、备用入口、Worker 和自动升级，排空在途操作。保存并试恢复停写时的一致备份。原库保持封存，全部准备工作在从该备份恢复的隔离候选库进行，禁止模型、调度及普通用户访问。对比初步清单，发生变化先重新预览并确认。

候选库先执行已审迁移，隔离 legacy、作废旧会话，拒读 edumind_session、edumind_local_session 及旧摘要。本次首次注册由助手通过临时受控入口代建目标账号，使用符合 A 的随机密码。验证登录后直接向本人交付账号和初始密码，说明候选状态，禁止写入仓库、命令参数、日志或验收记录。账号已存在时禁止覆盖，由本人登录。首次注册按 A、B 新建访客再注册，已有账号如触发 A 的预检停止条件，须逐条核实并确认兼容后才可继续登录，不重复注册。重新验密并核对正式 UUID 与预定标识，冲突或不一致即停。严禁按首个注册、首次登录、同一浏览器、邮箱、旧文件或旧凭据认领，无公开绑定 API。

重算最终清单，绑定备份版本、源和目标 UUID、标识、课程及关联记录、浏览器快照摘要、排除项及冲突决定。展示与初步清单的差异，本人明确确认正式 UUID 和最终摘要后才允许绑定。摘要漂移、目标变化或未确认均拒绝执行。

### D4 · 候选库绑定与本人恢复

仅显式 apply 加匹配的源、目标和已确认摘要可执行。事务锁定双方及关联记录并重算清单，按清单原位调整归属，写只追加审计和唯一操作号。0054 仅允许特定已完成且无版本的 OM 转移，不能直接复用。拟用前向 Alembic 增加受限绑定审计及触发器分支，限维护角色、同事务、精确表和主键、旧新 owner 匹配且仅归属字段变化。禁止关闭触发器或改历史审计。free_course_requests 等通过含 user_id 的复合外键引用画像（student_profiles.user_id）与版本，预览须遍历外键闭包，关联画像需逐项确认且无目标冲突。需要跨表同步的约束仅在迁移明确支持后事务内延迟检查，提交前恢复即时校验。不能安全转移的记录阻止整批提交。保留 ID、URL、内容、进度、失败与未完成状态、调度模式和用量，禁止重生成、重排或自动恢复。相同已完成操作复核后无写入，换目标拒绝。
提交前比对除归属外的内容摘要并撤销双方会话，异常整笔回滚。提交后独立配置测试目录授权。本人重新登录候选服务，服务端按已提交的绑定记录逐课核验目标 UUID、当前读取权限和版本，才可由本人主动导入已确认的快照。原浏览器只在受控预检时连接候选服务，使用正式切换时相同的 5217 来源，禁止普通流量。快照不提供授权。

按目标 UUID 重建键，验证任务、场景、轮次、讲稿和锚点存在，校验时间和偏移范围。目标已有不同位置、多标签冲突或版本不符时保留目标并提示，禁止静默覆盖或跨版本猜测。本人可在有效候选中逐项选择或跳过。缺失时保留服务端进度，无可用位置则从课程入口开始。写前备份目标键及缺失状态，按操作号逐项回读，相同值重试无写入。中断、配额不足或换号立即停止，按写入记录还原目标原值或移除本次新增键，保留源快照供重试。标签页位置仅在恢复的标签页内有效，不承诺跨重启保留。

### D5 · 正式开放与取消

停写期间核对原课、未完成任务、续学位置、目录和旧链接。在本人恢复的标签页核对阅读位置，另用独立上下文验证退出、重启、持久位置及访客和另一账号拒绝，模型调用为零。本人确认结果后才正式将日常 5217 路由指向已验证候选库，清除旧 Cookie 和已核对的旧身份缓存，保留受保护备份至验收结束后由本人处置。

停写后至开放前任一步取消或失败，停止候选入口，撤销临时会话，隔离候选库，回退浏览器写入，保留封存原库和快照。说明仅在候选库注册的账号未生效。开放后异常立即停服，保存失败快照，隔离新增写入并人工对账，禁止直接覆盖。恢复一致备份时离线清除旧会话，不自动重启固定身份服务，恢复旧免登录须另行决定。
