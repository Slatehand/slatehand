# Slatehand MCP

把固定 MCP 工具翻译成 Core HTTP 命令的窄 adapter。固定使用官方 Python SDK `mcp==2.2.0`（MIT），协商协议 `2026-07-28`；SDK 负责协议、
stdio 与取消，本包负责严格工具参数到 HTTP 命令的映射。它不启动 Core、不打开任何业务目录、不持有 Store。

工具清单、授权模型与 Agent 行为准则见 [外部 Agent 接入](../../docs/external-agents.md)；错误分类见 [错误契约](../../docs/error-contract.md)。

```sh
.venv/bin/python -m integrations.slatehand_mcp --core-origin http://127.0.0.1:8765 --token-file /protected/agent-token
```

这是受信启动配置，不是模型工具参数。`--debug` 把 `debug_prompt.md`（调试模式提示词，与工作区 AGENTS.md 共用）
放在 instructions 最前面，项目与 Playground scope 都支持。`--flat-tool-schemas` 面向不接受顶层 `oneOf` 的客户端（Claude Code）：发布扁平 schema，分支条件写入工具说明，运行时校验不变。token 是专属限域 Agent Bearer，文件权限 0600；不得交给 adapter 人类或 Provider 凭据。必须连接启用了
caller 策略（本机一键接入或 `--access-policy-file`）的既有单写服务；未配置策略的匿名开发服务不能作为外部 Agent 后端。Core origin 固定于
启动配置，不跟随重定向或宿主代理。

## 文件

- `app.py`：工具模型、发布 schema 与分派；项目 scope 与 Playground scope 两个 server。
- `production_tools.py`：编辑、生成、批次、装配、Generation 管理等工具的严格嵌套 schema 与固定翻译（不 import Core/Store）。
- `playground_tools.py`：Playground scope 的工具契约和命令翻译。
- `media.py`：项目和 Playground 的受控媒体审看。
- `bridge.py`：到 Core 的 HTTP 传输、错误信封映射与响应序列化。
- `argument_errors.py`：把参数校验失败翻译成 `issues`（JSON 路径、原因短码、中文说明、期望约束），不回显参数值；
  operation 数组按 `op` 判别，错误只落在对应分支。形状见[错误契约](../../docs/error-contract.md#参数错误的定位信息)。

## 项目 scope（默认）

`tools/list` 发布 40 个工具，逐字节基线是 `tests/fixtures/mcp_project_tools.json`。`read_human_handoff`、`read_workflow_state`、
`script_proposal`、`reference_proposal`、`location_proposal`、`keyframe_proposal` 仍可调用但不下发 schema；统一提交入口是
`submit_proposal`（`capability` 为 `script`、`reference_library`、`location` 或 `keyframe`）。submit 可直接内联 `proposal`；大型
proposal 可改用 `proposal_source={kind:"workspace_json", byte_count, sha256}`，adapter 只读取固定
`/workspace/proposals/<request_id>.json`，不接受模型提供路径。文件必须是 ≤1 MiB 的普通 UTF-8 JSON，大小和 SHA-256 完全匹配；
adapter 解析为对象后仍走同一 Core proposal 命令、revision CAS 和完整领域校验，文件本身不是项目事实。地点规划与引用库、脚本一样使用项目 scope：
`read_professional_workset` / `read_professional_contract` 的 `capability="location"` 不带 `scene_ids`，`location_proposal` 的 request
只有 `raw_user_instruction`，翻译为 `location.*_proposal`。`edit_script`、`edit_keyframes`、`edit_locations`、`edit_references` 发布严格的操作 schema：
`operations.items` 以 op 枚举和标准 JSON Schema if/then 指向对应定义。每个 `op` 分支同时公开嵌套字段形状、枚举和必填项，并由同一 runtime 模型校验；`edit_references` 翻译为 `reference.apply_operations`，字段形状随 reference_library 契约
（`references/library-edits.md`）下发；`edit_locations` 各操作的字段形状随 location 专业契约（`references/location-bible.md` 附录）下发。`edit_locations` 翻译为 `location.apply_operations`，顶层 `location_ids`、`scene_ids`
组成 scope，不含候选采用；地点图片候选由 `select_location_image` 原样翻译为 `location.select_image`（`image_id` + `asset_id`）。`select_keyframe_candidate` 翻译为 `keyframe.select_candidate`，按 `source=generation|keyframe|asset` 把 `source_id` 改写为 `generation_id`（只限该 Keyframe 的成功、未隐藏图片候选）/ `source_keyframe_id`（另一 Keyframe 当前选中图）/ `asset_id`（任一项目图片）；`select_reference_image` 翻译为 `video.select_reference_image`，按 `source=generation|keyframe|asset` 把 `source_id` 改写为 `generation_id` / `keyframe_id` / `asset_id`，`source=remove` 改写为 `asset_id: null`；齐声对白把声部 target_id 用作逐人生成与选音的 dialogue_line_id，再以整句 dialogue_line_id 和覆盖全部声部的 mix_starts 采用混音。`select_dialogue_candidate` 原样翻译为 `dialogue.select_candidate`（`dialogue_line_id` 加本句成功未隐藏的 `generation_id` 或项目 WAV 的 `asset_id`）。这些工具、`edit_references` 的 `select_look_image` / `select_voice`、`select_video_candidate` 与 `select_seam_repair` 提供候选采用。`generate_media` 的 `look_sheet` 翻译为 `reference.generate_look_sheet`（`identity_asset_ids` 为 0–4 张身份参考，可选 `prompt_text`）；
`voice` 翻译为 `reference.design_voice`（`target_id` 为角色卡或旁白身份 ID，旁白须给 `language`）；
`reference_image` 翻译为 `video.generate_reference_image`（`target_id` 为图片规划 ID）；`frame_extraction` 翻译为
`keyframe.extract_frame`（`target_id` 为首帧 Keyframe ID，`frame_index` 只属于该 kind，省略时不发送、由 Core 取倒数第 5 帧）；`save_reference_image_plan`
以 Scene scope、Segment ID 和 0–8 槽位保存一张任意内容的其他图片规划，完整字段在 tools/list 下发，不生成、不选择。
`read_story` 的 Segment `selection` / `keyframe` / `video_prompt` 扩展返回 `video_inputs`；其中 `video_prompt` 扩展不重复 `video_inputs`、
不内联 `bindable_assets`（绑定素材时读视频专业工作集），`keyframe` / `video_prompt` 生产前置未满足时返回 `{available: false, reason}`
而不让整次读取失败。Keyframe 与视频专业工作集也给出
`video_inputs[]`：包含规划 ID、画面正文、选图状态与实际绑定；已绑定图片即使没有规划也可按 Asset ID 读取。
`location_image` / `panorama_capture` 分别翻译为 `location.generate_image` / `location.capture_panorama`。`media_batch` 的 `kind` 选择批次类型：`keyframe` 翻译为
`keyframe.generate_batch` / `keyframe.continue_batch`，`location` 翻译为 `location.generate_set`
（start 带 `target_ids` 固定地点图片范围，continue 带原 `batch_id` 或关联 `execution_run_id`）。
`kind=video` 使用 `action=start`，翻译为 `video.generate_batch`。`scope=scene` 须带 `scene_id`，`scope=project` 覆盖整个项目。
`include_selected` 默认关闭；打开时也为已有选中视频的片段生成候选。回执返回接受的 Generation ID 及跳过原因。

参数规则：

- 工具顶层与嵌套请求都拒绝未知字段；条件参数用公开 `oneOf` 表达，与 runtime 共用同一参数矩阵（`read_story` 的 level 分支、专业 workset
  的项目级/Scene 级能力、`media_batch` 的 kind/start/continue、`assemble_media` 的 scene/final（`kind=scene` 可传 `subtitle_mode=burn|separate|off`，默认 `burn`）、`manage_generation` 的 wait（≤ 100）/dismiss（≤ 20）/cancel·retry（单目标）；wait 只观察，可省略 `expected_revision` 与 `idempotency_key`）。
- proposal 按 action 给出互斥字段分支；为兼容会把可选字段补成 null 的原生连接器，非当前 action 的 null 被归一为省略，非 null 越界值仍拒绝，
  且不会传入 Core。非法组合返回固定字段说明，不回显正文、凭据或本机路径。
- `submit_proposal` 的 submit 必须且只能提供 `proposal` 或 `proposal_source` 之一。工作区文件名由当前 `request_id` 确定，adapter
  拒绝 symlink、非普通文件、校验变化和非 object JSON；同一文件可配合同一 revision/idempotency key 重放。
- 读工具的幂等键由 MCP 生成（`mcp-read:<uuid>`）；写工具的 `idempotency_key` 必须由模型提供。
- `read_details(kind="video_seams")` 的 `ids` 为 Scene ID。用右侧 Segment ID 提交、预览或采用接缝候选；预览输出实际回贴结果的画面和原音轨。Segment 视频用产物 Asset ID 选片，两个采用工具均以显式 `null` 撤销当前选择。
- `read_details(kind="audio_assets")` 按需列出项目 WAV。用 `trim_audio` 提交 `asset_id`、`start_seconds`、`end_seconds` 与可选 `name`，
  翻译为 `asset.trim_audio`。Core 同步返回 `data.output_asset` 与 `data.reused`，无需等待。按返回的 `id` 试听或另行复用。
- `set_dialogue_timing.starts` 是以 32 位小写十六进制 `dialogue_line_id` 为键、非负有限秒数为值的 JSON 对象。
  JSON 语法中的包围引号不属于键名；键本身含引号或空白时返回字典键格式错误。空对象和多键对象均通过 MCP 形状校验，
  Core 再校验是否完整覆盖目标 Segment 的全部对白、已选 WAV 和视频时间边界；允许任意发声顺序与重叠，可重复调整。
- 旁白按项目的 `narration_languages` 建轨。`edit_script` 用 `insert_scene` 新增旁白场时，`scene.narration_cue` 必须同时给出
  `zh` 和 `en`。已选语言填含 `text`、`seed` 和可选 `recipe_params` 的对象，未选语言填 `null`。
  `edit_narration.fields` 只传要修改的语言子对象。`generate_media` 生成旁白必须指定 `language`；
  `edit_narration.fields.clear_selected_audio = "zh" | "en"` 独占一次调用并翻译为 `narration.clear_selection`。
- `save_video_prompt` 不带 `recipe_inputs` 与 `attach_dialogue_audio` 时翻译为 `video.set_prompt`；带任一项时翻译为
  `video.update_recipe_inputs`：正文整体保存，`bindings` 按槽位、`params` 按键合并（缺省为 `{}`），`attach_dialogue_audio: true`
  由 Core 合并本段已选对白 TTS。两种保存的回执 `data` 都是写入后的紧凑摘要（`prompt_chars`、`recipe_inputs`、
  `asset_inputs`、`prompt_problems`、`dialogue_audio.error/unbound_lines`），Agent 不必为确认保存重读工作集。发布 schema 只把 `recipe_inputs` 声明为 object，形状随
  `video_prompt` 工作集的 `recipe_inputs` 下发；runtime 模型仍严格校验 `{asset_id, description}` 绑定项（其他图片另支持可选布尔 `strict_keyframe`，单卡规划与选用工具同样支持）并拒绝未知字段。

响应：

- Agent 写工具走 `/application/commands`，成功时返回紧凑 workflow 摘要、receipt、new revision、warnings、ApplicationRequest/replay 与紧凑目标 data，
  不夹带 Web 全项目快照；摘要中动作的 `target_ids` 超过 8 个时截断并给出 `target_count`，批次 `active_task` 的逐目标明细只给按状态计数，完整主流程只由 `read_workflow` 返回。
  只读工具不附 workflow。
- `/application/commands` 接受至多 2 MiB 的 JSON，以容纳 adapter 已验证、重组后的 ≤1 MiB proposal 与命令信封；其它普通 JSON 路由仍保持 64 KiB 上限。
- text content 始终是完整 JSON，`structured_content` 携带同一份数据；只读 text 的客户端（如 AGY）也能直接拿到结果。
- `read_media_input` 校验受控 Asset 后返回 MCP 图片或音频内容块。MP4 可返回带时间信息的取样画面与同期音轨；预览解码使用 MCP 主机上的 FFmpeg 和 ffprobe。`delivery="file"` 通过 `file_path` 返回原文件副本路径，由能访问该路径的客户端播放或处理。默认临时目录随 MCP 进程清理，启动器配置容器临时目录使副本也能用于单次 CLI 调用。JSON 保存媒体清单、时间范围与校验信息。
- 随当前绑定插件发布的提示词 Skill 全文只在 `read_professional_contract` 中（`plugin/` 资源，可用 `if_hash` 缓存）；工作集的
  `plugin_skills` 只是目录，单个 Segment 的视频工作集因此通常不分页。
- `read_professional_contract` / `read_professional_workset` 支持按资源名或事实字段读取。本次结果超过 page_bytes 或对象数量预算时进入 `json_utf8_chunks` 模式，每个正文块 ≤ page_bytes（默认 60 KiB）；续读必须
  沿用同一 project/capability/scope/target_ids/page_bytes 并携带 `next_cursor`，拼接后校验 `content_sha256` 再解析；cursor 只绑定内容，
  无关写入推进 revision 不影响续读。
- `read_request` 查询 proposal request 时只返回紧凑状态与 `workset_recovery`；原始工作集用对应 proposal 的 get 恢复，最新事实用
  `read_professional_workset` 读取。
- 项目会话首次处理用户请求或重连时先读 `read_workflow`。其 `data.project_experience` 给出条数，
  非空时附内容哈希及读取指引。用 `read_details(kind="project_experience")` 读取正文，不传 ids，
  同会话已读且内容未变可复用。只在用户要求时增删改经验。
- `read_workflow` 返回的 `workflow.recommended_next_actions` 是不阻塞主流程的可选建议（如规划地点、继续地点成套批次）；
  读到后先向用户提议，收到明确指令再执行。

## 断连与恢复

- 断连不表示 Core 没提交。读取不做 revision CAS，总是取得 latest，响应始终给出本次 observation revision。
- 重连先用 `read_workflow` 的 `task_discovery` 发现 active/recent run 与 Generation（默认全部 active 加最近 5 条 recent，
  更早历史经 `next_cursor`），再按同一 revision 细查。
- 写请求不得换 revision 自动重试；丢响应只用原参数、原 revision、原 key 重放取得 Core 原回执。
- revision 落后不等于冲突：Core 按实体判断期间改动是否触及本次请求，不相交就按当前项目执行（回执 `rebased_from_revision`）；
  `revision_conflict` 的 `conflicts` 列出需要重读的对象。
- `manage_generation(action="wait")` 每次都动态观察，不缓存固定回执；Provider 事实未变化时不写回执、不递增 revision。
- 协议层取消只终止等待；业务取消需要显式调用对应 cancel 工具，不把进程退出当作回滚，也不因恢复观察重新提交生成。

## Playground scope

`--scope playground` 只发布 Playground 工具，使用 `POST /api/playground/commands` 的
`{"name", "idempotency_key", "arguments"}` 信封。`read_media_input` 同时从 Playground 的资产内容入口获取校验后的字节。
工具只接收 Playground Asset ID。工具表见 [Playground](../../docs/playground.md#agent)。
