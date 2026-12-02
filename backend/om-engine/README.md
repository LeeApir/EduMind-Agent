# 内置 OpenMAIC 生成引擎

后端镜像内置 Node 22.22.0 和 OpenMAIC 官方发布包 `@openmaic/generation@0.3.28`。`package-lock.json` 锁定发布包的 SHA-512 完整性摘要和全部传递依赖。发布包的 `templates`、`snippets`、`prompts-pbl` 和 MIT `LICENSE` 共 41 个文件，已与上游提交 `959909c5e20f22c85b759312b29d53135a0c59c6` 逐字节核对。[上游模板和许可](https://github.com/THU-MAIC/OpenMAIC/tree/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation) · [官方发布包](https://www.npmjs.com/package/@openmaic/generation/v/0.3.28)

从 EduMind 仓库根目录构建并执行原版模板加载检查。

```sh
docker build --tag edumind-backend-om ./backend
docker run --rm --network none --read-only --entrypoint node edumind-backend-om om-engine/engine.mjs check
```

检查通过时输出 Node 版本、生成包版本、模板来源提交和成功加载的模板 ID。容器直接从安装目录读取模板、片段和依赖。

## 离线生成一幕

`node om-engine/engine.mjs generate` 每个进程接受一个请求。调用方以 UTF-8 JSON Lines 写入标准输入，并从标准输出读取消息。

- 发送 `{"type":"generate","goal":"学习目标","stageId":"课程标识"}`。引擎读取原版大纲，选择第一张幻灯片，用同一大纲和生成的画面编排讲稿及动作。
- 收到 `model_request` 后，用其中的 `system` 和 `user` 获取响应。阶段依次为 `outline`、`scene-content`、`scene-actions`。回复 `{"type":"model_response","stage":"对应阶段","text":"模型文本"}`，或发送同阶段的 `model_error`。
- 成功时收到一条 `result`，包含课名、授课语言、大纲及 OM 场景。画面位于 `scene.content.canvas`，讲稿和动作按播放顺序位于 `scene.actions`。失败时收到带有阶段和错误码的 `error`，进程以状态码 1 退出。

固定回放从同一个子进程入口运行。脚本仅用动作提示词里的运行时元素 ID 绑定固定授课动作，验证它们指向组装后画面中的对应元素。

```sh
docker run --rm --network none --read-only --entrypoint node edumind-backend-om --test om-engine/engine.test.mjs
```

## 导入并打开私有课堂

生成请求的 `stageId` 使用课程 UUID。保存进程输出的最终 `result` JSON，随后在已迁移的后端环境中绑定到现有学生账号。

```sh
cd backend
uv run python -m scripts.import_om_classroom --owner-id "$student_id" --course-id "$course_id" --goal "$goal" result.json
```

命令输出 `/courses/:courseId/classroom`。同一账号刷新或从学习记录打开该链接时，播放器会从数据库读取对应的课件并播放讲稿和动作。重复导入同一产物会保留原记录。私有单幕支持文本、形状、线条、公式、内联图片和字幕、聚焦、激光动作。页面资源限定在当前课件和随前端打包的播放器内。

## 个人生成任务

本地开发后端在显式设置 `EDUMIND_PRODUCT_MODE=dynamic` 和 `EDUMIND_OM_GENERATION_DEV=1` 时受理新任务。目录模式可读取已有的私有结果。服务端 Gateway 接收原版大纲、课件和动作提示词，子进程只收发目标、提示词及模型文本。

- `POST /api/om-course-jobs` 使用当前会话、`X-CSRF-Token`、`Idempotency-Key` 和 `{"goal":"学习目标"}`。首次提交返回 `202`，同键同目标返回原任务及 `200`，同键不同目标返回 `409`。
- `GET /api/om-course-jobs/:courseId` 返回当前身份自己的目标、任务 ID、状态、阶段和错误码。提交响应的 `Location` 指向这一地址。
- 状态到达 `succeeded` 后，同一个课程 ID 可直接打开课堂。处理失败或中断时显示 `failed`。服务重启后会将运行期已过的任务收为中断。

受控回归通过测试替身替换服务端 Gateway 的 Provider 适配器，模型响应驱动实际 Node 子进程。本地运行这些测试前，在 `backend/om-engine` 执行 `npm ci --omit=dev --ignore-scripts`。

开发入口从「学习首页」输入目标并点击「生成我的课程」。大纲地址为 `/courses/:courseId/outline`，刷新会重新读取该课程的任务状态。成功后点击「进入课堂」，回到首页可用「再次打开」或个人课程卡继续。目录模式提供「保存学习目标」。

## 本地测试课程目录

常驻 5217 的 `/catalog` 展示已有共享示范课和显式登记的 OM 课件。用已保存的私有课程 JSON 注册测试预览。命令从仓库根目录运行，教学验收状态可选 `pending`、`passed` 或 `teaching_failed`。

```sh
PYTHONPATH=backend:. backend/.venv/bin/python -m scripts.om_test_courses \
  --review teaching_failed /path/to/saved-course.json
```

登记命令复用课件准入，只保存课件与验收标签到本机 `data/test-courses/`。重新打开目录即可按原课程 ID 播放。此功能由 `scripts/run_head_course_goal_dev.py --profile live-reuse` 启用。
