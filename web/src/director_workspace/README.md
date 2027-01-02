# 故事工作台

`StructuredDirectorWorkspace.tsx` 组合准备区、引用库、地点库与唯一故事工作台。
`StoryNavigation.tsx` 管理左侧 Scene → Segment 导航，Segment 标签按 `shot_ids` 显示覆盖的镜头（“镜头 1–2”，
与上一段共享边界 Shot 时附“（续）”），并展示 Core 提供的片段时长、视频 recipe 软时长上限
（`recipe_state.soft_duration_limit_seconds`）；Web 不重算这些规则。对白时长只读取已选对白 WAV 的真实时长与校准结果。
Shot 在 Scene 页的“镜头设计”中列出，每行同时显示被哪些 Segment 覆盖；Segment 页顶部列出覆盖的 Shot 描述。
`script_index.ts` 是 Segment↔Shot 覆盖关系的只读查找，不复制 Core 的覆盖校验。
`NodeEditor.tsx` 暂存当前节点编辑输入，携带起点 project revision 保存，冲突保留草稿。Shot 编辑器只包含创作字段，
不保存地点或地点图片绑定。
Segment 编辑器用起始/结束镜头选择连续覆盖区间并写 `shot_ids`；与上一 Segment 共享边界 Shot 时显示并编辑
`boundary_from_previous`，不共享时说明这是剪辑边界。覆盖是否合法只由 Core 判断，保存失败原样显示服务端错误。
`script_structure.tsx` 提供 Scene 页的新增镜头入口（并入已有 Segment 或新建一个只覆盖它的 Segment，以 Scene 整卡保存，
新 Shot 不带地点字段）和 Segment 页的拆分/合并入口。拆分/合并提交 `script.apply_operations` 的
`split_segment` / `merge_adjacent_segments`，提交前用 `project.preview_impact` 展示服务端影响预览，确认后才写入；
拆分在 Shot 内部时两段共享该 Shot 且第二段必填延续说明；有对白时可按完整对白行选择分界，前后段原样回传稳定 ID，
保留生成候选和已选 WAV，仅由 Core 清空并重新校准发声起点。合并的 `shot_ids` 为两段并集。
Scene 页的“与下一场合并”提交 `merge_adjacent_scenes`（只在两场都是 Drama Scene 时可用），同样先预览影响再确认。
**服务端是覆盖校验的唯一来源**：Web 只组装连续区间、消费快照、影响预览与 `allowed_actions`，不复制 Core 的覆盖校验规则。
`SceneMedia.tsx` 展示 Scene Animatic/成片与版本；其余媒体卡复用原有专业回调。
`script_draft.ts` 只提供新 Scene 的暂存输入（默认一个 Shot 与一个覆盖它的 Segment），正式 ID 仍由 Core 分配。
`keyframe.tsx` 的手动关键帧计划弹窗与 Keyframe Planner 读写同一组正文、可见角色和角色造型字段；地点语义由 Planner 工作集提供，
地点图片不会自动成为输入。“当前实际图片输入”只展示 Core 预览给出的角色参考、前置帧和手工辅助图及其 `input_roles` / `purpose`，
Web 不推断映射。
手工图片引用的每张缩略图提供“取消引用”，先更新 Segment 首尾帧共用的引用草稿，再由“保存图片引用”统一提交。
引用选择器展示全部项目图片，包含地点图片、全景图与角色造型图，不按关键帧用途过滤；仍由用户显式选择。
同一文件在首尾帧下方展示 Ref2VA“其他图片”，由 `VideoReferenceImageCard.tsx` 渲染最多九个独立槽位卡片，实际数量由 recipe 声明决定；提交视频前 Core 校验首尾帧与其他图片合计不超过九张。
每张支持规划正文、用途、角色造型与显式生图参考，提交生成候选、人工选图，也可从已选关键帧或资产库选图。
规划弹窗按当前草稿的参考图顺序展示已选缩略图与名称，点击可查看全图；在素材窗增减选择后即时更新。
图片没有时间位置，排除当前已启用边界；候选回调不自动绑定。规划存于 `SegmentVideo.reference_images`，实际选图
只存于当前 recipe 的 `additional_images`。`RecipeInputsControl.tsx` 共享草稿保持视频参数与输入修改原子保存。

导航和正文使用 App 已有权威 snapshot，不叠加投影请求，不另存业务稿。
媒体选择和权限始终来自当前快照的 workspace_layers / allowed_actions。
视频生成按钮禁用时，按钮正下方显示小字原因：时序、素材与 recipe 问题使用 Core 输入预览的 `reason`，
未保存草稿、Seed 无效、页面忙碌与进行中的视频任务显示对应提示；条件满足后提示自动消失。
Segment 的对白音频卡片允许搜索、试听并复用项目资产库中的 WAV，也会展示全部成功且未隐藏的本句候选。当前候选标为“当前已选”，其余候选均可试听后选择；
正文、音色或表演参数已变化时只显示 Core 的 `inputs_outdated` 软提示，不撤销选择入口。未被引用的候选可按
`allowed_actions` 隐藏；Web 不根据输入新旧过滤候选历史。Keyframe 候选在其参考关键帧或参考地点图片被改选后同样只显示 `inputs_outdated` 软提示。整个对白音频区可折叠并在标题展示已选进度；每句对白独立成可折叠卡片，
卡片标题保留序号、角色、音色路由与选择状态，展开后依次分为“对白与表演”“当前选择”“生成与候选”；候选列表也可单独折叠。
故事导航中，旁白场景卡在任一已启用语言的旁白音轨尚未选定音频时显示蓝色“旁白音频待选”，全部选齐后隐藏。
每个 Segment 根据当前快照中的选择事实显示“待生成项目”：有对白但仍缺已选 WAV 时列出“对白音频”，仍缺已选视频时
列出“视频”（不以视频层是否已经解锁为门禁，以便提前暴露后续待办）；没有缺项时不显示该行。导航用稳定的颜色语义区分
视频软时长、待选音频与待生成视频；同一待生成行中的不同项目也分别着色，文字仍完整保留。项目概览提供全局
“按真实音频校准全部对白时长”：与单段校准一样，只处理已选齐全部对白 WAV 且未设置时序的 Segment。按真实音频重算起点和视频时长，首尾各留 0.5 秒，句间留 0.25 秒。
对白卡支持逐句编辑起点与视频时长，允许重叠和任意发声顺序；Core 校验每句完整落在视频内。编辑草稿随无关快照刷新保留，时序发生并发变更时要求重新加载。
`location.tsx` 内的 `LocationLibrary` 在常驻工具栏“地点库”浮层中分级展示：入口页只列地点卡，点击后进入单个
地点详情，再查看其空间说明、状态与独立图片；新增地点使用独立浮窗，状态徽标只按 Core 的 `status` 着色；
`LocationBinding` 只嵌入当前 Scene，编辑地点与状态绑定。
`LocationEditor` 暂存编辑起点 revision；共用 `useLocationChange` 读取服务端影响预览，
确认后调用人类 HTTP 入口，预览过期时禁止保存，失败保留输入。
每张独立图片的权限、状态、生成文案与候选 ID 全部消费 Core snapshot。普通图与全景图都可任意选参考图生成；
图片“编辑”打开独立浮窗，参考图在项目资产库弹窗中多选，编辑浮窗展示已选缩略图并支持放大预览与移除；
普通地点图片与全景图还可通过卡片上的“从资产库选择”直接采用已有项目图片，全景图的 2:1 合法性仍由 Core 校验；
全景图有选图时点击进入 Pannellum 3D 查看器，调整 yaw/pitch/hfov 后填写子图名称与强制说明并显式取景。
卡片复用 `references.tsx` 的卡片样式、`CardHeading`、`TextField/TextArea`、
`GenerationCandidateList`、`MultiImageAssetPickerDialog` 与 `ZoomableImage`。

隔离浏览器验收由 `scripts/harness/real_agent/workspace_browser_fixture.py` 服务正式 Core/HTTP 与 Web 构建，
图片/全景裁切使用合成 Provider，必须传仓库外的新目录，不接真实作品：

```sh
cd web && npm run build && cd ..
PYTHONPATH=.:tests .venv/bin/python scripts/harness/real_agent/workspace_browser_fixture.py \
  --stories-directory /tmp/slatehand-workspace-browser --port 18766
```

工具输出三个合成项目 ID；浏览器访问 `http://127.0.0.1:18766/`。
`--resume` 可恢复该工具建立的临时目录。合成 PNG 只用于交互/协议验证，不提供真实视觉验收结论。
