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
