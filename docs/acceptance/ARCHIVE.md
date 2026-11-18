# 已退役验收包索引

## 退役批次导航

- 2026-11-17 T005：删除16个历史页面验收包内42文件及6份维护Markdown；未迁移运行代码。路径追加到[原T004恢复索引](../maintenance/acceptance-retirement-trials-20261116.json)，来源仍为 `787436a2c3a1b7806dada148c702374f771f536e`。使用原工具加 `--index docs/maintenance/acceptance-retirement-trials-20261116.json --path <原路径>` 恢复或核对。

- 2026-11-16 T004：集中退役60目录、15顶层文档及61个专属脚本/测试，共434文件；见本页末尾「T004 集中退役」。

- 2026-11-16：T102 九个旧过程包与专属消费者，共66文件；见本页末尾「T102 旧路线退役」。
- 2026-10-21：以下32包、346文件；原清单和恢复路径保持。

历史冻结文档里的旧路径按来源提交解释；通过本页或逐文件清单找回，不批量改写冻结文档。


以下32包已迁入`local-materials/acceptance-archive-20261021/snapshot/docs/acceptance/`，346个文件逐字节保留，未删除历史失败或改分。它们不是当前执行入口。来源提交：`a59038ccc73ed372e74139bdf14521ff8655d818`。

本地档案不随clone分发；可从已有Git历史离线恢复，不需要Provider或网络：

```bash
python3 scripts/manage_acceptance_archive.py restore
python3 scripts/manage_acceptance_archive.py check
```

恢复命令只写local-materials，不覆写现行源码或启动旧执行器。逐文件原路径、摘要及当前用途见[完整清单](../maintenance/acceptance-archive-20261021.json)。下列历史链接按来源提交查看；文件内的相对链接应按原提交解释。

## offline-c-t067

已归档：5文件，371,998字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/offline-c-t067)

## offline-c-t069

已归档：77文件，1,522,502字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/offline-c-t069)

## offline-c-toolchain-r02

已归档：10文件，50,068字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/offline-c-toolchain-r02)

## offline-c-toolchain-t067

已归档：4文件，110,202字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/offline-c-toolchain-t067)

## phase-1-a01-a02-targeted-fix-r01

已归档：7文件，17,875字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-a01-a02-targeted-fix-r01)

## phase-1-browser-evidence-r01

已归档：18文件，633,385字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-browser-evidence-r01)

## phase-1-failure-observation-v1

已归档：3文件，8,793字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-failure-observation-v1)

## phase-1-five-hour-a02-retest-r01

已归档：8文件，9,306字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-five-hour-a02-retest-r01)

## phase-1-five-hour-material-review-r01

已归档：10文件，138,790字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-five-hour-material-review-r01)

## phase-1-fixed-c-toolchain-amendment-r02

已归档：7文件，18,287字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-fixed-c-toolchain-amendment-r02)

## phase-1-formal-admission-proposal-r01

已归档：6文件，50,795字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-formal-admission-proposal-r01)

## phase-1-goal-scope-r01

已归档：6文件，9,999字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-goal-scope-r01)

## phase-1-integration

已归档：13文件，651,664字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-integration)

## phase-1-layered-review-design-r01

已归档：5文件，13,264字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-layered-review-design-r01)

## phase-1-layered-review-implementation

已归档：4文件，8,543字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-layered-review-implementation)

## phase-1-luna-v49-admission-r01

已归档：13文件，2,110,332字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-luna-v49-admission-r01)

## phase-1-plan-boundary-results-r01

已归档：21文件，432,011字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-plan-boundary-results-r01)

## phase-1-plan-check-r01

已归档：9文件，143,098字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-plan-check-r01)

## phase-1-plan-evidence-r01

已归档：5文件，6,803字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-plan-evidence-r01)

## phase-1-plan-rebuild-r01

已归档：10文件，70,933字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-plan-rebuild-r01)

## phase-1-plan-repair-audit-r01

已归档：5文件，19,742字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-plan-repair-audit-r01)

## phase-1-review-binding-preparation-t070

已归档：58文件，894,411字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-review-binding-preparation-t070)

## phase-1-review-history-r01

已归档：4文件，6,356字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-review-history-r01)

## phase-1-review-retrospective-20261017

已归档：8文件，82,335字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-review-retrospective-20261017)

## phase-1-review-taxonomy-audit-v1

已归档：2文件，7,924字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-review-taxonomy-audit-v1)

## phase-1-schema-observation-v1

已归档：2文件，6,796字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-schema-observation-v1)

## phase-1-shared-budget-r01

已归档：9文件，60,033字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-shared-budget-r01)

## phase-1-t040-claim-review-prototype

已归档：3文件，9,770字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-t040-claim-review-prototype)

## phase-1-t040-derived-budget-kernel

已归档：2文件，6,229字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-t040-derived-budget-kernel)

## phase-1-t040-derived-budget-proposal

已归档：2文件，2,918字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-t040-derived-budget-proposal)

## phase-1-teaching-binding-design-r01

已归档：5文件，7,608字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-teaching-binding-design-r01)

## phase-1-teaching-binding-implementation

已归档：5文件，8,595字节。当前回归/import依赖图未引用该包名称；作为历史证据保留，不作为当前质量资格。
[来源提交中的原目录](https://github.com/LeeApir/EduMind-Agent/tree/a59038ccc73ed372e74139bdf14521ff8655d818/docs/acceptance/phase-1-teaching-binding-implementation)


浅克隆若没有来源Git对象，需另行取得准确历史或由维护者提供本地档案；恢复工具不会自动联网取历史。

## T102 旧路线退役（2026-11-16）

按 ADR0066 停止路线及用户清理指令，以下九包从当前代码树退役，旧失败不改判。保留 `phase-1.5-manual-bc-redesign-t102` 的最终设计与独立复核、共享引擎和有效回归。不是删除 Git 历史。

来源提交：`3e1e37e28d658d4d3a6aa27fb49abcc4f2807946`。完整逐文件路径、大小、SHA-256 和九个配套脚本/测试见[恢复清单](../maintenance/acceptance-retirement-t102-20261116.json)。本批共66文件，8,665,590字节；不自动复制到本地档案。

- [phase-1.5-isolated-blockers-t102](https://github.com/LeeApir/EduMind-Agent/tree/3e1e37e28d658d4d3a6aa27fb49abcc4f2807946/docs/acceptance/phase-1.5-isolated-blockers-t102)
- [phase-1.5-manual-bc-contract-diff-t102](https://github.com/LeeApir/EduMind-Agent/tree/3e1e37e28d658d4d3a6aa27fb49abcc4f2807946/docs/acceptance/phase-1.5-manual-bc-contract-diff-t102)
- [phase-1.5-manual-bc-exploration-t102](https://github.com/LeeApir/EduMind-Agent/tree/3e1e37e28d658d4d3a6aa27fb49abcc4f2807946/docs/acceptance/phase-1.5-manual-bc-exploration-t102)
- [phase-1.5-manual-bc-offline-t102](https://github.com/LeeApir/EduMind-Agent/tree/3e1e37e28d658d4d3a6aa27fb49abcc4f2807946/docs/acceptance/phase-1.5-manual-bc-offline-t102)
- [phase-1.5-manual-bc-preparation-t102](https://github.com/LeeApir/EduMind-Agent/tree/3e1e37e28d658d4d3a6aa27fb49abcc4f2807946/docs/acceptance/phase-1.5-manual-bc-preparation-t102)
- [phase-1.5-reference-player-t102](https://github.com/LeeApir/EduMind-Agent/tree/3e1e37e28d658d4d3a6aa27fb49abcc4f2807946/docs/acceptance/phase-1.5-reference-player-t102)
- [phase-1.5-supervised-encrypted-t102](https://github.com/LeeApir/EduMind-Agent/tree/3e1e37e28d658d4d3a6aa27fb49abcc4f2807946/docs/acceptance/phase-1.5-supervised-encrypted-t102)
- [phase-1.5-teaching-experiment-preparation-t102](https://github.com/LeeApir/EduMind-Agent/tree/3e1e37e28d658d4d3a6aa27fb49abcc4f2807946/docs/acceptance/phase-1.5-teaching-experiment-preparation-t102)
- [phase-1.5-visible-migration-t102](https://github.com/LeeApir/EduMind-Agent/tree/3e1e37e28d658d4d3a6aa27fb49abcc4f2807946/docs/acceptance/phase-1.5-visible-migration-t102)

复用原恢复工具，旧批默认行为不变：

```bash
# 只读核对 Git 来源，无须恢复全包
python3 scripts/manage_acceptance_archive.py check-source --index docs/maintenance/acceptance-retirement-t102-20261116.json
# 按需恢复一个准确旧文件；省略 --path 则恢复本批全部文件
python3 scripts/manage_acceptance_archive.py restore --index docs/maintenance/acceptance-retirement-t102-20261116.json --path docs/acceptance/phase-1.5-manual-bc-offline-t102/BLOCKED.md
# 核对该恢复文件
python3 scripts/manage_acceptance_archive.py check --index docs/maintenance/acceptance-retirement-t102-20261116.json --path docs/acceptance/phase-1.5-manual-bc-offline-t102/BLOCKED.md
```

仅恢复到 Git 忽略的 `local-materials/acceptance-retired-t102-20261116/snapshot/`，不覆写工作源码、不执行历史脚本、不联网。浅克隆缺少准确来源对象时应明确报错，不自动拉取或使用替代版本。恢复脚本不提供恢复运行的授权。

## T004 集中退役（2026-11-16）

用户授权在T003清单基础上集中清理。本批退役60目录、15顶层历史文档、38个专属脚本及23个专属测试，共434文件、3,676,975字节。共享代码、后端回归、现存课程依赖、基础夹具和用户改动保留；66个复杂依赖候选本轮暂留，清理到此结束。

准确来源提交：`787436a2c3a1b7806dada148c702374f771f536e`（当前仅本地存在，不依赖远程链接恢复）。[逐文件路径、摘要与暂留理由](../maintenance/acceptance-retirement-trials-20261116.json)；[实际处置及验证](../maintenance/acceptance-retention-20261116.md)。原件和失败保留在Git；历史文件中的旧相对链接按该提交解释。

```bash
python3 scripts/manage_acceptance_archive.py check-source --index docs/maintenance/acceptance-retirement-trials-20261116.json
python3 scripts/manage_acceptance_archive.py restore --index docs/maintenance/acceptance-retirement-trials-20261116.json --path docs/acceptance/phase-1.5-data-model-t006/README.md
python3 scripts/manage_acceptance_archive.py check --index docs/maintenance/acceptance-retirement-trials-20261116.json --path docs/acceptance/phase-1.5-data-model-t006/README.md
```

只恢复到Git忽略的`local-materials/acceptance-retired-trials-20261116/snapshot/`，不覆写现行源码、不执行旧脚本或调用Provider。省略`--path`可恢复本批全部文件；日常开发不要求恢复。恢复历史文件不等于授权重新运行历史试验。

## T007 旧审核试验链退役（2026-11-18）

删除125文件（28脚本/测试、97材料），原失败与批准结论不变。恢复使用原工具：`python3 scripts/manage_acceptance_archive.py restore --index docs/maintenance/review-chain-retirement-20261118.json --path <原路径>`。新索引仅因本轮准确Git来源不同而独立保存，不新增报告；[逐文件来源](../maintenance/review-chain-retirement-20261118.json)。剩余兼容传输支持和其他路线的历史清单保留，清单旧路径按原提交解释，不表示授权重跑。

## T011 历史阶段文档（2026-11-18）

删除`docs/phase-1.5-task-plan.md`与`docs/compose-recovery.md`，原文追加到[既有恢复索引](../maintenance/acceptance-retirement-trials-20261116.json)，来源仍为787436a。使用原工具加`--index docs/maintenance/acceptance-retirement-trials-20261116.json --path <原路径>`恢复；旧ADR/账本里的链接按原提交解释，历史原件不改。

历史暂留：`PRD-limited-acceptance-20261020.md`为五小时/generation-mini旧执行清单摘要输入，保持原字节；`PRD-phase-1.5-draft.md`保留详细旅程/界面取舍；`phase-1.5-course-generation-direction.md`保留共享事实职责和目标—产物—证据细则，已有历史提示。三者均非当前任务入口，不恢复授权。
