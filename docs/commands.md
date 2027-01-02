# 命令目录

所有类型化写入都以 `DirectorCommand {name, expected_revision, idempotency_key, arguments}` 进入 Core，经
`POST /api/projects/{id}/structured-director/commands`（人类）或 `.../application/commands`（外部 Agent）提交。
请求如何被授权、幂等与提交见 [控制流](control-flow.md)。

**调用方图例**：

| 标记 | 含义 |
| --- | --- |
| **R** | 只读，`project.read` 即可；不推进 revision |
| **A** | 在 Agent 操作白名单内：持 `project.execute` 委托或精确 grant 的 Agent 可调用，人类也可调用 |
| **P** | Agent 需 `project.propose`，且 Core 验证原 request 属于该 caller |
| **H** | 仅人类（`human.write`）；Agent 即使持 grant 也被拒绝 |

## 共同契约

- `arguments` 由命令专用 parser 严格解析：拒绝缺失字段、未声明字段、错误类型、无效枚举、重复或格式错误的 ID。
- `expected_revision` 是调用方观察到的项目版本。落后时 Core 按实体判断期间改动是否触及本次请求（参数中的实体、实际改动与
  项目级字段），不相交就在当前文档上执行并在回执标记 `rebased_from_revision`，相交才返回 `revision_conflict`；精确 grant 调用方
  保持严格 CAS（见[控制流](control-flow.md)）。`idempotency_key` 与规范化请求一一对应，同键不同请求被拒绝。
- 目标已处于请求状态时返回 `noop`，不推进 revision。
- 相互依赖的对象在一次 Store 事务内完成，只对最终对象图校验；失败不留半写状态。
- 失效只撤销已过期的当前选择、派生计划或 Approval，不删除历史。

## 读取

| 命令 | 调用方 | 结果 |
| --- | --- | --- |
| `project.get_projection` | R | 共源故事语义投影（outline / scene / shot / segment，显式 scope，分页） |
| `project.locate_story` | R | 把“场景 N”“场景 N－镜头 N”或“场景 N－片段 N”（片段在 Scene 内编号）解析为稳定 ID 与上下文 |
| `project.get_details` | R | `keyframe` / `location` / `location_image` / `character` 按 1–20 个 ID 读取完整详情，`director_plan` 读取原始导演方案全文，`project_experience` 读取项目经验板，`audio_assets` 列出项目 WAV 的 ID、名称、时长等元数据 |
| `project.get_contract` | R | 某专业能力的完整 Skill 与参考正文及 SHA-256 |
| `project.get_workset` | R | 某专业能力在当前 revision 的事实工作集与输出 schema |
| `project.get_asset_manifest` | R | 实际媒体输入清单（Asset ID、MIME、长度、SHA-256） |
| `project.get_workflow_state` | R | 主流程投影（见 [外部 Agent 接入](external-agents.md#主流程读取)） |
| `project.get_handoff` | R | 人类入口、`allowed_actions` 与分页任务发现 |
| `project.get_request` | R | 按原 key 恢复本 caller 的应用回执 |
| `project.list_candidates` | R | 明确目标的当前可审核候选 |
| `project.get_dependencies` | R | 目标依赖摘要（仅供参考，不是提交校验） |
| `project.preview_impact` | R | 对一个完整严格命令做只读影响预览，与同 revision 真实执行一致 |
| `run.get_status` | R | DirectorRun 持久状态 |
| `{reference,script,location,keyframe}.get_proposal` | R | 原 proposal 请求的冻结工作集与当前观察 |

## 外部 proposal

四类专业规划共用 request → get → submit / reject / cancel 生命周期（见 [控制流 · 外部 proposal](control-flow.md#6-外部-proposal-生命周期)）。

| 命令 | 调用方 | 参数要点 |
| --- | --- | --- |
| `reference.request_proposal` | A | `raw_user_instruction`；脚本已确认，首次建立引用库或只补当前脚本的缺失身份 |
| `script.request_proposal` | A | `raw_user_instruction`；要求尚无脚本 |
| `location.request_proposal` | A | `raw_user_instruction`；项目 scope，要求已有结构化脚本；增补地点库与 Scene/Shot 绑定，未列出的项不删除 |
| `keyframe.request_proposal` | A | `scene_ids`（上下文）+ 非空 `target_ids`（可写 Segment；也可给 Scene 表示其全部 Segment） |
| `*.submit_proposal` | P | `request_id`、`proposal`；新节点由 Core 分配 ID，引用库用脚本已有的角色 ID 补齐资料 |
| `*.reject_proposal` | P | `request_id`、`reason` |
| `*.cancel_proposal` | P | `request_id` |

## 工作流确认

| 命令 | 调用方 | 效果 |
| --- | --- | --- |
| `reference.confirm_review` | H | 记录引用库 SHA-256；首次引用审核后解锁旁白层 |
| `script.confirm` | H | 确认结构化脚本，有引用需求时进入引用步骤；无引用需求时直接解锁旁白层；已解锁时为 noop |
| `visual_production.unlock` | A | 生产基线就绪后解锁视觉生产（建立 Keyframe 与视频空卡，首帧默认取 Segment 首个覆盖 Shot 的视图、尾帧取末个覆盖 Shot 的视图）；回执附 `location_advisory`，列出未绑定地点的 Scene 与未绑定视图的 Shot；解锁本身就是跳过地点规划 |

生产基线没有单独的确认命令：旁白层解锁后，每个改动脚本或旁白的命令都由 Core 在同一次写入里按真实音频校准并写入基线，
无法校准时基线保持失效，主流程返回 `reason = narration_timing_conflict` 的 `script.apply_operations`。

## 脚本

`script.apply_operations`（A）：在显式 `scope.scene_ids` 内按顺序原子执行 1–100 项操作。

| 操作 | 要点 |
| --- | --- |
| `update_scene_fields` | 只接受 `title`、`summary`、`setting` 的非空子集；保留 `driver`、Shot、Segment 与地点绑定；`setting` 变化按视觉上下文失效该 Scene 视频选择 |
| `insert_scene` | 必填 `title/summary/setting`；可选 `driver`（默认 drama）、本 Scene 的新 `shots` 与 `segments`（Segment 用 `shot_indexes` 覆盖新 Shot）、`narration_cue`；Narration Scene 必须带 Cue 且不能同时带 Shot/Segment，Drama Scene 不能带 Cue；新 Scene 在同一 patch 内视为已授权，ID 写入回执 |
| `move_scene` / `delete_scene` | 锚点必须在 scope 内且不能自引用；Scene 旁白已选音频时拒绝删除，需先解除音频选择；删除含对白的 Scene 须把其全部对白列入 `dialogue_removals` |
| `update_shot_fields` | 只改创作字段（可见角色、构图、运镜、动作、声音、转场意图）；视图建议走地点操作 |
| `insert_shot` | 只插入 Shot；必须且只能给出 `attach_to_segment_id`（并入已有 Segment 的覆盖）或 `new_segment`（新建只覆盖它的 Segment）之一，插入位置必须与所并入/新建的覆盖区间相容 |
| `delete_shot` | 同一 patch 内从覆盖它的全部 Segment 移除；任一 Segment 因此失去全部 Shot 时整批拒绝 |
| `update_segment_fields` | 可改 `shot_ids`、时长、`action`、对白与 `boundary_from_previous`；时长不短于 0.2 秒，不设上限；对白数组改写时，显式 ID 优先，未带 ID 但内容完全未变的对白沿用原 ID 与已选 TTS，只有新增或改写的对白失效；从数组中消失的已有对白须列入 `dialogue_removals` |
| `insert_segment` / `move_segment` / `delete_segment` | 以 `scene_id` 为容器；覆盖用 `shot_ids`，移动用 `after_segment_id` |
| `split_segment` | 提供完整 `first`、`second` 并指定 `preserve_id`（first / second）；两段各自给 `shot_ids`，在某个 Shot 内部拆分时两段共享该 Shot，第二段必须带 `boundary_from_previous`；其 `reason` 只允许 `model_constraint`、`continuity_anchor`、`control_boundary`、`failure_cost`；原段每句对白须带原 `id` 分到两段之一，未分配又未列入 `dialogue_removals` 时拒绝；内容完全未变的对白跨两段保留原 ID 与已选 TTS |
| `merge_adjacent_scenes` | `{left_scene_id, right_scene_id}`，两者都须在 scope 内、真实相邻且都是 Drama Scene（Narration Scene 恰好一条 Cue，不能合并）；右侧 Shot/Segment 保留 ID 接到左侧末尾，沿用左侧 Scene 字段与地点绑定（左侧未绑定时沿用右侧），关键帧、视频与候选随 Segment ID 保留 |
| `merge_adjacent_segments` | 只接受同一 Scene 中真实相邻的左右 Segment，提供完整 `merged` 并指定保留哪一侧 ID；合并后的 `shot_ids` 必须是两段覆盖的并集；两段对白须带原 `id` 全部进入 `merged`，遗漏又未列入 `dialogue_removals` 时拒绝；内容完全未变的对白保留原 ID 与已选 TTS |

`insert_scene` 新增旁白场时，`scene.narration_cue` 必须包含 `zh` 和 `en` 两个键。按项目的 `narration_languages`，
已选语言提供 `text`、`seed` 和可选的 `recipe_params`，未选语言显式填 `null`。

patch 可带 `dialogue_removals`（DialogueLine ID 数组）：写入后消失的已有对白必须恰好列在这里，否则整批拒绝并逐句列出，
规则见[控制流 · 对白守恒](control-flow.md#对白守恒)。
插入与移动用显式 `after_*_id`，`null` 表示移到容器首位；锚点必须存在于合法容器且不能自引用。新增 Shot/Segment 的 ID 由
Core 分配。不支持单独移动 Shot：整场并入上一场用 `merge_adjacent_scenes`；其余重排或跨 Scene 迁移 Shot 时在同一 patch 内
删除并重新插入、同时补足覆盖（新节点获得新 ID）。整批操作结束后 Core 做一次完整覆盖校验，并校验角色引用、旁白互斥与生产对象图，失败整批拒绝；成功时同一次写入重建 Keyframe/视频绑定与生产基线。

`project.apply_repair_patch`（H）：缺少正式能力时的安全阀，不是通用写接口。只接受用户已授权、目标唯一、Scene scope 明确的
白名单字段（`set_fields`），每次真实修改写一条 `CapabilityGapAlert`（含反向 operation）。只涉及 Shot/Segment 字段时，Core 把它
规范化为 `script.apply_operations`，不记录缺口。不支持选择、Approval、Provider 提交、删除历史、任意路径或扩大 scope。

## 角色造型

| 命令 | 调用方 | 要点 |
| --- | --- | --- |
| `reference.apply_operations` | A | 1–64 项操作按顺序原子执行，见下表；同一 patch 新建的角色卡与造型用局部 `key` 互引，回执 `data.created_ids` 返回 key → 正式 ID；引用库内容未变为 noop |
| `reference.generate_look_sheet` | A | `look_id` + `identity_asset_ids`（0–4 张项目图片）+ 可选 `prompt_text`；省略时 Core 编译设定图提示词，给出时原样提交；固定 2:1，只新增 `character_look_sheet` 候选 |
| `reference.design_voice` | A | `target_id` + `language` + `voice_description` + `sample_text` + 可选 `seed`（默认 42，Core 逐次递增）：`language = null` 时目标是角色卡，`zh` / `en` 时目标是旁白身份；只新增 `character_voice` / `narrator_voice` 候选 |
| 人类整卡保存 | H | `PUT characters/{id}` 携带 `looks`（只有 `id/name/appearance/usage`），新造型 `id` 为 null 由 Core 分配，其余 ID 必须是该卡已有造型，已有造型图沿用；删除造型时剪除 Keyframe 对它的选择 |
| 设定图提示词 | H | `POST characters/{id}/looks/{look_id}/sheet-preview`（`identity_asset_ids`）只读返回 Core 编译的完整提示词；`sheet-generations` 可带 `prompt_text`（人类编辑过的完整提示词，原样提交），省略或 null 时由 Core 编译 |
| 造型图选择 | H | `POST characters/{id}/looks/{look_id}/select-sheet`（成功设定图候选）或 `/select-asset`（资产库已有图片）：写入 `selected_asset_id`；Keyframe 引用造型，不需要改写 |
| 造型图取消 | H | `POST characters/{id}/looks/{look_id}/clear-selection`：清空 `selected_asset_id`，Keyframe 不改写，引用该造型的帧在重新选图前不能生成；无选择时 noop |

`reference.apply_operations` 的操作：

| 操作 | 要点 |
| --- | --- |
| `add_character` | `key`、`name`、`visual_description`（null 表示非出镜声音）、`voice_description`、`looks`（`key/name/appearance/usage`；非出镜声音必须为空） |
| `update_character` | `character_id` + `name` / `visual_description` / `voice_description` / `voice_reference_transcript` 的非空子集；保留造型与造型图 |
| `delete_character` | 脚本仍有 Shot 可见角色或对白说话者引用时拒绝并列出“场景 N－镜头 N / 片段 N”；Keyframe 与视频参考图规划中的选择随之剪除；历史候选与 Asset 保留 |
| `add_look` / `update_look` / `delete_look` | 新增（`character_id` 可为新建角色的 key）、改文字（不失效已选造型图）、删除（剪除 Keyframe 对它的选择） |
| `select_look_image` / `clear_look_image` | `source=generation`（该造型成功、未隐藏的设定图候选）或 `asset`（任一项目图片）写入 `selected_asset_id`；取消后引用该造型的帧在重新选图前不能生成 |
| `select_voice` / `clear_voice` | 角色给 `character_id`、旁白给 `language`；`source=generation` 采用该目标同语言的成功音色候选（描述与文字稿随候选），`asset` 采用任一项目 WAV 且必须给完整 `transcript`；`clear_voice` 解除参考 WAV 与文字稿 |
| `update_narrator` | `name` 与已启用语言 `zh` / `en` 的 `voice_description` / `voice_reference_transcript` 子集 |

所有操作作用在同一份引用库上，最后经唯一的引用库变更入口落盘：Keyframe 对已删除角色/造型的选择被剪除；角色实际进入对白 TTS 的
音色输入（参考 WAV + 文字稿，或无参考时的描述）变化时，清除其所在 Segment 的对白音频选择、发声时序与视频选择，回执 `invalidated` 列出。

## 旁白

| 命令 | 调用方 | 要点 |
| --- | --- | --- |
| `narration.update_cue` | A | 修改 `zh` / `en` 子对象里的正文、`recipe_params`（按当前 speech recipe 声明校验、逐 recipe 合并）与 seed；Cue 覆盖整个 Scene，没有起止 Shot 字段。只有实际变化才清除该语言音频选择与装配依赖 |
| `narration.generate` | A | `cue_id` + `language`（zh / en）；当前 `speech.synthesize` recipe 合成候选 |
| `narration.select_candidate` | H | 采用某语言候选 |
| `narration.clear_selection` | A | 解除某语言当前音频引用；Agent 只能在用户明确要求时调用，不授予采用其它候选的能力 |

`insert_scene` 和 `narration.update_cue` 的旁白 `recipe_params` 以工作集中的 `speech_recipe.recipe.id` 为键。
若客户端把一对双引号写入 `插件名.recipe名` 键本身，命令解析时去掉这一层引号。去除后重复的键会导致整条命令被拒绝。
Core 仍按已安装的声音克隆插件校验 recipe 和参数，参数值中的引号保留。

## 对白音频

| 命令 | 调用方 | 要点 |
| --- | --- | --- |
| 对白表演参数保存 | H | 按 `dialogue_line_id` 保存当前 `speech.synthesize` recipe 的机制参数；参数变化会清除该句已选音频、整段时序与下游视频选择 |
| `dialogue.generate` | A | 为单条 `dialogue_line_id` 提交 WAV 候选；角色有参考音色时强制 `speech.synthesize` 克隆，否则强制 `voice.design` |
| `dialogue.generate_batch` | H | Web 批量按钮只为当前未选且没有在途任务的 DialogueLine 逐条提交；不选择候选、不自动校准时序 |
| `dialogue.select_candidate` | A/H | 齐声用声部 `target_id` 作为 `dialogue_line_id` 分别选音，再以整句 `dialogue_line_id` 和 `mix_starts`（全部声部 target_id 到非负起点秒数的对象）合成并采用。选单轨时保留已采用混音和时序。普通选音给出 `dialogue_line_id` 以及 `generation_id` 或 `asset_id`。前者选择本句成功、未隐藏的 WAV 候选，后者复用带真实时长的项目 WAV。换选清空该 Segment 全部起点并失效视频选择，之后用 `dialogue.set_timing` 重新校准。已是当前选择时命令返回 noop；Web 经 `POST dialogue-lines/{id}/select` 选用同一来源 |
| 对白候选取消 | H | `POST dialogue-lines/{id}/clear-selection`：清空该句已选 WAV，与换选同样清空该 Segment 全部起点并失效视频选择；历史候选保留，无选择时 noop |
| `dialogue.set_timing` | A | `segment_id` + 全部 DialogueLine 的 `starts` + `duration_seconds`；起点为非负有限秒数，允许任意顺序与重叠，每句 WAV 必须完整落在视频时长内；可重复调整 |

## 地点

`location.apply_operations`（A）：在 `scope = {location_ids, scene_ids}` 内按顺序原子执行操作。scope 内 ID 必须存在；
地点级操作要求地点在 scope 内或由本 patch 新建，图片操作按所属地点判定，`bind_scene` 要求目标 Scene 在 scope 内。
同一 patch 新建的地点、陈设、状态、图片用局部 `key`（`[a-z][a-z0-9_-]{0,63}`，不能是 32 位 hex）互相引用，回执
`data.created_ids` 返回 key → 正式 ID。

| 操作 | 要点 |
| --- | --- |
| `create_location` | `key`、`name`、`description` |
| `update_location` | `fields` 是 `name`、`description`、`key_light`（`{description}` 或 null）的非空子集 |
| `delete_location` | Scene 仍绑定该地点时拒绝；历史图片 Asset、Generation 与全景取景子图保留 |
| `upsert_fixture` / `delete_fixture` | `fixture` 为已有 ID（整体替换）或 key（新建）；`name`、`description` |
| `upsert_state` / `delete_state` | `state` 为已有 ID 或 key；`name`、`description` |
| `create_image` / `update_image` | `fields`：`name`、`kind`（image / panorama）、强制 `description`、`prompt_text`、`reference_asset_ids`（≤5）、可选冻结 `source`；create 必含前三项 |
| `delete_image` | 删除地点中的图片条目；历史 Asset/Generation 与已生成子图保留 |
| `bind_scene` | `scene_id`、`location_id`、`state_id`（可空） |
| `clear_image_selection` | 清除该独立地点图片的已选图，不级联 Keyframe/视频 |

| 命令 | 调用方 | 要点 |
| --- | --- | --- |
| `location.generate_image` | A | `image_id`；普通图跟随项目画幅，全景图固定 2:1；使用该条目保存的任意显式图片参考 |
| `location.capture_panorama` | A/H | `image_id`（全景）、新子图 `name` / 强制 `description`、yaw/pitch/hfov；创建普通图片并提交确定性取景 |
| `location.generate_set` | A | `target_ids`（地点图片 ID）启动批次，或 `run_id` 继续；全景取景不进入批次 |
| `location.select_image` | A/H | `image_id`、`asset_id`：可采用该图片条目成功且未隐藏的候选，或直接采用项目资产库中的图片；全景图仍校验 2:1，全景取景子图只接受自己的裁切产物 |

人类 HTTP 另有：`POST locations/operations`、`POST location-images/{id}/generate`、`POST location-images/{id}/select`、
`POST location-images/{id}/capture`，都构造同一命令执行。

## Keyframe

`keyframe.apply_operations`（A）：1–100 项操作。Core 不相信调用方另报的 scope，而是从操作涉及的 Segment、Keyframe、Asset
反查完整受影响范围并校验授权。

| 操作 | 要点 |
| --- | --- |
| `set_activation` | 同时设置 Segment 首尾槽位是否启用 |
| `update_frame_fields` | 画面正文、可见角色、每个可见角色本帧使用的造型（`character_references`，`look_id` 或 null）、参考的其它 Keyframe（`reference_keyframe_ids`，0–4 个，整体替换，每个都必须已有选中图且不能是自身）、参考的地点图片条目（`reference_location_image_ids`，0–4 个，整体替换，只限已有选中图的普通图片）、是否建议抽帧（`extraction_suggested`）、建议原样复用的来源 Keyframe（`reuse_keyframe_id`，来源可尚未选图、不能是自身，`null` 取消，与建议抽帧互斥）；不含地点绑定。正文、造型或参考变化会清除本帧选择，建议抽帧与建议复用不影响选择 |
| `set_aux_references` | 替换 Segment 手工辅助图集合（≤4） |
| `bind_slot` | 把已有 Keyframe 绑定到某首帧或尾帧槽位 |
| `share_boundary` | 让真实相邻 Segment 的左尾与右首共享一个 Keyframe；可给 `source_keyframe_id` 复用现有对象及其血缘，否则 Core 从边界事实中挑选可复用对象，没有时才新建 |
| `split_boundary` | 拆开共享边界，明确克隆哪一侧以及是否复制当前选择 |
| `clear_selection` | 撤销当前候选选择 |

| 命令 | 调用方 | 要点 |
| --- | --- | --- |
| `keyframe.generate` | A | 单个 `keyframe_id`；只提交该帧 |
| `keyframe.generate_batch` | A | `target_ids` 为显式、不重复、已启用的 Keyframe 集合；本轮只提交依赖已满足的帧；标记建议抽帧且尚无结果的帧跳过（批次观测状态 `extraction_suggested`，视为已结束）；建议复用且尚无结果的帧也不生图：来源未选图时留作等待项（`dependency_kind = reuse_keyframe`），来源已选图时状态为 `reuse_ready`（视为已结束），等 Agent 或人类以 `source_keyframe_id` 选入；单帧 `keyframe.generate` 不受这两种提示影响 |
| `keyframe.continue_batch` | A | `batch_id` 或任一关联 `run_id`；不能带新范围 |
| `keyframe.extract_frame` | A | `keyframe_id` 为 Segment 首帧，可选 `frame_index`（`0…N-1`，省略取倒数第 5 帧 `max(0, N-5)`）；来源是脚本顺序上一 Segment 当前生效视频（有超分取超分），由 Core 在执行时解析；共享边界、第一个 Segment 或上一段尚未采用视频时拒绝；同一帧已有进行中的抽帧时拒绝；成功产物登记为该帧候选，不自动选择 |
| `keyframe.select_candidate` | A/H | Agent 以 `keyframe_id` 加恰好一个来源选定图片：`generation_id`（该帧成功、未隐藏且产出图片的 `keyframe_image` 或抽帧候选）、`source_keyframe_id`（另一 Keyframe 当前选中图，原样复用同一 Asset）或 `asset_id`（任一项目图片）；人类直接选项目图片。双方写同一字段，任一方随时可改选 |

人类 HTTP 另有：保存首帧卡共享开关（`PUT segments/{id}/keyframe-boundary`）、“从上一 seg 抽取”（`POST keyframes/{id}/extract-frame`，
必须给 `frame_index` 与弹窗所见的 `source_video_asset_id`，上一段已换版时拒绝；与 `keyframe.extract_frame` 走同一实现）、取消选择（`POST keyframes/{id}/clear-selection`）、建议抽帧开关（`POST keyframes/{id}/extraction-suggestion`，
`suggested` 布尔值）与设置或取消建议复用（`POST keyframes/{id}/reuse-suggestion`，`reuse_keyframe_id` 为 Keyframe ID 或 null）；
后三者构造 `keyframe.apply_operations` 的 `clear_selection` / `update_frame_fields` 执行。

## 视频

| 命令 | 调用方 | 要点 |
| --- | --- | --- |
| `video.set_prompt` | A | 保存单 Segment 视频正文（≤ 20,000）；回执 `data` 同 `video.update_recipe_inputs` 的写入后摘要 |
| `video.update_recipe_inputs` | A | 原子保存 `prompt_text`、当前 recipe 的 `bindings`（槽位 → 有序 `{asset_id, description}`）与机制 `params`，按槽位、按键合并进当前 recipe 的输入簿（给出的槽位整体替换、空列表清空，未给出的保留）；可选 `attach_dialogue_audio: true` 按“一键添加本段对白音频”规则合并已选对白 WAV（缺句或超额整次拒绝）；按 manifest 校验槽位、数量、媒体类型、时长、说明与唯一性，只接受本项目 Asset；人类与 Agent 同一路径；回执 `data` 是写入后摘要（`prompt_chars`、`recipe_inputs`、`asset_inputs`、`prompt_problems`、`dialogue_audio.error/unbound_lines`）。多 Shot Segment 的正文按覆盖顺序读取工作集 `context.shots` |
| `video.set_recipe` | A | 保存 `recipe_id`；Core 校验目标可用性及输入兼容性，保留各 recipe 的 book |
| `video.generate` | A | `segment_id`；纯程序动作，原样提交已保存正文 |
| `video.generate_batch` | H/A | `scope: "scene"` 加 `scene_id`，或 `scope: "project"`。`include_selected` 默认为 `false`。按单段生成规则校验后创建 Generation，回执 `accepted` 给出 Segment 与 Generation ID，`skipped` 给出 Segment 与原因 |
| `video.select_candidate` | H/A | `scope.scene_ids`、`segment_id`、`asset_id`，采用该 Segment 成功且未隐藏的 MP4 候选。 |
| `video.clear_selection` | H/A | `scope.scene_ids`、`segment_id`，清除当前视频与超分选择。 |
| `video.generate_seam_repair` | H/A | `scene_id`、`right_segment_id`，按两段已选视频和当前接法提交候选，回执返回 Generation ID。 |
| `video.preview_seam_repair` | H/A | `scene_id`、`right_segment_id`、`generation_id`。`null` 预览当前接法，给 ID 预览实际回贴效果；只读，返回短 MP4。 |
| `video.select_seam_repair` | H/A | `scene_id`、`right_segment_id`、`generation_id`。采用匹配当前边界的候选；`null` 撤下。 |
| `video.clear_upscale` | H | 撤销超分：只清超分选择，恢复使用所选原视频；超分 Asset/Generation 保留，可再次超分 |
| `video.upscale` | A | 对已选原视频提交视频超分 |

人类 HTTP 另有：把资产库 MP4 挂接为 Segment 候选（`attach`），重复挂接同一 Asset 为 noop，重新挂接已隐藏候选只恢复可见性。

## Generation 生命周期

| 命令 | 调用方 | 要点 |
| --- | --- | --- |
| `generation.wait` | A | 动态观察明确的 Generation ID 集合，无变化时不写回执、不推进 revision；不校验、可省略 `expected_revision` |
| `generation.cancel` | A | 先持久化取消意图，再请求 Provider |
| `generation.retry` | A | 仅 `failed` / `cancelled` / `submission_uncertain`；当前业务输入必须与原规范化签名完全一致，新建带 `retry_of` 的 Generation |
| `generation.dismiss` | A | `generation_ids` 为 1–20 个 ID，一次 revision 原子隐藏候选卡片。核查后可放弃未知提交并解除占用。任一目标仍在提交、排队、运行或其媒体被当前业务对象采用则整批拒绝，已隐藏的跳过 |

## Scene 输出与最终成片

| 命令 | 调用方 | 要点 |
| --- | --- | --- |
| `animatic.generate_scene` | A | 已审核旁白 + 已选 Keyframe 的动态分镜 |
| `final.assemble_scene` | A | 渲染对应语言的 Scene 成片。可选 `subtitle_mode` 为 `burn`（默认，可编辑及烧录）、`separate`（仅可编辑）或 `off`（关闭） |
| `final.assemble` | A | 拼接全部 Scene 成片（所选语言版本）；任一缺失或过期则拒绝并列出 |
| `final.select_candidate` | H | 按 Generation 采用某语言最终成片 |
| `final.clear_selection` | H | 撤销当前最终成片选择 |
| `final.approve` | H | 以精确 Asset 一次批准所选语言版本；要求本轮明确批准，且 Asset、Generation、装配与 revision 完全对应 |
| `final.reopen_production` | H | 清除当前装配与 Approval，回到视频审核位置；历史与内容层保留 |

候选选择、普通正面反馈与最终批准是三种不同权限；对 Agent 开放的候选选择只有 Keyframe、对白 WAV、Segment 其他图片，以及引用库的造型图与参考音色。

## 音频资产

| 命令 | 调用方 | 要点 |
| --- | --- | --- |
| `asset.trim_audio` | A | `asset_id` 指向当前项目 WAV，`0 ≤ start_seconds < end_seconds ≤ 源时长`，对齐采样帧后至少保留一帧且短于原音频。可选 `name` 最多 120 个字符，不含路径。返回 `data.output_asset`（含 ID、实际名称与时长）和 `data.reused`。不改变引用或选择。 |

## 领域 run

| 命令 | 调用方 | 要点 |
| --- | --- | --- |
| `run.cancel` | A | 停止该 run 的后续步骤并释放 active run；不取消已提交的 Provider 任务 |
| `run.resume` | H | 让 `waiting_user` 的 run 回到 `running` |

## 人类专用 HTTP 资源

除命令外，人类界面还通过资源路由完成：项目创建/列表/删除、引用卡、造型图与音色、脚本表单保存、Asset 导入/删除/内容读取、
资产中心处理（`audio-trim`、`audio-effect`、`transcription`、`audio-remix`、`video-frame`、`audio-generations`）、
跨域资产复制、`generations/refresh` 观察、全局设置。它们与命令共享同一 Service、Store、CAS 与 Generation 规则，
不是第二套 authority。路由与实现的对应由 `tests/test_http_api_route_matrix.py` 守卫。

项目经验板通过项目快照中的 `project_experience` 读取。人类通过 `POST project-experience` 新增，
`PUT project-experience/{id}` 编辑，`DELETE project-experience/{id}` 删除。路径相对于项目的
`/structured-director` 资源。写入要求 `expected_revision`，新增和编辑还要求 `text`。成功返回更新后的项目快照。

Agent 经 `project.get_details` 的 `kind="project_experience"` 读取。用 `project.add_experience` 传 `text` 新增，
用 `project.update_experience` 传 `entry_id` 和 `text` 修改，用 `project.delete_experience` 传 `entry_id` 删除。
Core 为新条目分配 ID，写入回执的 `changed_ids`。三个命令走项目授权、revision 校验与幂等回执。

## Segment 其他图片

`video.save_reference_image_plan` 以 Scene scope、Segment ID 和 `slot_index`（0–8）保存当前 recipe
的一张无时间位置参考图规划，包含画面正文、用途说明、可见角色/造型与显式生图参考；Core 分配稳定规划 ID。
图片内容可为任意画面，不限定来源或题材；MCP 同名 `save_reference_image_plan` 提供单卡规划入口，无角色时角色数组为空。
`video.generate_reference_image` 只接收该 `image_id`，通过当前图片 Provider 生成独立候选，回调不改视频输入。
`video.select_reference_image` 由人类与 Agent 共用（MCP `select_reference_image`），以 Scene scope、Segment ID、
槽位序号、实际内容/参考用途说明和恰好一个来源原子更新当前 recipe 的图片输入：`asset_id`（任一项目图片，`null` 移除该图片）、
`generation_id`（成功、未隐藏且有产物的 Generation，取其产物）或 `keyframe_id`（取该 Keyframe 当前选中图）。
说明为空时沿用该槽位已绑定说明，其次是该卡片规划的参考用途，仍为空则拒绝；当前已启用的首尾帧不能重复选入。
规划和选图命令都支持可选布尔值 `strict_keyframe`。首次选图默认继承规划，改选继承现有绑定，显式 false 可关闭。直接更新 recipe 时按槽位整体替换，图片项省略该字段即关闭。
未填的槽位不占提交名额；选入后面的空卡片时，规划随图片移到实际提交位置。
`read_story` 的 Segment `selection` / `keyframe` / `video_prompt` 扩展返回 `video_inputs`，其中包含规划 ID、正文、选图状态与实际图片绑定；
Keyframe 与视频专业工作集提供同一 `video_inputs[]`。规划、生成与选图都可由 Agent 调用，人类随时可改选；Agent 的通用 recipe 输入写入不能直接绑定参考图候选，须经 `video.select_reference_image` 以同步卡片规划。
