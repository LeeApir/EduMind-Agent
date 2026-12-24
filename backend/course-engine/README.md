# 课程生成引擎

后端镜像内置 Node 22.22.0 和 OpenMAIC 官方发布包 `@openmaic/generation@0.3.28`。`package-lock.json` 锁定发布包的 SHA-512 完整性摘要和全部传递依赖。发布包的 `templates`、`snippets`、`prompts-pbl` 和 MIT `LICENSE` 共 41 个文件，已与上游提交 `959909c5e20f22c85b759312b29d53135a0c59c6` 逐字节核对。[上游模板和许可](https://github.com/THU-MAIC/OpenMAIC/tree/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation) · [官方发布包](https://www.npmjs.com/package/@openmaic/generation/v/0.3.28)

## 自研模块命名

EduMind 在 T097 统一了课程生成与课堂播放的内部命名。

| 职责 | 当前代码入口 |
| --- | --- |
| 场景生成子进程 | `backend/course-engine/engine.mjs`（本地私有包 `edumind-course-engine`） |
| 子进程通信 | `backend/app/services/course_engine.py` |
| 课程生成任务 | `backend/app/api/course_generation_jobs.py`、`backend/app/services/course_generation_jobs.py`、`backend/app/models/course_generation_job.py` |
| 场景准入与课堂保存 | `backend/app/services/generated_classrooms.py` |
| 任务前端与课堂播放 | `web/src/api/courseGenerationJobs.ts`、`web/src/components/ProgressiveClassroom.vue`、`web/src/components/CourseClassroomPlayer.vue` |
| 播放器控件与页面辅助 | `web/src/components/classroom-*` |
| 测试课程目录 | `scripts/generated_course_catalog.py` |

兼容标识沿用现行契约，包括 `/api/om-course-jobs`、`om_classroom`、`om_classroom_title`、`om_generation_available`、既有 `EDUMIND_OM_*` 配置及数据库表列、迁移、错误码和 OpenAPI schema 名称。历史课程、进度、课件格式及课程 URL 共用同一读取与播放链路。OpenMAIC 原版资产、依赖包、模板、图元和动作协议、许可证及导入工具的来源标识继续可追溯。

从 EduMind 仓库根目录构建并执行原版模板加载检查。

```sh
docker build --tag edumind-backend-course ./backend
docker run --rm --network none --read-only --entrypoint node edumind-backend-course course-engine/engine.mjs check
```

检查通过时输出 Node 版本、生成包版本、模板来源提交和成功加载的模板 ID。模板和片段从引擎同级的 [prompts](prompts/README.md) 加载。依赖由 npm 安装。

OM 0.3.28 的生成函数通过 dist/prompts/index.js 导入 loader.js，未传递目录。prompt-loader.mjs 先加载上游 loader，再用 Node registerHooks 仅将这个导入指向本地适配模块。动态导入生成包并核对绑定后立即注销钩子。适配模块把固定目录传给原版 buildPrompt 等函数，不改写源码。自研模板可直接导入该模块的 buildPrompt 并传入独立 ID。

升级时在 course-engine 执行 `node engine.mjs check`、`node prompt-check.mjs`、`node --test engine.test.mjs`。第二项在隔离副本验证每个生成环节的 system/user 标记、测验公共片段、独立 ID 和缺文件失败，并用未标记请求模拟回退。若报绑定错误，检查上游模块路径与导出。若报 bypass，按输出的模板 ID 检查对应调用。

## 按大纲生成整课

固定提交 [OpenMAIC 959909c5](https://github.com/THU-MAIC/OpenMAIC/blob/959909c5e20f22c85b759312b29d53135a0c59c6/lib/server/generation/run/engine.ts) 的课堂入口由生成任务先出大纲，再按大纲项生成内容和动作，组装场景并保存。生成动作时把全课标题、幕次和上一幕讲稿传给原版模板。内置引擎沿用这条主链路，在当前幕失败时停止并保留已准入的前序场景。

`node course-engine/engine.mjs generate` 使用 UTF-8 JSON Lines。

- 发送 `{"type":"generate","goal":"学习目标","stageId":"课程标识"}`。大纲模型回调成功后输出 `plan`，包含课名、授课语言和按原顺序排列的场景摘要。
- 按序处理 `model_request` 的 `system`、`user`，回复 `{"type":"model_response","stage":"对应阶段","sceneOrder":1,"text":"模型文本"}`。大纲回调的 `sceneOrder` 为 `null`。每幕有 `scene-content` 和 `scene-actions` 两次回调。
- 每幕组装后输出绑定大纲 ID、幕次、类型和课程 ID 的 `scene`。最后输出 `result` 和 `sceneCount`，调用方确认完整数量后再保存整课。
- 播放器支持幻灯片、测验、仿真（`simulation`）、图解（`diagram`）、代码练习（`code`）和教学游戏（`game`）。代码练习在浏览器运行 Python 或 JavaScript，已保存的 C 头插示例沿用原状态演示。游戏沿用原版模板，经准入后在双层沙箱播放内联 HTML，进度随当前实例清理。
- 大纲预检遇到缺少有效挑战描述的游戏、项目式学习（`pbl`）等无法播放的场景时，`plan.issues` 会列出对应幕次和缺失能力。引擎随后输出 `unsupported_scene_type` 错误（`stage: "outline"`、`sceneOrder: null`），以非零状态退出，不生成任何场景。

固定回放覆盖 1、2、4 幕，分别实际执行 3、5、9 次回调。脚本从原版动作提示词提取运行时元素 ID，以验证高亮绑定和下一幕的讲稿上下文。

```sh
docker run --rm --network none --read-only --entrypoint node edumind-backend-course --test course-engine/engine.test.mjs
```

## 导入并打开私有课堂

生成请求的 `stageId` 使用课程 UUID。离线导入文件使用 `type: "result"`、`courseTitle`、`languageDirective`、`outlines` 和 `scenes`。其中 `outlines` 来自 `plan.outlines`，`scenes` 汇集每条 `scene` 消息的场景。历史单幕文件仍可用 `scene` 导入。随后在已迁移的后端环境中绑定到现有学生账号。

```sh
cd backend
uv run python -m scripts.import_om_classroom --owner-id "$student_id" --course-id "$course_id" --goal "$goal" result.json
```

命令输出 `/courses/:courseId/classroom`。同一账号刷新或从学习记录打开该链接时，播放器会从数据库读取对应的课件并播放讲稿和动作。重复导入同一产物会保留原记录。私有课堂的幻灯片支持文本、形状、线条、公式、内联图片、字幕、聚焦和激光动作。测验播放讲稿和本地自测。页面资源限定在当前课件和随前端打包的播放器内。

## 个人生成任务

本地开发后端在显式设置 `EDUMIND_PRODUCT_MODE=dynamic` 和 `EDUMIND_OM_GENERATION_DEV=1` 时受理新任务。目录模式可读取已有的私有结果。服务端 Gateway 接收原版大纲、课件和动作提示词，子进程只收发目标、提示词及模型文本。

- `POST /api/om-course-jobs` 使用当前会话、`X-CSRF-Token`、`Idempotency-Key` 和 `{"goal":"学习目标"}`。首次提交返回 `202`，同键同目标返回原任务及 `200`，同键不同目标返回 `409`。
- `GET /api/om-course-jobs/:courseId` 返回当前身份自己的目标、任务 ID、状态、阶段和错误码。新任务返回原大纲顺序、当前幕、已完成幕数、已占用请求额度和模型报告的用量。提交响应的 `Location` 指向这一地址。
- `GET /api/om-course-jobs/:courseId/classroom` 返回同一持久状态中的 `job` 和 `classroom`。大纲前课件为 null，大纲后包含完整 `outlines` 与按顺序通过准入并提交的 `scenes` 前缀（可为空）。任务成功后返回同一课程的完整已发布产物。接口仅当前课程所有者可读，响应 no-store，重复读取不会生成内容。
- 生成请求出站前持久记录在途状态，成功返回后清除。已确认无在途请求的中断可在既有预算内续做，最后一幕已经保存时可以直接完成发布。历史状态未知或请求结果不确定时继续隔离。执行租约用于拒绝过期执行者的迟到写入。
- 所有大纲项通过准入后，整课产物与 `succeeded` 在同一事务保存。失败时持久保留已完成幕，并显示停止位置。服务重启后会将运行期已过的任务收为中断。

每门课默认最多 25 次请求、800 KiB 提示词和 900 秒。可通过 `EDUMIND_OM_MAX_MODEL_CALLS` 和 `EDUMIND_OM_MAX_PROMPT_BYTES` 下调本机进程的单课额度。每次出站前先持久化额度占用，每次最多 4,096 输出 token，关闭自动重试。对未返回用量的调用，进度只记录已占用额度，模型用量统计另带已报告次数。

真实验收按当批授权的课程目标、额度和停止条件执行。T063、T069 的真实试验失败及原额度见根账本 `retired_tasks`，后续完整课程验证见 T084–T086。旧生成链退役由 T111–T114、T065 完成交付并交 T066 独立复验，后续规划见 T097–T110。

受控回归通过测试替身替换服务端 Gateway 的 Provider 适配器，模型响应驱动实际 Node 子进程。本地运行这些测试前，在 `backend/course-engine` 执行 `npm ci --omit=dev --ignore-scripts`。

开发入口从「学习首页」输入目标并点击「生成我的课程」，立即进入 `/courses/:courseId/classroom`。旧大纲地址仍可打开同一课堂。大纲返回后目录展示全部计划幕次；首幕准入保存后即可播放，后续追加期间保留正在播放的课件。失败提示保留已就绪内容，并在预算及中断结果允许时提供同 ID 续做。刷新和从首页「再次打开」恢复该身份、课程及任务对应的幕次，该幕讲解可重新播放。目录模式提供「保存学习目标」。

## 本地测试课程目录

常驻 5217 的 `/catalog` 展示已有共享示范课和显式登记的 OM 课件。用已保存的私有课程 JSON 注册测试预览。命令从仓库根目录运行，教学验收状态可选 `pending`、`passed` 或 `teaching_failed`。

```sh
PYTHONPATH=backend:. backend/.venv/bin/python -m scripts.generated_course_catalog \
  --review teaching_failed /path/to/saved-course.json
```

登记命令复用课件准入，只保存课件与验收标签到本机 `data/test-courses/`。重新打开目录即可按原课程 ID 播放。历史课程的本地只读验收入口为 `scripts/run_head_course_goal_dev.py --profile live-reuse --verify-classroom catalog-only`。旧生成开发 profiles 已退役。旧课的读取、停止、练习、反馈、历史证据校验，以及数据库模型和迁移继续兼容。旧调度器与模拟生成处理器只用于 `backend/tests/legacy_generation` 中的隔离测试构造，测试目录不进入后端镜像；历史请求摘要重建仍使用对应版本的原提示词。

### 离线请求对照

在 backend 执行以下命令。需要 T115 提交 32c65cdd 及其锁文件。baseline 从 Git 读取迁移前的四个引擎模块，读取安装包提示词。clean 使用当前引擎，negative 额外在临时目录给大纲加一个字符、验证首条差异并恢复复验。

```sh
export PYTHONPATH=.
baseline=$(mktemp)
.venv/bin/python course-engine/compare_requests.py baseline > "$baseline"
.venv/bin/python course-engine/compare_requests.py negative < "$baseline"
```

固定时间和随机序列仅预加载到回放子进程。头插法覆盖大纲、幻灯片、测验、代码及其动作。进程与线程覆盖大纲、图示、仿真及互动动作。两边复用课程任务的文本请求构造、默认 Responses 适配器和固定模型配置。MockTransport 捕获序列化后的完整 HTTP 正文，按调用顺序比较原始字节。课堂走 generate_text，无额外结构化 schema。测试不连接真实服务，不覆盖可选传输或故障重试。

### 重装与镜像复验

从仓库根运行 `bash backend/course-engine/check-install.sh`。需要可用的 backend/.venv、Node、npm、Docker 和构建期依赖下载。脚本导出 HEAD 的 backend 到临时目录，使用工作区 Dockerfile 和 prompt-check.mjs。测试前先提交待验证的引擎文件。

在同一副本先验证原版，再加入临时标记并重新执行 npm ci，比较两次安装的 generation 包。两轮分别执行 docker build --no-cache，构建时自检目录，随后以 --network none --read-only 运行镜像，无宿主卷。原版通过标准输入接收 T115 请求基线，标记版检查两门课的 HTTP 正文。构建日志中的 edumind-prompt-check-<pid>-marked 仅用于测试，不用于部署。脚本保留临时副本、同名前缀的 .baseline 和 .package、两份本地镜像供复核。

## 通用互动课件

生成前检查当前安装的模板与片段。规划请求在原用户消息后说明支持范围，保留目标和上游模板。完整大纲在首幕内容前预检，操作技能、游戏、三维和学生程序执行尚未开放。不能把算法演示计作运行。

原生 HTML 在服务端只作数据。widget_html/v1 使用 inline-v1 资源集和分类型消息协议。保存原件、内容摘要、配置、目标与内联事件摘要，读取端单独生成沙箱文档。两层仅允许脚本，教师消息另验挂载实例、顺序和已准入动作。切换挂载后旧实例失效。浏览器沙箱不提供脚本 CPU 和内存硬限额。旧头插、数据图解、数据仿真及 simulation_html 沿用对应格式。

新图解在 OM 后处理前保留去围栏的 HTML，使用原始 SVG 布局和内联交互。课程计划的 `diagram_profile` 绑定模板与补充约束的摘要。续做时校验摘要，缺少该字段的历史计划仍走原数据版。图解需提供唯一的 widget-config、连通的节点与边、完整展示顺序和实际目标。教师状态用节点 ID 映射布尔可见性。恢复讲稿时重新应用此前的展示和状态，临时批注与学生点击不写入书签。

在已构建 web 的环境，从仓库根目录执行 `backend/.venv/bin/python web/tests/e2e/progressive_classroom.py --diagrams --output /tmp/edumind-diagrams`，使用隔离 PostgreSQL 和固定响应核对两种布局、错误续做、教师动作、断网点击及重开。静态检查不能保证任意生成脚本的教学行为正确。

## 操作练习

首页只收学习目标。服务端设置 `EDUMIND_OM_ENABLE_PROCEDURAL_SKILL=1` 且启用新版
分步调度时，新课从 requirements-to-outlines 根据教学需要选择操作练习，和其他场景
共用同一份大纲。操作幕使用 procedural-skill-content 及 interactive-actions。
显式 `task_engine_mode` 任务使用 task-engine-outlines。职业大纲的两个原件来自固定提交 959909c5 的
`lib/prompts/templates/task-engine-outlines/`，SHA-256：

- system.md `50daa6985473d7a673a19e4260fb8dcc8619bfb76638071cd1d8c809f739131c`
- user.md `0a1db1973ef2ada66e06f40eaf56e087fb792c32dcf23696ed512348f6629810`

`node engine.mjs check --task-engine` 额外自检这两类模板。新版分步调度按已保存大纲生成，
续做复用原课程和大纲。旧调度和兼容限额任务沿用各自策略。
