# 外部 Agent 接入

Slatehand 不内置 Agent。用户在自己的终端启动成熟的外部 Agent，Agent 通过 MCP 工具调用 Core 的正式入口，
完成专业规划与生产操作，按项目授权采用候选。导演可随时改选，并负责审核确认与 Approval。

用户把录像放入当前项目的 `footage/` 后，项目 Agent 会经现有授权获得项目素材集合。
项目 `read_workflow` 提供可用集合，素材工作流从
`inspect_footage(view="workflow")` 开始。参见 [存量录像检索与剪辑](footage.md)。

## 支持的 Agent

| 选择 | Shell 命令 | 安装版本 | 原生配置卷 |
| --- | --- | --- | --- |
| Pi | `pi` | `@earendil-works/pi-coding-agent@latest`（镜像构建时解析） | `slatehand-native-pi-profile`（首次导入宿主 auth/models/settings，之后由 Pi 自己维护） |
| Codex CLI | `codex` | `@openai/codex@latest`（镜像构建时解析） | `slatehand-native-codex-profile`（首次只导入文件式 `auth.json`；无缓存时设备码登录） |
| Antigravity CLI | `agy` | 官方安装器 latest（镜像构建时解析） | `slatehand-native-agy-profile`（终端选择账号登录或 Gemini API Key） |
| Kimi Code | `kimi` | 官方安装器 latest（镜像构建时解析） | `slatehand-native-kimi-profile`（容器内登录，`--auto`） |
| DeepSeek Harness | `dsh` | `@deepseek-ai/dsh@latest`（镜像构建时解析） | `slatehand-native-dsh-profile`（Web UI 交互，宿主回环随机端口） |
| Grok Build | `grok` | `@xai-official/grok@latest`（镜像构建时解析） | `slatehand-native-grok-profile`（容器内登录） |
| Claude Code | `claude` | `@anthropic-ai/claude-code@latest`（镜像构建时解析） | `slatehand-native-claude-profile`（容器内登录，不读宿主钥匙串） |

全部七种 CLI 与交互 Shell 共用 `slatehand-external-agents:latest-v1` 镜像。
手动启动 Agent 时挂载该 Agent 的工作区和原生配置卷。跨项目构建锁避免并发重复构建。
构建时 apt、npm、pip 默认使用国内镜像（阿里云、npmmirror）；`start.local.env` 或环境变量设
`SLATEHAND_AGENT_BUILD_MIRROR=official` 改用官方源。Grok 与 agy-powerline 从 npmjs 安装，AGY 与 Kimi 使用各自的官方安装器。
软件源只在构建期生效，不进入运行时环境。
源码摘要变化时重建公共镜像并复用依赖安装层。删除项目容器不会更新 CLI；需要更新全部 CLI 时，
在连接命令末尾加 `--update-agents`，该次构建禁用层缓存并重新获取官方 latest。

项目和 Playground 的七种 Agent 默认在隔离容器内使用 Full Access，执行工具无需逐次确认。
容器仍以非特权用户运行，Core 继续校验委托范围、操作白名单和人工审核权限。
各 CLI 的[启动参数](../integrations/agent_launcher/README.md)由启动器和镜像提供。

模型选择、切换与账号登录刷新由原生 Agent 处理。Antigravity CLI 每次启动时可选择订阅账号或 Gemini API Key，
API Key 在容器终端隐藏输入，只传给当次 AGY 进程。每个 Agent 都在启动时把固定的 `slatehand` stdio MCP
写入隔离配置，不导入宿主的其它 MCP、插件或会话。
AGY 默认由镜像内置的 agy-powerline 显示上下文和额度，状态栏采用该隔离配置卷里的设置。
Mac 上可在启动器终端用 Ctrl+V 粘贴图片（≤16 MiB，经容器回执校验字节数与 SHA-256 后才转发按键）。

## 一键接入流程

```mermaid
sequenceDiagram
    actor U as 用户
    participant SH as start.sh
    participant CS as 本机控制 socket
    participant B as 浏览器
    participant L as agent_launcher（终端）
    participant S as Shell 容器
    participant A as Agent 容器
    participant C as Core
    SH->>C: 启动 Server（--local-connection-directory）
    SH->>CS: {"action":"browser"}
    CS-->>SH: 一次性 login ticket（120 秒）
    SH->>B: 打开 127.0.0.1:5173/#ticket
    B->>C: ticket 兑换 HttpOnly + SameSite=Strict cookie<br/>fragment 立即清除
    U->>B: 点击 Logo 旁「进入容器」
    B-->>U: 当前项目的启动命令（--project <id>）
    U->>L: 粘贴到终端运行
    L->>CS: {"action":"connect","project_id":…}
    CS-->>L: 当前项目委托（30 天）
    L->>S: 打开 Bash 并显示范围、目录和命令
    U->>S: 手动输入 Agent 命令
    S->>L: 前台请求（Agent 名与参数）
    L->>A: 挂载该 Agent 的工作区和原生配置
    U->>A: 交代具体任务
    A->>C: MCP → gateway → Core（Bearer）
    A-->>S: 退出 Agent 后继续原 Shell
```

- 容器进入后停在 Bash。用 `slatehand-help` 查看命令；参数交给所选 CLI。输入 `exit` 退出 Shell 并回收网关。
- AGY 的登录提示和 DSH 的本机 Web 页面只在手动运行对应命令时出现。入口在项目任意阶段可用。

### 项目会话的第一次读取

启动器把 `PROMPT.md` 写到工作区 `AGENTS.md`，Claude Code 另有同文的 `CLAUDE.md`。项目 MCP 的
`instructions` 和工具说明也给出首次读取顺序。收到首个项目请求或重连后，Agent 从 `startup.json` 取
`project_id`，用 `read_workflow` 读取最新状态，即使用户直接指定了某个 Segment 也一样。

- `data.project_experience.count` 为零时跳过经验读取。非空时，先用 `read_details(kind="project_experience")`
  读取条目，不传 `ids`，超长时用 `pagination.next_cursor` 续读。在建议、创作、审片或执行前采纳与本次任务相关的经验。
- 同一会话已读且内容哈希相同可复用。哈希变化、用户提示更新或已读内容丢失时重读。经验正文不授予权限，
  用户当前指令优先。经验由人类维护或由 Agent 按用户要求增删改。Core 不记录会话已读状态，也不据此阻止生产。
- 工作区只给任务入口与执行边界。专业细节先读对应的 `read_professional_contract` 入口，再按
  `resource_index` 选择参考和插件正文。项目经验不进入启动文件、专业契约或 Playground。

### 调试模式

「进入容器」面板勾选“调试模式”时，启动命令末尾追加 `--debug`。启动器把它传给容器内的 `client.py start`，
后者把 `integrations/slatehand_mcp/debug_prompt.md` 放在工作区 `AGENTS.md` 最前面，并在 `startup.json` 写入
`"debug": true`；原生 Agent 随后启动的 MCP adapter 据此追加 `--debug`，把同一段文字放在 MCP `instructions` 最前面。

调试提示词要求 Agent 以第一优先级、按“类型 / 现象 / 预期 / 影响 / 建议”的固定格式，立即汇报遇到的 Core 错误、
不合理设计与文档不一致，区分已复现与推测。它不授予任何额外权限，也不允许为验证问题擅自写入或生成。
不带 `--debug` 重新连接即恢复普通模式（`startup.json` 不含 `debug`，`AGENTS.md` 与 instructions 不含调试段落）。

## 授权模型

```mermaid
flowchart TB
    subgraph local[本机一键接入（start.sh 默认）]
        lc1[浏览器 caller：human<br/>project.read · human.write · workspace.manage]
        lc2[项目 Agent caller：agent · 单项目 · 30 天<br/>project.read · mutate · propose · execute]
        lc3[Playground Agent caller：agent · 无项目 · 30 天<br/>playground.use]
    end
    subgraph custom[自定义部署（--access-policy-file）]
        cp[策略文件 version 2<br/>callers: id · role · project_ids · capabilities<br/>expires_at · token_sha256 · grants]
    end
    local -. 二者互斥 .- custom
```

**本机一键接入**：`server/local_connection.py` 在 `--local-connection-directory` 下只通过当前用户独占的 Unix socket
（0600）签发身份；HTTP 不提供此管理动作。服务从启动起就需要身份，没有匿名 human fallback。所有写 cookie 的请求校验固定
本机 Web Origin；Agent Bearer 与 cookie 人类身份分别验证。它只防御非宿主权限的进程，不防御宿主管理员。

**项目执行委托**（`project.execute`）：替代逐命令 grant，覆盖整个 Agent 操作白名单，但不绕过有效期、项目范围、Core schema、
状态、revision 与 proposal 归属校验。Agent 可采用 Keyframe、对白 WAV、Segment 视频、接缝修复、其他参考图、地点图片与引用库候选。Approval、业务状态修补和浏览器专用写路由由人类权限控制。Core 不读取外部对话，也不声称能验证指令来源。

**自定义部署**：策略根严格为 `{version: 2, external_mutations: false|true, callers: [...]}`；策略文件由服务用户持有，必须是普通文件、
0600、无 symlink 祖先，**每次请求重读**——失效、撤销、损坏都直接拒绝。Bearer 只经受保护渠道交付，不进入 URL、日志或业务 JSON。
没有 `project.execute` 时，每条写命令都需要一条精确 grant：`{id, project_id, command_digest, expires_at}`，摘要绑定命令名、全部参数与
原 revision；这类请求保持严格 revision CAS，不做按实体的 rebase。

**未配置任何策略的开发服务**是匿名模式，**不得交给外部 Agent**。

## 隔离拓扑

```mermaid
flowchart LR
    subgraph container[Agent 容器：非特权 · 只读根 · cap-drop · 无宿主 home/作品/源码/Docker socket]
        agent[原生 Agent] --> mcp[slatehand_mcp stdio]
        agent -->|模型 API| tunnel
    end
    subgraph gwbox[gateway 容器]
        route[Core 路由白名单<br/>只放行当前项目 Core 路径]
        tunnel[认证 HTTPS CONNECT<br/>只允许 443 · 全部解析结果为公网 IP<br/>普通目标连接已校验 IP]
    end
    mcp --> route --> core[Core 127.0.0.1:8765]
    tunnel --> internet[(公网模型服务)]
    tunnel -->|固定 Google / OpenAI / Anthropic 域名 · 公网预检| proxy[受信宿主 HTTP 代理<br/>保留域名分流] --> internet
```

- 内部网络只有两类出口：当前项目的 Core application/Asset 路径，与公网 HTTPS 隧道（TLS 端到端透传，gateway 不解析模型协议、不读凭据）。
- gateway 不设自己的请求体上限，按块把请求体转发给 Core；大小只由 Core 按路由裁决（application command ≤ 2 MiB），超限返回结构化 `request_too_large`。
- 系统 DNS 返回非公网地址（本机代理的 Fake-IP）时，gateway 用固定的 `https://1.1.1.1/dns-query` 重新解析 A 记录（直连失败且配置了宿主代理时经宿主代理 CONNECT 隧道访问同一 `1.1.1.1:443` 并保留证书校验）；仍非公网则拒绝。
- 启动器优先从宿主 `HTTPS_PROXY`（兼容小写与 `HTTP_PROXY`）读取代理；变量未设置时，macOS 从当前系统
  HTTPS/HTTP 代理读取。只接受无认证的本机 HTTP 代理，只向 gateway 传入端口。
  gateway 的 `HOST_PROXY_TARGETS` 列出的固定 Google（AGY）、OpenAI（Codex 工作区查询、登录和推理）与 Anthropic（Claude Code 登录和推理）域名通过公网预检后，保留原域名经受信宿主代理 CONNECT，
  继承宿主的域名分流；此分支由宿主代理再次解析厂商域名。其它目标仍连接已校验 IP，拒绝 DNS 重绑定。
  宿主代理失败返回 502，不回退直连；Agent 不获得宿主代理地址或直接宿主网络权限。CONNECT 隧道开启 TCP keepalive；启动器在收到 `SIGTERM`/`SIGHUP` 时同样回收临时容器与隔离网络。
- Shell 的工作区及 Bash 历史在 `slatehand-shell-<project_id>` 卷。Agent 仅挂自己的
  `slatehand-<agent>-<project_id>` 和原生配置卷。项目委托保留在宿主，启动时交给对应 Agent，Shell 无项目凭据。
  两侧的 `/workspace` 各自独立，退出 Agent 后回到原 Shell 的目录和环境。
- 同一项目（或 Playground）可以用同一条命令同时启动多个终端，同一种或不同 Agent 都行。每次进入有独立 Shell、网络和 gateway，
  同种 Agent 共用工作区卷和 profile 卷，委托凭据也相同。工作区文件一律原子替换，实例之间不会读到半截内容。
  调试标记写在共享的 `startup.json`，以最近一次启动为准。Core 串行提交写入并校验 revision 与任务作用域。
  有明确 Scene 范围的 Keyframe proposal 等待提交时，局部脚本、对白、旁白、Keyframe 和视频命令按实际写入目标判定冲突。
  新的 proposal 仍占用同一个导演工作流槽位。跨场编辑成功后，原 proposal 的工作集事实仍相同即可按当前 revision 提交。
- npm 缓存使用可写的 `/tmp/npm-cache`；Pi 扩展持久化在 profile 卷。
- 这一边界缩小绕过面，但应用层校验仍然完整保留，部署隔离不复制领域规则。

## MCP 工具

项目 scope 的 `tools/list` 发布 40 个工具（逐字节基线见 `tests/fixtures/mcp_project_tools.json`）。工具仅接受当前项目与权限范围内的类型化参数。候选采用包括 Keyframe、对白音频、Segment 视频、接缝补片、其他参考图、地点图片与引用库选择。所有工具顶层与嵌套参数都拒绝未知字段，条件参数用公开 `oneOf` 表达，MCP runtime
与 schema 共用同一参数矩阵。参数不合法时返回 `invalid_arguments`，`message` 写出第一处问题，`issues` 逐项给出字段路径、原因与期望约束
（见[错误契约](error-contract.md#参数错误的定位信息)）；operation 数组按 `op` 判别，`edit_script` 的 `insert_shot` 以同名定义发布，
`attach_to_segment_id` 与 `new_segment` 二选一也写在公开 schema 中。

| 分组 | 工具 | 翻译为 |
| --- | --- | --- |
| 读取 | `read_story` | `project.get_projection`（outline 用项目 scope；scene/shot/segment 必须给 `scene_ids`；`parent_id` 只用于 segment 且是 Scene ID；Shot 与 Segment 都直接属于 Scene，shot 层给出 `segment_ids`、segment 层给出 `shot_ids`；Segment 的 `dialogue_lines` 给出稳定 `id` 与完整写回字段，脚本编辑前应带 `text` 扩展读取完整正文；`video_prompt` / `keyframe` 扩展只用于 segment；Segment 的 `selection` / `keyframe` / `video_prompt` 扩展同时给出 `video_inputs`，含其他图片规划与实际绑定；`video_prompt` 扩展不重复 `video_inputs`、不内联 `bindable_assets`（绑定素材时读 `read_professional_workset`）；`keyframe` / `video_prompt` 前置未满足时该扩展为 `{available: false, reason}`，其余内容照常返回） |
| | `locate_story` | `project.locate_story` |
| | `read_details` | `project.get_details`（`keyframe` / `location` / `location_image` / `character` 给 1–20 个目标 ID，`video_seams` 给 1–20 个 Scene ID；`director_plan`、`project_experience` 与 `audio_assets` 不带 `ids`；只读，可按游标续读） |
| | `read_professional_contract` / `read_professional_workset` | `project.get_contract` / `get_workset`（支持 `if_hash` 内容协商与分块续读） |
| | `read_workflow` | 主流程 + handoff + contract hashes |
| | `read_media_input` | 受控 Asset 内容（见下文） |
| | `list_candidates` / `read_run` / `read_request` | 对应读取命令 |
| 选择 | `select_keyframe_candidate` | `keyframe.select_candidate`（`keyframe_id` + `source=generation\|keyframe\|asset` 与 `source_id`，分别改写为该帧成功、未隐藏的 `keyframe_image` 或抽帧 `generation_id`、另一 Keyframe 当前选中图 `source_keyframe_id`、任一项目图片 `asset_id`） |
| 音频 | `trim_audio` | `asset.trim_audio`（用 `read_details(kind="audio_assets")` 找音频，传 `asset_id`、`start_seconds`、`end_seconds` 和可选 `name`。同步返回 `data.output_asset` 与 `data.reused`，可用返回的 ID 试听或另行选用） |
| 选择 | `select_dialogue_candidate` | `dialogue.select_candidate`（齐声时从 `selection.dialogue_audio[].tracks` 获取各声部 `target_id`，用于逐人生成与选音。再按整句 ID 传 `mix_starts` 覆盖全部声部合成采用。普通选音用 `dialogue_line_id` 加本句成功、未隐藏的 `generation_id` 或带时长的项目 WAV `asset_id`；从 `read_story` 的 `selection.dialogue_audio` 可查其他对白的已选 Asset；换选会清空该 Segment 全部发声起点，之后用 `set_dialogue_timing` 重新校准） |
| | `select_reference_image` | `video.select_reference_image`（Scene scope、Segment ID、0–8 槽位；`source=generation\|keyframe\|asset` 配 `source_id`，或 `source=remove`；`description` 留空沿用已绑定说明或卡片规划用途） |
| | `select_location_image` | `location.select_image`（`image_id` + `asset_id`：该条目成功、未隐藏候选的产物 Asset，或任一项目图片；全景条目校验 2:1，全景取景子图只接受自己的裁切产物） |
| 视频 | `select_video_candidate` | `video.select_candidate` / `video.clear_selection`（`scene_id` + `segment_id` + 产物 `asset_id`，`null` 清除） |
| 接缝 | `generate_seam_repair` / `preview_seam_repair` / `select_seam_repair` | `video.generate_seam_repair` / `video.preview_seam_repair` / `video.select_seam_repair` |
| 规划 | `submit_proposal` | 统一入口：`capability` + `payload`；schema 按 capability 与 `payload.action` 公开完整字段：request（`raw_user_instruction`；keyframe 另需 `scene_ids` 与 Segment `target_ids`）/ get、cancel（`request_id`）/ submit（`request_id` 加内联 `proposal` 或受限 `proposal_source`）/ reject（`request_id`、`reason`） |
| 编辑 | `edit_script` / `edit_narration` / `edit_locations` / `edit_keyframes` / `edit_references` | 各自的 `*.apply_operations` / `narration.update_cue` / `reference.apply_operations`（角色卡、造型、造型图、参考音色与旁白身份的增删改与选定，字段形状随 `reference_library` 契约下发）；`edit_narration.fields.clear_selected_audio = "zh"\|"en"` 独占一次调用并翻译为 `narration.clear_selection`；`edit_locations` 的 scope 是 `location_ids` / `scene_ids`，可编辑地点、状态、陈设、独立图片和 Scene 绑定，字段形状随 `location` 契约下发；`edit_script` 的 `insert_shot` 必须给出 `attach_to_segment_id` 或 `new_segment`，Segment 操作以 `scene_id` 为容器，保留已有对白须回传其 `id`，删除已有对白须经用户确认后列入 `dialogue_removals`（见[对白守恒](control-flow.md#对白守恒)）；`edit_keyframes` 的 `update_frame_fields.fields.extraction_suggested` 标记或取消“建议抽帧”，`fields.reuse_keyframe_id` 设置或取消（`null`）“建议复用”来源，`clear_selection` 撤销本帧选择 |
| | `save_video_prompt` / `save_keyframe_prompt` | 不带 `recipe_inputs` 时 `video.set_prompt`；带 `recipe_inputs: {bindings, params}` 或 `attach_dialogue_audio` 时 `video.update_recipe_inputs`（正文整体保存，绑定按槽位、参数按键合并）；两者回执 `data` 带写入后的输入摘要 / 单项 `update_frame_fields` |
| | `save_reference_image_plan` | `video.save_reference_image_plan`（Scene scope、Segment ID、0–8 槽位与完整画面计划；可规划任意图片内容，不生成、不选择） |
| | `add_project_experience` | `project.add_experience`（按用户要求向当前项目的经验板添加一条正文，使用 `read_details(kind="project_experience")` 查看已有条目） |
| | `update_project_experience` / `delete_project_experience` | `project.update_experience` / `project.delete_experience`（用 `entry_id` 定位已有条目，修改时带新正文 `text`） |
| | `set_video_recipe` | `video.set_recipe` |
| | `unlock_production` | `visual_production.unlock` |
| 生产 | `generate_media` | 单目标 `narration.generate`（必须给 `language`）/ `location.generate_image`（`location_image`）/ `location.capture_panorama`（`panorama_capture`，创建带说明的普通子图）/ `keyframe.generate` / `video.generate_reference_image`（`reference_image`：`target_id` 为图片规划 ID）/ `video.generate` / `video.upscale` / `reference.generate_look_sheet`（`look_sheet`：`target_id` 为造型 ID，必须给 0–4 张 `identity_asset_ids` 身份参考，可选完整 `prompt_text`）/ `reference.design_voice`（`voice`：`target_id` 为角色卡或旁白身份 ID，旁白须给 `language`，必须给 `voice_description` 与 `sample_text`，可选 `seed`）/ `keyframe.extract_frame`（`frame_extraction`：`target_id` 为 Segment 首帧 Keyframe ID，可选 `frame_index`，省略取倒数第 5 帧；来源与可用性见 `project.get_details` `kind=keyframe` 的 `start_frame_extraction`） |
| | `media_batch` | `keyframe` 的 `start` / `continue` 对应 `keyframe.generate_batch` / `keyframe.continue_batch`；`location` 的两种 action 对应 `location.generate_set`（`target_ids` 启动、`run_id` 继续）；`video` 以 `start` 调用 `video.generate_batch`，指定 `scope="scene"` 加 `scene_id` 或 `scope="project"`，可选 `include_selected=true` 为已选片段生成新候选 |
| | `assemble_media` | `animatic.generate_scene` / `final.assemble_scene` / `final.assemble` |
| | `manage_generation` | `generation.wait`（只观察，可省略 `expected_revision` 与 `idempotency_key`，≤ 100 个目标）/ `cancel` / `retry`（各 1 个目标）/ `dismiss`（≤ 20 个目标，一次原子隐藏） |
| | `cancel_run` | `run.cancel` |
| 提醒 | `ring_alarm` | `alarm.ring`（`message`；见下文主机闹钟，不读写项目） |

另有 6 个**可调用但不在 `tools/list` 中下发 schema** 的旧名：`read_human_handoff`、`read_workflow_state`、`script_proposal`、
`reference_proposal`、`location_proposal`、`keyframe_proposal`，供尚未更新的客户端使用。

MCP 约定：

- 工具默认以顶层 `oneOf` 发布条件参数。Claude Code 会静默丢弃带顶层 `oneOf` 的工具，因此启动器给它的 adapter 加
  `--flat-tool-schemas`：去掉顶层 `oneOf`，裸 object 字段（`submit_proposal.payload`）取各分支完整字段，分支条件写入工具说明。
  只改变发布形状，运行时参数矩阵与 `invalid_arguments` 不变；其它 Agent 仍收到逐字节基线。
- Antigravity CLI 启动器将接收对象数组的工具注册为 eager 工具，AGY 按各自的 schema 直接调用。其它工具沿用懒加载。
  已打开的 AGY 会话可退出后通过原项目连接命令重新启动，再恢复会话。
- 读工具的幂等键由 MCP 生成，不暴露给模型；写工具的 `idempotency_key` 必须由模型提供，不同动作不得复用。
- 为兼容会把可选字段补成 null 的原生连接器，MCP 把非当前 action 的 null 归一为省略；任何非 null 越界值仍拒绝。
- 大型 submit 可将完整 object JSON 写入 Agent 自己的固定 `/workspace/proposals/<request_id>.json`，调用时只传
  `proposal_source={kind:"workspace_json", byte_count, sha256}`。MCP 不接受任意路径，只读取 request ID 决定的普通文件并拒绝
  symlink、非 UTF-8、非 object、超过 1 MiB 或校验变化；文件只是不受信的传输缓冲。解析后仍由 Core 在当前 request/revision 下
  对完整 proposal 做同一套 schema 与领域校验，成功时一次原子写入，半成品不成为项目 authority。
- 每个结果的 text content 都是完整 JSON，`structured_content` 携带同一份数据；只读 text 的客户端（如 AGY）与只读
  `structured_content` 的客户端都能直接拿到结果，不需要经 shell 转调 Core。
- 项目写入与进行中的 Agent 请求冲突时，HTTP 409 `action_not_allowed` 带出 `reason=active_task_conflict` 和
  `active_task`。停止受阻操作，保留原始错误与目标，报告给用户。对共享凭据下发现的 proposal，恢复或取消均需要用户明确指定。
- 错误信封保留 Core 原始 `code`，并区分 MCP schema、连接器与 Core 各层（见 [错误契约](error-contract.md)）。

### 接缝修复与视频选片

1. 用 `locate_story` 找 Scene ID，再用 `read_details(kind="video_seams", ids=[scene_id])` 取得同一镜头、两侧已选片的接缝，读取 `right_segment_id`、源 Asset、接法和可用状态。
2. 用 `generate_seam_repair` 提交候选，按回执的 Generation ID 用 `manage_generation` 等待，或用 `list_candidates(kind="video_seam_repair")` 按右侧 Segment 查询。
3. 用 `preview_seam_repair` 看同一个 1.5 秒窗口。`generation_id=null` 返回当前接法，给候选 ID 返回实际回贴效果。返回带时间戳的取样画面与原音轨，`delivery="file"` 可取可播放的 MP4 副本。
4. 用 `select_seam_repair` 显式采用候选或传 `generation_id=null` 撤下。采用应用于下一次 Scene 装配。换片后，旧补片会自动撤下。

使用 `select_video_candidate` 选片前，先用 `list_candidates(kind="segment_video")` 找目标片段的候选，可用 `read_media_input` 查看产物。传成功候选的产物 `asset_id` 选用，传 `null` 清除当前选择。

## 专业能力

七项专业能力以固定 Skill 包形式保存在 `core/director_proposals/skills/`，通过 `read_professional_contract` 交付。MCP 首读返回入口和资源目录（名称、字节数、SHA-256），用 `resource_names` 一次选择本任务所需资源；显式 null 领取全包。仅对已经读过的同一查询使用返回的 hash。
Skill 是 Agent 的唯一规则来源，不依赖任何 Agent 品牌。

| capability | Skill | 工作集 scope | 产出 |
| --- | --- | --- | --- |
| `reference_library` | `slatehand-reference-library` | 项目（脚本已确认） | 按脚本角色 ID 补造型与音色，按旁白 Cue 补独立旁白身份 |
| `script` | `slatehand-structured-director-script` | 项目 | 结构化脚本 proposal：登记角色，先设计 Shot 再打包 Segment；含模型无关的 cinematic director intent 契约 |
| `narration` | `slatehand-narration-review` | `scene_ids`，可指定 Cue | 中英旁白正文、seed 与 recipe_params（经 `edit_narration` 保存） |
| `location` | `slatehand-location-planner`（参考 `location-bible.md`、`view-coverage.md`） | 项目（要求已有脚本） | 地点、陈设、主光、状态、可选独立图片与 Scene 绑定的增补 proposal |
| `keyframe` | `slatehand-keyframe-planner` + `slatehand-keyframe-sequence` | `scene_ids` + 可写 Segment `target_ids` | Keyframe 计划 proposal：`segments[]` 首尾计划、角色造型与承接关系；地点只作语义上下文 |
| `video_prompt` | `slatehand-video-prompt` + 当前插件的专业 Skill | 恰好一个 Segment | 视频正文，以及用户要求时的 recipe 参考素材与机制参数（经 `save_video_prompt` 保存） |
| `song_prompt` | `slatehand-song-prompt` + 当前文字生成音乐插件的 Skill | 无工作集（只读契约，上下文经 `read_story` / `get_details`） | 只在对话中交付的 Playground 文字生成音乐参数（风格描述、歌词等），由用户复制到 Playground 生成；不写入项目 |

- Keyframe 契约另附 `production/slatehand-keyframe-sequence/SKILL.md`：全流程制作或专项连续生产关键帧时，
  先打样确立基准，再按依赖与锚点帧排序，逐帧看图审核、按原因重试（每帧有预算）、选图或原样复用已选帧后推进批次，
  隐藏有明确依据的不合格候选并如实汇报。它只是 Skill
  层的软约束，不产生 proposal，也不新增 Core 门禁。
- 六个生产契约共同附带 `slatehand-consistency-review`：修改前预检授权范围内的上下层联动，提交后重读核对；只读校对不修改；
  需要越出授权范围时先说明。它是共享工作原则，不是第七个生产阶段。
- 工作集返回当前 revision 的事实、输出 schema 与 provenance：
  - 图片写作统一遵守 `slatehand-image-prompt-writing`。地点与 Keyframe 契约默认附带 `global/` 下的该 Skill，
    图片工作集的 `image_prompt.global_skills` 提供资源索引与哈希，`recipes` 补充当前模型标签。
  - 随当前绑定插件发布的提示词 Skill 只在对应专业契约中交付全文
    （`plugin/<skill>/<file>` 资源）；工作集的 `plugin_skills` 只是目录（资源名、sha256、字节数）。契约可用 `if_hash` 缓存，
    逐 Segment 读取工作集不再重复传输 Skill 正文。
    有输入图时在 `prompt_text` 顶部逐图写“真实标签: 用途与保留边界”，空行后正文逐图引用，不写文件名；无图时只写正文。
    默认标签为 `<PictureN>`；插件可以约定别的标签（例如多图 `<imageN>`、单图“图片”）。
  - MCP Keyframe 工作集指定 target_ids 时只交付目标 Segment 的正文、绑定、相关参考；需要整场及全项目参考索引时指定 `keyframe_context="scene"`。proposal 使用完整 Scene 上下文。局部读取可以用 `fact_keys` 选取所需事实，传空数组查看目录。工作集提供上下文，并明确 `context_segment_ids` / `writable_segment_ids`
    （`target_segment_ids` 与后者相同）、锁定节点、辅助图映射，以及按 Scene 裁剪的 `saved_keyframe_plan`（未建立时为
    `not_established`）。`scenes[].segments[]` 按顺序给出覆盖的 `shots[]`、派生可见角色与 `continues_from_previous`；
    Scene 给出可选 `location_id` / `state_id`，proposal 写 `segments[]`，每个 Segment 给 `frame_strategy=none|start|end|both`、启用端点计划与可选 `reference_images` 规划，以及
    `continues_from_previous`。每个可见角色的造型条目给出 `look_id`、名称、使用场合、已选造型图 `selected_asset_id` 和派生的
    `has_image`，Agent 可将该 Asset ID 直接交给 `read_media_input` 查看受控原图。
    已建立关键帧的实际 `image_inputs` 给出 `asset_id`、`label`、`roles`；这些只表示实际输入，不代表图片内容或使用意图，输入变更后重新读取映射。关键帧工作集、`saved_keyframe_plan.keyframes`、`read_details(kind="keyframe")` 与 `reference_image_plans` 还会附带当前图片插件 `prompt_linter` 给出的 `prompt_problems` 软提示（不进入依赖阻塞，也不拒绝生成）。
  - 地点工作集给出完整导演方案、画幅、每个 Scene 的标题/梗概/设定与当前地点/状态，全部 Shot 的构图、运镜、动作与可见角色，
    以及完整地点库（每张独立图片带 kind、强制说明、生成计划、参考图与选图状态）和图片插件的
    `image_prompt` 约定。request 回执内嵌的冻结工作集不带 `image_prompt`，以 `read_professional_workset` 为准。
  - `read_professional_workset` 的 `keyframe` 与 `video_prompt` 工作集提供同范围的 `keyframe_review`，可用 `fact_keys` 单取。每段列出当前启用端点的制作计划及段内严格计划 ID（`planned_ids`）、实际启用且已选的端点及当前 recipe 严格绑定（`frame_inputs`）、是否仅绑定造型或地点资料图（`material_images_only`）和缺少入镜线索的角色（`unverified_character_ids`）。已选 Keyframe 和段内生图产物按 Asset 追溯声明的可见角色，造型、地点和取景资料不作人物入镜证据。无声明的手工图、抽帧也可能适用，使用 `read_media_input` 审看。复查信息不写入 proposal 冻结事实。
  - Keyframe 与视频工作集的 `video_inputs[]` 给出每个 Segment 的当前 recipe、合法 `frame_strategies`、媒体槽位与
    `require_any`、已绑定独立参考与已保存 `reference_image_plans`。无需锁定起止画面时可按 recipe 选择 `none`，通常用其他图片承载本镜头的段内关键帧；
    关闭端点无需编造正文，Core 保留其历史计划。可选 `segments[].reference_images[]` 按 0–8 的 `slot_index`
    增补无时间位置参考图规划，不生成、不选择、不改变已有视频绑定；已有成功候选和选图受到规划保护。
    其他图片可为任意内容，不限角色、地点或关键帧。`save_reference_image_plan` 可单独新建或编辑其中一张；
    `generate_media(kind="reference_image", target_id=<规划ID>)` 单独生成候选，经 `select_reference_image` 选入对应卡片后才进入视频输入（Agent 或人类均可）。
    `reference_image_plans` 给出稳定 ID、正文与选图状态；没有生成计划的已绑定图片也会出现在 `reference_inputs`，
    每张已保存规划还给出其生图用 `image_inputs`（含角色造型参考），无法解析时给出 `image_inputs_error`；
    其中 `slot_index` 是当前媒体槽位中的位置，`asset_id` 可直接交给 `read_media_input` 查看真实图片。
  - Keyframe 工作集另给出当前 Scene 使用的 `location_library` 语义（含该地点图片的强制说明）与全项目 `location_images`
    索引（图片 ID、名称、kind、所属地点、是否可参考）；这些只帮助 Agent 理解空间，不会自动成为 Provider 图片输入。
  - 专业工作集只给导演脚本、本次目标与其它对象的极简索引：`referenceable_keyframes` 不含画面正文，地点规划不含原始导演方案全文与
    地点图片说明；完整详情由 `read_details` 按 ID 读取（`director_plan` 不带 ID）。
  - 视频工作集给出当前 `video_recipe`（槽位与参数声明、`editable_params`）、`context`（含 `scene.driver`，决定无对白时是否声明预留旁白通道；
    `context.shots` 按覆盖顺序列出 Segment 的每个 Shot（构图、运镜、动作、声音、可见角色名与视图建议名）；
    `segment.continues_from_previous_segment` / `continues_into_next_segment` 表示相邻 Segment 共享边界 Shot 的延续关系；
    `segment.dialogue[]` 的 `on_screen` 为 null 表示引用库外的临时说话者）、`dialogue_timing`（已选 WAV 的真实起点、时长与最晚结束时间，以及首句前 `lead_seconds`、末句后 `tail_seconds` 余量与不足 0.5 秒时的 `breathing_hints` 软提示；段尾按插件实际输出时长计算；未完成 TTS 时明确标记未就绪）、插件可在 `context` 中给出实际输出时长（H3 为 `output_duration_seconds`：请求时长向上取到模型帧网格后的成片长度）、`prompt_dialogue`（按剧本顺序的说话者、原台词与实际 `audio_label`；台词只能按插件 Skill 写进正文一次）、`prompt_problems`（插件检查已保存正文得到的格式与参考图问题，只是软提示、不阻止生成）、`asset_inputs`、`plugin_skills`（插件 Skill 目录，
    全文在 `video_prompt` 契约中）、`character_visuals`（本段可见角色的造型资产、是否出现在已启用首尾帧、已绑定参考图标签及完全未锚定的角色清单 `unanchored_characters`。每套造型的 `in_segment_plan` 表示本段启用的首尾帧或当前 recipe 的其他图片计划显式选择了它，`bound_label` 只在附加图片实际绑定其当前选图时给出标签），以及 `recipe_inputs`（已保存的 `{bindings, params}`；`save_video_prompt.recipe_inputs` 只需给出要改的槽位与参数）与
    `bindable_assets`（当前 recipe 显式槽位可接受的项目 Asset：`asset_id`、`name`、`media_type`、`duration_seconds`、`slots`；
    只列导入素材、引用库与地点库已选资源、本 Scene 已选的关键帧/旁白/视频与显式媒体参考）。标签按 manifest namespace 由 Core 计算，绑定变化后重读
    工作集取新标签；插件只转换自己的专业格式。软时长提示来自插件 hints，超过只提示、不拒绝；缺帧直接拒绝。
- 用户的修改要求与语言偏好由 Agent 作为用户输入单独处理，不当作 Core 事实。

### 程序化渲染

单语言项目中无对白的 Segment 可从 `video_prompt` 工作集的 `render_options` 选择程序化渲染 recipe。
经 `set_video_recipe` 切换后，重新读取同一工作集。它给出画幅、时长、Shot 描述、旁白原文与 Scene 内起点、
已有图片素材及插件 Skill。Agent 用 `save_video_prompt` 把源码写进 `recipe_inputs.params.composition_source`，
`prompt_text` 填空字符串，同时可绑定图片。按同一 `generate_media(kind="video")` 提交渲染。用户在导演台审核和选片。

## 主流程读取

`read_workflow`（`project.get_workflow_state` + `get_handoff`）返回：

| 字段 | 含义 |
| --- | --- |
| `current_stage` / `stage_status` | 主流程焦点（见 [生产工作流](production-workflow.md#全景)），不是能力锁 |
| `keyframe_review` | Agent 用的非阻塞复查摘要，按脚本现状计算，排除程序化渲染。主流程在对白、关键帧或视频时，Agent 写回执也带紧凑摘要。 |
| `required_next_actions` | 主流程下一步，结构化对象：`action`、`tool`、`target_ids`、`human_only`、`requires_explicit_user_request`，以及精确 `generation_ids`、`batch_id`、候选类型与当前真实候选数、Web 入口 |
| `recommended_next_actions` | 不阻塞主流程的可选建议，结构同 required；当前只有地点：规划（`location.request_proposal`，只带缺口数量）、成套生成（`location.generate_set`）、继续在途地点批次（`location.continue_set`） |
| `blocked_actions` / `blocking_prerequisites` | 以动作命名空间为 key 的已知写入阻塞及原因 |
| `active_task` | 只表示占据主流程的 proposal / run / 批次 |
| `activity_summary` | 全项目非终态 Generation 数量；并行任务看 `task_discovery` |
| `workspace_capabilities.unlocked` | 累计解锁层 |
| `allowed_actions` | 人类 UI 能力，**不是**主流程下一步 |
| `project_experience`（handoff） | 条数 `count`，非空时另带按条目 ID 与正文顺序计算的 `hash` 和读取指引 `instruction`。不含正文，不进入写回执的紧凑 workflow。 |
| `task_discovery`（handoff） | 从 run、ApplicationRequest、Generation 派生的活动/最近任务；未指定 `limit` 时返回全部进行中任务与最近 5 条已结束任务，更早历史经 `next_cursor` 分页，cursor 绑定 observation revision。`active` 每项带 `active_reason`：`task_status` 表示任务本身未结束；`open_batch` 表示 run 已结束、只因所属批次未终结而保留，附 `batch_phase`（如 `blocked_on_dependency`、`awaiting_explicit_continue`），不占用算力 |

关键约束：

- 候选数只统计当前可审核的候选：成功、未隐藏、产物仍存在且类型正确、目标仍在当前计划中并满足选择约束。
  Agent 必须在同一 revision 用 `list_candidates` 复核，不能根据卡片存在、历史成功或 `allowed_actions` 推断。
- Narration Scene 选齐 TTS 但仍无 Shot 与 Segment 时，主流程返回 `script.apply_operations`（`reason = narration_shot_plan_required`，目标为缺
  Shot/Segment 的 Scene）。规划 Shot 与 Segment 的那次写入由 Core 自动校准时序并建立生产基线，没有人工确认时序步骤；无法校准时返回
  `reason = narration_timing_conflict` 的 `script.apply_operations`，`message` 给出具体原因。
- `active_task = null` 不代表项目没有任务；并行 Generation 与 run 由 `task_discovery` 单独列出。
- 专业工作集在非当前阶段仍可读。`not_current_stage` 表示主流程相关性，`mutation_blocked` 表示已知工作流前置或当前任务对目标
  范围的编辑阻塞。`allowed_actions` 仅描述人类 Web 入口，Agent 应按工作集和正式命令判断局部可写性。
- proposal 的 `active_task.phase` 与 `task_discovery.status` 在同版观察使用同一语义，例如 `awaiting_agent_submission` 或
  `workset_stale`；持久 run 的生命周期另列为 `run_status`。等待提交期间没有 Core 后台模型任务。
- `request_association=current_caller` 表示凭据匹配。`session_association=unverified` 表示 Core 无法据此识别 Agent 会话。
  本次请求直接返回的工作集带提交动作；发现同凭据的其它工作时，恢复动作需要用户明确指定。其它 caller 的请求在发现界面隐藏请求键和动作。
- **镜头复查**　按 Segment 统计实际计划与输入。人物段由覆盖 Shot 的可见角色确定，只有画外对白不计。至少 5 个人物段且其中至少 80% 没有任何可见角色的入镜线索时提示 `sparse_character_frames`。有人物但全片无计划也无帧绑定、人物段只有造型或地点资料、同场重复出镜的角色没有入镜线索、同 Shot 拆段缺帧参考时分别提示。摘要最多列三个示例，复查按授权范围读各场。提示不代表实图结论，不推断用户是否主动省略，也不进入动作或门禁。
- **推荐动作语义**：`recommended_next_actions` 永不进入 `required_next_actions`、不改变 `allowed_actions` 与门禁。Agent 读到后向用户说明
  收益与可选性并提议，收到用户明确指令才执行；用户只说“推进”“下一步”时不执行推荐动作。推荐只在引用库已确认、生产基线已建立且无
  活动 run 时出现；视觉生产解锁后只保留在途地点批次的继续提示。

## 媒体读取

`read_media_input` 按当前项目或 Playground 的 Asset ID 读取清单，再从配置的 Core 地址流式获取字节，校验 MIME、长度与 SHA-256。
读取使用当前状态与权限。工具参数只接收 Asset ID 和审看选项；网络请求只发往固定 Core 地址。

- PNG、JPEG、WebP 和小音频可直接返回 MCP 图片或音频内容。大图返回缩放预览，大音频可按区间审听 WAV。
- MP4 默认审看前 15 秒，返回最多 8 张带实际时间位置的帧和对应区间的 WAV。可用 `start_seconds`、`duration_seconds`（单窗最多 30 秒）、`frame_count`（最多 12 张）与 `tracks` 调整数目、区间及所需媒体轨。用 `next_start_seconds` 顺次审看任意时长的素材。取样帧描述会标明时间，音轨使用第一条音频流。
- `delivery="file"` 交付经校验的完整原文件副本。支持本地媒体文件的客户端可连续观看和审听，也可在隔离环境内进一步裁剪或转码。启动器把副本保存在当前容器的临时目录；独立 stdio 连接默认在进程结束时清理。原文件的实际播放与模态输入由客户端处理。

试拍、候选审片或 Scene 成片诊断，从 `video_prompt` 契约按名读取 `references/scene-review.md`。报告指出素材、审看的时间范围、实际证据与返修建议。

## 主机闹钟

用户交代长线任务后可以离开。Agent 在任务完成、失败停下或需要用户决定时调用 `ring_alarm`（Playground scope 同名，
翻译为 `playground.ring_alarm`），任何 Agent 都走同一个 MCP 工具，不依赖各 Agent 自己的 hooks 或浏览器。

```mermaid
sequenceDiagram
    participant A as 外部 Agent（容器内）
    participant M as Slatehand MCP
    participant C as Core（macOS 主机）
    A->>M: ring_alarm(message)
    M->>C: POST application/commands {name: "alarm.ring"}
    C-->>M: 200 {status: ringing | already_ringing}
    C->>C: 循环 afplay Glass + osascript 对话框
    Note over C: 点“知道了”或 120 秒后停止
```

- 只需当前项目的 `project.read`（Playground 为 `playground.use`）；不校验 revision、不写回执，也不改项目或 Playground 状态。
- 同一时刻只响一个闹钟，响铃期间再次调用返回 `already_ringing`。
- Core 主机不是 macOS 时返回 `host_alarm_unavailable`，Agent 改为在回复中说明。
- 何时响铃是提示词约定：普通问答、即时完成的小操作和中途进度不响铃。实现见 `core/host_alarm/`。

## Agent 行为准则

1. 先 `read_workflow`，按 `required_next_actions` 定位技术目标，进入视频、批量或恢复时先做镜头复查。“推进”沿用既有授权，全流程或“推进直到所有视频生成”包括范围内必要的关键帧规划、打样、审选、复用和后续视频生成。明确跳过时照办，未答复不授权跳过。用户以自然语言或 `@功能名` 请求某功能时，直接映射为对应类型化动作，
   不要求用户再输入功能标签。功能提示本身不授予权限、不自动执行。
2. 写入携带最近一次响应中的 revision 与新的幂等键。revision 落后但期间改动与本次请求无关时，Core 直接按当前项目执行
   （回执 `rebased_from_revision`）；返回 `revision_conflict` 时只重读 `conflicts` 列出的对象，用户意图仍适用才发起新的写请求。
3. 断连后先 `read_workflow` / `task_discovery` 发现任务，再按任务归属和用户指令用 `read_request` / `read_run` 恢复；
   丢响应只用原参数、原 revision、原 key 重放。
   遇到 `action_not_allowed` 或同一观察版本的矛盾，最多补读一次正式工具后停止受阻操作并汇报，不自动重试、不轮询，也不读取
   `/app`、日志或文件系统追因。长线任务因此停下时调用一次 `ring_alarm`，响铃失败则直接回复。
4. 不对 `submission_uncertain` 自动重试；不靠新生成绕过未确认的取消。核查后按用户意图显式 retry，或用 `manage_generation(action="dismiss")` 放弃，
   二者都会让它退出活动任务。
5. 生成与采用分开。Agent 可按权限选用关键帧、对白 WAV、Segment 视频、接缝补片、Segment 其他图片、地点图片及引用库造型图与参考音色。其余候选、人类审核与 Approval 交给用户。
6. Segment 视频优先使用多参考 recipe（Ref2VA），FL2VA 只在无需额外参考且已选首尾帧已完整呈现全部角色所需外观或纯空镜时才考虑；含对白 Segment 用 `attach_dialogue_audio` 添加已选对白 WAV，Ref2VA 中本段每个出镜的引用库角色都必须直接绑定本场次对应造型的已选原图，即使首尾帧或段内关键帧已完整呈现角色；插件 Skill 明确委托按镜头意图选择的专项机制参数由 Agent 按段设置；按本轮制作授权补齐镜头关键帧；其它非角色造型的手工参考与机制参数只在用户明确要求时修改，只提交要改的槽位。
7. 用 `read_media_input` 自主审看图片、音频和视频，可使用原生多模态能力或处理已取得的副本。用画面和声音的实际证据支持判断；客户端只支持部分模态时，说明已覆盖部分和待确认项。

## 命令计时

Core 为每条外部 Agent 命令（项目与 Playground）追加一行 `.stories/.runtime/agent-timing.jsonl`，用于判断慢在 Core 还是慢在 Agent 自身：

| 字段 | 含义 |
| --- | --- |
| `command` / `detail` | 命令名与读取能力、kind、level 或 action |
| `request_bytes` / `response_bytes` | 请求体与响应 JSON 字节数 |
| `core_ms` | Core 处理耗时 |
| `agent_ms` | 同一调用方上一次响应完成到本次请求到达的间隔，即 Agent 思考、生成与传输耗时；首条为 null |

日志只含元数据，不含参数正文、响应正文或凭据；超过 8 MiB 轮转为 `.prev.jsonl`。

## Playground Agent

从 Playground 页面复制的命令使用 `--playground`（与 `--project` 互斥）。它获得只有 `playground.use`、`project_ids = []` 的 30 天 caller，
Shell 使用 `slatehand-shell-playground`，手动启动的 Agent 使用 `slatehand-<agent>-playground` 卷，提示词为 `PLAYGROUND_PROMPT.md`，
MCP 以 `--scope playground` 启动、只发布 5 个工具。项目 Agent 拿不到 Playground，Playground Agent 拿不到任何项目，双方都不能跨域复制
资产。详见 [Playground](playground.md#agent)。
