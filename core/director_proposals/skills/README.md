# 专业 Skill 资源

六个通用能力（引用库、脚本、旁白、地点、Keyframe、视频提示词）与只读的歌曲提示词能力的纯 Markdown/YAML 资源，由 professional_contracts 固定映射读取。
各目录的 SKILL.md 是入口，方法细节放在各自 `references/`；不包含 Agent 执行器或会话状态。

地点规划入口 `slatehand-location-planner` 只在用户明确要求规划地点（或 Director 采纳推荐的规划地点动作）时使用，
“推进/下一步”不等于规划地点；`references/location-bible.md` 讲地点合并、状态、陈设与主光，并附 `edit_locations` 各操作的字段形状，
`references/view-coverage.md` 讲按实际复用价值积累独立地点图片；不为 Shot 机械预建视图。普通图与全景图都可选，
每张图片必须维护与生成提示词分离的实际内容说明，全景图只在用户需要时通过 3D 查看器手动取景。

六个专业能力共同提供 `shared/slatehand-consistency-review/SKILL.md`（正文及 SHA-256），通过 `read_professional_contract` 读取。它是内容修改的共享工作原则，不是第七个生产阶段：Agent 修改前预检授权范围内联动，提交后重读核对；只读校对不修改，超范围先说明。人工保存提醒只复制有边界的任务，不发送消息或增加生产门禁。

Agent 启动提示、MCP instructions 和 Web 校对任务里的一致性说明，以本文件为唯一事实源；
加载器只引用 `consistency_instruction.md` 或 `read_professional_contract(include=["consistency-review"])`，
不在这三处各自改写新的规则。`read_professional_contract` 默认返回入口与资源目录，按 resource_names 读取适用参考；地点与 Keyframe 还附带
`global/slatehand-image-prompt-writing/SKILL.md`，其唯一源文件位于 `core/model_providers/skills/`，是跨图片插件的强制写作规范；
需要共享校对原则时必须显式传 `include=["consistency-review"]`。

`slatehand-keyframe-sequence` 是 Keyframe 契约附带的生产执行 Skill（资源名 `production/slatehand-keyframe-sequence/SKILL.md`）：
全流程或专项关键帧生产时，先打样确立基准，再按依赖与锚点帧排序、逐帧看图审核、诊断重试、选图或原样复用已选帧后推进批次，
隐藏有明确依据的不合格候选并如实汇报。它不产生 proposal、不新增 Core 门禁，画面决定仍以 planner 为准。

Keyframe 入口 `slatehand-keyframe-planner` 开头是每次规划必答的三问（要演的动作状态、是否连续与抽帧、首中尾位置），答案写在 Agent 回复里，属于软约束。它读取 Scene 地点、状态与地点图片说明来理解空间，但不绑定地点；只有 Keyframe 显式参考的地点图片和人类加入
Segment 辅助参考的 Asset 才进入生图。景别或机位不能服务镜头功能时，它可以调整并在计划提交后写回 Shot 的 `composition`，不改变镜头功能和揭示路径。
`references/cinematic-keyframe-design.md` 讲连续过程、景别与重心、从 Shot 推导空间与正反打背景，
`references/cinematic-frame-prompting.md` 讲静态画面正文怎么写：地点事实、受力定点、光学和情绪。

视频入口 `slatehand-video-prompt` 先按 `keyframe_review` 复查镜头，读取当前 recipe 工作集、`context.shots` 与 `character_visuals`：优先使用多参考 recipe（Ref2VA），FL2VA 只在无需额外参考且首尾帧已完整呈现全部角色所需外观或纯空镜时才考虑；对首尾帧未覆盖的切镜/入画角色或首尾帧仅拍到局部而后续拉远露全身/正脸的角色，主动切到多参考 recipe 并绑入对应角色造型图；多 Shot Segment 的段内切镜按顺序写成软约束，首尾 Picture 只锚定首末 Shot。`references/motion-direction.md` 将导演意图、实际画面和声音落实为起拍、变化和落点；当前视频插件的格式与机制由契约 `plugin/` 资源说明。
试拍、候选审片或成片返修按同一契约的 `references/scene-review.md`，从可观察的画面或声音定位问题、建议最小返修，沿用原有生产授权和人审。

歌曲入口 `slatehand-song-prompt` 是只读能力（`CONTRACT_ONLY`）：只有契约、没有工作集与 proposal。用户在项目对话里要求写歌时，
Agent 结合项目上下文按契约 `plugin/` 下当前文字生成音乐插件的 Skill 编写参数，只在对话中交付，
由用户复制到 Playground 生成；项目 Agent 不获得 Playground，也不写入项目。
