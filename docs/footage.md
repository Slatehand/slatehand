# 存量录像检索与剪辑

已登记的素材集合可跨项目复用本地索引。导演或项目 Agent 搜索录像、复核原片的短窗，
把选定区间裁成正常的 Segment MP4 候选。采用后的画面按现有流程进入 Scene 装配和最终装配，
也能与同段的生成视频候选互换。项目带着已挂接的字节和来源回执即可离线播放和装配。

## 将录像加入项目

1. 在项目的资产中心旁打开「实录素材」，点击「打开原片文件夹」。把录像拖入当前项目的 `footage/` 目录。
   旧项目会在首次访问时准备该目录。原片保存在作品目录下，未转为项目 Asset。
2. 点击「刷新原片」查看大小、时长、分辨率、帧率、音轨和章节。首次可点「初始化并开始分析」，
   后续点「开始分析」增量更新。也可以在项目 Agent 中明确请它分析刚放入的录像并开始剪辑。
3. 分析在后台运行。项目工具栏显示进行中或失败状态。面板和同项目 Agent 都能查看当前阶段和进度，面板无需一直打开。
   关闭页面后分析仍在后台运行。Core 重启后从已保存进度继续。面板会区分分析失败和部分完成，并引导重试。
   删除项目会把原片随项目移入作品根的回收站，共享分析库保留。

可选素材 Provider 使用作品根的 `.footage/` 作为持久库。本机项目目录无需写 TOML。
项目集合只向绑定当前项目的人与 Agent 开放，索引和回挂遵循 Core 授权，默认裁片静音。
打开文件夹仅接受已登录的本机 Slatehand 页面，目录由服务端固定为当前项目的 `footage/`。
Agent 经既有 MCP 和 Core 审片，没有新的容器挂载。

宿主也可用 TOML 注册跨项目的手动集合并发放搜索、预览、原声、回挂和索引权限。
`SLATEHAND_FOOTAGE_ROOT` 可指定已经初始化的持久根，`SLATEHAND_FOOTAGE_CONFIG` 指定配置。
容器内的库必须显式挂载持久 volume 或宿主目录，原片可以另作只读挂载。
已有库丢失时恢复原路径或备份，不能从面板覆盖。生产索引放在 Core 所在机器的本地盘。

## 剪辑与审阅

| 操作 | 工具与约定 |
| --- | --- |
| 查授权与工具用法 | `read_workflow` 与 `inspect_footage(view="workflow")`。 |
| 检查原片并开始分析 | 项目集合用 `inspect_footage(view="inventory")` 发现本次置入的录像及章节。经用户要求，`footage_job(action="index", collection, job_key, initialize_if_new=true)` 可首次初始化空白默认库并分析。准备中稍候用同一作业键重试；已有库异常时由宿主恢复。 |
| 进度与续跑 | 项目集合用 `footage_job(action="latest")` 发现网页或 Agent 创建的最近分析，或用 `status` 查指定作业。全部失败报告 `failed`，有可用时段并含失败时报告 `outcome="partial"`。以 `retry_failed=true` 补扫失败模态；暂停、恢复、取消传所见 `expected_job_version`。 |
| 批量找画面 | `search_footage(collection, queries)`。每项带 `key` 并使用 `text`、`image_asset_id`、`similar_hit` 之一。可传 `origin_id`、`within_us`、`must`、`exclude` 和 `fit`。每批最多 12 条需求和 36 个候选。 |
| 探索无字无声或未命中的源 | `inspect_footage(view="sources")` 列源，`view="overview", origin_id` 看分层代表帧。可先用章节的 `range_us` 限定窗口，再沿代表帧的 `bucket_us` 逐层缩小范围，使用对应短窗 hit 审片或裁切。 |
| 看实际证据 | `inspect_footage(view="sheet", collection, hit)` 在联系表中按时间顺序排帧。`view="audio"` 得到至多 10 秒同期声。`footage_job(action="refine")` 复查至多 30 秒并返回文字证据。 |
| 按旁白或脚本排片 | `inspect_footage(view="plan", scene_id)` 返回从真实旁白和脚本导出的时段。用 `fit={scene_id,segment_id,anchor_us}` 将命中与目标帧数对齐。`anchor_us` 可省略，提供时是 Scene 内时刻。 |
| 确定裁片 | `footage_job(action="render")` 带集合、命中、目标、`range_us`、旧选择、当前 revision 和作业键。可选 `crop` 和 `audio_db`。 |
| 挂接与审选 | 用 `status` 取得票据，`attach_footage_candidate` 提交项目候选。通过 `read_media_input` 审看实际媒体，再用 `select_footage_candidate` 对比当前旧选择。 |
| 局部重剪与撤销 | 用 `get_footage_usage(mode="selected" 或 "history")` 查来源，`inspect_footage(view="relink")` 以项目 Asset 续接原片。重新裁切、挂接并显式改选。可恢复挂接时记录的旧选项。 |
| 输出成片 | 用 `assemble_media` 逐场装配、用 `manage_generation` 等待，再装配全片。最终选择和批准由导演完成。 |

时间字段为整数微秒，区间半开。批量建议优先给命中稀少的需求预留素材，记录重复使用，
默认保护已有 Segment 选择。文字、相似度和时间拟合用于定位审片线索。对白、动作、同帧关系与连续性要回看媒体证据。
旁白对点采用已选 WAV 时长和场内起点，可提供听审得到的锚点。跨语言以较长旁白建立画面时间轴。已选片段按实际时长进入规划，旁白段尾按装配规则裁补。
含脚本对白的 Segment 使用正式对白与视频制作流程。

实录默认静音，`audio_db` 接受 −60 至 0 dB 并要求原声授权。裁剪框按显示方向给出 `[x,y,w,h]`，
保留整个裁切区域并按项目画幅填边。输出为 24 fps、H.264 MP4。单个候选不超过 128 MiB，
最短五帧，最长两分钟。原库离线时可继续审阅和装配已经挂接的候选。

## 持久化

~~~mermaid
flowchart LR
    A[已授权目录] --> B[本地索引和分块作业]
    B --> C[项目 Agent 审片]
    C --> D[受控区间生成 MP4 与票据]
    D --> E[Core 原子挂接]
    E --> F[项目 Asset 与来源回执]
    F --> G[候选选用与装配]
~~~

库内的 SQLite/WAL、源指纹、时段、字幕、OCR、ASR、视觉特征和作业记录随库保留。
模型权重与模型缓存独立保存，暂存渲染和工作文件分开管理。索引作业按模态版本补算，未变模态可跨项目复用。
库标识、数据库及作品根的 `.footage-library-id` 必须一致，已知部署路径不可用时不会新建库。
支持 Apple Vision 的 Mac 可从英文硬字幕和全帧文字建立 OCR 索引。可读的 MP4 章节、内嵌文字字幕与无模型的代表帧和裁片仍可用。旧版布局、备份、恢复及 Windows 离线建库
见 Provider Example 的本地实录素材库说明。已回挂的裁片及来源继续随项目文件保存。

导入由 Core 校验当前授权、目标上下文、MP4 帧网格、摘要与精确 revision。单次提交写入 Asset、
成功候选和来源回执，重放已提交原键时可脱离素材库。选用另行提交并校验旧选择。
来源回执记录内容哈希、登记副本、视频轨、裁剪区间、画面裁切、音量、目标段和前次选用。
同一项目 Asset 对应多个来源时显示歧义，重连须给出明确来源。授权目录可读性与发行许可分别确认。

成片 Asset 上限为 2 GiB。本机最终装配逐个校验并流式暂存各 Scene MP4，按预计输出时长限制编码峰值，
输出回收也会检查大小。长片交付应复查最终画面细节与音画首尾。
