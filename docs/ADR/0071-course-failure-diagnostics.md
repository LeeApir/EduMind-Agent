# ADR0071 新版调度失败诊断

2026-12-24 · T170。按用户确认的日志与数据库分离要求，沿用 [ADR0070](0070-course-step-scheduling.md) 的派发、重试和脱敏边界。

在 backend 目录，使用有权读取课程调度库的服务端环境，先按部署流程执行 Alembic 0058，再启动新版 Worker。开发者可运行以下只读命令，将占位符替换成课程 UUID。

```sh
python -m app.course_diagnostics <course_id>
```

- 先看 `branches` 的当前状态，再按 `failures` 的顺序查看事件。后台 `course_generation_jobs.usage` 日志按 `course_id` 筛选，`failure_id` 对应数据库事件，`attempt_id` 对应 `attempts` 中的具体尝试。旧记录缺少详情时只看已有证据。
- `prefetch_failed` 表示预取失败。同一尝试随后可能进入 `retry_wait` 或 `failed`。按尝试 ID 区分调用，事件条数不能用于计费。`retry_count` 为同一计划、幕次、步骤跨版本已安排的自动重试次数。`next_at` 为步骤最早允许时间，日志使用 Unix 毫秒 `retry_at_ms`。
- `error_code` 表示原始错误，`stop_reason` 解释本轮停止原因，如自动重试耗尽、格式纠正次数用尽、等待冷却或试验授权不足。后续手动恢复不会抹去前次停止记录。
- `om_run_failures` 与失败处理同事务写入，随任务删除。只有数据库的 `diagnostic` 保存校验器提供的字段、元素、行列、动作序号或讲义路径与偏移。无明确位置时留空。沿用既有学生端提示，不对外开放诊断查询。日志与诊断均不保存正文、源码、凭据、原始幂等键或模型响应。
- 迁移不回填旧失败。已有诊断时拒绝直接降级删除，避免丢失历史。
