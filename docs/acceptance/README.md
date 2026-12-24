# 验收资料入口

Phase 2 本地交付已通过独立复验，见[评审记录](../../process_2.txt#L1410)和[归档账本](../tasks/phase-2.json)。Phase 1.5 已按 ADR0066 收敛退出，**原开发质量、独立质量与性能没有通过**。当前任务以[根账本](../../task.json)为准，正式产品默认使用 `catalog_only`。

**后续开发不必通读本目录。** 从当前任务、PRD 对应范围和本页相关能力入口开始；只有修改涉及来源或旧缺陷时才查对应证据，不默认重跑旧批次。[保留清单与开发入口](../maintenance/acceptance-retention-20261116.md)记录处置：2026-11-16 T004退役60目录、15顶层历史文档及61个专属脚本/测试，剩余154目录和7个非缓存顶层文件。原候选中的66目录本轮保持不动；清空历史资料不作为重设计前置。

## 后续记录方式

统一遵守 [AGENTS.md 精简交付与验收规则](../../AGENTS.md#精简交付与验收2026-11-17用户明确要求)，本页只保留能力与证据导航。

## 打开四主题历史课程

在项目根目录执行。需要已启动并恢复学习数据的 `edumind-postgres`。日常入口见 [5217 本地学习工作区](../../README.md#5217-本地学习工作区)。

```sh
backend/.venv/bin/python scripts/run_head_course_goal_dev.py --profile live-reuse --start --open-courses
```

启动器打开一个带原访客身份的独立 Chromium，集中显示「学习记录」，并打开头插、栈、队列和二分查找四个准确 v2 课程标签。使用该窗口内的 [学习入口](http://127.0.0.1:5217/) 阅读和切换。课程来自专用库 `edumind_catalog_p15_t127_reuse`，会话沿用原访客的两小时期限。另一个浏览器的新访客无法读取这些私有课程。

API 和前端已运行时，仅重新打开课程窗口或续会话。

```sh
backend/.venv/bin/python scripts/run_head_course_goal_dev.py --profile live-reuse --open-courses
```

前三课采用 T127 的已验收版本，二分采用 T131 程序帧说明版。启动器按原版本及候选摘要核对，只新增登录会话，保留课程、原作答及停止记录，Provider 调用为 0。浏览器启动记录在 `/tmp/edumind-t127/browser.log`，关闭该课程浏览器会结束对应本机浏览进程。

<details>
<summary>已有能力、契约与历史依据（按需查阅，不是开发前置）</summary>

## 可复用成果

| 要了解什么 | 入口 |
| --- | --- |
| 阶段结束原因、缺口和保留范围 | [Phase 1.5 收敛交接](phase-1.5-t038-gap-review-t123/GAPS.md)、[ADR0066](../ADR/0066-phase-1.5-contracted-closeout.md)、[只读任务归档](../tasks/phase-1.5.json) |
| 四主题课程的已有能力 | [四主题共用流程](phase-1.5-shared-live-reuse-t127/RESULTS.md)、[二分查找程序帧](phase-1.5-binary-search-program-frames-t130/RESULTS.md) |
| 栈的目标选择、多场景与判卷 | [栈统一结果](phase-1.5-stack-boundaries-t138/RESULTS.md)；不同批次和版本的成绩不能合并 |
| 画像适配的实际局限 | [A/B 课程及对照](phase-1.5-stack-profile-pair-t132/RESULTS.md)：两课合格，最后跨批对照仅 1/3，不通过 |
| 私有课程与兼容能力 | [四主题封存回放](phase-1.5-course-trial-replay-t120/RESULTS.md)、[已有头插导入](phase-1.5-archived-head-import-t117/README.md)、[兼容检查](phase-1.5-compatibility-t021/README.md) |
| 核心工程的原验证范围 | [集成记录](phase-1.5-integration-t035/README.md)、[浏览器记录](phase-1.5-browser-t036/README.md)；历史检查不自动证明新设计通过 |

## 保留的契约与历史

- [课程契约](phase-1.5-course-contract-r01/README.md)、[生成契约](phase-1.5-generation-contract-r01/README.md)、[质量契约](phase-1.5-quality-contract-r01/README.md)、[验收契约](phase-1.5-acceptance-contract-r01/README.md)：原指标和失败不回填，新设计如需调整另作决定。
- [T102 最终重设计与独立复核](phase-1.5-manual-bc-redesign-t102/DESIGN.md)：保留代表性失败，不恢复执行器路线。其历史相对链接可通过下述归档索引定位原提交。
- [Phase 1 交接](phase-1-closeout-20261021/README.md)、[原目录课程签核](mvp-0.3-catalog-human-signoff-20261003.json)、[目录退出](mvp-0.3-catalog-exit-20261003.md)：保留正式课程来源与历史限制。
- H01–H08 继续封存，不作为新阶段开发材料，不继承样本资格。

</details>

## 退役资料与恢复

[ARCHIVE.md](ARCHIVE.md) 列出已退役的资料批次、准确 Git 来源和恢复方法。只需日常开发时阅读本页及当前任务，不必逐个打开历史包。

- 2026-11-17 T005：删除历史页面验收42文件及维护Markdown6文件，复用[原恢复索引](../maintenance/acceptance-retirement-trials-20261116.json)；批准依赖与旧试验脚本保留。
- 2026-10-21：32 包、346 文件，原恢复清单保留。
- 2026-11-16 T004：集中退役434文件，准确来源、恢复及定向验证见[最终清单](../maintenance/acceptance-retention-20261116.md)。本轮清理结束。
- 2026-11-16 T002：退役九个 T102 过程包及专属消费者，共 66 文件；未删除 Git 历史，不在工作区复制完整档案。见[来源与恢复索引](ARCHIVE.md)。

保留材料仍可能被课程导入、准入或有效回归按准确路径读取，不能按目录日期批量删除。历史文件中的 pending、旧任务数和旧阶段名称保留当时含义，不构成执行授权。密钥、私有数据库与加密原件继续本机保管。
