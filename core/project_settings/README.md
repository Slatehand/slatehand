# Project settings

这里定义创建项目时由用户确定、此后只能读取的少量项目级设置。当前只有画面比例，允许 `16:9`、
`9:16` 或 `2:1`。权威值保存在 `project.json`，Agent 工作稿和 Provider 请求都只是它的消费者。

全局字幕样式保存到 `.stories/.runtime/subtitles.json`，由人类通过全局设置修改。Core 读取主机安装的字体，字幕
烧录时使用提交时冻结的字体、字号、文字颜色、描边和底部边距。项目 schema 不保存这些全局默认值。
