# 生产工作流

本文按阶段描述一个项目从导演方案到批准成片的完整业务流程：每一步由谁触发、读什么、写什么、被什么门禁。
命令的精确参数见 [命令目录](commands.md)，请求如何穿过系统见 [控制流](control-flow.md)，时序与输入编译算法见
[数据流](data-flow.md)。

## 全景

```mermaid
flowchart TB
    A[1 创建项目<br/>人类] --> B[2 脚本 proposal<br/>Agent]
    B --> C[2 确认脚本<br/>人类 script.confirm]
    C -->|需要引用| D[3 按脚本补齐引用库]
    D --> E[3 审核引用库<br/>人类 reference.confirm_review]
    C -->|无需引用| F{有旁白场吗？}
    E --> F
    F -->|有| G[4 分语言合成旁白<br/>人类试听并选定]
    G --> H[4 按实长设计旁白场的镜头与片段<br/>Core 自动校时]
    H --> J[建立生产基线]
    F -->|无| J
    J -.可选.-> K[5 地点规划与选图<br/>Agent 或人类]
    J --> Dlg[6 有对白时选定 WAV 并校时]
    Dlg --> L[6 解锁视觉生产<br/>建立关键帧与视频空卡]
    L --> M[6 判断镜头控制需求<br/>按需制作、复用或省略关键帧]
    K -.-> M
    M --> O[7 保存视频提示词与参考素材并提交生成<br/>Agent 或人类]
    O --> P[7 选择视频 · 可选超分<br/>Agent 或人类]
    P --> Q[8 Scene 成片 所选语言版本<br/>Agent / 人类]
    Q --> R[9 最终装配 所选语言版本<br/>Agent / 人类]
    R --> S[9 选择所选语言成片<br/>人类]
    S --> T([9 Approval<br/>人类])
```

**主流程投影**：Core 的 `reads/workflow_state.py` 从当前 document 派生“主流程现在停在哪、下一步必须做什么”，
不持久化第二份状态。外部 Agent 通过 `read_workflow` 读取，Web 与 Agent 看到的是同一份事实。投影的判定顺序就是
上图的门禁顺序：

```mermaid
flowchart TB
    s0{有活动 run?} -- proposal run --> p0[stage = 对应 proposal<br/>下一步：submit/get/cancel]
    s0 -- 批次执行 run --> p1[stage = execution<br/>下一步：read_run]
    s0 -- 否 --> s1{approved?}
    s1 -- 是 --> p2[final / approved]
    s1 -- 否 --> s2{有脚本?}
    s2 -- 否 --> p5[script / awaiting_proposal]
    s2 -- 是 --> s3{已确认脚本?}
    s3 -- 否 --> p6[script / awaiting_human_review]
    s3 -- 是 --> s4{待补齐引用?}
    s4 -- 是 --> p3[reference_library / awaiting_proposal]
    s4 -- 否 --> s5{引用待审核?}
    s5 -- 是 --> p4[reference_library / awaiting_human_review]
    s5 -- 否 --> s6{生产基线 = 当前脚本 revision?}
    s6 -- 否 --> p7[narration：生成 / 选择 / 规划 Shot / 修正时长冲突]
    s6 -- 是 --> s7{videos_unlocked?}
    s7 -- 否 --> s8{有待选音或校时的对白?}
    s8 -- 是 --> p10[dialogue / 准备对白]
    s8 -- 否 --> p8[visual_production / awaiting_unlock]
    s7 -- 是 --> p9[keyframe → dialogue → video → final 逐层检查实际产物]
```

## 1. 创建项目

- **触发**：人类在首页提交项目名、画幅（`16:9` / `9:16` / `2:1`）、完整 Markdown 导演方案（≤ 50,000 字符）和旁白语言。`narration_languages` 必填，仅允许 `zh`、`en`，至少一种、不重复；未选择时页面禁用创建，Core 拒绝请求。
- **写入**：`POST /api/projects` 建立 `<项目名>-<project_id>/project.json`，`status = awaiting_script_proposal`，
  标题、画幅和旁白语言永久固化。原始方案可由人类在导演台经 `PUT /structured-director/director-plan` 手工修改；Agent 无该入口。
  修改只更新原始方案和项目 revision，不自动改写或失效已有引用库、脚本与媒体。创建接口只持久化项目、立即返回，**不等待任何 Agent**。
- 单选中文或英文时，只建立该语言的音色、旁白、Scene 成片和最终成片；两种都选时才走双语流程，按较长音频校准共用画面。未选语言的字段为 null，不能提交对应语言的合成、装配或批准。
- **之后**：页面直接进入导演台并显示“结构化导演脚本尚未建立”，等待外部 Agent 通过正式入口提交脚本 proposal。

## 2. 结构化脚本

- **触发**：用户明确要求 Agent 根据导演方案生成脚本。创建项目立即返回，请求由用户发起。
- **读取**：脚本 Skill 读取当前原始导演方案、已有角色身份和必要的当前脚本。地点规划也读取当前原始方案；Keyframe 与视频提示词工作集以结构化脚本、引用库、地点与生产输入为准，不直接携带原始方案。
- **写入**：`script.submit_proposal` 可用顶层 `characters` 为新角色登记 `key` 与 `name`。Shot 和对白共享该 key。
  Core 原子分配角色及 Scene、Shot、Segment、Cue 的正式 ID，项目进入 `reviewing_script`。
- **初稿规则**：
  - `narration` Scene 只有一个语义原子的 Cue（不按标点数量判断），所选语言的轨道，**不规划 Shot**；之后规划的
    Segment 不含对白；
  - `drama` Scene 先设计 Shot，不预设 Scene 总时长；不含旁白，对白可有可无；
  - 同一内容既需要旁白又需要对白时拆成相邻的 narration 与 drama Scene，Core 拒绝在同一 Scene 混用；
  - 脚本 Skill 分两步：先设计 Shot 列表（镜头功能、构图、运镜、动作、声音与剪辑决定），再按打包规则把 Shot 装进
    Segment。Shot 列表来自剪辑决定；一个 Segment 可覆盖多个相邻 Shot（段内切镜，只用于同空间、同节拍的紧密镜头组，
    当前不超过 3 个），一个 Shot 可跨多个相邻 Segment（长镜头拆段，边界落在可截帧续拍的稳定状态）；相邻 Segment
    共享边界 Shot 即延续同一镜头并填写 `boundary_from_previous`，不共享即剪辑；
  - 每个 Segment 预计不超过 15 秒；需要精确构图控制的镜头（建立镜头、关键揭示、全场最重的镜头、严格首尾状态）
    独占 Segment；仍超过软约束的 Segment 留给生成视频前提醒，不压缩动作或台词凑时长；
  - 每条 DialogueLine 另有独立的 15 秒脚本约束：按自然语速、表演要求和停顿预计超过 15 秒时，脚本 Agent 必须
    在自然语义或表演停顿处拆成连续多条，保持原文、说话者和顺序；拆 Segment 不能代替拆长对白；
  - 已有 Segment 只在用户明确要求时拆分或合并，拆分、合并或插入后覆盖仍完整连续（打包偏好与段内切镜上限是
    Skill 约束，Core 校验完整连续覆盖但不校验 Shot 的 Segment 数量）；
  - 初稿与回改在 `reply_markdown` 简述打包理由：哪些镜头组合并进一个 Segment、为什么；
  - 脚本必须先确定镜头功能、视觉重心、空间调度、揭示路径、起止状态与连续性锚点，Keyframe 与视频提示词只具体化这些既定意图；
  - 先调度、再设计 Shot 列表。选切点时交代观众注意力或认知如何改变，动作阶段、说话人、连续运镜中的景别变化或模型时长本身不要求切镜。
    导演方案用文字明确写出的剪辑决定照做，没有独立剪辑动机的连续镜号可以合并；
  - 合并只合并摄影、不删内容：方案的节拍、台词（含引用库外说话者）、可见文字、伏笔与回收、声音与配乐入点逐项落到
    Segment 或 Shot；方案给出时间码时每个 Scene 合计时长与方案同一量级，偏差超过约 30% 或有意删减时在
    `reply_markdown` 逐条说明（Skill 约束，Core 不校验）；
  - 用户要求拆分时，拆 Segment 不改变 Shot 设计，边界落在可从上一段实际视频截帧续拍的稳定状态，后一段从同一
    时刻、同一运镜继续；两段共享该 Shot 时后一段填写 `boundary_from_previous`；
  - 初稿与多 Scene 回改先成稿、再逐 Scene 复查后提交，复查过程不进入 proposal。
- **修改**：人工表单与 `script.apply_operations` 都走同一组原子操作（见 [命令目录](commands.md#脚本)）。
  讨论不等于授权修改；Agent 返回空操作时 Core 不改变 revision。
- **确认**：人类 `script.confirm` 后，Core 按当前脚本检查角色与旁白引用。需要补齐时进入引用库，已有引用资料待确认时直接展示审核。
  无须引用或已有有效审核时立即解锁旁白层并建立可用的生产基线。

## 3. 引用库

```mermaid
sequenceDiagram
    actor U as 用户
    participant A as 外部 Agent
    participant C as Core
    participant W as Web
    U->>A: “整理角色和旁白”
    A->>C: reference.request_proposal(raw_user_instruction)
    C-->>A: request_id + 当前脚本及待设计角色 + 卡片输出 schema（冻结工作集）
    A->>A: 读 Skill、按脚本角色 ID 撰写卡片
    A->>C: reference.submit_proposal(request_id, characters, narrator)
    C->>C: 按角色 ID 补齐 · status = reviewing_references
    W->>C: 轮询快照
    U->>W: 编辑卡片与造型、生成或选定造型图、设计/上传参考音色
    U->>W: “确认角色与声音引用”
    W->>C: reference.confirm_review（human-only）
    C->>C: 保存引用摘要、解锁旁白层
```

- Agent 根据已确认脚本中的出镜、对白和旁白 Cue 补齐 `pending_character_ids`，用原始方案补充外观事实。
  出镜角色在 proposal 中有 1–8 套造型。Core 保留角色 ID，只为新的造型和旁白身份分配 ID。一次性对白仍可用脚本的临时说话者字段。
- 造型图、参考音色的生成只新增候选；用户或 Agent 显式采用后才成为当前参考。隐藏候选不删除历史。

### 造型与设定图

```mermaid
flowchart LR
    plan[proposal 或 edit_references<br/>造型名 · 外观 · 使用场合] --> look[(CharacterLook)]
    look --> gen["reference.generate_look_sheet<br/>look_id + 0–4 张身份参考"]
    gen --> compile[Core 编译提示词<br/>固定版式 · 2:1]
    compile --> cand[character_look_sheet 候选]
    cand -->|人类或 Agent 选择| sel["CharacterLook.selected_asset_id"]
    lib[资产库已有图片] -->|人类或 Agent 选择| sel
    sel --> kf[Keyframe 按造型场合选造型]
```

- **造型是角色图的唯一单位**：角色卡上的图只能是某套造型的造型图，每套至多一张。造型图有两种来源，人类与 Agent 都可选定：
  选择设定图候选，或把资产库里已有图片（导入的照片、外部设定图）设为造型图。
- 每套造型可生成一张**设定图**（柔和浅灰底，固定 2:1）：左侧约四分之三为同一主体的正面、正侧、背面与最能展示形态的第四个角度
  （直立人形取四分之三侧，伏地、爬行或多足生物取俯视），右侧约四分之一为头部正面特写。只有一套版式、没有形体标记：
  提示词先写主体（角色视觉描述与本次造型外观），再写版式；版式不含站姿、双臂、头肩、五官、妆容、服装等只属于人的措辞，
  并明确要求非人生物按真实生物绘制、不得人形化或拟人化、只画主体本身而不画巢穴、蛛网等所处环境。
  身份参考图（≤ 4 张项目图片）作为附件显式传入；Core 提供实际输入清单，不把自动引用说明或默认用途拼入提示词。
- 人类在造型图弹窗里看到按当前图片插件约定编译的完整提示词（`sheet-preview`，只读不写），可直接编辑后生成；
  编辑过的提示词原样提交并记入 Generation，重试沿用当时提交的提示词与身份参考。Agent 默认用 Core 编译的提示词，也可经 `prompt_text` 提交完整提示词。
- 分辨率按插件上限：画幅由画布保证的插件沿用其全局分辨率档位，不写画幅句；画幅写进提示词的插件
  由 Core 在提示词里写“2:1 横构图、4K（4096×2048）”。
- 生成只新增候选，人类在角色卡的造型图弹窗中选择，Agent 经 `select_look_image` 选择；双方都可取消造型图。Keyframe 引用造型而不是图片，改选或取消造型图
  不需要改写 Keyframe，也不失效已有 Keyframe 候选；取消后引用该造型的帧在重新选图前不能生成。
- 引用库建立后，Agent 与人类拥有同样的编辑权。人类在角色卡上增删改（新造型 id 为 null，由 Core 分配；整卡保存只改造型文字）；
  Agent 用 `edit_references`（`reference.apply_operations`）在一次原子 patch 里增删改角色卡与造型、选定或取消造型图与参考音色、
  修改旁白身份，用 `generate_media` 的 `look_sheet`（`reference.generate_look_sheet`）生成设定图、`voice`（`reference.design_voice`）
  设计参考音色。删除造型时 Core 剪除 Keyframe 对它的选择，该角色回到默认规则；脚本仍有 Shot 可见角色或对白说话者引用的角色卡
  拒绝删除并列出位置。改造型文字不失效已选造型图；角色实际进入对白 TTS 的音色输入变化时清除相关对白与视频选择。
- 旁白身份按已选语言各有一套独立音色（各自的音色描述、参考 WAV 与完整文字稿）。Agent proposal 分别给出
  `zh_voice_description` / `en_voice_description`（未选语言为 null）；设计、上传与采用都按语言进行，只替换同语言的那一套。
- Clone/Direction 音色需要完整参考文字稿：用户填写，或点击按钮调用当前语音转写插件后校对回填。ASR 不对 Agent 开放。
- 首次引用审核保存当前引用摘要并解锁旁白层。生产期添加角色时，可以只登记身份，等脚本实际使用后再补该角色的资料。
  已有角色、造型、素材和已解锁内容层继续保留。

## 4. 旁白审核与校时

```mermaid
sequenceDiagram
    actor U as 用户
    participant A as Agent / Web
    participant C as Core
    participant P as speech.synthesize 插件
    A->>C: narration.generate(cue_id, language=zh)
    C->>P: 中文正文 + recipe 机制参数 + seed + 中文旁白参考音色
    A->>C: narration.generate(cue_id, language=en)
    C->>P: 英文正文 + recipe 机制参数 + seed + 英文旁白参考音色
    P-->>C: WAV 候选（Core 读取真实时长）
    U->>C: narration.select_candidate（中、英各一次，human-only）
    alt Narration Scene 尚无 Shot
        C-->>A: 主流程要求 script.apply_operations<br/>附目标画面时长 = max(中,英) + 尾部缓冲
        A->>C: 规划 Shot / Segment
    end
    C->>C: 同一次写入内按真实时长校准 Narration Scene 画面<br/>写入 production_baseline_revision
```

- 每条 Cue 的所选语言的轨道各自保存正文、seed、`recipe_params` 与已选音频，**分别合成、分别选择**。英文是适合朗读的意译；对白不做双语。
  机制参数以 `recipe_params[recipe_id]` 保存。快照 `provider_recipes` 与专业工作集 `speech_recipe` 给出当前绑定的
  `editable_params`，Web 按声明渲染，Agent 按同一声明调整。正文、语言、seed 与同语言的参考音色由 Core 填充。
- 修改某语言正文或合成参数只清除该语言的音频选择，并使时序与装配失效；既有视觉设计保留。纯结构锚点重建不重做 TTS。
- 用户明确要求时，Agent 可用 `narration.clear_selection` 解除某语言当前音频引用；这不授予采用其它候选的能力。
- 旁白层解锁后，每次脚本或旁白写入（含选择音频、规划 Shot）都由 Core 在同一次写入里自动校准时序，没有人工确认步骤。
  校准要求每条 Cue 已选语言的音频都已选择、存在旁白身份、所有 Narration Scene 已有可校准的 Shot 与 Segment；成功时保证 Narration Scene
  画面不短于真实音频（加相邻旁白边界缓冲），不足时等比拉长，并把校准后的脚本写为**生产基线**。画面可以比旁白长，
  多出的时间在旁白前后平分；足够长的时长逐位保留，重算不会让无关 Segment 的视频选择失效。
- 无法校准（缺音频、Shot 或 Segment）时生产基线保持失效，主流程返回
  `script.apply_operations`（`reason = narration_timing_conflict`，`message` 为 Core 的具体原因，`target_ids` 为无法校准的 Scene），
  Web 在项目概览显示该原因；修正脚本的那次写入即重新建立基线。
- Drama Scene 没有旁白，不参与校准，表演时长保持脚本设计。
- 时序算法见 [数据流 · 旁白时序](data-flow.md#旁白时序)。

## 5. 地点（可选）

地点库把跨 Scene 共享的固定空间建成结构化事实：名称、空间描述、固定陈设、主光、状态变体，以及一组可选、彼此独立的图片。
地点不要求主图；全景图也不是其它图片的根。Shot 与 Keyframe 不保存地点或图片绑定，LLM 在规划 Keyframe 时根据 Scene setting、
绑定地点与状态、图片的实际说明和镜头上下文判断画框内的空间。只有 Keyframe 显式参考的地点图片和人加入 Segment 辅助参考的图片才进入生图输入。
数据结构见 [数据模型 · 地点库](data-model.md#地点库)。

```mermaid
flowchart TB
    S[生产基线已建立] -. 推荐 location.request_proposal .-> P[Agent 规划地点<br/>location proposal]
    P --> B[地点语义 + 可选独立图片 + Scene 地点/状态]
    B -. 推荐 location.generate_set .-> G[成套生成批次]
    G --> I[各图片独立生成候选]
    I --> SI[人类或 Agent 选择图片]
    SI --> V{全景图?}
    V -- 是 --> C[3D 预览中手动取景]
    C --> CI[新建并直接选中普通子图]
    V -- 否 --> U[按需继续积累]
    CI --> U
    U --> K[Keyframe 规划<br/>不建立地点绑定，可显式参考已选地点图片]
    S --> U
```

**规划**：用户明确要求后，Agent 通过 `location` 专业能力规划（`location.request_proposal` 要求已有结构化脚本，
否则 409）。工作集给出完整导演方案、每个 Scene 的标题/梗概/设定与全部 Shot 的构图、运镜、动作与可见角色，以及当前地点库。
proposal 一次提出地点（含陈设、主光、状态与可选图片）和 Scene 绑定，Core 编译为与
`location.apply_operations` 相同的操作并在一次提交内落库：

- 同一物理空间只建一个地点；彼此看不见的空间不硬合并；同一空间的昼夜、天气、布置或破坏变化建为状态，Scene 绑定 `state_id`；
- 陈设只描述稳定存在的结构与物体，不绑定某张图片的方位；不放人物、群众或剧情临时道具；
- 图片是扁平独立条目，`kind=image|panorama`。每张图必须有用户或 Agent 填写的纯文本 `description`，它描述实际画面，
  与生成意图 `prompt_text` 分离；全景图可选，不自动派生镜头视图；
- proposal 是增补：未列出的项不删除，列出的已有项整体替换；
- 规划期间持有 `location_plan` run，其它业务写入被锁。

人工可在导演台地点工作区逐项创建、编辑、删除地点、陈设、状态与图片，并在 Scene 上改绑。地点图片生成可任意选择至多 5 张
项目图片作为显式参考，不要求先有主图或来自同一地点。人类或 Agent 可通过 `location.select_image` 采用当前条目的生成候选，也可直接
从项目资产库选择已有图片；全景图仍校验 2:1，全景取景子图只接受自己的确定性裁切产物。Agent 经 MCP `select_location_image` 使用同一入口，人类随时可改选。
删除地点仍在 Scene 使用时拒绝；删除图片只删除当前地点条目，历史 Asset/Generation 与已取景子图保留。
地点库从项目创建起即可编辑，不受阶段门禁；Approval 后或有活动 run 时关闭。

**生成**：

- `POST /location-images/{image_id}/generate` 按图片自身 `prompt_text`、`reference_asset_ids` 与 kind 提交。
  普通图跟随项目画幅；全景图固定 2:1，并由 Core 加入等距柱状、左右无缝等投影约束。回调只新增候选，不自动选图。
- 点击已选全景图进入 3D 查看器。用户转动到目标 yaw/pitch/hfov，填写新图片名称与强制说明后，
  `POST /location-images/{image_id}/capture` 创建普通图片并提交确定性 `PANO_VIEW` 处理。成功产物直接成为该子图的选中 Asset；
  来源角度作为 provenance 冻结，之后父图改选或删除不级联。
- 所有生成与取景都只处理显式目标；回调和选择不会自动继续其它图片。

**成套生成**：`location.generate_set` 的 `target_ids` 是明确的地点图片 ID。每轮只提交范围内当前没有选图、没有成功待选候选、
也没有在途 Generation 的图片；其它项报告等待选择或已完成。每轮结束自己的 run，选择或回调不自动推进；继续仍需显式调用并且
范围不扩大。全景取景不属于成套生成，永远由查看器中的用户动作发起。

**推荐与跳过**：生产基线建立、引用库已确认且无活动 run 时，`read_workflow` 在 `recommended_next_actions` 里给出可选建议：
有 Scene 未绑定地点时推荐规划（只带缺口数量）；已有地点图片未选齐且没有在途批次时可推荐成套生成；
在途地点批次等待显式继续时只推荐继续。推荐永不进入 `required_next_actions`、不改变 `allowed_actions`，Agent 读到后只向用户提议。
解锁视觉生产本身就是跳过地点：解锁后不再推荐规划与成套生成；解锁的影响预览与回执附 `location_advisory`，列出未绑定地点的
Scene。地点缺口不阻止解锁或生图。

## 6. 解锁视觉生产与 Keyframe

**齐声对白**。在戏剧片段内点「编辑这一段」，新增对白或修改已有对白，选择「齐声对白」并勾选至少两名角色。「说话方式」按一个人说话来写，例如「兴奋，提高音量，短促有力地回答」。每个声部单独生成，提交 TTS 时会从表演和音色提示中去掉「齐声」「异口同声」等常见群体指令，保留台词和参考音频逐字稿。

保存后可在对白音频卡一次生成全部声部，或为每人单独生成、选候选或复用项目 WAV。生成不自动选音。展开角色的候选可隐藏未被引用的候选，也可以隐藏失败记录。确认隐藏只收起记录，保留音频资产。

每个人的组内起点默认为 0 秒。时间条显示各轨长度和相对位置，「混合试听」使用浏览器的共同音频时钟，调整起点和试听都不写入项目。「合成并采用」调用本机 FFmpeg 保留原语速、静音和尾音，按人数等比例降低各路增益，保存一个混合 WAV。整句时序、字幕和视频绑定均只使用这条 WAV。四人齐声也只占一个参考音频名额。整句起点另在「对白起点与视频时长」设置。

**对白音频**：Drama Scene 的每句对白在视频生产前须选定一段 WAV。对白卡的“从资产库复用音频”支持搜索、试听并选用已导入的录音或其他对白的 WAV。
同一 WAV 可用于多句对白，例如后续片段中的录音机回放。Agent 也可通过 `dialogue.select_candidate` 选择已有 WAV 或本句生成候选。
生成 TTS 时，引用库角色已有参考音色则强制克隆，缺少
完整参考文字稿时拒绝；没有参考音色的角色以及引用库外临时说话者使用 Voice Design，提交的音色描述后接本句剧本表演要求，
并注明本句表演覆盖描述中的朗读状态。选择完成后按真实 WAV 时长设置每句
`start_seconds`，可随时调整，允许重叠与任意发声顺序；Core 仅要求起点非负且每句音频完整落在 Segment 视频时长内。自动校准只处理已选齐 WAV 且未设置时序的片段，按真实音频和留白缩短或延长视频时长。需要额外表演时间时，可在校准后手动调整。
对白卡同时显示角色基础音色描述与剧本表演要求；克隆 recipe 的可编辑机制参数由当前 Provider manifest 渲染，例如表演指示类
参数可描述语气、情绪、语速与停顿。参数按 DialogueLine 保存到 `recipe_params`，修改后清除该句已选音频、整段时序和下游
视频选择；未保存显式覆盖时，声明了表演指示参数的克隆 recipe 默认使用 DialogueLine 的剧本表演要求。任一句正文、说话者、音色路由或已选音频变化
也会清除该 Segment 的时序与下游视频选择。人类可在对白卡“当前选择”里取消已选 WAV，效果与换选相同，历史候选保留。

**解锁**（`unlock_visual_production`）要求生产基线 = 当前脚本 revision。主流程会先要求含对白项目完成上述对白音频选择与真实时序；
无论视觉计划何时建立，视频生成入口都会重新硬校验对白已就绪。解锁一次性：

1. 为每个 Segment 建立独立的首帧与尾帧 Keyframe（尾帧以首帧为前置），两个槽位默认都不启用；
2. 为每个 Segment 建立视频卡，按当前插件声明选择默认 recipe（示例部署的 H3 默认使用 Ref2VA）；
3. 置 `keyframes_unlocked` 与 `videos_unlocked`，`status = reviewing_videos`。

只建空卡，**不自动生成**。`saved_keyframe_plan.status=established` 只表示有槽位。全流程制作时，Agent 在写视频正文或批量生成前结合 `workflow.keyframe_review` 复查各场。造型图定义身份，地点图定义空间、陈设、透视和光照，二者不能证明人物在本镜实际入画。人物表演、道具交互、连续动作或服装变化等优先考虑可复用的镜头基准。空镜、抽象画面、自由表演等可以有意省略，程序化渲染独立处理。

**规划**（Keyframe Planner Skill 或手工弹窗，读写同一份计划）：

- 工作集给出当前视频 recipe、合法 `none/start/end/both` 策略与实际独立参考。Planner 按 Shot 评估观众在具体机位和动作瞬间应看到的画面，按需制作、复用或省略。首尾槽位默认关闭（`none`），通常用 Ref2VA 的其他图片承载段内关键帧。角色、地点、道具资料图可另行补充。
  仅在画面必须精确锁在开头或结尾时启用对应端点。显式共享交接须启用两侧对应的边界。关闭端点时 Core 保留其历史计划。
  当前 recipe 要求端点但镜头无需锁定端点时，应建议显式切换到支持 `none` 的 recipe，按新工作集提交规划。
- 每张帧先判断本段动作的先后顺序、与上一段的连续关系和图片的位置。确需首帧且镜头连续时，优先共享边界或从上一段视频抽帧。
  首帧对应启动前，尾帧对应动作完成后。进行中的画面有参考价值时用 Ref2VA 的其他图片。三问答案写在 Agent 回复里，属于 Skill 层的软约束。
- 景别服从镜头功能，一帧一个重心，不为交代地点拉远。Planner 发现 Shot `composition` 的景别或机位不能服务镜头功能时，
  保持镜头功能、第一视觉重心和揭示路径不变进行调整，计划提交后用 `script.apply_operations` 的 `update_shot_fields` 写回；
  写回会清除覆盖该 Shot 的 Segment 已选视频，这种情况先问用户。这是 Skill 层的软约束，Core 不校验关键帧与 Shot 文字是否一致。
- 相邻 Segment 的边界默认是两个独立 Keyframe；用户或 Planner 可显式 `share_boundary` 共享为同一 Keyframe。
- 角色唯一、造型可多套：每套造型对应不同时期、服装或状态，带使用场合。每个 Keyframe 为可见角色选择本帧使用的造型
  （`character_references`），Planner 与手工弹窗读写同一字段；多套造型未选择时该帧不能生成，所选造型没有造型图时也不能生成
  （批次中作为等待依赖）。删除造型时 Core 同步剪除各 Keyframe 对它的选择，已生成候选与选择保留。
- 默认只规划用户指定范围；Planner 可读目标 Segment 所属完整 Scene 作上下文，但 Core 只合并目标 Segment 的 Keyframe 子图。
  只有用户明确授权全片制作或全部规划时才遍历整个项目；局部规划恢复时目标范围丢失，必须无修改结束并要求重试，绝不扩大成全量。
- **规划锁定节点**：已有未隐藏成功候选或已选候选的 Segment，重新规划时保留其首尾绑定、正文、候选与辅助图。

### Keyframe 与地点解耦

Keyframe 不保存地点绑定。Planner 工作集给出当前 Scene 的 `location_id` / `state_id`、相应地点语义，以及地点图片的
强制说明和是否可参考（`referenceable`）；Agent 用它们理解空间，再结合 Shot 构图自行写静态画面。地点图片不会自动进入 Provider 输入。
需要使用某张图片时，Planner 或 `edit_keyframes` 把它写进本帧 `reference_location_image_ids`（只限已选的普通图片条目），
提交时取其当前选中图并附带强制说明；用户也可把已选 Asset 显式加入 Segment 辅助参考。
图片输入只有角色造型图、前置帧、参考关键帧（`reference_keyframe_ids` 指向的其它已选 Keyframe 的当前选中图）、参考地点图片和手工辅助图，
按实际输入编译并合计不超过 5 张。Agent 可先采用上游关键帧候选，再让后续帧参考它们，从而沿已选图保持连续性。

**生成**：

- Agent 生图统一读取 `slatehand-image-prompt-writing`：有参考图时逐行说明真实标签与用途，正文逐图说明保留与调整，不写文件名；无参考图时只写正文。
  Keyframe、其他图片、地点图与 Playground 共用该规范，模型专用 Skill 仅补充标签与写法；Core 只提供输入清单并校验真实标签，不补写或拼接引用说明与参考方式指令。Agent 必须实际看图，无法看图时请用户提供各图内容与用途，信息不足时暂停相关编写与生成。
- 卡片单图按钮只提交该 Keyframe，成功回调只保存结果，不触发其它任何 Keyframe。
- 批量（`keyframe.generate_batch`，MCP `media_batch` `kind=keyframe` `action=start`）固定一个显式目标集合，每轮只提交其中“当前依赖已满足”的帧
  （例如前置帧有成功候选、角色造型已有选图、参考关键帧与参考地点图片已有选中图）；其余帧留作等待项并在回复中说明原因。依赖满足后，
  Agent 在全流程或连续制作授权内显式调用 `keyframe.continue_batch`（`action=continue`），仅授权一轮则停下，批次不会自动补齐；输入超额仍是计划错误，整轮拒绝。见 [控制流 · Keyframe 批次](control-flow.md#7-keyframe-批次)。
- 图片输入的编译顺序与映射见 [数据流 · Keyframe 输入编译](data-flow.md#keyframe-输入编译)。

**首帧“从上一 seg 抽取”**：首帧卡可按帧号（范围 `0…N-1` 由 Core 从 MP4 读出，默认倒数第 5 帧 `max(0, N-5)`）抽取脚本顺序上一个
Segment 当前生效视频（有超分取超分）的一帧。Agent 用 `keyframe.extract_frame`（MCP `generate_media` `kind=frame_extraction`）
走同一实现，省略帧号时同样取倒数第 5 帧；`project.get_details` `kind=keyframe` 的 `start_frame_extraction` 给出来源与是否可抽。
产物只作为该首帧的候选，不自动选择，Agent 与人类都可看图后选入；需要后期处理时，用户导入处理后
的图片再选择。上一段换版不会改写已选首帧，Core 不维护“尾帧续接”状态。共享首帧本身就是上一段尾帧，不提供此入口。相邻 Segment 连续（同一 Shot 拆段，或动作跨段未完）且无法共享边界（上一段不启用尾帧）时，
Keyframe 与视频提示词 Skill 建议优先抽取上一段真实末帧作为首帧，而不是独立生图，并按抽到的画面重写首帧正文和视频提示词开头；这只是 Agent 侧建议。

**建议抽帧标记**：Keyframe 的 `extraction_suggested` 表示本帧应从视频抽帧获得（典型是上一段视频尚未生成、此时无从抽帧）。
人类在关键帧卡勾选“建议抽帧”，Agent 经 Planner proposal 的 `start_extraction_suggested`（只限启用的独立首帧）或
`edit_keyframes` 的 `extraction_suggested` 写同一字段；卡片显示“建议抽帧”标记。标记只是规划提示：不清除选择、不改变生图输入，
批量生成跳过带标记且尚无结果的帧并在回复中说明，单帧生成按钮照常提交。抽帧候选选定后标记可保留或由任一方取消。

**建议复用**：Keyframe 的 `reuse_keyframe_id` 指向另一 Keyframe，表示本帧画面与它相同，应原样复用它的已选图而不是另行生图。
典型是同一 Shot 因模型时长或对白上限拆段（脚本 `boundary_from_previous.reason = model_constraint`，Planner 工作集以
`boundary_reason` 给出）而机位不变的后段首帧，以及多轮对话里回到同一机位的回切帧。来源可以尚未选图，因此 Planner 可在规划时
用 `start_reuse_keyframe_id` / `end_reuse_keyframe_id`（只限启用的帧，承接上一 Segment 的首帧不能设置）声明，Agent 也可经
`edit_keyframes` 的 `reuse_keyframe_id` 补设或取消（`null`）。它与建议抽帧互斥，同样只是规划提示：不建立活依赖、不改变生图输入、
不清除选择，来源帧被移除时随写入剪除。批量生成不为它生图：来源未选图时列为等待项，来源选定后提示以 `source_keyframe_id` 选入；
Core 不自动选择。关键帧卡显示“建议复用 @来源”，提供“复用 @来源 的已选图”（来源已选图时可用）与“取消复用建议”；单帧生成照常提交。

**取消选择**：关键帧卡在已选图片时提供“取消选择”，与 Agent 可用的 `clear_selection` 操作相同；历史候选保留，
参考该帧的其它帧在重新选图前不能生成。

**脚本回改后的重建**：合并、拆分、增删 Segment 后，Core 立即按当前脚本重建 Keyframe 绑定：仍在的 Segment 保留原绑定
与已选帧；新 Segment 获得独立空首尾槽位；被删 Segment 的槽位随之移除；显式共享边界只在两侧仍紧邻时保留，否则复制为独立首帧。

## 7. Segment 视频

导演台的“Segment 画面输入”把三类图片并列展示：首帧、尾帧和“其他图片”。首尾帧来自 KeyframePlan，具有明确时间位置；
“其他图片”显示九张独立子卡片，每张可保存画面正文、参考用途、可见角色/造型和显式生图参考，生成独立候选后由人类或 Agent 选用；
图片可以是任意内容，也可从已选关键帧或资产库选图，无需属于角色或地点。当前已启用的首尾帧不重复列入，停用的边界图仍可改作视觉参考。
“严格关键帧”用于指定段内要复现的镜头画面，造型、地点等资料图默认关闭。用途写明动作时机，保存后需同步修改视频正文，开关不自动重写提示词或保证逐帧一致。
H3 Ref2VA 对首尾帧与严格关键帧检查独立 Picture 定义、对应镜头和时机、复用关系及任务类型。对出镜的引用库角色，按本段计划和实际绑定检查造型图及主体定义中的引用。多套造型无明确计划时由 Agent 结合使用场合与场次内容判定。问题由工作集和保存回执软提示，不阻止生成。
规划保存于 `SegmentVideo.reference_images`，图片不带硬时间码；实际选图唯一写入当前 Ref2VA recipe 的 `additional_images`，
生成回调不自动选用。每张选图必须说明实际内容与参考用途；从关键帧加入只复用 Asset，不建立中间帧语义。
上方入口与下方视频卡共享受保护的 recipe 草稿并原子保存；Agent 与人类经同一 `video.select_reference_image` 选图（来源可为候选、关键帧已选图或任一项目图片），通用输入写入不能直接绑定参考图候选。

**生成前置**（Core 在提交时校验）：

- FL2VA 至少有一个**启用且已选择**的首帧或尾帧；Ref2VA 不要求首尾帧或图片，但所有媒体槽位合计至少有一个输入资产；
- 已保存的非空视频提示词（空提示词必须先填写或显式让 Agent 用当前插件的提示词 Skill 优化）；
- 含对白 Segment 的全部 TTS WAV 已选择并完成真实时序，当前 recipe 支持参考音频；多参考 recipe 的手工参考音频/视频/其他图片也都合法（存在、类型正确、时长与描述符合插件槽位声明）；
- 实际使用的 Keyframe 仍然有效、时长在预算内。

**视频 recipe**（下表是默认部署 slatehand-providers-example 的视频插件；其它插件按各自 manifest）：

| 模式 | 适用场景 | 输入 |
| --- | --- | --- |
| `minimax_h3.ref2va` | 默认推荐 | 可选首/尾帧 + 可选 ≤9 张其他图片（Core 提交前校验与实际使用的首尾帧合计 ≤9 张）（`additional_images`）+ 显式加入的已选对白 WAV 与手动参考音频（合计 ≤3）+ 可选 ≤3 条参考视频 + 提示词正文；五类媒体槽位至少有一项 |
| `minimax_h3.fl2va` | 无需额外参考 | 启用且已选的首/尾帧 + 提示词正文（无对白、无音频/视频参考，且首尾帧已完整呈现所需角色全貌或纯空镜时选用） |

默认规则、可用槽位和参数由当前绑定插件的 manifest 声明。视频卡按 recipe 渲染，切换前由 Core 校验；每个 recipe 的机制参数与显式输入独立保存。含对白 Segment 不能切换到不支持参考音频的 FL2VA；无对白 Segment 切回 FL2VA 前必须先清空全部其他图片、音频与视频引用。参考音频列表是实际提交的完整输入。“一键添加本段对白音频”要求每句均已选 WAV，按剧本顺序覆盖对应旧条目并保留其他手动参考；重复点击不增加重复音频，合计超限则整次拒绝，添加后需保存视频计划。本段所需对白音频数超过参考音频上限时，投影的 `dialogue_audio.error` 预先提示拆分 Segment 或只手动绑定其中几句；脚本 Skill 打包时就按脚本工作集 `video_packing.dialogue_audio_maximum` 规划每个 Segment 的对白句数，Core 不拒绝脚本写入。说明包含说话人、原台词、真实时长与严格应用对白的要求。Core 只提交已保存列表，不隐式补齐；已选对白 WAV 未出现在参考音频中时，视频卡与工作集 `dialogue_audio.unbound_lines` 软提示，仍可生成；换选对白音频只刷新已经显式加入的对应引用。手动参考的用途由用户描述决定，不从角色卡参考音频自动推导。参考视频只作视觉参考（运镜、节奏、续写），其音轨不会自动成为音频参考。

**多 Shot Segment**：一个 Segment 覆盖多个 Shot 时，`video_prompt` 工作集的 `context.shots` 按覆盖顺序给出每个 Shot 的
构图、运镜、动作、声音、可见角色名与视图建议名；`segment.continues_from_previous_segment` /
`continues_into_next_segment` 表示相邻 Segment 共享边界 Shot、延续同一镜头。段内切镜按插件 Skill 的写法
（默认部署为 `[Shot N] At MM:SS.mmm`），切点只是软约束：Core 不按 Shot 切视频、不记录段内切点，生成后切点漂移仍是合格候选。首尾 Picture
只锚定第一个 Shot 的开头与最后一个 Shot 的结尾；中间 Shot 的人物与空间靠参考图维持。同空间、同节拍的段内切镜
当前不超过 3 个，需要更多切镜时拆成多个 Segment。

**Agent 保存 recipe 输入**：外部 Agent 与人类走同一条 `video.update_recipe_inputs`，原子保存正文、当前 recipe 的 `bindings`
与机制 `params`（MCP `save_video_prompt` 带 `recipe_inputs`）。媒体校验共用：manifest 槽位、数量、媒体类型、视频时长、说明必填、
不重复、只引用本项目 Asset、进行中任务冲突与 revision。`video_prompt` 工作集给出槽位声明、已保存输入（`recipe_inputs`，
按槽位、按键合并：给出的槽位整体替换，未给出的保留）、可绑定 Asset（`bindable_assets`）、本段可见角色锚定状态（`character_visuals`）与参数声明；Agent 优先使用多参考 recipe，Ref2VA 中本段每个出镜的引用库角色都必须直接绑定本场次对应造型的已选原图，即使首尾帧或段内关键帧已完整呈现角色，插件 Skill 明确委托按镜头意图选择的专项机制参数由 Agent 按段设置；按本轮制作授权补齐镜头关键帧；其它非角色手工参考与机制参数只在用户明确要求时增删或替换。
含对白 Segment 生成前每句对白必须已选 WAV；是否把它们加入参考音频由用户决定，未加入只软提示。命令带 `attach_dialogue_audio: true` 时，Core 按与 Web“一键添加本段对白音频”相同的规则合并进参考音频列表。
导演和项目 Agent 均可显式选用或清除 Segment 视频候选。Agent 用 `list_candidates(kind="segment_video")` 获取候选，通过 `select_video_candidate` 传产物 Asset ID，或传 `null` 清除当前选择及超分选择。

**视频提示词**由用户手工编辑，或由 Agent 显式使用当前插件随附的提示词 Skill 优化。Agent 默认用英语撰写正文，
用户指定语言时按其要求。视频契约中的[镜头动作设计](../core/director_proposals/skills/slatehand-video-prompt/references/motion-direction.md)
按实际起拍画面、动作触发与可见落点组织表演、运镜和声音。对白、歌词和画面内文字保留原文，沿用插件规定的字段、引用标签与时间语法。
Core 不在正文外追加对白映射。插件可以声明
`prompt_linter` 检查自己的格式（默认部署的 H3 插件检查对白位置、标签、说话者、段落顺序与切镜时间语法），
结果只在工作集 `prompt_problems` 中软提示，不阻止生成。

**视频生成是纯程序动作**：Core 校验输入后原样提交已保存的正文，不调用 Agent、不重写正文。插件实例设置（例如默认部署的模型预设与分辨率）
读自全局 Provider 设置（见 [媒体 Provider 与部署](providers-and-deployment.md)），并记录在 Generation 的 `provider_snapshot` 中。
seed 可指定；留空时按该目标历史实际 seed 递增。

**批量生成**：Scene 页可生成本场景可生成视频，项目概览可生成全项目可生成视频。两个入口共用「包含已选成片的片段」
开关，默认关闭；打开后也为已有选中视频的片段生成新候选。Agent 可用 `media_batch(kind="video", action="start")`
指定同样的范围与选项。Core 按脚本顺序校验各片段，跳过已在生成、提交结果待核查或输入未就绪的目标，逐项返回接受和跳过结果。
已接受的 Generation 持久化后在后台提交 Provider，可继续在片段页查看进度、当前选中视频和历史候选。新视频产出后由导演或项目 Agent 显式选择。

**时长**：Core 与 Provider 不设时长上限，只要求不短于 0.2 秒的有限值。插件可以声明单 Segment 的时长软约束
（默认部署为 15 秒，超过可能但不一定显存不足）。视频工作集读取插件 hints，返回 `soft_duration_limit_seconds` 与 `exceeds_soft_duration_limit`，视频卡在超过时显示提示；
Agent 在生成前对超过的 Segment 主动提醒风险并建议拆分点，用户同意后用 `split_segment` 拆分，坚持不拆则照常提交。

**对白时长**：TTS 生成前不提供按字数换算的秒数。选择 WAV 并校准后，视频工作集的 `dialogue_timing` 给出真实起点、
单句时长与最晚结束时间，Segment 时长必须大于等于该结束时间。Agent 可根据镜头设计和情绪增加尾部余量；不得删减、
改写或加速台词来挤进原时长。首句开口前与末句结束后各建议留 0.5 秒（`breathing_seconds`），避免相邻 Segment 硬切后
对白贴在一起：工作集给出 `lead_seconds` / `tail_seconds`（段尾按插件实际输出时长计算，例如向上取到帧网格后的长度），
不足时 `breathing_hints` 软提示，Core 不拒绝。自动校准本身按首句 0.5 秒开口、末句后 0.5 秒结束排布。

**候选与超分**：

- 选择只要求候选“成功、未隐藏、属于该 Segment、有 MP4 产物”。生成时的关键帧、提示词或参考输入快照变化只作软提示
  （`inputs_outdated`），不阻止选择、超分、Scene 成片或最终装配。
- 用户可把资产库中任意真实时长 ≥ 0.2 秒的 MP4 挂接为某 Segment 的候选（`attach`），不伪装成渲染、不自动选择。
- 选择原视频后可显式提交视频超分；结果绑定同一 Segment，不覆盖原视频。装配时优先使用超分版本。
- 用户要求安排试拍、审看候选或返修时，Agent 读视频契约中的[审片与返修参考](../core/director_proposals/skills/slatehand-video-prompt/references/scene-review.md)，
  对照实际画面、声音或用户的带时间位置反馈，定位应该修提示词、参考、脚本时序还是交给外部剪辑。候选按导演委托显式采用。

## 8. Scene 级输出

用户可以在 Scene 卡分别触发两种输出，也可委托 Agent 执行。

| 输出 | 命令 | 输入 | 作用 |
| --- | --- | --- | --- |
| Scene Animatic | `animatic.generate_scene` | 已审核旁白 + 已选 Keyframe 图 | 动态分镜预览；不影响生产基线；历史保留，再点生成新版 |
| Scene 成片 | `final.assemble_scene` | 当前已选 Segment 视频 + 所选语言旁白 | 所选语言分别确定性渲染；Scene 内转场与旁白对轨在此固化 |

Scene 装配默认从剧本原文生成可编辑字幕并烧录到画面，用户也可以选择仅生成可编辑字幕或关闭字幕。长对白与旁白按标点自动拆分为短句；
已配置带时间码的语音识别服务时会按成片实际音轨校准起止时间，未配置或不可用时使用剧本校准时序按语速权重分配，未校准时序的对白跳过。
烧录使用全局「字幕设置」的字体、颜色、字号、描边和底部边距，并按画布可用宽度显式换行。调整时可按当前项目画幅预览草稿样式，背景默认全黑，也可临时选用项目资产库中的图片。
同一 Shot 的相邻 Segment 都已选片后，导演台左侧「生成片段」列表会在两张片段卡之间显示「修复接缝」。
打开面板可播放现有接法、查看生成进度，并与 H3 候选同步对比及四分之一速播放。H3 接缝推理画布与普通 H3 视频共用 Provider 的分辨率设置和画幅计算规则。
项目 Agent 用 `read_details(kind="video_seams")` 按场景定位边界，可提交候选、预览当前接法与实际回贴画面，以及显式采用或撤下。工具接入见[外部 Agent](external-agents.md#接缝修复与视频选片)。
面板可在「保留短融合」（默认硬切的边界显示「保留硬切」）和「采用 H3 修复」之间切换。这个选择只影响当前接缝。任一侧的有效视频或共享关键帧转场变化会撤销采用，
历史候选保留。下次生成 Scene 成片才在既有画面时间线上回贴 12 帧，保留原音轨及旁白与字幕的位置。
中英成片共用采用结果。

含剧本字幕轨的 Scene 成片可分别下载 MP4 和对应的 SRT，字体文件可在全局设置单独下载。
在 Kdenlive 中，将播放头放到该 Scene 在总时间线中的起点，选择导入字幕并勾选在播放头位置导入。

重新生成或删除 Scene 成片会作废已建立的最终装配计划。

## 9. 最终装配与 Approval

```mermaid
sequenceDiagram
    actor U as 用户
    participant C as Core
    participant F as Core 本机成片装配工具
    U->>C: final.assemble
    C->>C: 每个 Scene 都有基于当前输入的所选语言 Scene 成片?
    alt 有缺失或过期
        C-->>U: 拒绝，一次列出全部缺失 Scene 与语言
    else 齐备
        C->>F: zh：按脚本顺序拼接各 Scene 中文成片字节
        C->>F: en：同一画面计划拼接英文成片字节
        F-->>C: 两个候选
    end
    U->>C: final.select_candidate（中、英各选一个）
    U->>C: final.approve（精确 Asset，human-only）
    C->>C: FinalApproval 绑定所选语言全部 Asset/Generation/revision<br/>status = approved，生产写入口关闭
```

- 最终装配只拼接 Scene 成片字节，不再读取原始 Segment 或重新混入旁白。跨 Scene 边界沿用同一接缝规则（见数据流）。
- 装配结果仍是候选；用户先分别选择所选语言版本，再以精确 Asset 一次批准所选语言的全部版本。
- 批准后生产写入口关闭；`final.reopen_production` 清除当前装配与 Approval、回到视频审核位置，保留全部历史与已开放内容层。

## 上游回改的影响

上游修改随时允许发生。Core 按依赖图精确失效当前选择与派生计划，**不删除** Asset/Generation 历史、**不回退**内容层、
**不重锁**入口。Agent 工作期间锁定冲突写入；相关任务进行中、或提交结果未知且尚未隐藏或重试时，冲突修改被拒绝。完整传播规则见
[数据流 · 失效传播](data-flow.md#失效传播)。

## 资产中心

资产中心与生产层并列，不改变主流程：

- 可一次多选导入图片（先选分类：角色参考 / 地点图片 / Keyframe）、WAV、MP3 或 MP4。Web 按文件串行提交并沿用 Core 返回的最新 revision。MP3 由 Core 在本机解码为 PCM16 WAV，只保存转换后的 WAV。Core 逐项校验签名、读取真实时长，只登记未绑定 Asset；
- 通用音频生成（当前绑定的 voice.design 或 speech.synthesize recipe），产物进入 `assets/audio/generated/`，不绑定任何节点；
- WAV 截取与后处理（`radio` 效果，可限定时间区间），生成保留原文件的新副本；
- 视频音轨编辑：分离人声/背景 → 可对任一轨后处理 → 选择原始或处理后副本 → 各自增益与时间区间 → 重新混音为新 MP4；
- 任意 MP4 按帧号抽帧，产物进入“抽帧图”页签，被 Keyframe 选择前保持未使用；
- 永久删除没有项目引用、可见候选或未结束任务的 Asset（规则见 [数据流 · 资产使用与删除](data-flow.md#资产使用与删除)）；
- 与 Playground 互相复制资产（只能由人类发起，复制产生新 Asset）。
