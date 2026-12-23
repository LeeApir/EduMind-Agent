# EduMind 课堂提示词

原版课堂文件来自锁定的 `@openmaic/generation@0.3.28`，对应 [OpenMAIC 959909c5e20f22c85b759312b29d53135a0c59c6](https://github.com/THU-MAIC/OpenMAIC/tree/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation)，保留 [MIT 许可](LICENSE) 和 THU-MAIC 版权。初始基线含全部 13 组 system.md 和 user.md、11 个公共片段。独立的 prompts-pbl 不属于本引擎的课堂加载路径。

职业大纲 task-engine-outlines 源自同一固定提交的应用层 lib/prompts/templates/task-engine-outlines，来源摘要见[引擎说明](../README.md#操作练习模式)。它与发布包模板分开比较。

升级时先在干净副本更新锁文件，核对发布包与上游提交、许可及新增或删除的文件。以下命令在 course-engine 运行，初次迁移应无差异。升级时逐项审查差异后同步原版资产，更新来源与引擎版本记录，复验接入与完整请求。避免整目录覆盖，EduMind 自研模板使用独立的 templates/<id>/ 目录，讲义使用 [course-handout](templates/course-handout/system.md)（[v1 设计与样例](../../../docs/design/phase-2-learning/course-handout.md)），单独核对，不改原版课堂文件。

```sh
npm ci --ignore-scripts --no-audit --no-fund
src=node_modules/@openmaic/generation
diff -r -x course-handout -x task-engine-outlines "$src/templates" prompts/templates
diff -r "$src/snippets" prompts/snippets
cmp "$src/LICENSE" prompts/LICENSE
```
