# 5218 停发启动与恢复

运行目录使用已汇合、已验证的本机工作树。配置与共享文件放在本机持久私有目录。重启无需原临时启动器。

私有目录权限为 `0700`，启动配置权限为 `0600`。配置字段如下。

| 字段 | 内容 |
| --- | --- |
| `database_url` | 原库既有 PostgreSQL 连接，限定 `127.0.0.1:15438/edumind_demo_5218` |
| `anchor_owner` | 原站本人正式账号 ID，用于确认数据库身份 |
| `revision` | 含此启动入口的已审核运行提交，使用完整 SHA |
| `shared_sha256` | 已核对的 `shared/index.json` 和四份公开投影的文件名及 SHA-256 |

`shared/` 可以从 T205 私有归档复制，后台只返回其中经过校验的公开投影。原 Vite 发行组件仍从本机既有发行目录读取四份带发行摘要的副本，保留共享测验本地判分。切换前应分别核对两份来源。配置及原始活动库均不纳入 Git。

两条命令在相同工作树执行，分别管理进程。前端代理保留请求的 Host。启动时不加载后端或 Vite 的本地环境文件。

```sh
backend/.venv/bin/python scripts/run_daily_5218.py /absolute/private/daily.json
backend/.venv/bin/python scripts/run_daily_5218.py /absolute/private/daily.json --web
```

后端 `/health` 仅检测进程，`/ready` 核对现有目标库、Alembic 版本及本人账户，并报告共享投影状态。库缺失、连不上或身份不符时，私有 API 返回 `503 DATABASE_UNAVAILABLE`。原库恢复且校验通过后，重试原操作即可。启动器不会新建或迁移数据库，也不启动旧清理和模型任务。共享投影缺失时该独立入口返回 `503 SHARED_RESOURCES_UNAVAILABLE`，私有课程继续可用。

`--status` 只读查询本人内部设置和以北京时间记月的已结算用量，另列仍在途的预约和跨月未决。服务商账单为空代表此处没有服务商账单。设置存为本人文件，默认停发。用 `--stop` 持久保存本人停发状态。偏好和目录确认均不签发外发许可。预算、提醒设置与用量可查看。历史缺少冻结价格的费用以空值表示。预算原子拦截和提示触发由后续派发接线消费，当前入口保持零模型出站。

按设置决策 66，日常启动器不再启动官方核价进程。可在账号服务配置本地参考单价 `EDUMIND_LOCAL_MODEL_PRICES`，条目按 `provider_type`、规范 `base_url`、`protocol` 和 `model_id` 精确匹配，使用 `currency`、`input_micros_per_million` 和 `output_micros_per_million`。只有单价和两项 Token 已知时才估算，估算只用于用量展示。停发启动器中的旧本机状态只供回退诊断。

回退先停止新进程，再使用经隔离验证、兼容当前 Alembic 版本且禁用旧清理的停发运行提交。任何版本不匹配先保持停发，不回写归档到原卷。

隔离环境另加 `--rehearsal`，使用 5297/8207 与 15437 的 A 线独立库。专项测试如下。

```sh
PYTHONPATH="$PWD" backend/.venv/bin/python scripts/run_catalog_db_tests.py \
  --database edumind_catalog_p15_t020_fa_t209b tests/test_daily_5218.py
```

## 独立派发进程

默认启动保持停发。在核定账号和运行环境后，API 启动命令可显式增加
`--enable-account-dispatch`。该模式要求账号密钥加密配置及已核实的能力目录。
入口负责启动及回收同一版本的独立 Python worker。API 和共享读取始终受原有回环审计保护。
Worker 不监听端口，连接测试和课程任务只从 PostgreSQL 领取。连接测试 POST 返回原操作回执，
若还未得到结果，通过同一操作 ID 查询。API 进程不执行该请求，重启也不会重发已领取的请求。

去掉启用选项重启即可恢复只读派发模式，`--stop` 可持久暂停指定本人账号。
两种停发方式均保留课程、作答和历史回执。`--rehearsal` 使用隔离库与隔离端口，
保留 worker 回环限制。实际模型验证和原站切换另行授权。
