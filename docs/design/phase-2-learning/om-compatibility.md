# OpenMAIC 整课兼容性盘点

第一阶段，2026-12-03。上游固定为 `959909c5e20f22c85b759312b29d53135a0c59c6`，EduMind 基线为 `d33b14e`，生成包为 `@openmaic/generation@0.3.28`。原版提示词与播放器的支持范围分别核对。播放器有渲染分支、旧示范能打开、固定响应端到端通过、真实模型整课成功是四种不同的证据。

## 证据与判据

- 固定上游从目标和可选材料生成大纲，再按场景分派内容，使用上幕讲稿及全课标题生成动作，组装并保存。上游支持准备材料、角色和媒体，也有场景失败后继续及按条件降级；当前 EduMind 在首个未承接的场景停止，按原序保存已准入前缀，整份大纲通过后才开放同一课程 ID。[上游生成运行器](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/engine.ts) · [上游大纲降级](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation/src/outline-generator.ts#L208) · [EduMind 引擎](../../../backend/course-engine/engine.mjs) · [持久任务](../../../backend/app/services/course_generation_jobs.py)
- 表里的「端到端已验证」限所列样例。T068 固定响应走实际 Vue、FastAPI、PostgreSQL 和 Node，三幕按 `slide → quiz → slide` 保存并从头播放到最后，刷新和首页重开通过。Node 另有 1、2、4 幕回放。T069 真实模型请求 7 次，保存前三幕，第 4 幕在内容出站前停止。一幕历史真生成与旧示范播放只作为各自范围的证据。完整真实多幕课程仍待验证。[引擎回归](../../../backend/course-engine/engine.test.mjs) · [持久任务回归](../../../backend/tests/test_course_generation_jobs.py) · [旧示范浏览器回归](../../../web/tests/e2e/t131_classroom.py) · [T068、T069 账本](../../../task.json)
- Vue 按课程 ID 读入 `OmClassroom`，检查新课与大纲的身份、类型、顺序，再注入已有独立播放器。新生成课的内嵌播放器使用独立原点和 CSP，仅放行打包脚本及内联图片与字体。当前清空 `agents` 和 `mediaIndex`。旧示范使用预先导出的专用文档。后端的元素、动作和场景白名单是新课重开的前一道门槛。[后端课件契约](../../../backend/app/contracts/free_course.openapi.json) · [准入](../../../backend/app/services/generated_classrooms.py) · [Vue 读取](../../../web/src/api/freeCourses.ts) · [Vue 注入](../../../web/src/components/CourseClassroomPlayer.vue)
- 上游源只使用固定提交。场景和控件取自大纲与 DSL，元素取自画布类型与渲染分派，动作以 DSL 和独立播放器执行器交叉核对。[大纲定义](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation/src/outline-types.ts#L69) · [场景生成器](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation/src/scene-generator.ts) · [场景 DSL](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/dsl/src/stage.ts#L22) · [元素 DSL](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/dsl/src/slides.ts#L862) · [渲染分派](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/renderer/src/SlideElement.tsx#L105) · [动作 DSL](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/dsl/src/action.ts#L235) · [独立播放器执行器](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/standalone-player/playback/sequencer.ts#L140)
- 本轮重新核对 41 个打包提示词、片段、项目提示词和许可文件，均与固定提交字节一致。Node 固定响应 9 项通过，并重跑了三幕课堂、互动第 2 幕和预算第 4 幕的浏览器回放。数目随大纲变化。当前幻灯片和测验各需一次内容和一次动作回调，其他类型的调用量以后续实现实测为准。[模板与回放说明](../../../backend/course-engine/README.md)

## 兼容表

| 能力及上游形态 | EduMind 生成 | 后端保存 | Vue 重开 | 浏览器行为 | 阶段一结论 |
| --- | --- | --- | --- | --- | --- |
| 大纲、顺序、同课程 ID | 原版大纲，逐幕发内容和动作，传入上一幕讲稿 | 保存阶段、预算和完成前缀，所有 ID、幕次、类型匹配才发布 | 以原课程 ID 打开，刷新后从第一幕进入 | 固定混合三幕可播放到最后，真实 T069 验证第 4 幕失败后刷新状态一致 | **端到端已验证**。固定响应；真实多幕只有失败证据 |
| `slide` 幻灯片 | 原版内容及动作模板均接入 | 画布和受支持动作可准入 | 已接通 | 固定响应、T063 单幕真实生成可重开并播放 | **端到端已验证**。元素与动作各自见下方 |
| `quiz` 测验 | 原版测验模板及教师开场；上游含单选、多选、简答 | 支持三种题型的课件数据；简答无在线评分契约 | 已接通 | 固定混合课程实际进入单选幕；多选和简答未单独完整回放 | **端到端已验证**。限固定单选样例，多选和简答待各自复验 |
| `interactive` 互动 | 大纲可产生，进入内容前停止；上游产物为 HTML、`widgetType`、`widgetConfig` | 大纲持久摘要只有 ID、幕次、标题、场景类型；无互动课件保存契约 | 新课类型检查只接收幻灯片和测验 | 上游有嵌套 iframe，旧导出示范含互动幕；新生成课的隔离、资源和消息运行未验证 | **缺生成、保存、重开及运行复验**。T069 实际停在此处 |
| `interactive/simulation` 仿真 | 上游用变量生成原版控件；EduMind 未调用 | 同互动缺口 | 同互动缺口 | 待验证变量变更、状态还原及外部依赖处理 | **缺全链**。候选 T078 |
| `interactive/diagram` 图解 | 上游以图类型、可选节点生成；EduMind 未调用 | 同互动缺口 | 同互动缺口 | 待验证节点、边、点击和窄屏 | **缺全链**。候选 T079 |
| `interactive/code` 代码控件 | T069 原大纲第 4 幕是 `widgetType: code`、`language: c`。上游控件模板列 Python、JavaScript、TypeScript，类型声明也没有 C | 同互动缺口；代码、测试、运行权限尚无本地契约 | 同互动缺口 | 上游模板要求运行/测试，部分语言依赖 CDN；新课尚无 C 运行器 | **缺全链与语言边界**。优先请用户确认 C 只读、状态操作或是否另行设计执行，候选 T077 |
| `interactive/game` 游戏 | 上游有原版模板；EduMind 未调用 | 同互动缺口 | 同互动缺口 | 待验证输入、规则、计分及资源 | **建议延期**，待用户选择 |
| `interactive/visualization3d` 三维 | 上游有原版模板；EduMind 未调用 | 同互动缺口 | 同互动缺口 | 待验证 WebGL、库依赖及失败提示 | **建议延期**，待用户选择 |
| `interactive/procedural-skill` 操作技能 | 固定 DSL 列为第六种，生成器另有 `allowProceduralSkill` 开关；大纲模板的常规子类型清单为五种 | 同互动缺口 | 同互动缺口 | 另需验证步骤和操作状态 | 历史盘点建议延期。现行范围见[操作技能入口](#操作技能入口) |
| `pbl` 项目式学习 | 大纲可选；上游项目规划与动作另有链路，EduMind 前置拒绝 | 无项目、里程碑或学习活动保存 | 无项目式重开 | 上游独立播放器只有项目简报和返回在线链接；完整工作台另有在线组件 | **建议延期**。若选中需单列生成、学习状态及工作台范围 |
| `text` 文本及富文本 C 片段 | 原版幻灯片模板支持；T069 输出 C 片段为 `text` | 白名单清理，保留 `pre/code` 等标签 | 已接通 | 固定生成文本可重开；T069 C 片段停在已保存前缀 | **端到端已验证**。限文本路径，原生代码块另列 |
| `shape` 形状、`line` 连线 | 原版模板支持；T069 前三幕真实产物含形状、指针连线 | 两类均可准入；至少已保存 T069 样本 | 同幻灯片 | 旧示范浏览器可播放这些静态画布 | **缺同一生成样本的完整重开执行证据**。保存与旧示范分开验证 |
| `latex` 公式 | 原版模板明确；支持公式内容 | 可准入，HTML 清理 | 同幻灯片 | 上游有公式渲染分支；盘点证据未单独回放新生成公式 | **缺浏览器端到端证据**。建议范围确认后补样例 |
| 原生 `code` 代码块 | 上游 DSL、渲染器均定义；固定 `slide-content` 未列为标准元素，课堂现有代码片段走 `text` | 元素白名单拒绝原生 `code` | 无可读取的准入样本 | 上游代码元素用于显示，和可运行的互动代码控件分开 | **缺生成形态的验证及保存、重开回归**。候选 T073 |
| 原生 `table` 表格 | 原版幻灯片模板明确 | 白名单拒绝；富文本清理也不保留表格结构 | 无可读取的准入样本 | 上游有表格组件；EduMind 未验新课 | **缺保存及端到端**。候选 T074 |
| 原生 `chart` 图表 | 原版幻灯片模板明确；DSL 列八种图表 | 白名单拒绝，数据、维度和渲染资源未接 | 无可读取的准入样本 | 上游有图表组件；EduMind 未验新课 | **缺保存及端到端**。候选 T075 |
| `image` 内联栅格图片 | 原版可用已有/生成图片；本地任务未传材料映射或图片生成配置，T060 用过断网引擎产物 | 仅接受 PNG、JPEG、GIF、WebP 的内联 data URI；远程图有拒绝回归 | [T060 离线导入](../../../task.json#L2074)中的两个课程各自读回对应图片 | T060 浏览器验证两份图片切课、刷新与重开 | **端到端已验证**。限断网生成后离线导入；缺从学习目标自动生成图片的任务链证据 |
| 图片背景、材料图/生成图 | 上游有材料索引、生成图占位与资产回填 | 背景仅准入纯色、渐变；无 `assetId` 关联 | 无资源索引 | 私有播放器只放行内联图片；无资源绑定验证 | **建议延期**。由用户决定是否接材料图、AI 生图或图片背景 |
| `audio` 音频元素 | 上游 DSL/渲染器有音频元素；现有生成路径没有音频素材供给 | 白名单拒绝音频类型 | 无音频资源索引 | 私有 CSP 无 `media-src` 例外；单独音频元素未接 | **建议延期**，与教师语音分别决策 |
| `video` 视频及 `play_video` | 上游可申请视频资源；EduMind 校验目标类型，错误绑到文字框有回归 | 两者分别被元素、动作白名单拒绝 | 无 `mediaRef` 对应索引 | 上游独立播放器可播已嵌入视频或显示占位；EduMind 新课未接媒体 | **建议延期**。若选中，需同课资源和播放行为一起验 |
| 教师 `speech` 讲稿、字幕及播放节奏 | 原版动作模板接入；下一幕带上一幕讲稿 | 保存文本，移除 `audioRef` | 已接通 | 固定混合课可播放字幕；T063 一幕真实课可重开 | **端到端已验证**。限文本讲稿和字幕 |
| `spotlight` 聚焦 | 原版动作可生成，校验元素存在 | 幻灯片白名单准入 | 已接通 | [T062 历史浏览器验收](../../../task.json#L2159)记录文字聚焦动作通过 | **端到端已验证**。限固定文字目标 |
| `laser` 激光 | 原版动作可生成，跟聚焦共用目标校验 | 幻灯片白名单准入，测验只收讲稿 | 已接通 | 上游执行器及旧示范含该动作，未见新生成课的独立浏览器断言 | **缺新生成课的动作执行证据** |
| `widget_highlight`、`widget_setState`、`widget_annotation`、`widget_reveal` | 上游互动动作利用 HTML 元素清单选目标，EduMind 尚无互动回调 | 动作白名单和互动契约均未接 | 无生成互动课重开样本 | 上游以消息分派给隔离 iframe，旧示范含高亮和批注；四类消息未端到端验证 | **缺全链**。按获准动作及控件范围实施，候选 T080 |
| 白板 `wb_*` 与讨论 `discussion` | 上游 DSL 有开关白板、绘制文本/形状/图/表/公式/线/代码、编辑代码、清理/删除，以及讨论 | 当前动作白名单均拒绝 | 无准入课件 | 上游独立播放器忽略白板动作；讨论显示可跳过的提示卡，在线多角色另接 | **建议延期**。白板和在线讨论分别决策 |
| 教师语音、配音资源 | 上游可按教师音色生成 TTS 并写 `audioRef`；本地只生成讲稿 | `audioRef` 进入准入后移除；无语音资源存储 | 无媒体索引 | 上游可播放已嵌入语音；本地新课目前字幕按时间推进 | **建议延期，用户决定**。可先完成纯字幕整课 |
| 材料输入、PDF 文本/图、视觉 | 上游材料分析生成文本与图片映射；本地生成 API 只有目标，模型回调只收文本 | 现有任务无原材料与资产契约 | 无该入口 | 新课不具备附件上传、筛选和引用呈现 | **建议延期，用户决定**。材料类型和读取边界要单列 |
| 多角色、生成角色及在线讨论 | 上游可解析角色及声线并传入内容/动作阶段；本地未接角色上下文 | 无角色包或互动状态存储 | 私有播放器的 `agents` 为空 | 现有生成课可播放教师字幕；多角色对话未连接 | **建议延期，用户决定** |
| 联网研究、教学材料导入和资源解析 | 上游有可选研究及材料步骤；本地此链仅接教学目标 | 无研究引用或教学材料资源绑定 | 无教学材料入口；[已有 OM 课件可离线另行导入](../../../backend/course-engine/README.md) | 无此链的在线资源加载验证 | **建议延期，用户决定** |

代码控件的语言差异在两处都可追溯。类型声明列 Python、JavaScript、TypeScript、Java、C++，控件生成模板明确列前三种。T069 的 `c` 是真实模型在第 4 幕写出的原始大纲字段，课件生成尚未触发。独立播放器的互动 iframe 和项目简报是上游播放能力证据。[语言类型](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation/src/outline-types.ts#L33) · [代码控件原版提示词](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation/templates/code-content/system.md#L1) · [互动播放器](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/standalone-player/scenes/InteractiveScene.tsx#L14) · [项目简报](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/standalone-player/scenes/PblScene.tsx#L73)

原版大纲仍允许四类场景，并把编程概念、算法列为代码控件的适用场合。上表描述盘点时的实现与证据，首版目标按下方 T071 决定执行。[大纲原版提示词](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation/templates/requirements-to-outlines/system.md#L153)

## T071 首版决定

用户于 2026-12-03 确认三项决定。

1. **大纲完成后立即报告缺口。** 首幕内容出站前，检查大纲里的场景类型、互动子类型及已声明的能力。遇到缺口时标明幕次、能力和原因，保留原大纲以便刷新复查。若某项元素或动作直到生成输出时才出现，在该幕准入时显示原因并停止。固定原版提示词、大纲幕数和顺序是验收要求，整份大纲齐全才标记整课成功。
2. **头插法互动进入首版。** 学生能操作两次指针赋值，从空表依次插入 4 和 7，观察正确的 `7 → 4 → NULL` 和错误顺序的结果。该互动与前后幻灯片、测验和讲稿在同一课程 ID 下播放，刷新后可重开。首版验证的是可操作的指针状态，具体隔离与执行方案在 T076 中确认。
3. **原生表格与原生图表延期。** T074、T075 暂停。大纲若明确要求这两类元素，直接在大纲报告缺口。若先前只计划了幻灯片，在生成课件后才出现对应元素，则在该幕准入时报告。核对结果时保留原类型和停止位置。

### 相较固定上游的延期能力

| 能力 | 首版安排 |
| --- | --- |
| 原生 `table`、`chart` | 用户明确延期，分别由 T074、T075 保留任务 |
| 通用互动仿真、节点图解、代码执行、游戏、三维和操作技能控件 | 本轮只确认头插法互动，其余子类型和通用运行能力留待单独确认。T078、T079 保留仿真和图解候选 |
| 项目式学习 `pbl` | 项目工作台、角色任务、里程碑和提交反馈暂缓 |
| 教师语音、独立音频、视频和 `play_video` | 先用教师讲稿字幕。配音、媒体资源绑定及播放另行确认 |
| 白板、在线讨论和多角色 | 白板绘制及编辑、角色生成和在线对话暂缓。头插法首版需要哪些教师控件动作另行确认 |
| 图片背景、材料图、生成图片或视频 | 既有内联图片路径可用。本轮范围未选择背景图片及外部或新生成媒体 |
| PDF 和其他材料输入、视觉解析、联网研究 | 材料上传、资源索引、模型视觉输入和联网研究暂缓 |

表中仅原生表格和图表是本轮用户明确延期的项目，其余按上一轮的建议暂未纳入首版，保留后续选择。已有实测范围仍见上表，新增能力以实施后的独立复验为准。

## 任务与独立复验

| 任务 | 依赖 | 交付或状态 |
| --- | --- | --- |
| T070 | T068 | 固定源码兼容表、证据与候选拆分，阶段结束交独立复验。T069 是失败证据 |
| T071 | T070 | 记录已确认的三项首版决定和延期能力 |
| T081 | T071 | 待用户确认第二、第三阶段交付、顺序及各自独立复验入口 |
| T072 | T071、T081 | 大纲结束立即检查并报告兼容性缺口 |
| T073 | T071、T081 | 原生代码块及完整 C 代码展示的候选任务 |
| T074、T075 | T071 | 用户明确延期的原生表格、图表 |
| T076 | T072 | 互动课件存储、浏览器隔离和消息边界 |
| T077 | T076 | 首版必需的头插法互动 |
| T078、T079 | T076 | 暂未纳入首版的通用互动仿真与图解 |
| T080 | T077 | 按头插法教学需求另行确认的教师控件动作 |

第二、第三阶段各自的独立复验安排由 T081 登记。复验从真实 Vue 路由逐幕核对同 ID、顺序、最后一幕、刷新和重开，并按实际获准的能力验证。真实 Provider 复验以本批明确授权为前提。[根任务账本](../../../task.json)

## 第二阶段的续做入口

课程大纲页显示「继续生成」时，课程所有者可以发送 `POST /api/om-course-jobs/{course_id}/resume`。沿用会话、CSRF 和 `Idempotency-Key`。请求成功时沿用原任务与课程 ID。重发同一键读取同一任务状态，其他用户查询该课程返回 404。

续做读取当时保存的完整大纲和已验收前缀，从第一条缺失产物开始。生成上下文衔接前一幕的教师讲稿。预算仍累计在原任务上。额度不足、已知大纲缺口和请求结果未知时，大纲页显示该次的停止状态。只存了大纲摘要的历史任务需要原始大纲才能构造可复验的检查点。

## 第二阶段实测范围

T081 记录用户将原生表格、图表、互动仿真和图解全部纳入第二阶段。此前 T071 的延期决定保留作为历史。

- 原生 C 代码按源码和行序转义显示，并使用与固定上游同版本的 Shiki 做本地语法高亮。表格允许受校验的合并单元格。图表沿用播放器的八种图形，饼图和环图各接收一组数据，散点图最多接收两组坐标数据。
- 互动代码限明确描述头插法且包含单个整数插入序列的 C 课堂场景。互动仿真支持最多八个区间变量和预设，图解支持最多十二个节点、连线、节点说明和逐步展示。互动产物保存契约数据。在隔离播放器中，教师可以对本幕的已知控件高亮、批注、展开或设置允许的状态。
- 固定上游的提示词、片段与许可文件逐字节核对 41 个。课堂继续沿用字幕讲稿。通用代码执行、独立音视频、项目工作台、其他互动类型、材料输入和多角色仍未纳入本批。

## 第三阶段原始六幕验收

在课程大纲打开「单链表头插法入门」，显示已完成 3 / 6 幕，停在第 4 幕。点击「继续生成」后，通过同一课程 ID `daa3283b-34fd-48b2-b623-73dcea199f9e` 进入课堂。前三幕内容和 ID 与原检查点逐项一致。

- 第 4 幕用按钮依次插入 4 和 7。先更新 `head` 时看到自环与旧链不可达，重试后得到 `7 → 4 → NULL`。
- 第 5 幕显示 `head_insertion.c`，可以滚动看到完整源码的最后一行。第 6 幕两道单选题得 2 / 2，简答题显示参考答案。题目中的指针符号按纯文本显示。
- 从首页「继续学习 → 再次打开」回到同一课程，刷新后仍从第一幕开始。另从首页生成并播放 1 幕和 4 幕样例，实际固定回调数各为 3 和 9。

原始大纲与前三幕来自 T069 原件。验收脚本在独立 PostgreSQL 副本中保留原任务、课程 ID 和已计数的 7 次历史请求，只补入当时保留的完整大纲，并将副本的离线调用上限设为 13。正式续做请求只取第 4–6 幕的六份固定响应，提示词共 83,706 字节。原始历史输入为 150,992 字节，合计 234,698 字节，低于原上限 262,144 字节。真实 Provider 新调用为 0。

复现先运行 `pnpm --dir web build`，再从仓库根目录执行下列命令。输入目录需含 T069 原始 `01-outline.txt`、`checkpoints.json` 和 `receipt.json`。脚本校验三个文件的 SHA-256，并在输出目录记录检查点、六次回调和浏览器截图。本机原件与截图另存于仓库忽略的 `tmp/om-offline-verification/`。

```sh
backend/.venv/bin/python web/tests/e2e/om_course_checkpoint.py \
  --source tmp/om-offline-verification/source --output /tmp/edumind-om-checkpoint-replay
```

### 独立证据复验与真实模型预算

独立复验重新计算了三份原件的摘要，逐项核对六幕大纲、前三幕、课程与任务 ID、回调顺序与预算。复验者也对照了六张浏览器截图、API 请求记录和验收断言。只读复验通过。最初受自动审批额度限制的 T084 完成提交已于 2026-12-03 补交。

真实整课验证需用户另行确认。按六幕回放测得的链路，一份六幕大纲需要 1 次大纲请求、6 次内容请求和 6 次动作请求。建议新开一轮真实整课验证，硬上限 13 次请求和 256 KiB 提示词。幕数仍由真实大纲决定，超过预算时在对应幕停止。原 T069 的预算为 9 次，已使用 7 次。其余三幕需要至少 6 次请求，现有真实任务的剩余额度为 2 次；离线副本上限 13 仅用于回放。

### 本轮真实整课生成

用户于 2026-12-03 确认按同一目标新生成一门课，批准本轮上限 13 次请求、262,144 字节提示词。保留固定上游原版提示词，沿用配置的 `deepseek-flash` 和每次 4,096 输出 token 上限。

真实大纲为 7 幕，课程 ID `a985eda8-74b1-41b6-9150-70df962caeaf`，任务 ID `c6f40f15-7820-4670-a148-ccba8620a451`。前三幕已保存。第 8 次请求在第 4 幕互动内容阶段返回 HTTP 200，实际输出 4,096 token 并触发 `OUTPUT_TOKEN_LIMIT`，应用保存 `PROVIDER_INVALID_OUTPUT`。共使用 8 次真实请求、169,095 字节提示词，厂商报告 45,315 输入 token、11,291 输出 token。刷新后仍显示第 4 幕失败，请求整课返回 404。在本机忽略目录 `tmp/om-live-20261203/` 保留检查点、出站记录和截图。

剩余四幕从第 4 幕内容阶段开始，需要 8 次请求。原任务剩 5 次，现有上限无法覆盖剩余大纲。续做及预算变更需另行确认。

### 真实七幕续做结果

用户于 2026-12-03 授权优先完成整课。本轮在隔离副本中沿用原课程、任务 ID 和前三幕，从第 4 幕继续。该幕内容返回 7,289 输出 token，完整通过。第 4–7 幕新增 8 次真实请求，整课累计 16 次请求和 299,136 字节提示词，终态为 7 / 7 幕成功。累计厂商用量为 80,031 输入 token、23,224 输出 token。

浏览器以原课程 ID 从头播放至最后一幕，通过首页重开和刷新。课件已登记到本机 5217 的「测试课程目录」，标记为「待教学验收」。另从目录验证了错误指针顺序自环、重试得到 `7 → 4 → NULL`，以及第 5 幕测验得分 25 / 25。第 6 幕的完整 C 原稿由模型放入富文本框，后半段超出画布。播放器复用原代码渲染器提供滚动和高亮，原始课件仍按同一 ID 保存。截图、检查点和请求审计位于本机忽略目录 `tmp/om-live-20261203-resumed/`。

### 进程与线程仿真课件修复

第 6 幕的模型回复此前两次在内容阶段被拒绝，历史记录只保留通用错误，无法确定这两份回复的具体问题。T088 保留原版模板文件，在仿真内容请求附加本地数据约定。从 HTML 按标签属性解析唯一的 `widget-config`，浏览器使用受校验的数据驱动内置控件。配置、变量、预设和对比分别返回稳定的失败码，原大纲和已保存场景可继续使用。

用原有九幕大纲和五幕前缀的隔离副本，在浏览器从第 6 幕续做。共八次固定回调，结果 9 / 9 幕。第 6 幕允许选择进程或线程，调整切换次数，应用预设，观察按示意系数计算的结果。复核了末幕和刷新后重开。实际任务仍在原进度，离线复验期间没有真实模型调用。

T089 用固定上游 `959909c5` 的桌布仿真演示作为视觉参考。第 6 幕按原课保存的示意系数播放进程和线程两条轨迹，点击启动、暂停、继续或重置，窄屏改为纵向布局。计算假设注明共享数据量不参与这组计算。使用已完成的原九幕课件做 Chromium 回放，核对双轨、不同参数、暂停与继续、重置、末幕及原 ID 刷新。回放只读，本轮真实模型调用为零。[固定版 OpenMAIC 仿真演示](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5/assets/interactive_mode/simulation_interactive.gif)

T090 按《空链表头插》第 3 页的教学界面配色更新仿真对比。背景沿用蓝灰色，主按钮为蓝色，前两条轨迹复用指针图的蓝色和琥珀色。沿用 T089 的布局，并以《进程与线程的区别》第 6 幕的桌面回放核对。

T091 用现有混沌摆 HTML 作为固定内容响应。从首页提交，经过三次固定响应生成并保存一幕，课程 API 读回的 HTML 与原件逐字节一致。Chromium 从该课程 URL 打开并刷新，验证原滑块更新读数、原按钮启动和暂停绘图。测试还覆盖另一访客无法读取、课件无法访问父窗口或存储、网络探测被阻止及场景消息过滤。数据版仿真仍由原播放器承接。本轮真实模型调用为零。[保存与隔离契约](../../ADR/0067-native-om-simulation-html.md)

T092 在原生仿真的画面阶段区分 HTML 中断、缺少内联交互、JavaScript 语法、模块导入、容量及模型输出截断。校验允许 HTML5 可省略的标签和可独立播放的 HTML 片段，仅在 Node 解析脚本。大纲页显示场景与失败项。续做只给首个失败场景的内容请求附上对应诊断，保持原课程检查点和累计预算。历史 `SIMULATION_HTML_INVALID` 未保存细项或被拒 HTML，续做使用通用修复提示。

教学状态配置可选。配置无效时在场景数据记录 `teacherConfigWarning`，教师只能使用讲解和已绑定的元素动作，浏览器继续播放通过校验的 HTML 及其内联交互。

真实课程 `5704ebed-f0f8-4b57-864b-daefd4f2165b` 初始停在第 6 幕，已用 12/25 次。首次续做定位到仿真变量配置不符合本地约定，随后带具体诊断续做完成 9/9 幕，累计 21/25 次，前五幕摘要一致。Edge 原访客在第 6 幕把进程切换设为线程，单次示意开销从 5.50 μs 变为 1.20 μs；调高切换频率并启动，累计开销更新。浏览至第 9 幕并刷新，重开同一 ID 后再次切换通过。模型在代码围栏外的说明从播放文档移除。

## T128 六类互动课件兼容表

本节更新上表的互动与教师动作行。现状以 T127 放行提交 `2b48985b` 为准。T129 已按用户确认的 [ADR0069 基础版](../../ADR/0069-interactive-courseware.md) 更新验收范围。下表区分已有能力与待实施目标，设计确认不代表运行时已开放。固定上游 [959909c5](https://github.com/THU-MAIC/OpenMAIC/tree/959909c5e20f22c85b759312b29d53135a0c59c6)，安装包 `@openmaic/generation@0.3.28`。

### 从目标到课堂

普通目标经 [engine.mjs](../../../backend/course-engine/engine.mjs) 调用 `generateSceneOutlinesFromRequirements({requirement})`。[原版大纲](../../../backend/course-engine/prompts/templates/requirements-to-outlines/system.md#L153) 明列前五类，均要求 `type=interactive`、`widgetType`、`widgetOutline`。五类无各自的上游内容开关。下表列 [上游实际分派](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation/src/scene-generator.ts#L1275) 的输入，不能仅按 DSL 枚举断言可用。旧 interactiveConfig 可被上游推断，缺类型甚至回落仿真。新课先用 [capabilities.mjs](../../../backend/course-engine/capabilities.mjs) 和 [widgets.mjs](../../../backend/course-engine/widgets.mjs) 检查明确类型及配置，不接受猜测或替换。预检检查所有幕，目标能力未开启时在首幕内容出站前报告具体幕次和缺项。

| 类型与大纲字段 | 内容模板、资源及本地现状 | 教师动作和学生操作（拟验收） | 保存、同 ID 重开与失败 |
|---|---|---|---|
| simulation，concept、keyVariables | simulation-content。已有独立原始响应检查，内联 HTML、CSS、JS，变量配置可选 | 定位真实控件，按声明的范围或枚举设置变量。改变条件观察结果，重置。无变量表时只允许讲稿和有效目标 | 延用 simulation_html，旧 simulation 仍按数据渲染。重建当前句前的教师设置。非法变量拒绝动作，缺完整文档拒绝内容 |
| diagram，diagramType 缺省 flowchart，nodeCount、nodes | diagram-content。现从 widgetConfig 提取节点、边、展示顺序。T131 拟保留原生 SVG/DOM 和内联交互 | 资源分配图和生物分类树分别点节点、看连线和说明、逐步展示、复位。目标 #node-ID、实际存在的 #edge-from-to。原生状态为节点 ID 到布尔值 | 新 widget_html/v1 按图解重建。旧 diagram 仍用 revealOrder 与单个 node 状态。指定节点缺失、悬空边或不可定位目标分别拒绝内容或动作 |
| code，language | code-content。上游未给语言会取 python，starterCode、testCases、hints 由模型生成。本地仅预检特定 C 头插输入，提取 values，不执行生成的编辑器 | 旧赋值、链表与提示目标，showHint/reset。新课共用 Vue 编辑器，教师可定位、提示，仅学生主动运行和测试。Python 与 JavaScript 在隔离的浏览器 Worker 中执行公开用例，C 只展示和演示 | 旧 head_insertion 仍可操作自环。新 code_lab/v1 从初始代码和用例重开，学生改动和结果不上传、不持久化。未支持语言在预检拒绝，测试不合法拒绝内容，运行报错保留编辑区，离开时终止 |
| game，gameType 缺省 quiz，大纲也可给 challenge、playerControls | game-content。分派传游戏类型、描述、要点及 10/5 计分参数，不能假定其余字段单独透传。现拒绝。拟内联 Canvas/DOM，无远程素材 | 参数滑块、开始和复位按钮可定位，仅允许声明范围内的参数。用分类拖放及路径规划核对不同输入、规则反馈、达标、重新开始 | 新 widget_html/v1，重开从初局恢复教师参数，不存分数。缺必要资源拒绝内容，运行中失效停止本局，禁止换成测验 |
| visualization3d，visualizationType 缺省 custom，objects、interactions | visualization3d-content。现拒绝。拟本地 three 与 OrbitControls，WebGL 可用才启动 | 实际 DOM 控件可定位。相机三元组、缩放须有限且在声明范围内。几何体旋转和行星轨道缩放分别验证可见变化、教学操作、复位 | 新 widget_html/v1 绑定资源版本，重建相机。未知模块拒绝内容，缺 WebGL、上下文丢失或本地包损坏仅提示本幕运行失败 |
| procedural-skill，职业操作技能 | T138 待实施。双开关启用 task-engine-outlines 和 procedural-skill-content | 教师引导本幕，学生按状态选择操作、观察后果、纠正、达标和复位 | widget_html/v1，同 ID 重开，拒绝以图解替代。切幕清理临时练习状态 |

[自管模板](../../../backend/course-engine/prompts/templates/) 现有六套内容和 interactive-actions。引擎 check 只列其中仿真、代码、图解及动作，后续逐类补安装检查。加载、预检、生成、[后端准入](../../../backend/app/services/generated_classrooms.py)、[课件契约](../../../backend/app/contracts/free_course.openapi.json)、[Vue 类型](../../../web/src/api/freeCourses.ts) 和 [实际播放器](../../../web/src/components/CourseClassroomPlayer.vue) 必须同时支持才放开。当前 API/Vue 只承接 simulation、diagram、code 的既有四种数据形态。

本批开放的互动类型都走 interactive-actions。speech 保留讲稿，widget_highlight、widget_annotation、widget_reveal 只指向本幕唯一实际目标，widget_setState 按表逐字段验值，不接受任意选择器。三维模板有 action/payload 示例，常规模板用 type/state，播放适配器按已验证契约选择单一路径，不重复广播。只有已绑定的控件才进入动作提示。内容与动作分别记录脱敏原因、幕次、字段和动作序号。手动续做沿用 T125，保留原大纲、前缀与讲义，不重排、不跨幕传纠正信息。播放设备故障不触发模型重发。

### 操作技能入口

2026-12-23 修订。用户确认将 T138 恢复到本批，T137 后实施，T139 统一复验三类互动。下列为固定上游行为与验收目标。现有离线分派探针不能证明 EduMind 已支持整课操作练习。

固定上游 [feature-flags.ts](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/config/feature-flags.ts#L117) 要求服务端 OPENMAIC_ENABLE_VOCATIONAL 和请求 taskEngineMode 同时为真。NEXT_PUBLIC_SHOW_VOCATIONAL_TEST_UI 仅控制入口。服务器 [outline.ts](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/steps/outline.ts#L493) 优先选 task-engine-outlines，其次 interactive-outlines 或普通路径。非职业模式会清除技能字段并转图解。职业模式保留普通五类并规范化操作幕，其他类型可能转幻灯片。[scene-content.ts](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/steps/scene-content.ts#L146) 将同一判定传给大纲回退和内容分派。上游 agent-runtime 的单独工具显式传 true，EduMind 未接此入口。

[职业大纲模板](https://github.com/THU-MAIC/OpenMAIC/tree/959909c5e20f22c85b759312b29d53135a0c59c6/lib/prompts/templates/task-engine-outlines) 位于上游应用层。T138 将该目录下 system.md、user.md 与本地已有的 [操作技能内容模板](../../../backend/course-engine/prompts/templates/procedural-skill-content/system.md) 一并核对原文、来源与打包结果。普通课保持默认。分别验证用户选择与服务端开关的四种组合，只有同时启用才进入操作练习。显式选择却不可用时明确提示。

- **大纲与分派。** 适用任务首幕为简报，原版模板规划 10–14 幕，结合操作练习、讲解和游戏。不适用目标可能得到普通大纲。明确请求操作练习却无操作幕时，保留原大纲并提示未满足要求。在上游回落前核对类型，记录大纲、内容与教师动作实际调用的模板，不把图解计为操作幕。
- **额度。** 大纲一次、每幕两次、讲义一次。无重试且额度为 25 次时，11 幕共 24 次，12 幕加讲义差 1 次，13、14 幕仅课堂各差 2、4 次。初次生成和续做都按实际剩余额度提示，不截幕、不扩额。普通课与操作课分别回放，不强求六类互动出现在同一份大纲中。
- **课堂实操。** 用订单复核和打印机排障两门固定响应混合课，分别验证漏核对时阻止提交、错误工具无效、状态反馈、纠正后完成、重置及重开。教师定位须指向本幕真实控件，学生操作不写入讲义。T139 另选主题复验，T140 更新实际支持证据。

### T128 离线核对结果

- 通过 git show 比对固定提交的 26 个模板文件及 11 个片段，逐字节一致。在 course-engine 通过 loadGeneration 调用 generateSceneContent，给每类送入单幕大纲、一个知识点和简短描述、固定按钮 HTML 回调。普通五类各调用一次并返回对应 widgetType。对同一技能幕分别执行 applyOutlineFallbacks 和直接内容分派，默认得到图解和零回调，显式允许得到技能和一次回调。两条是独立探针。当前 supportsWidget 对该组输入仅接受仿真与图解，代码样例语言为 python。结果只验证路由。
- 在断网 Chromium 153.0.8010.12，用 esbuild 0.24.2 打包本机上游 three 0.160.0 和 OrbitControls，置于仅允许脚本的单个 srcdoc 沙箱，以 nonce 放行，default-src 和 connect-src 均为 none。创建 WebGLRenderer、PerspectiveCamera 与 OrbitControls，读得 REVISION=160、控制器 enabled=true、origin=null，页面请求事件为零，随后 dispose 并主动释放上下文。约 465 KiB 的探针包仅含该例使用的库代码。该检查未覆盖双层正式播放器、交互画面、长期资源泄漏或恶意导航。
- 代码运行样例仅人工核算。未安装执行镜像，未执行模型或学生代码，未写真实课程。未将上游路由、资源加载或历史状态演示算作新增类型端到端通过。
