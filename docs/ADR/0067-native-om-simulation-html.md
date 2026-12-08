# ADR 0067 · OpenMAIC 仿真 HTML 的保存与隔离播放

2026-12-08，依据用户对新生成仿真和固定响应验收的要求，由 T091 实施。

新 `interactive/simulation` 在原课程场景 JSON 中保存 `simulation_html`。HTML 正文保留原字节，模型回复的 Markdown 围栏只作为传输包装。可供教师操作的 ID、可设置变量及内联事件摘要由引擎提取。课程 ID、场景 ID、课件读权限和整课原子发布沿用现有契约。已保存的 `simulation` 数据版继续使用 EduMind 渲染器。

Vue 仅在课程播放器的嵌套 iframe 内使用重新解析的播放文档。两层 iframe 只授予 `allow-scripts`，采用浏览器不透明源。播放文档移除外部脚本、嵌套框架、跳转元数据和外链。课堂 CSP 仅为内联脚本配置当次 nonce，内联事件按 SHA-256 白名单校验；课件 CSP 同时限制网络资源与子文档，并关闭 WebRTC 入口。教师消息校验直属父窗口和场景 ID，课堂没有接受课件消息来调用课程接口的通道。浏览器在本机执行剩余的内联代码，沙箱不提供脚本 CPU 配额。

验收用 Daniel V. Schroeder 已发布的自包含混沌摆 HTML，原件含许可声明，SHA-256 为 `889988cc94797dccce84d667fe4b21aa513472c61da519585b96591950fafbfc`。可将本地原件传给 `web/tests/e2e/om_course_checkpoint.py --simulation-html`，按常规首页提交并从课程 URL 重开。[固定响应来源](https://physics.weber.edu/schroeder/software/demos/ChaoticPendulum.html)
