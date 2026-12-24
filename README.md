# EduMind Agent

启智学伴：面向数据结构学习的个性化学习系统。

当前交付：**MVP 0.3 课程目录版**，范围依据 [PRD §0](docs/PRD.md) 与 [ADR-0007](docs/ADR/0007-curated-course-catalog.md)。从10节固定课程选择节点，阅读讲解/完整C示例、完成每节3道固定练习，查看进度与路径推荐；保留两个链表动画模板、预设数组 vs 链表演示及 Markdown/MP4/SRT 导出。核心学习流程无需 Provider key，模型调用为0。

`linear-course v0.1.0` 已由 Lee 实际审阅并签核具体摘要；[签核记录](docs/acceptance/mvp-0.3-catalog-human-signoff-20261003.json)与[受信发布清单](data/course_catalog/release-allowlist.json)独立保存。当前通过的是目录版阶段退出，见[退出报告](docs/acceptance/mvp-0.3-catalog-exit-20261003.md)；课程只在隔离测试库核验登记/撤回，尚未部署。

**动态生成、重解释、实时AI互动及动态辩论仍暂缓**；服务端默认 `catalog_only`，在构建模型依赖前拒绝动态入口。T033 保持 blocked，原模型质量/延迟成绩不变，目录静态性能不作为动态生成通过。固定题由服务端确定性计分，首次完整作答形成掌握度证据，重复练习有反馈但不刷掌握度；做完课程不等于已掌握。

**Phase 2 本地交付已通过独立验收，[任务账本](docs/tasks/phase-2.json)已归档。Phase 3 待规划。** 5217 提供已有课程、课堂与讲义，新课使用分步调度并由大纲按需选择操作练习。范围见 [PRD §9.1](docs/PRD.md#91-阶段路线图)，交接见 [执行日志](process_2.txt)。正式目录版仍默认使用 `catalog_only`。Phase 1.5 的收敛结论与证据见 [ADR0066](docs/ADR/0066-phase-1.5-contracted-closeout.md)。

开发从[根账本](task.json)、[PRD](docs/PRD.md)及[项目规则](AGENTS.md)开始。已有能力、限制和阶段历史按需查[验收入口](docs/acceptance/README.md)，退役文件查[恢复索引](docs/acceptance/ARCHIVE.md)。

## 后端

后端固定使用 Python 3.11，并由 `uv.lock` 固定依赖版本。首次安装依赖：

```bash
cd backend
uv sync --frozen --python 3.11 --all-groups
```

启动 API（健康检查不需要 Provider 凭据）：

```bash
cd backend
uv run --python 3.11 uvicorn app.main:app --host 127.0.0.1 --port 8000
curl http://127.0.0.1:8000/health
```

运行测试：

```bash
cd backend
uv run --python 3.11 pytest
```

## Web

首次安装并启动学习入口：

```bash
pnpm --dir web install --frozen-lockfile
pnpm --dir web dev
```

生产构建：

```bash
pnpm --dir web build
```

## Compose 开发启动

需要 Docker Compose（OrbStack 兼容）。项目名为 `edumind`。PostgreSQL 容器为 `edumind-postgres`，可选的 API 和 Web 容器分别为 `edumind-backend` 和 `edumind-web`。目录版启动、签核登记、Worker 和撤回步骤见[部署说明](docs/DEPLOYMENT.md)。首次启动目录版时准备私有环境文件。

```bash
cp .env.example .env
# 编辑 .env，替换 EDUMIND_POSTGRES_PASSWORD；目录版不填 Provider 凭据
EDUMIND_PRODUCT_MODE=catalog_only EDUMIND_PROVIDER_BASE_URL= \
EDUMIND_PROVIDER_API_KEY= EDUMIND_PROVIDER_MODEL= docker compose up --build -d
docker compose ps
curl --fail http://127.0.0.1:8000/health
curl --fail http://127.0.0.1:5173/
```

PostgreSQL 仅向宿主回环地址的 15432 端口开放，供独立动画 Worker 连接；API、Web 分别仅在回环地址暴露 8000、5173。端口可用 `EDUMIND_POSTGRES_PORT`、`EDUMIND_API_PORT`、`EDUMIND_WEB_PORT` 覆盖。Compose 会先等待数据库与 API 健康检查，API 启动时自动执行 `alembic upgrade head`。目录学习不需要 Provider 凭据。健康检查不证明课程已登记；API不会自动导入课程，须受信操作者在部署另行获授权后登记已签核版本。没有批准课程时目录为空，不能用自由生成补齐。

MVP 0.3 动画 Worker 是宿主机上的独立进程，需要可用的 Docker CLI、已拉取的固定 Manim 镜像和仅含本地数据库 URL 的私有 `.env.worker`（不要提交）。先创建可写媒体目录 `mkdir -p data/videos/cache/approved`；Compose 以只读方式把同一目录挂给 API，Worker 在宿主机写入经审核媒体。`.env.worker` 中将 `EDUMIND_DATABASE_URL` 指向 `127.0.0.1:15432/edumind_dev`，然后另开终端运行：

```bash
cd backend
uv run --env-file ../.env.worker python scripts/run_animation_worker.py
```

Worker 不接收 Provider 密钥；渲染时启动的固定 Manim 容器不挂 Docker socket、数据库或媒体库。只启动 API 而不启动 Worker 时，缓存命中仍可读，但新动画 Job 会保持排队。Worker 重启先回收过期租约，最多自动尝试两次；取消或旧尝试的迟到结果不能重新发布。历史验证按[恢复索引](docs/acceptance/ARCHIVE.md)追溯。

仅保留用于历史动态开发的仓库示例配置使用 DeepSeek Responses API、`https://api.deepseek.com` 和 `deepseek-flash`；实际模型以服务端配置及验收记录为准，示例不代表该模型通过所有质量指标。API Key 只留在服务端 `.env`，不要提交或放入浏览器。支持的传输与安全边界见 [Provider 说明](docs/PROVIDERS.md)。

开发停止但保留数据卷：

```bash
docker compose down
```

不要使用 `docker compose down -v`，除非明确要删除本地开发数据。配置检查与重新构建：

```bash
docker compose config --quiet
docker compose build
```

## 5217 本地学习工作区

已恢复课程的单用户工作区使用 `edumind-postgres`、宿主 API 8197 和 Vite 5217。私有 `.env` 的 `EDUMIND_POSTGRES_DB` 指向 `edumind_catalog_p15_t127_reuse`，PostgreSQL 使用固定回环端口 15432。启动前确认学习库已恢复并升级至 0058，且已启用共用派发。私有 `.env` 使用 `EDUMIND_OM_SCHEDULER=step` 和 `EDUMIND_OM_ENABLE_PROCEDURAL_SKILL=1`。固定学习身份保存在 `tmp/local-dev/local-owner-id`。服务端 Provider 配置沿用该工作区的既有设置。

```bash
docker compose up -d --wait postgres
# 在两个终端分别运行
backend/.venv/bin/python scripts/run_local_workspace.py
EDUMIND_API_PROXY_TARGET=http://127.0.0.1:8197 pnpm --dir web dev --host 127.0.0.1 --port 5217 --strictPort
```

打开 [本地学习首页](http://127.0.0.1:5217/)。「课程」进入已保存课堂，课堂内可打开「课程讲义」。「课程生成记录」可打开历史未完成任务。按课程 ID 查询后台诊断见 [ADR0071](docs/ADR/0071-course-failure-diagnostics.md)。

## 本地数据备份与恢复

Compose 使用命名卷 `edumind_edumind_postgres_data` 保存 PostgreSQL 数据，动画媒体默认保存在宿主 `data/videos/cache`（可通过 `EDUMIND_MEDIA_CACHE_HOST_PATH` 改为绝对路径）。该目录须由 Worker 用户可写、API 可读；不要让 API 写入或直接公开为静态目录。日常重启使用
`docker compose restart`，或停止后重新 `docker compose up -d`；两者都会保留该卷。
在升级镜像或迁移前，建议先导出逻辑备份，并同时复制媒体缓存的 `approved/entries` 与 `approved/objects`（其余临时尝试目录不作为恢复数据）：

```bash
umask 077
docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > edumind-backup.dump
tar -C data/videos/cache -cf edumind-media-backup.tar approved/entries approved/objects
```

恢复到已启动的空数据库时，先核对容器内的 `POSTGRES_DB`。

```bash
docker compose exec -T postgres sh -c 'pg_restore --exit-on-error --single-transaction --no-owner --no-privileges -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < edumind-backup.dump
tar -C data/videos/cache -xf edumind-media-backup.tar
```

数据库和媒体须按同一时间点成对备份/恢复；恢复后核对 API owner 授权及 MP4/SRT 摘要。`docker compose down` 不会删除数据卷或宿主媒体；`docker compose down -v` 会删除数据库卷，只应在明确放弃本地数据后使用。当前 Compose 配置没有自动备份、跨主机复制或生产级灾备；备份文件可能包含学习数据，应保存在受保护位置且不得提交到 Git。

## 浏览器 E2E

首次运行先安装锁文件中的开发依赖和 Playwright 对应的 Chromium：

```bash
cd backend
uv sync --frozen --python 3.11 --all-groups
uv run playwright install chromium
cd ..
pnpm --dir web install --frozen-lockfile
```

随后用单个命令执行浏览器 E2E；命令会在 `127.0.0.1:4173` 临时启动 Vite，结束后自动停止：

```bash
pnpm --dir web e2e
```

这是历史动态流程的回归套件，不能替代目录版真实集成证据。干净 checkout 的目录版离线预检运行 `python3 scripts/check_catalog_workflow.py` 和 `python3 scripts/verify_catalog_release.py`，历史结果边界按[恢复索引](docs/acceptance/ARCHIVE.md)追溯。`verify_catalog_exit.py` 是依赖原 `.env` 和历史实验文件的冻结工作树审计器，不能作为干净 checkout 的检查入口。该历史套件使用浏览器路由级 mock API，稳定覆盖一句话开始、正式资源、课堂模式与多视角、练习、文件下载、Provider 故障、审核拒绝和 SSE 异常恢复，不会调用或计费真实 Provider。隔离 PostgreSQL 后端测试负责审核、owner、幂等和持久恢复。真实前后端集成需要另外运行 `web/tests/e2e/real_stage_flow.py`：先迁移隔离测试库、准备已审核的真实模板媒体缓存，再设置 `EDUMIND_TEST_DATABASE_URL` 和 `EDUMIND_DATABASE_URL` 指向该库，从 `backend/` 执行 `uv run python ../web/tests/e2e/real_stage_flow.py`。这条流程使用确定性 mock Provider，不能替代真实模型质量或首段 P95 验收；真实模型证据由 T033 单独记录。

数据库测试使用单独的 `edumind-test-postgres`，仅在测试期间启动。它绑定 15437，数据库写入临时文件系统，关闭时自动移除测试容器。5217 的学习库使用 15432。

```bash
docker run --detach --rm --name edumind-test-postgres --label edumind.test-only=catalog \
  --tmpfs /var/lib/postgresql/data --publish 127.0.0.1:15437:5432 \
  -e POSTGRES_USER=edumind_test -e POSTGRES_PASSWORD="$(openssl rand -hex 24)" \
  "$(docker compose config --images postgres)"
docker exec edumind-test-postgres pg_isready -h 127.0.0.1 -U edumind_test
backend/.venv/bin/python scripts/run_catalog_db_tests.py \
  --database edumind_catalog_p15_t020_local tests/test_course_runtime.py
docker stop edumind-test-postgres
```

测试入口验证容器标签、临时存储和回环绑定，再创建匹配测试套件要求的数据库。未设置测试库而跳过测试不算通过。历史试验入口和旧预算不提供新的执行授权。
