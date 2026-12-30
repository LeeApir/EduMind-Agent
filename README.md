# EduMind Agent · 启智学伴

启智学伴是一个以数据结构为起点的 Web 学习系统。你可以从首页打开课程，听讲解、读讲义、做练习，再从错题和学习画像回到需要复习的知识点。启用模型后，输入学习目标即可生成新课，第一幕就绪后就能开始学习。

| 想做什么 | 从哪里开始 | 需要准备 |
| --- | --- | --- |
| 首次启动，体验已签核的固定课程 | [Compose 目录版](#compose-开发启动) · Web `5173`，API `8000` | Docker Compose，按部署说明登记课程，无需模型密钥 |
| 继续学习已有课程 | [本机日常站](#5218-本机日常站) · Web `5218`，API `8198` | 已配置的本机工作区，登录后可打开个人课程 |
| 参与开发 | [后端](#后端) · [Web](#web) · [浏览器 E2E](#浏览器-e2e) | Python 3.11、uv、Node.js、pnpm |

## 课堂与讲义

- **课堂**　[内置课程引擎](backend/course-engine/README.md)基于 OpenMAIC，按大纲组织幻灯片、测验和互动演示。引擎会根据学习目标选择适用的场景。
- **讲义**　在课堂打开「课程讲义」，阅读核心知识、详细案例、小结与思考及拓展阅读。讲义生成失败时可以单独重试，已完成的课堂仍可学习。
- **进度**　首页可在最近学习和共享课程之间切换。按名称搜索课程，给个人课程改名或移入文件夹。打开中断的课程可学习已完成的部分，符合恢复条件时可继续生成。

## 课后练习与学习分析

1. 打开课程的「课后练习」，完成基础测验并提交。查看逐题反馈和参考答案，需要时申请 AI 讲解或单题加练。
2. 从「错题本」按课程回看、重做或标记题目。也可以在课后练习中按知识点和偏好选择个性化练习。
3. 打开课程的「学习分析」，查看知识点等级、已评目标和原题依据。侧栏的「学习分析」提供全站概览、学习画像与学习记录。缺少证据的能力维度显示待评估。

**项目进度**　[Phase 3 单点学习首版](docs/tasks/phase-3.json)（脱敏摘要）已完成本地开发收尾，218 项完成，3 项延期。已交付指定历史课的画像补录和初评，其他历史课暂不批量补录。小规模真实用户测试、真实模型质量与吞吐等[发布指标](docs/PRD.md#十产品指标与发布标准)仍待验证。

[产品路线图](docs/PRD.md#91-阶段路线图) · [当前任务](task.json) · [贡献约定](AGENTS.md) · [执行日志](process_2.txt) · [验收记录](docs/acceptance/README.md) · [历史材料恢复索引](docs/acceptance/ARCHIVE.md)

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

默认目录版提供 10 节固定课程，每节包含讲解、C 示例和 3 道练习。首次完整作答计入掌握度，重复练习仍有反馈。课程版本见[签核记录](docs/acceptance/mvp-0.3-catalog-human-signoff-20261003.json)和[受信发布清单](data/course_catalog/release-allowlist.json)，验收范围见[目录版退出报告](docs/acceptance/mvp-0.3-catalog-exit-20261003.md)。

需要 Docker Compose（OrbStack 兼容）。项目名为 `edumind`。PostgreSQL 容器为 `edumind-postgres`，可选的 API 和 Web 容器分别为 `edumind-backend` 和 `edumind-web`。目录版启动、签核登记、Worker 和撤回步骤见[部署说明](docs/DEPLOYMENT.md)。首次启动目录版时准备私有环境文件。

```bash
test -e .env || cp .env.example .env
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

开发停止但保留数据卷：

```bash
docker compose down
```

不要使用 `docker compose down -v`，除非明确要删除本地开发数据。配置检查与重新构建：

```bash
docker compose config --quiet
docker compose build
```

## 5218 本机日常站

已配置日常站的用户可打开[学习首页](http://127.0.0.1:5218/)。访客可浏览共享课程。点击侧栏底部的「登录 / 注册」，注册会保留本次访客记录，登录已有账号只显示该账号的数据。勾选「保持登录」可在会话有效期内跨重启使用。

- **阅读与作答**　模型停发时仍可打开已有课堂、讲义、试卷和已发布的学习评价。
- **模型设置**　从侧栏齿轮进入[模型设置](http://127.0.0.1:5218/settings/models)，管理本人的提供方、API Key、模型及任务分配，查看用量和费用估算。保存连接不会自动发起测试。点击「测试连接」可能产生费用。
- **生成条件**　日常站初始停发。需启用独立派发进程，确认渠道支持相应能力，并取得本人对相应用途的授权。旧演示许可不自动沿用。具体规则见 [日常站运行设计](docs/ADR/0086-daily-5218.md) 和 [账号模型设置](docs/ADR/0087-account-model-settings.md)。

本机日常站由[专用启动器](scripts/run_daily_5218.py)核对版本、数据卷、库标识及共享课件。需另行准备私有运行配置，切勿将配置或加密密钥提交到仓库。首次体验可使用上方 Compose 目录版。旧 5217 工作区已独立归档停用，历史数据未合入 5218。

### 账号隔离复验

安装浏览器测试依赖并启动下文的临时 PostgreSQL 后，从仓库根目录运行以下命令。测试使用 5298 和 8208，覆盖注册、会话重启、换号及私有课程隔离。

```bash
backend/.venv/bin/python -B web/tests/e2e/account_workspace.py --library
```

旧身份绑定与切换演练见 [ADR0072 D](docs/ADR/0072-unified-accounts.md#d--绑定与切换顺序)。下方备份示例针对 Compose 目录版。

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

数据库测试使用单独的 `edumind-test-postgres`，仅在测试期间启动。它绑定 15437，数据库写入临时文件系统，关闭时自动移除测试容器。日常站使用独立数据卷，测试不得连接日常库。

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

### 学习分析隔离复验

登录后从侧栏进入「学习分析」。在「学习画像」选课，查看本课行为、能力依据和可用的审核评价。用「学习记录」打开课堂、讲义和原答，浏览器后退可回到筛选位置。个人课程统一从首页打开。私有完整课的第四项进入本课分析，正式共享课可从全站概览回到已保存的位置。

启动上文的临时 PostgreSQL 并安装 Chromium 测试依赖后，从仓库根目录运行：

```bash
backend/.venv/bin/python -B web/tests/e2e/learning_analytics.py
```

用例自动创建并迁移专用数据库，在 5298 / 8208 启动真实 Vue 与 API，使用固定模型响应。栈与银行家算法各完成一次测验和两次错题复习，核对课内分析、全站概览与学习记录；另验证共享教材续学、撤权和同浏览器换号。API 见 [OpenAPI](docs/api/openapi.yaml)。

第四批复验沿用同一入口，使用 5297 / 8207 和 15437 上的全新 A 线隔离库。

```bash
backend/.venv/bin/python -B web/tests/e2e/learning_analytics.py --profile
```

此模式在隔离进程注入两课的版本绑定、授权和固定网关，核对首卷后的画像与课程建议共用同一评价。额外写入五道固定练习，检查前四道保留旧评价、第五道更新，以及页面读取零新增结算。服务故障由浏览器拦截模拟。正式启动默认无评价出站配置，拓展需提供已审课程和目标的精确映射。
