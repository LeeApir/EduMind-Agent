# ADR0079 · 课程学习分析、原题定位与复习入口

2026-12-27 · T080 用户确认，基于 T078 `cc0fff5f`。依据 [PRD §9.1](../PRD.md#91-阶段路线图)、[单点学习 §5、§6、§8](../design/phase-3-single-topic.md)、[课程学习分析](../design/phase-3-learning/course-analysis.md)及 ADR0072–0078。本批新增四个只读接口，T090 统一接入。

## A. 本课分析的事实与口径

第三批在本人已完成的私有课的第四个入口「学习分析」展示本课五档分布、知识点列表与详情、题型表现、测验记录、原题及复习入口。页面优先显示事实，期间允许切换课堂、课程讲义及课后练习。读取复用 T077 已验证的数据和授权，在请求内投影，无需新存储、回填、模型或生成任务。第四批才接入本课 AI 建议和自主选择拓展，相关设计由 T093 提出并交 T094 确认。第三批不渲染占位建议、画像评价或可点的拓展卡片。

| 区块 | 数据来源与计算 |
| --- | --- |
| 知识点分布 | 唯一分级来源是 [现有按课 mastery](../../backend/app/services/course_mastery.py)的当前版投影，复用同一版本知识点与已核实证据。每个可评知识点按汇总等级计一次。按熟练掌握 `proficient`、基本掌握 `basic`、初步掌握 `initial`、尚未掌握 `not_mastered`、待评估 `unassessed` 排列，保留五项含零值。条长与环弧分母均是本课知识点数，总数为零时无需计算比例。 |
| 覆盖与建议复习 | 知识点逐项给 `assessed_target_count/target_count`，课程覆盖分别求两列之和。仅现有 mastery 中已定级目标计已评。首错有依据且仍待评估。等价题、有提示、重做、缺证、自评均不为分级增加题数。任一目标的复习信号沿用已有输出。资料覆盖可说明可评目标，避免用出卷题量或泛标签替代已评目标。 |
| 逐目标依据 | 按 ADR0078 直接取得逐目标等级、连对、连错、正确和有效证据数。逐目标可有同一题的不同有效分项，课程级若需实际作答数按作答标识去重。当前实现的 `evidence_count` 知识点字段是各目标证据数之和，不能当全课答题量。汇总等级的中间档和偶数较低档沿用决策 44，覆盖不足不人为降低档位。 |
| 题型表现 | 首版只取本人本课**当前发布版本已交基础测验**的冻结 `Review.items`。按 `question.kind` 分单选、多选、判断、填空、简答，五类均返回。每道实际发卷题按冻结结果落入 `correct`、`incorrect`、`blank` 或 `self` 一次。客观正确率为 `correct / (correct + incorrect)`，分母为零时返回 null，可显示「无客观作答」。空题、主观自评单列。无标注的冻结客观分数仍可纳入题型统计。 |
| 测验记录 | 实际一次交卷为一条，身份是 `basic_quiz_submissions.id`，取持久化提交时间、实际发卷项数、四类结果与客观正确率。包含本人仍可读的原版历史，逐卷明确版本与当前/历史标记。题型统计及五档分布仍限当前版。无有效冻结项明细的可证旧收据可以列出，缺失指标返回 null 并标 `summary_only`。无法核实来源归属或完整性时排除相应记录，保留其他可核实记录。 |
| 相关作答 | 除分级证据外，可列当前知识点下可读的真实基础卷作答、已提交变式、个性化练习及已有可定位的重做。由原件题目标记和归因绑定知识点，无可信关联的旧题保留在其测验记录。已登记持久化重做单独列。同一操作重放仍一行，另有真实作答的等价题可读且标为不计入。仅看到等价题或打开材料不生成作答。 |

`issued_count = correct + incorrect + blank + self`，`answered_count = correct + incorrect + self`，`objective_answered = correct + incorrect`。比率为 0 到 1 的可空数值，客户端显示分子、分母和四舍五入后的百分比。三个事实的计量单位分别是交卷、卷内实际题及用于定级的有效证据。初始化、生成中的卷、草稿、幂等收据重放、个性化练习、变式与重做都不追加基础测验条目或题型分母。与 ADR0080 通过相同的原始提交和作答键对账，允许全站练习覆盖更多来源。时间线合并仅影响展示，保留实际事件规模和时间并沿用 B 线定义。

发布课堂有权访问但知识点还未就绪时返回 `preparing`，暂不画零环。已完成清单且无可评知识点返回 `empty`。现行 manifest 要求非空且有效场景约束，未发现合格清单时不能自动判定为空。T081 需区分确知为空和清单缺失或失败。已有知识点且无作答时返回 `ready`，五档全部计入待评估。有过首错时显示证据和复习提示，仍可能无已评目标。分析的题型区可独立非空。当前版确无交卷时题型区用 `no_submission` 和五类零值，能核实交卷但无法复算题项时用 `unavailable` 和 null，避免把缺失当作零分。课堂未完成返回 `409 NOT_READY`，已检测到读取故障返回可重试错误，均不显示虚构的零记录。

## B. 原题定位、权限与复习

最小原题引用为 `course_id + course_version + source + attempt_id`。定位返回真实 `question_id`、`question_version` 和必要的提交或练习标识。重做返回真实作答和原件身份。线协议使用实际课程 UUID、发布版本摘要及存储主键，样例使用可读别名。基础卷尝试 ID 复用 mastery 的 `submission_id:question_id`。版本、来源及身份组合由服务端交叉复核，深链接不是授权凭据。

| 来源 | 复用点与定位行为 |
| --- | --- |
| `basic_quiz` | [基础卷提交读取](../../backend/app/api/basic_quiz.py)的 `GET /api/courses/{course_id}/basic-quiz/submissions/{submission_id}`、`read_review` 和题序。从本人冻结卷提取指定项，核对摘要及题目版本。已有 Web `/courses/:courseId/practice?submission=…&question=…` 和 `GeneratedCoursePractice` 精确读取并聚焦。符合展示资格的题可复用。仅已提交并判错、符合 ADR0074 的原卷项显示原有「再练一题」。 |
| `variant` | [复用原卷 Q](../../backend/app/api/quiz_followup_variant.py) 的 `GET Q/variant` 和已提交尝试表，核对本人、原卷 Q、实际变式题、已发布代次和尝试 ID。分析可在详情内复盘实际变式及其原题关系，单独打开原卷时使用经核实的 Q。变式自身不递归出下一道变式。 |
| `personalized` | [个性化练习](../../backend/app/api/personalized_practice.py)的本人已提交作答和 `GET /api/courses/{course_id}/personalized-practice/{exercise_id}`。用真实练习任务和首答定位，无需该题已在错题本，也无需有基础卷。 |
| `redo` | 从 ADR0074/0077 的原件索引和持久重做行核实重做 ID。旧卷及变式的读取入口是 `GET /api/mistakes/{submission_id}/{question_id}/{origin}`。个性化历史使用 `GET /api/mistakes/personalized/{first_attempt_id}`。现有错题历史按时间列作答，公共形状不含逐条重做 ID，T084 须在服务端用真实重做行定位，不能取最后一项、按时间猜测或覆盖原始反馈。 |
| `interaction` | ADR0078 允许能核实独立分项及持久原答的来源。现有 `read_scoped_evidence` 只读取基础卷、变式、个性化三种首答。本批按已接通来源供定位，未知或未接通的互动引用返回 404，样例中的互动分项只供核对该语义。 |

新增分析读接口先解析服务端会话，只接收正式账号本人获准的私有课，按课程、原发布版本及来源检查读权，再校验实际题目与冻结作答/评分引用。公开教材阅读权与测试目录权限不能用于私人分析或成绩读取。新增接口对缺会话返回 `401 UNAUTHORIZED`，访客返回 `403 LOGIN_REQUIRED`，非本人、错课、错来源、错误的原件版本、删除、撤权及未提交命中均统一返回 `404 NOT_FOUND`，无计数、题面、答案或存在性差异。整个课程确知可读且只请求某当前清单的过期摘要时，返回 `409 STALE_VERSION`，客户端重读当前分析。无法验证内部摘要或来源遇系统故障时返回 `503 UNAVAILABLE`，不回退到其他题或版本。

- 仅在本人实际提交了该题非空作答且该来源允许复盘时，事实解析器提供已有冻结反馈。答错或自评也可回看原答和已允许的反馈。自评结果没有客观正误。
- 已交卷中留空的项若通过本分析定位，返回 `question_only`，只含公开题面和空答状态，省略 Feedback、参考答案和解析，不从该项跳到含解答的整卷页面。未整卷提交、草稿、已生成未答的独立题不提供定位。既有提交复盘仍遵循 ADR0073 的整卷读取规则，保留原响应。新增分析中查看整卷时采用只含汇总与逐题定位项的视图。
- 等价题与提示后的本人作答保留原反馈。展示类别依据可信原件与已核实的 mastery 计入关系，区分首次独立且计入、核实重复、提示后、重做、缺证和无客观结果。只有明确观测到提示或解析在先才标明提示后。未知用缺证。排除原因若未能核实则用缺证，现有 mastery 响应只给计入依据，不能由「缺少在证据清单中」推出具体排除原因。
- 本人仍可读的原版作答可以通过原版引用回看，标为历史，保持该版分数和原答。分析聚合、同点练习和新作答仍使用当前有效材料版本。源撤权或删除后，从计数、明细和引用一起去除并按获准证据重算。先前打开的 URL 也重新验权。浏览器收到身份变化或失权信号，清除相关缓存、抽屉详情与未完成读取。每个响应使用 `Cache-Control: no-store`。

**复习入口。** 知识点抽屉按决定 18 保存焦点和列表位置，关闭时归还给「查看详情」。原题可在抽屉内复盘。容许进入既有原卷复盘组件时保留可返回本课和原知识点的本地路由状态，前进、后退和刷新仍重读真实来源。回看课堂从当前/原版的获准清单或冻结反馈核实唯一的场景 ID。阅读讲义还需同发布版可读讲义及章节 `outlineIds` 与该场景匹配，沿用 [QuizMaterialLinks](../../web/src/components/QuizMaterialLinks.vue) 的核对。当前 `ProductApp` 的 `openMaterial` 只切换课堂/讲义视图并携带原提交和题号，精确落点还需 T084 接入实际播放器场景与讲义章节焦点。缺关联、原版材料丢失或未验证时展示不可定位状态，允许保持原答，不使用当前版材料替换。专项练习由当前可选知识点预选 ADR0077 的错题本练习入口，核对本人、课程版本和 topic，入口导航本身不生成，学生可清除预选或主动生成。

## C. OpenAPI 增量

由 T090 统一并入主契约，沿用 ADR0072 的 `session` Cookie（正式账号），复用既有 Question、Feedback 和错误响应模式。全部为只读 GET。记 `A=/api/courses/{course_id}/analysis`。JSON 顶层为对象，所列字段必填，可空字段显式标记。拒绝重复、未知或超范围查询参数（422）。格式正确但不匹配受权对象的参数按 B 节返回 404。目标 ID 沿用 mastery 的目标文本键，不能用列表下标替代。

| method / path / operationId | 参数 | 200 返回 |
| --- | --- | --- |
| `GET A` · `readCourseAnalysis` | path `course_id: uuid` | `CourseAnalysis` |
| `GET A/topics/{topic_id}` · `readCourseAnalysisTopic` | path 加 `topic_id`，query 必填 `course_version`，可选 `cursor, limit` | `CourseAnalysisTopic` |
| `GET A/quizzes` · `listCourseAnalysisQuizzes` | query 可选 `submission_id: uuid, cursor, limit`。按具体提交过滤时禁止附游标 | `CourseAnalysisQuizzes` |
| `GET A/attempts/{source}/{attempt_id}` · `readCourseAnalysisAttempt` | `source` 枚举 `basic_quiz`、`variant`、`personalized`、`redo`。`attempt_id` 为当前来源的规范键。query 必填 `course_version` | `CourseAnalysisAttempt` |

| schema | 字段定义与约束 |
| --- | --- |
| `CourseAnalysis` | `course_id`、`course_version`、`topics_state: preparing\|empty\|ready`、`distribution: {total, proficient, basic, initial, not_mastered, unassessed}\|null`、`coverage: {assessed_target_count,target_count}\|null`、`topics: TopicSummary[]`、`quiz_stats_state: ready\|no_submission\|unavailable`、`question_types: QuestionTypeCounts[5]\|null`。准备中时 distribution/coverage 为 null。已知为空时各数为 0。 |
| `TopicSummary / CourseAnalysisTopic` | 摘要字段为 `topic_id,name,level,assessed_target_count,target_count,review_suggested`。抽屉返回 `course_id,course_version,topic,targets,attempts,page`，加 `review_links`。每目标 `target_id,level,review_suggested,correct_streak,error_streak,correct_count,evidence_count`。相关作答页中用 `counted_target_ids` 标识该作答计入的本知识点目标，展开原题按 B 节。各目标计数是全量投影，分页不影响计数。 |
| `QuestionTypeCounts / Counts` | `QuestionTypeCounts` 由 `kind` 与 `counts: Counts` 组成。Counts 字段为 `issued_count,answered_count,correct,incorrect,blank,self,objective_answered,accuracy`。除 `accuracy: number\|null` 外均为非负整数。 |
| `CourseAnalysisQuizzes` | `course_id,course_version,items,page`。每项 `submission_id,paper_id,course_version,submitted_at,version_state: current\|historical,detail_state: full\|summary_only,counts: Counts\|null`。`submitted_at` 为持久化 UTC 时间。按 `submission_id` 查询该条时，`full` 项另返回 `attempts` 按卷内题序列出的引用与结果，含 `blank`。无法核实题项时按 `summary_only` 返回空数组，无替代题。不可读取的明确 ID 返回 404，普通空列表返回 200。 |
| `AttemptRef / RelatedAttempt` | `AttemptRef` 含 `course_id,course_version,source,attempt_id`。`RelatedAttempt` 含 `ref,question_id,question_version,position,submitted_at,result,role,counted_target_ids`。结果 `correct\|incorrect\|blank\|self`。`role` 为 `counted\|assisted\|redo\|equivalent\|unverified\|non_objective\|unattributed`。仅在已核实该原因时赋相应枚举。计入其他目标时只有现有经核实的归因字段可用于解释。 |
| `CourseAnalysisAttempt` | 同 `RelatedAttempt` 的身份、题序、时间和结果，加 `version_state,detail_state: feedback\|question_only,question,review_links`。仅 `feedback` 分支附已公开 `feedback`。另按来源提供可空的 `origin_ref`（变式/重做的真实原件）及 `original_quiz: {submission_id,question_id}\|null`（能回既有原卷的身份），仅可定位且仍获准的来源填写。 |
| `ReviewLinks / Page` | `ReviewLinks` 列元素为 `{kind: classroom\|handout\|targeted_practice\|variant, state: ready\|unavailable, target: object\|null}`。课堂填场景 ID，讲义填场景 ID 和章节，专项练习填课程版本与 topic_id，变式填原卷 `AttemptRef`，所有跳转还要复核。缺目标时 `target=null`，不可点。Page 为 `{next_cursor: string\|null}`，默认 20，范围 1–50，查询范围及会话绑定。 |

两个分页列表均按持久化提交时间倒序。平局时，测验列表按提交 ID，相关作答按来源、原提交/操作 ID、题序和作答 ID。查询按同一排序键继续，游标不是持久访问权。旧游标重新验权，只返回当时仍可读的项。题序从冻结物按 1 开始，单题任务题序为 1。

联调时的 OpenAPI 3.1 `paths` 增量。路径引用的参数、响应及 Schema 由 T090 按上表和既有错误契约登记。

```yaml
paths:
  /api/courses/{course_id}/analysis:
    parameters: &course [{ $ref: '#/components/parameters/AnalysisCourseId' }]
    get:
      operationId: readCourseAnalysis
      security: &session [{ session: [] }]
      responses:
        '200': { $ref: '#/components/responses/CourseAnalysis' }
        '409': { $ref: '#/components/responses/AnalysisNotReady' }
  /api/courses/{course_id}/analysis/topics/{topic_id}:
    parameters: *course
    get:
      operationId: readCourseAnalysisTopic
      security: *session
      parameters:
        - { $ref: '#/components/parameters/AnalysisTopicId' }
        - { $ref: '#/components/parameters/AnalysisCourseVersion' }
        - { $ref: '#/components/parameters/AnalysisCursor' }
        - { $ref: '#/components/parameters/AnalysisLimit' }
      responses:
        '200': { $ref: '#/components/responses/CourseAnalysisTopic' }
        '409': { $ref: '#/components/responses/AnalysisStaleVersion' }
  /api/courses/{course_id}/analysis/quizzes:
    parameters: *course
    get:
      operationId: listCourseAnalysisQuizzes
      security: *session
      parameters:
        - { $ref: '#/components/parameters/AnalysisSubmissionId' }
        - { $ref: '#/components/parameters/AnalysisCursor' }
        - { $ref: '#/components/parameters/AnalysisLimit' }
      responses:
        '200': { $ref: '#/components/responses/CourseAnalysisQuizzes' }
  /api/courses/{course_id}/analysis/attempts/{source}/{attempt_id}:
    parameters: *course
    get:
      operationId: readCourseAnalysisAttempt
      security: *session
      parameters:
        - { $ref: '#/components/parameters/AnalysisSource' }
        - { $ref: '#/components/parameters/AnalysisAttemptId' }
        - { $ref: '#/components/parameters/AnalysisCourseVersion' }
      responses:
        '200': { $ref: '#/components/responses/CourseAnalysisAttempt' }
```

所有操作另包含上文相应的 401、403、404、422、503 错误响应与 `Cache-Control: no-store`。

**前端衔接。** 在现有课程路由中增设 `/courses/:courseId/analysis`，展示第四项「学习分析」。详情可用 `?topic=…` 深链接，原件在本课程抽屉内处理，跨视图只传安全标识。先保存课程 ID 和获准快照版本，再调用定位读接口。当前全局路由 guard 会清除名为 `version` 的 query，新增参数若涉及快照用 `course_version`，不改变旧 `submission`、`question` 入口。保留 `/history`、错题本、课堂、课程讲义和课后练习原路由。实施项的真实路由、导航、API 注册和主 OpenAPI 留给 T090 汇合后接入。

## D. 离线对账及确认结果

[两课样例](../api/course-analysis.examples.json)引用 [mastery 样例](../api/mastery.examples.json)的 `learner-01`、`stack`、`banker`、同版本及既有作答 ID。标明单独补造的收据分组、题型、清单目标和空题，只有这些补充是本提案的接口假设。按样例选定情景或前缀重放。各情景独立，保留同号的原答、时间和归因。样例覆盖首错、等价、提示、自评、重做、缺证、跨会话、错源、未提交及撤权。旧题若只缺归因则客观成绩可用。缺授权时不计数也无入口。真实接口、浏览器与运行数据留待实施后隔离验证。

T080 已核对，用户确认以下口径。共享课的全站记录按 [ADR0080](0080-learning-activity-and-overview.md) 进入续学，不能调用本课私有分析接口。

1. 题型表现采用当前版已交基础卷、客观已答题分母，历史按原版独立列出。同步与 ADR0080 的交卷、已答题及活动统计对账，保持各自适用范围。
2. 新增分析的原题读取对已交卷空题仅提供题面，已作答的旧版可读反馈继续按原权限提供。原版课件无法精确验证时只保留可读原答。
3. 按 C 节采用独立只读接口、按需分页和既有课程 URL 新增 `analysis` 视图。仅由 T090 汇合批准的接口和注册，T081–T084 使用固定样例验证状态和返回焦点。
