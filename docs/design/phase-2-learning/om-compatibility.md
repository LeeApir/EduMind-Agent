# OpenMAIC 整课兼容性盘点

第一阶段，2026-12-03。上游固定为 `959909c5e20f22c85b759312b29d53135a0c59c6`，EduMind 基线为 `d33b14e`，生成包为 `@openmaic/generation@0.3.28`。原版提示词与播放器的支持范围分别核对。播放器有渲染分支、旧示范能打开、固定响应端到端通过、真实模型整课成功是四种不同的证据。

## 证据与判据

- 固定上游从目标和可选材料生成大纲，再按场景分派内容，使用上幕讲稿及全课标题生成动作，组装并保存。上游支持准备材料、角色和媒体，也有场景失败后继续及按条件降级；当前 EduMind 在首个未承接的场景停止，按原序保存已准入前缀，整份大纲通过后才开放同一课程 ID。[上游生成运行器](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/engine.ts) · [上游大纲降级](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation/src/outline-generator.ts#L208) · [EduMind 引擎](../../../backend/om-engine/engine.mjs) · [持久任务](../../../backend/app/services/om_course_jobs.py)
- 表里的「端到端已验证」限所列样例。T068 固定响应走实际 Vue、FastAPI、PostgreSQL 和 Node，三幕按 `slide → quiz → slide` 保存并从头播放到最后，刷新和首页重开通过。Node 另有 1、2、4 幕回放。T069 真实模型请求 7 次，保存前三幕，第 4 幕在内容出站前停止。一幕历史真生成与旧示范播放只作为各自范围的证据。完整真实多幕课程仍待验证。[引擎回归](../../../backend/om-engine/engine.test.mjs) · [持久任务回归](../../../backend/tests/test_om_course_jobs.py) · [旧示范浏览器回归](../../../web/tests/e2e/t131_classroom.py) · [T068、T069 账本](../../../task.json)
- Vue 按课程 ID 读入 `OmClassroom`，检查新课与大纲的身份、类型、顺序，再注入已有独立播放器。新生成课的内嵌播放器使用独立原点和 CSP，仅放行打包脚本及内联图片与字体。当前清空 `agents` 和 `mediaIndex`。旧示范使用预先导出的专用文档。后端的元素、动作和场景白名单是新课重开的前一道门槛。[后端课件契约](../../../backend/app/contracts/free_course.openapi.json) · [准入](../../../backend/app/services/om_classrooms.py) · [Vue 读取](../../../web/src/api/freeCourses.ts) · [Vue 注入](../../../web/src/components/OmClassroomPlayer.vue)
- 上游源只使用固定提交。场景和控件取自大纲与 DSL，元素取自画布类型与渲染分派，动作以 DSL 和独立播放器执行器交叉核对。[大纲定义](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation/src/outline-types.ts#L69) · [场景生成器](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation/src/scene-generator.ts) · [场景 DSL](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/dsl/src/stage.ts#L22) · [元素 DSL](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/dsl/src/slides.ts#L862) · [渲染分派](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/renderer/src/SlideElement.tsx#L105) · [动作 DSL](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/dsl/src/action.ts#L235) · [独立播放器执行器](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/standalone-player/playback/sequencer.ts#L140)
- 本轮重新核对 41 个打包提示词、片段、项目提示词和许可文件，均与固定提交字节一致。Node 固定响应 9 项通过，并重跑了三幕课堂、互动第 2 幕和预算第 4 幕的浏览器回放。数目随大纲变化。当前幻灯片和测验各需一次内容和一次动作回调，其他类型的调用量以后续实现实测为准。[模板与回放说明](../../../backend/om-engine/README.md)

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
| `interactive/procedural-skill` 操作技能 | 固定 DSL 列为第六种，生成器另有 `allowProceduralSkill` 开关；大纲模板的常规子类型清单为五种 | 同互动缺口 | 同互动缺口 | 另需验证步骤和操作状态 | **建议延期**。现有上游开关与降级行为待用户决定 |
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
| 联网研究、教学材料导入和资源解析 | 上游有可选研究及材料步骤；本地此链仅接教学目标 | 无研究引用或教学材料资源绑定 | 无教学材料入口；[已有 OM 课件可离线另行导入](../../../backend/om-engine/README.md) | 无此链的在线资源加载验证 | **建议延期，用户决定** |

代码控件的语言差异在两处都可追溯。类型声明列 Python、JavaScript、TypeScript、Java、C++，控件生成模板明确列前三种。T069 的 `c` 是真实模型在第 4 幕写出的原始大纲字段，课件生成尚未触发。独立播放器的互动 iframe 和项目简报是上游播放能力证据。[语言类型](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation/src/outline-types.ts#L33) · [代码控件原版提示词](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation/templates/code-content/system.md#L1) · [互动播放器](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/standalone-player/scenes/InteractiveScene.tsx#L14) · [项目简报](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/standalone-player/scenes/PblScene.tsx#L73)

原版大纲仍允许四类场景，并把编程概念、算法列为代码控件的适用场合。范围确认时需要一并决定大纲选中未支持能力时的行为，保留原始大纲及原版模板是这次规划的约束。[大纲原版提示词](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation/templates/requirements-to-outlines/system.md#L153)

## 任务与独立复验

| 任务 | 依赖 | 本阶段交付或待确认内容 |
| --- | --- | --- |
| T070 | T068 | 固定源码兼容表、证据与候选拆分，阶段结束交独立复验。T069 是失败证据 |
| T071 | T070 | 用户确认整课必需类型、互动语言与执行范围、可选能力和第二、第三阶段顺序 |
| T072 | T071 | 保留大纲互动子类型，确定未支持类型的显式处理 |
| T073、T074、T075 | T071 | 分别验证原生代码、表格、图表的生成、准入和重开 |
| T076 | T072 | 互动课件存储、浏览器隔离和消息边界 |
| T077、T078、T079 | T076 | 分别承接批准的互动代码、仿真、图解 |
| T080 | T077 | 验证互动代码基线上的教师控件动作 |

T072–T080 是供用户选择的候选。教师语音、材料、多角色及其他延期能力根据 T071 决定是否另拆。第二、第三阶段各有独立复验节点，阶段任务和验收依赖待用户确认后写入账本。复验时须从真实 Vue 路由逐幕核对同 ID、顺序、最后一幕、刷新和重开，并按媒体与动作的获准范围验证。任何真实 Provider 复验以本批明确授权为前提。[根任务账本](../../../task.json)
