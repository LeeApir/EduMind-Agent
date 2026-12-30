# 阶段任务归档

根目录 `task.json` 只保存当前活动阶段。本目录保存已结束阶段的最终账本，只读追溯，不得领取或更新任务。

旧执行日志已原样归档到 [process.txt](process.txt)。后续日志写入根目录的 [process_2.txt](../../process_2.txt)。

## 规则

- 阶段退出验收完成后才能归档。经批准的收尾决定明确暂缓的任务，保留原blocked及失败证据，不伪造完成；其余done任务须有完成提交。
- 将最终根 `task.json` 逐字节复制为 `docs/tasks/<phase>.json`。下一阶段未确认时，根账本暂存归档索引，`active_phase` 为空，执行和退役队列均为空。
- 历史更正只在 [当前执行日志](../../process_2.txt) 追加说明，不覆盖归档。后续恢复遗留能力须在新阶段建立任务并引用旧记录。
- 归档、根账本切换、规则与日志在同一治理提交中完成。未来阶段仅保留目标，正式进入后再细化。

## 当前索引

| 阶段 | 状态 | 账本 |
|---|---|---|
| MVP 0.1 | 已结束 | [mvp-0.1.json](mvp-0.1.json) |
| MVP 0.2 | 已结束，38项完成 | [mvp-0.2.json](mvp-0.2.json) |
| MVP 0.3 | 课程目录版退出，45 done、T033 blocked | [mvp-0.3.json](mvp-0.3.json) |
| Phase 1 | 收敛结束，89 done、2 blocked | [phase-1.json](phase-1.json) |
| Phase 1.5 | 收敛结束，141 done、13 blocked、4 todo | [phase-1.5.json](phase-1.5.json) |
| Phase 2 | 本地交付已验收，167 项完成，3 项退役 | [phase-2.json](phase-2.json) |
| Phase 3 | 单点学习首版本地开发收尾，218 项完成、3 项延期 | [脱敏任务摘要](phase-3.json) · [PRD 路线图](../PRD.md#91-阶段路线图) |

MVP 0.2快照与收尾提交 `f7cacc2` 中的根账本相同。MVP 0.3快照与提交 `30fcd4e1f9384359a72b451bb40243a2095691cf` 中的根账本逐字节相同，SHA256：`0edbd007af6313235f94caaa536b8d60c4084f1472cfdaee9e0a2a41c3791a4f`。完整46任务、原T033状态/结果/阻塞原因/完成标记均未改写。

课程目录版退出依据[ADR-0007](../ADR/0007-curated-course-catalog.md)和[退出报告](../acceptance/mvp-0.3-catalog-exit-20261003.md)。原动态质量/性能未通过的事实不因归档解除；历史Provider累计2033/2500不自动成为Phase 1预算。

Phase 1采用`PHASE-1-T001`起的独立编号和依赖图，从范围与验收冻结开始。Provider/BYOK、持久化队列、DSL与约30节点图谱是本阶段核心；新ADR和动态恢复门禁按[PRD §0.1](../PRD.md)执行。教学正文首token P95≤2秒仍是单列的非阻塞遗留优化。此次仅规划，无任务领取或功能实施。

2026-11-16：按 [ADR0066](../ADR/0066-phase-1.5-contracted-closeout.md) 归档 Phase 1.5。归档保留未执行的 todo，不要求伪造完成；本页较早的 Phase 1 规划描述为历史记录。最终旧根与归档 SHA-256：`fbd54c2ef856de6c25d090a55f917ddc4473fb0eff31c177245116e8e5291dc9`。

2026-12-24 归档的 Phase 2 账本与独立评审提交 `f87b6301` 的根账本逐字节一致，SHA-256 为 `c0e3ad2ff3af9151f86ed45c5644954aff4539b4f1603a1a4bf9e1b34cdf9747`。原样保留 T063、T069 的历史失败和已被替代的 T064 评审。验收范围及已知问题见[独立复验记录](../../process_2.txt#L1410)。

2026-12-30 完成 Phase 3 本地归档。此处提供只读脱敏摘要，省略本机操作记录、账号信息、机器路径、授权明细及私有提交引用。公开摘要的 SHA-256 为 `88af34db341f2178dfa50c1c9d1d92eeecbb619221a8e7485820b273005b3b23`。T053、T054 保留原决定。T203 只延期其余历史课的补录和初评。真实用户测试与正式发布仍需单独验收。
