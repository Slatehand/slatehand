# Playground Web

`PlaygroundPage` 组合能力列表、参数表单与运行流；`usePlaygroundScheduler` 负责可见性感知轮询。
`forms/RecipeForm` 按当前绑定的 recipe 渲染全部模型表单（直接显示向量与高级参数，按声明过滤素材）；确定性工具在 `forms/` 提供手写表单，`RunCard`/`CompareDrawer` 展示 run，`AssetPanel`/`CopyToProjectDialog` 处理资产与跨域复制。
`forms/useVoiceTranscript` 在单人克隆和多人配音选入样音时复用原文或已完成的转写，缺少文字稿且支持识别时自动提交 ASR。同一录音共享进行中的请求，回填前检查目标和手动编辑。
`forms/ChorusForm` 在「多人配音 TTS」里按各声部的台词、参考音频和参数分别提交声音克隆，支持参考文字稿转写与已有干声。
单声部结果由 run ID 对应，`VoiceMixer` 提供起点编辑与试听，最终用 `audio.chorus` 生成混合 WAV。
`usePlaygroundState` 在当前标签页保存各能力草稿、已选能力、运行流筛选与对比、资产窗口和媒体筛选。
多人配音草稿由 `forms/chorusDraft` 校验，记录每个声部的台词、开始时间、参与开关、声部与样音详情展开状态和单人 run ID，刷新后从 Core 快照获取进度与音频。
输入标签预览来自 Core，链式输入目标来自 recipe slots。
`forms/PanoViewForm` 是全景裁切表单：带正前/右/后/左与 hfov 60/90 预设，素材选择器和“作为输入”只列出
`allowed_actions` 含 `pano_view` 的 2:1 全景；“四个方向依次裁切”由 `RunForm` 按 `batchVariants` 逐条提交，
不存在批量后端接口。
本目录只消费 Core 的 Playground 快照、错误和 `allowed_actions`，不推断 run 能做什么。

`AssetPanel` 是悬浮的独立窗口：标题栏可拖动（`clampOffset` 保证窗口至少有一部分留在视口内），窄屏下占满视口；
卡片统一为 4:3 媒体框，图片用 `ZoomableImage` 点击放大，音频和视频预览使用 Web 共用的播放条，时间显示到 0.1 秒。
资产列表只按 `allowed_actions` 决定能否勾选删除；
“全选”只勾选当前类型过滤下可删除的资产，“删除所选”的计数与删除范围同样只算当前可见的已勾选资产。
