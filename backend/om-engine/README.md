# 内置 OpenMAIC 生成引擎

后端镜像内置 Node 22.22.0 和 OpenMAIC 官方发布包 `@openmaic/generation@0.3.28`。`package-lock.json` 锁定发布包的 SHA-512 完整性摘要和全部传递依赖。发布包的 `templates`、`snippets`、`prompts-pbl` 和 MIT `LICENSE` 共 41 个文件，已与上游提交 `959909c5e20f22c85b759312b29d53135a0c59c6` 逐字节核对。[上游模板和许可](https://github.com/THU-MAIC/OpenMAIC/tree/959909c5e20f22c85b759312b29d53135a0c59c6/packages/@openmaic/generation) · [官方发布包](https://www.npmjs.com/package/@openmaic/generation/v/0.3.28)

从 EduMind 仓库根目录构建并执行原版模板加载检查。

```sh
docker build --tag edumind-backend-om ./backend
docker run --rm --network none --read-only --entrypoint node edumind-backend-om om-engine/engine.mjs check
```

检查通过时输出 Node 版本、生成包版本、模板来源提交和成功加载的模板 ID。容器直接从安装目录读取模板、片段和依赖。
