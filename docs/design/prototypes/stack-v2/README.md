# 栈 v2 互动课堂

用浏览器打开 index.html，点击「进入课堂」。页面下方的三个 iframe 各有独立的课堂状态。直接打开 classroom.html 从空栈开始。view 支持 demo、reading、practice，step 支持 0–4。

course.js 保存同版封存的六段正文、小结、五条帧说明、两份 C 程序及四道迁移题。来源为四主题批次栈候选 64e34811ab967f41009a01751feea658e2cc97d5c45b22c2daa79f46d9c99e58，场景版本 1a027849-09d9-4874-b0be-e73ffeac4224。studio.css 提供共享设计样式，studio.js 管理帧、阅读块、题目草稿和逐题反馈。切走演示即暂停。刷新开启新体验。

Vue 3 实现可以由课堂父组件持有上述状态，让演示图、代码高亮、讲解定位共用一个帧索引。静态原型在本地判题，答案随源码交付，正式产品仍通过后端提交作答。

使用 Bootstrap 5.3.6（MIT）和 Feather 的 layers 图标（MIT，Copyright 2013–2017 Cole Bemis）。截图位于 screenshots/。
