# 控制流

本文描述请求如何穿过系统：身份与授权、命令分发、幂等与 CAS、原子提交、Generation 生命周期、外部 proposal、
Keyframe 批次和重启恢复。数据结构见 [数据模型](data-model.md)，命令清单见 [命令目录](commands.md)。

## 1. 请求入口与身份

```mermaid
flowchart TB
    req[HTTP 请求] --> parse[server/http.py<br/>严格解析 · 拒绝 % 编码与 // 路径]
    parse --> mode{启动模式}
    mode -- 未配置策略 --> anon[匿名开发模式<br/>不得交给外部 Agent]
    mode -- 本机一键接入 / 自定义策略 --> auth[认证]
    auth -->|浏览器 cookie| human[human caller]
    auth -->|Bearer token 摘要比对| agentc[agent caller]
    human & agentc --> authorize[AccessPolicy.authorize<br/>路由 × 角色 × 能力 × 项目]
    authorize -->|拒绝| deny[401 unauthenticated / 403 scope_denied<br/>capability_denied / grant_required / external_mutation_disabled]
    authorize -->|通过| route[server/api.py 路由]
    route --> projects["/api/projects"]
    route --> sd["/api/projects/:id/structured-director/..."]
    route --> pg["/api/playground..."]
    route --> settings["/api/settings/..."]
```

- caller 由服务端签发：`id`、`role`（human / agent）、`project_ids`、`capabilities`、`expires_at`、精确 `grants`。
  请求正文永远不是身份来源，模型自报的角色、scope 或“用户已批准”都不授予任何能力。
- 能力：`project.read`、`project.mutate`、`project.propose`、`project.execute`、`playground.use`、
  `human.write`、`workspace.manage`、`diagnostics.read`。
- 授权规则摘要（`core/application/caller.py`）：

| 路由 | 允许 |
| --- | --- |
| `/api/settings/providers`、`/api/settings/providers/*` | human + `workspace.manage`，GET/PUT |
| `/api/projects`（列表、创建） | human + `workspace.manage` |
| 项目内 GET | human + `project.read`；agent 只能 GET Asset 内容 |
| 项目内 `POST .../commands`、`.../application/commands` | 读命令：`project.read`；agent 写命令：见第 3 节 |
| 项目内其它写路由 | human + `human.write`；agent 一律 `external_mutation_disabled` |
| `/api/playground*` | human + `human.write`；agent 只有 `playground.use` 且只能 `POST /api/playground/commands` 白名单命令 |

## 2. 命令信封与分发

所有类型化写入都以 `DirectorCommand` 进入 Core：

```json
{"name": "script.apply_operations", "expected_revision": 42, "idempotency_key": "…", "arguments": {}}
```

```mermaid
flowchart TB
    cmd[DirectorCommand] --> svc[Service.execute_director_command]
    svc --> isread{project.* 读命令<br/>run.get_status<br/>*.get_proposal?}
    isread -- 是 --> internal
    isread -- 否，且有 caller --> appcmd[execute_application_command<br/>外部/受保护入口]
    isread -- 否，无 caller<br/>（内部手工按钮路径） --> internal[_execute_internal_director_command]
    appcmd --> authz[authorize_command<br/>白名单 · execute 委托 · 精确 grant]
    authz --> kind{命令类别}
    kind -- generation.wait --> wait[动态观察分支<br/>不写回执]
    kind -- 同步领域写 --> atomic[execute_atomic_request]
    kind -- 生成 / 批次 / 装配 --> genreq[带持久回执的生成分支]
    internal --> k2{命令类别}
    k2 -- keyframe.*_batch --> batch[external_batches]
    k2 -- generation.* --> genobs[execute_generation_command]
    k2 -- animatic / final.assemble* --> media[execute_media_command]
    k2 -- 其余 --> registry[DirectorCommandRegistry<br/>按命令名查表：parser + Store 方法]
    atomic --> registry
    genreq --> service_methods[Service 生成用例<br/>media_submission]
```

Registry 用单一模块级命令表声明每个命令的 parser、Store handler 与 scope 规则；proposal、workflow 与领域命令都走同一
查表入口。parser 拒绝缺失字段、未声明字段、错误类型、无效枚举、重复或格式错误的 ID；Store 继续校验存在性、实体类型、
scope、邻接、业务状态与完整对象图。

**Web 手工按钮与 Agent 命令最终进入同一个类型化 handler**；UI 没有任何直接赋值状态的路径。

## 3. Agent 写入的授权判定

```mermaid
flowchart TB
    a[agent 写命令] --> r1{读命令且有 project.read?}
    r1 -- 是 --> ok([放行])
    r1 -- 否 --> r2{mutations_enabled 且有 project.mutate?}
    r2 -- 否 --> e1[external_mutation_disabled]
    r2 -- 是 --> r3{proposal submit/reject/cancel<br/>且有 project.propose?}
    r3 -- 是 --> ok2([放行；Core 再验证原 request 属于该 caller])
    r3 -- 否 --> r4{命令在 Agent 操作白名单?}
    r4 -- 否 --> e2[capability_denied]
    r4 -- 是 --> r5{有 project.execute 委托?}
    r5 -- 是 --> ok3([放行])
    r5 -- 否 --> r6{存在未过期 grant<br/>摘要 = sha256 name+arguments+expected_revision?}
    r6 -- 是 --> ok4([放行])
    r6 -- 否 --> e3[grant_required]
```

- Agent 操作白名单只包含编辑计划、单目标生成、批次、装配、Generation 观察/取消/重试/隐藏、proposal 请求、run 取消与
  旁白解绑与 Keyframe 候选采用；**不包含**其它候选采用、审核确认、Approval、重新开放、repair 或旧写路由。
- 本机一键接入为当前项目签发 30 天的 `project.execute` 委托，覆盖整个白名单；没有委托的部署必须为每条命令签发精确 grant。
- 每次重放也重新授权；撤权后旧幂等键无法恢复权限。

## 4. 同步写命令：原子回执

```mermaid
sequenceDiagram
    participant A as Agent
    participant S as Service（_lock）
    participant R as Registry
    participant St as Store
    A->>S: command(name, expected_revision, idempotency_key, arguments)
    S->>St: read()
    S->>S: request_id = sha256(caller, project, key)<br/>digest = sha256(规范化命令 + caller 能力/grant)
    alt 同 request_id 已存在
        S->>S: digest 不同 → 拒绝（幂等键已用于不同请求）
        S-->>A: digest 相同 → 返回原回执，replay = true
    else 新请求
        opt revision ≠ expected
            S->>St: change_journal：(expected, current] 期间改动的实体
            S->>S: 与参数中的实体 ID 或项目级字段相交 → revision_conflict（附 conflicts）
            S->>S: 否则改用当前 revision 执行，回执标记 rebased_from_revision
        end
        S->>S: require_workflow_action（主流程门禁）
        S->>R: execute(command)，Store 写入被“捕获”而非落盘
        R->>St: 领域变换 → 捕获最终 document
        S->>S: 已 rebase 时比较本次实际改动（含级联失效）与期间改动 → 相交则 revision_conflict，不落盘
        S->>St: 一次 _atomic_write：业务变化 + ApplicationRequest(committed, 回执)
        S-->>A: receipt + 紧凑 data + workflow
    end
```

**按实体判定写入冲突**：项目只有一个 revision，但冲突按实体判断。Store 每次落盘都把文档拆成实体索引，
把本次改动的实体 ID 记入内存变更日志（`core/structured_director/change_journal.py`）。请求带的 revision 落后时：

```mermaid
flowchart TB
    start["写命令：expected = E，当前 = C"] --> eq{"E == C ?"}
    eq -->|是| run["照常执行"]
    eq -->|否| who{"调用方是人类或持项目执行委托？"}
    who -->|否：精确 grant| strict["409 · conflict_reason = exact_grant"]
    who -->|是| cov{"日志连续覆盖 (E, C] ？"}
    cov -->|否| na["409 · conflict_reason = journal_unavailable"]
    cov -->|是| deps{"期间改动 ∩（参数中的实体 ID ∪ 项目级字段）"}
    deps -->|非空| hit["409 · conflict_reason = entities_changed<br/>conflicts = 相交对象及定位"]
    deps -->|空| exec["在当前文档上执行"]
    exec --> ws{"同步命令：本次实际改动 ∩ 期间改动"}
    ws -->|非空| hit
    ws -->|空| ok["提交 · 回执 rebased_from_revision = E"]
```

- 判定只决定能否在当前文档上执行；所有领域校验、失效传播与派生状态（生产基线、自动校准、prune）都按当前文档重新计算，
  不做字段合并或 diff 重放。
- 实体是 Scene、Shot、Segment（含其关键帧绑定与视频计划）、Keyframe、旁白 Cue、对白行、角色与造型、地点及其陈设/状态/图片、
  Asset、Generation、Director run 等；容器的有序子实体 ID 列表计入容器，按下标的参数因此在顺序变化时冲突。
  revision、请求回执、生产基线与 `source_script_revision` 等簿记/派生字段不参与；其余未登记字段（阶段、内容层、标题、
  导演方案、Scene 顺序……）合成一个项目级键，任何变化都与所有落后的写请求冲突。
- 生成类命令（Keyframe、视频、地点图片等）在自己的写锁内再判定一次，覆盖入口判定到加锁之间的写入；新建的 Generation
  与 Asset 不与已有实体相交。
- 人类 Web 写路由走同一判定：HTTP 入口为带 `expected_revision` 的 JSON 写请求建立 rebase 作用域，依赖取路径与请求体中的
  实体 ID；Store 与 Service 的 revision 检查（`revision_matches`）在作用域内按实体判定，作用域内第一次落盘时再比较实际改动
  与期间改动。Web 因此不必携带额外的并发前置条件，Agent 在其它对象上的写入也不会让人类操作失败。
- 日志只在内存、按项目路径进程内共享，保留最近 1024 个 revision；Core 重启或出现断档后无法覆盖更早的 revision，
  这类请求按严格 CAS 拒绝。

- 业务变化与回执在**同一次**原子替换中落盘：要么都在，要么都不在。
- 同步命令只允许一次 Store 提交；嵌套应用事务被拒绝。
- 目标已处于请求状态时返回 `noop`，不推进业务内容。
- Agent 专用 `/application/commands` 的写响应只返回紧凑 workflow 摘要（当前阶段、状态、阻塞与活动摘要、`active_task`，批次观察的逐目标/逐执行明细只给 `target_status_counts` 与 `execution_count`；动作的 `target_ids` 超过 8 个时只留前 8 个并给出 `target_count` 与 `target_ids_truncated`；不含固定语义说明与能力层，完整主流程由 `read_workflow` 读取）、完整回执、
  ApplicationRequest/replay 与紧凑目标 data，不附带全项目快照；只读命令不附 workflow，只返回回执与 data。
  人类 `/commands` 返回完整 workflow，可在需要时附带 Web 快照。两者共用同一执行与回执。
  这样 Agent 的常规回执能留在客户端直接内联的体积内，不必每次落盘再读。

### 回执（`CommandReceipt`）

`command_id`、`status`（succeeded / noop）、`old_revision`、`new_revision`、`changed_ids`、`invalidated`、`preserved`、
`decision_summary`、`applied_summary`、`assumptions`、`warnings`。最新主流程建议在写响应顶层 `workflow`，而不是回执里。

### 脚本原子操作与覆盖校验

`script.apply_operations` 在一个显式 `scope.scene_ids` 内按顺序原子执行 1–100 项操作：`update_scene_fields`、
`insert_scene`、`move_scene`、`delete_scene`、`update_shot_fields`、`insert_shot`、`delete_shot`、
`update_segment_fields`、`insert_segment`、`move_segment`、`delete_segment`、`split_segment`、
`merge_adjacent_segments`、`merge_adjacent_scenes`。不支持单独移动 Shot；把整场接到上一场用 `merge_adjacent_scenes`，
其余重排或跨 Scene 迁移 Shot 时在同一 patch 内删除并重新插入、同时补足覆盖（新节点获得新 ID）。

- Segment 以 `scene_id` 为容器；已有 Scene 的 Segment 用 `shot_ids` 表达覆盖，新 Scene 的 Segment 用本 Scene
  新 `shots` 数组的 `shot_indexes`。
- `insert_shot` 必须且只能给出 `attach_to_segment_id`（并入已有 Segment 的覆盖）或 `new_segment`（新建一个只覆盖
  新 Shot 的 Segment）之一。
- `split_segment` 的 `first` / `second` 各自给出完整 `shot_ids`；在某个 Shot 内部拆分时两段共享该 Shot，第二段必须带
  `boundary_from_previous`。`merge_adjacent_segments` 只接受同一 Scene 中真实相邻的左右 Segment，合并后的 `shot_ids`
  必须是两段覆盖的并集。
- `merge_adjacent_scenes` 只接受 scope 内真实相邻的两个 Drama Scene（Narration Scene 恰好一条 Cue，不能合并）：右侧 Scene 的 Shot 与 Segment
  按原顺序接到左侧末尾并保留全部 ID，右侧 Scene 消失。合并后沿用左侧的 title、summary、setting 与地点绑定（左侧未绑定时
  沿用右侧）。Keyframe 槽位、视频输入簿、候选与已选视频按 Segment ID 原样保留；视频重基只因归属 Scene 变化时不比较
  Scene 的 setting 文本，其余内容变化照常让已选视频过期。最终装配计划随脚本写入作废，合并后的 Scene 成片需要按当前
  Segment 重新生成。

整批操作先应用在内存草稿上，结束后构造完整 `DirectorScript` 做一次覆盖校验：每个 Segment 连续覆盖、按顺序拼接后
恰好覆盖全部 Shot，不跳过、不倒序、不重复，只允许相邻 Segment 共享边界 Shot；失败则整批拒绝并指出 Scene 与原因。
成功时同一次写入重建 Keyframe/视频绑定与生产基线。

### 对白守恒

已有 DialogueLine 只能被显式删除。整批操作结束后，Core 按 DialogueLine ID 比较写入前后的整份脚本：写入前存在、
写入后不再存在的对白必须恰好列在 patch 的 `dialogue_removals` 中，否则整批拒绝，错误逐句给出 ID、所在 Scene 与
Segment 序号和原文；`dialogue_removals` 里列出了并未删除或不存在的 ID 同样拒绝。比较只看 ID：

- 对白带原 `id` 回传时可以改正文、说话者或 `delivery`，也可以移到同一 patch 中的另一个 Segment，都不算删除；
- 未带 `id` 时，只有字段完全相同的对白沿用原 ID，其它一律视为新增对白，原句按删除计；
- `delete_segment`、`delete_scene`、拆分、合并与 `update_segment_fields` 一视同仁。

```mermaid
flowchart LR
  A[按顺序应用全部操作] --> B[完整覆盖与对象图校验]
  B --> C{写入前的对白 ID<br/>写入后仍存在?}
  C -- 全部存在 --> W[原子写入]
  C -- 有消失 --> D{消失集合 ==<br/>dialogue_removals?}
  D -- 是 --> W
  D -- 否 --> R[整批拒绝并逐句列出]
```

`project.preview_impact` 对 `script.apply_operations` 用同一校验，并在 `removed_dialogue_lines` 返回本次将删除的
对白（`dialogue_line_id`、`scene_id`、`scene_title`、`segment_id`、`segment_number`、`character_id`、`speaker_label`、
`text`）；写入回执的 `warnings` 为每句删除给出 `DIALOGUE_REMOVED:<id>`。Web 的拆分与合并按 ID 原样回传全部对白，
人类在导演台整卡保存时删除对白属于直接编辑，不经此校验。

## 5. 生成命令与 Generation 生命周期

### 提交

```mermaid
sequenceDiagram
    participant A as Agent / Web
    participant S as Service（_application_lock）
    participant St as Store
    participant P as Provider 插件
    participant X as 外部媒体服务
    A->>S: video.generate(segment_id)
    S->>St: 已有同 request_id?
    alt 已有且 phase = pending
        S->>St: 标记 uncertain（中断过），返回恢复信息，绝不再次提交
    end
    S->>S: CAS + 主流程门禁 + 输入校验
    S->>St: 写入 Generation(phase=submitting) + ApplicationRequest(pending, generation_ids)
    S->>P: submit(类型化请求 + 输入字节)
    alt Provider 接受
        P->>X: HTTP
        X-->>P: external_id
        S->>St: Generation → queued，记录 plugin_id / external_id<br/>ApplicationRequest → committed
    else 明确拒绝
        S->>St: Generation → failed(error_code)
    else 传输失败 / 响应无效
        S->>St: Generation → submission_uncertain；回执 uncertain
    end
    S-->>A: 回执（含全部 generation_ids）
```

关键规则：

- **先持久化、后调用**：Generation 以 `submitting` 落盘后才触网。进程若在提交窗口崩溃，重启时 Store 把所有
  `submitting` 迁移为 `submission_uncertain`，同时把 `pending` 回执标为 `uncertain`。
- **未知提交绝不自动重试**：`submission_uncertain` 只能由人或 Agent 先核查，再显式 `generation.retry`（由新 Generation 接替）
  或 `generation.dismiss`（放弃）。处理之前它占用目标、计入 `active_generation_count` 与 `task_discovery.active`，并阻止删除其输入；
  隐藏或已有 retry child 后即视为已处理，不再阻塞。原始 phase 和错误留作审计，任务发现与 wait 在
  `recovery.resolution` 标记 `dismissed` 或 `retried`，`retry_policy` 为 `none`。
- `models/generation.py` 的 `occupying_generations` 汇总 submitting、queued、running 和未处理的未知提交。
  依赖检查、单条及批量视频生成、所有媒体提交落盘前都按种类、目标 ID 和语言检查占用。
  显式重试只接替指定的未知提交。视频输入快照、参数或正文已变化时，需先放弃旧提交，再按当前输入新建任务。
- Web 顶部任务菜单将未知提交单列为“待核查”。先在服务端确认原任务未运行并核查计费，再选择“重试原请求”
  或“放弃并解除占用”。放弃不会取消远端任务，也不会触发新生成。Scene 未知提交只处理所选记录，不级联隐藏成片。
- MCP 的 `generation.inspect_uncertain` 指向 `manage_generation(action="wait")`，此时只能读取本地记录。
  核查后经用户明确授权，用同一工具指定 `generation_ids`、最新 `expected_revision` 和新 `idempotency_key`
  执行 `retry` 或 `dismiss`。放弃后如需生成，用 `read_workflow` 确认依赖，再单独调用 `generate_media`。
- 同一应用请求产生的多个 Generation（如批次一轮）全部记入同一回执；用原 key 重试只回放。
- 视频批量生成逐段校验输入，一次落盘所有通过校验的 Generation，再在后台按脚本顺序提交 Provider。
  批次回执的 `accepted` 表示 Core 已创建任务，Provider 受理情况见各 Generation 的状态。
- Provider 网络调用不持有项目业务写锁。
- **Core 确定性工具**（抽帧 `VIDEO_FRAME`、全景取景 `PANO_VIEW`）走同一套 submit/observe/cancel/read_artifact 生命周期，
  `provider_snapshot` 为 null。全景取景先创建普通地点图片，以新图片为 target 并记录 `panorama_capture_request`；成功回调导入
  不可变 Asset 并直接设为该子图的选择。父全景图与角度只作为冻结 provenance，不形成活依赖。

### 观察与产物回收

```mermaid
flowchart TB
    trigger[触发：Web 轮询 POST .../generations/refresh<br/>或 Agent generation.wait] --> snap[固定本轮全部非终态 Generation ID]
    snap --> loop{逐个}
    loop --> c{cancellation_requested?}
    c -- 是 --> cancel[Provider.cancel] --> apply
    c -- 否 --> observe[Provider.observe（按 Generation 自己的 plugin_id 路由）] --> apply
    apply{结果}
    apply -- 同阶段进度 --> mem[只写内存观察缓存<br/>不推进 revision]
    apply -- 阶段变化 --> persist[transition_generation → 原子写入]
    apply -- succeeded --> import[下载产物 · 校验类型/大小/SHA-256/时长<br/>导入为不可变 Asset · 写 output_asset_id]
    import -- 校验失败 --> keep[artifact_import_failed：保留句柄<br/>等待同一 Generation，不新建任务]
    apply -- 单个 Provider 观察失败 --> skip[保留该 Generation 既有事实，继续批次]
    persist & import & mem & skip --> loop
    loop -- 完成 --> resp[返回一个最新快照]
```

- 本轮观察期间新产生的依赖任务留到下一轮，避免单轮无界扩展。
- **观察从不扩大生成授权**：单目标完成后只导入该目标产物，不触发任何其它目标；批次的下一波必须显式 continue。
- `generation.wait` 是动态观察：对明确的 Generation ID 集合最多等待约 15 秒（默认，每 2 秒一轮），
  在 MCP bridge 20 秒超时前返回 `wait_again`。单轮刷新同样受截止时间约束（至少 1 秒宽限）：Provider 观察或大文件
  Artifact 导入未完成时先返回当前快照，刷新在后台继续并落盘，下一次 wait 复用同一刷新而不重复观察；Playground 的
  `wait_runs` 使用同一机制。Provider 事实无变化时不写 ApplicationRequest、不递增 revision；
  因此断连后可以安全再次 wait，但上一次响应不代表当前状态。wait 不校验 `expected_revision`，可以省略：Generation 回调本身
  会推进 revision，观察动作不应因此冲突。

### 取消、重试、隐藏

| 动作 | 前置 | 行为 |
| --- | --- | --- |
| `generation.cancel` | 非终态 | 先持久化 `cancellation_requested = true`，再调用 Provider；HTTP 失败时意图仍保留，后续观察沿原句柄继续确认取消 |
| `generation.retry` | `failed` / `cancelled` / `submission_uncertain` | Core 从**当前项目事实**重建 target、prompt、mode、seed、输入与参数，与原规范化签名逐项比较；任何业务输入变化都拒绝（新的相似生成不能伪装成重试）；通过则创建带 `retry_of` 的新 Generation；已有 retry child 时返回 noop |
| `generation.dismiss` | 未被当前业务对象采用 | 只隐藏候选卡片，不删除 Generation 或 Asset |

## 6. 外部 proposal 生命周期

引用库、脚本、地点、Keyframe 四类专业规划共用同一生命周期（`proposal_requests.py`），持久任务复用对应
kind 的 `DirectorRun`（`reference_proposal`、`script_proposal`、`location_plan`、`keyframe_plan`）。

```mermaid
stateDiagram-v2
    [*] --> awaiting_agent_submission: *.request_proposal<br/>冻结工作集（source_revision · scope · targets · 原始指令）
    awaiting_agent_submission --> awaiting_agent_submission: *.get_proposal（重读同一工作集）
    awaiting_agent_submission --> completed: *.submit_proposal<br/>工作集仍有效 · 同一 run · 原 grant 有效
    awaiting_agent_submission --> cancelled: *.cancel_proposal
    awaiting_agent_submission --> rejected: *.reject_proposal(reason)
    awaiting_agent_submission --> workset_stale: 冻结事实变化或项目级 proposal revision 变化
    workset_stale --> cancelled: *.cancel_proposal（之后重新 request）
    awaiting_agent_submission --> failed
    completed --> [*]
    cancelled --> [*]
    rejected --> [*]
    failed --> [*]
```

- `awaiting_agent_submission` 表示等待发起方基于冻结工作集完成并显式 submit；此时 Core 无需运行后台模型。
- request 回执保存原始用户指令、scope、目标与完整 Core 工作集（`raw_user_instruction` 与 `core_facts` 分开）；
  get 与重放恢复同一输入，不会根据当前环境偷换工作集。
- submit/reject/cancel 需要 `project.propose`，并验证原 request 属于当前 caller、原 grant 未撤销；Agent 不能借
  request_id 接管其它 caller 的任务。拒绝与取消在 run 上都是 `cancelled` 终态，投影按回执 outcome 区分 `rejected` 与 `cancelled`。
- 迟到的 submit（已取消/拒绝/完成/过期）被拒绝。
- 脚本 request 用于无脚本的冷启动。引用库 request 用于已确认脚本；生产期只允许补齐当前脚本使用但尚未设计的角色与旁白身份。
- 地点 request 是项目级 scope，要求已有结构化脚本（否则 409）；规划期间 `location_plan` run 锁住其它业务写入。submit 把 proposal
  编译为与 `location.apply_operations` 相同的操作（新建地点、陈设、状态与图片用局部 `key` 互引），在同一次提交里落库并结束 run；
  图片说明为空、来源不属于同一地点或 Scene/状态归属不合法时整体拒绝为 `invalid_proposal`。
- Keyframe 请求可读目标 Segment 所属完整 Scene 作上下文，但 proposal 只能覆盖原请求的 `target_ids`（Segment；给 Scene
  表示其全部 Segment）；触及跨范围共享边界时拒绝，并给出最小扩展范围让用户重新授权。
- 等待 Keyframe proposal 期间，Core 按项目中实际归属的 Scene 检查局部命令，并在提交时比较冻结工作集中的事实。
  其它 Scene 的独立编辑可以推进项目 revision，原事实仍一致时可按当前 revision 提交。已选的跨场图片等事实发生变化时，观察和提交均判定
  `workset_stale`。项目同时保留一个 proposal 工作流槽位。
- 地点仍被 Scene 绑定时拒绝删除并列出引用者；地点图片没有 Shot/Keyframe 硬引用，删除条目只保留历史 Asset、Generation 与
  已生成的全景子图。地点修改不产生 Keyframe、视频或装配失效。
- 观察投影 `proposal_observation` 同时给出 `source_revision` 与本次 `observation_revision`。发现与当前凭据关联的请求时，
  工具动作要求用户明确指定恢复；不同凭据只显示公开任务状态。

## 7. Keyframe 批次

```mermaid
sequenceDiagram
    actor U as 用户
    participant A as Agent
    participant C as Core
    participant P as 图片 Provider
    U->>A: “生成这个 Scene 的关键帧”
    A->>C: keyframe.generate_batch(targets)
    C->>C: 展开为已启用 Keyframe ID（去重共享槽位）<br/>空范围或任一无效目标 → 整批拒绝
    C->>C: 新建 DirectorRun(kind=director)<br/>authorization.generation_scopes = keyframe:<id>…<br/>cursor.pending_target_ids = 未提交目标
    loop 本轮依赖已满足的帧
        C->>P: 提交（逐个持久化 Generation）
    end
    C-->>A: batch_id + execution_run_id + 本轮提交 / 等待前置帧、参考关键帧选图或角色造型图的帧
    Note over C: 本轮提交结束 → 执行 run completed<br/>（≠ 批次完成）
    A->>C: generation.wait / read_run …
    U->>A: “继续生成关键帧”
    A->>C: keyframe.continue_batch(batch_id 或任一关联 run_id)
    C->>C: 沿最新一轮继续：新 execution_run_id，记录 root / previous run<br/>重新检查依赖，只提交新满足的帧
```

- 每个 start 建立独立稳定 `batch_id`；每轮使用新的 `execution_run_id`，在原回执中保存 root/previous 关联与原目标。
  continue 不能携带新范围，也不能凭目标相同合并两个独立批次。
- 依赖包括前置帧已有成功候选、参考关键帧与参考地点图片已有选中图（`dependency_kind = reference_keyframe` / `reference_location_image`），以及每个显式选择的角色造型已有造型图。未满足的帧留作等待项并写明原因；满足后同样需要
  显式 continue。地点图片不是 Keyframe 绑定或批次依赖；只有人类已加入 Segment 辅助参考的 Asset 才作为普通显式输入。
- 批次跳过已有成功候选或已选 Asset 的帧；要为这类帧追加候选，使用单帧 `keyframe.generate`。
- 批次也跳过标记了建议抽帧（`extraction_suggested`）且尚无结果的帧，观测状态为 `extraction_suggested`，视为已结束而不是等待；
  这类帧等上一段视频选定后由人类或 Agent 抽帧（`keyframe.extract_frame`）再选择，确需生图时用单帧 `keyframe.generate`。
- 建议复用（`reuse_keyframe_id`）且尚无结果的帧同样不生图：来源未选图时为依赖阻塞（`dependency_kind = reuse_keyframe`，
  `dependency_target_id` 为来源 Keyframe），留作等待项；来源选定后状态为 `reuse_ready`，视为已结束，回复提示 Agent 或人类以
  `source_keyframe_id` 选入来源已选图。Core 不自动选择。
- 空提示词的帧被拒绝；不存在内置 Planner 兜底补写。
- `batch_observation` 从原范围、各轮回执与当前 Generation 动态派生逐目标状态，区分：等待 Generation、等待显式 continue、
  依赖阻塞（例如 `dependency_kind = predecessor_keyframe`，`dependency_target_id` 为前置 Keyframe ID）、失败/取消/
  提交不确定、全部成功。读取从不提交下一波或自动重试。
- 中断时先读 request 与 run；原 run 未结束时必须先显式取消它，再以原 batch 身份继续，不扩大范围、不重复已有提交。

### 地点成套批次

`location.generate_set` 复用同一批次骨架（单活跃 run、`begin_production_instruction` 建立 `director` run、回执关联、`batch_observation`），
一个命令两种参数：`{target_ids: [image_id…]}` 启动，`{run_id}`（`batch_id` 或任一 `execution_run_id`）继续；MCP 都经
`media_batch`（`kind=location`）。范围持久化为 `location-image:<id>`，开始时校验图片存在且不重复。

```mermaid
flowchart TB
    start[start / continue] --> items[location_set_items：逐个独立图片分类]
    items --> ready{ready?}
    ready -- 是 --> g[按图片 kind 和显式参考图提交 generate / edit]
    ready -- 否 --> why[in_progress · awaiting_selection · selected ·<br/>failed · target_missing …]
    g & why --> done[本轮结束，执行 run completed<br/>继续须再次显式 generate_set(run_id)]
```

- 分类函数 `location_requests.location_set_items` 同时服务提交与观察；判定顺序与 Keyframe 批次一致：进行中 → 提交不确定 →
  已有成功候选（等待选择）→ 失败/取消不自动重试 → 前置校验。
- 批次只调用单项入口的锁内提交函数，seed、`provider_snapshot` 与重试签名逻辑与单项生成相同；全景取景不进入成套批次。
- 每轮结束自己的 run，不进入 `waiting_user`：等待的正是人类选择图片，活跃 run 会挡住选择。等待由观察 phase
  （`awaiting_selection`、`blocked_on_dependency`、`awaiting_explicit_continue`）表达；批次观察带 `batch_kind = location`，与 Keyframe 批次不混淆。
- 图片或所属地点被删除时该项报告 `target_missing`，范围不扩大。

## 8. DirectorRun 状态

```mermaid
stateDiagram-v2
    [*] --> running
    running --> waiting_user: 需要用户决定
    running --> waiting_jobs: 等待明确的 Generation ID 集合
    waiting_user --> running: run.resume
    waiting_jobs --> running: 集合内全部进入终态
    running --> completed
    running --> failed: 动作翻译/目标校验在提交前失败
    running --> cancelled: run.cancel
    waiting_user --> cancelled
    waiting_jobs --> cancelled
```

- 同一项目最多一个非终态 run；它与业务审核状态正交。
- `waiting_jobs` 只等待当前步骤明确给出的 Generation ID；建立后出现的无关任务不加入；
  `succeeded` / `failed` / `cancelled` / `submission_uncertain` 都算终态。
- 命令完成与 cursor/回执更新原子持久化；重启后跳过 `completed_command_ids`，已提交的 Provider 任务不会重发。
- `run.cancel` 只停止后续步骤并释放 active run；已提交的 Provider 任务、候选与 Asset 保留，不会被隐式取消。

## 9. 读取路径

| 读取 | 用途 | 特性 |
| --- | --- | --- |
| Web 快照（GET structured-director） | 人类导演台 | 完整快照 + `allowed_actions` + Asset 使用状态 + 内存进度 |
| `project.get_projection` / `read_story` | 故事语义投影 | 显式 scope；outline/scene/shot/segment 分层；默认长文本截至 240 字符（`text_mode=preview`），`extensions=["text"]` 取完整正文；`limit` 默认 30、最大 100 |
| `project.locate_story` | 把“场景 N－镜头 N”或“场景 N－片段 N”解析为稳定 ID | 只读 |
| `project.get_contract` / `get_workset` | 专业 Skill 与工作集 | 工作集只含导演脚本、本次目标与极简索引；超过 page_bytes 或对象预算时分块，每块至多 page_bytes（默认 60 KiB）；cursor 绑定 project/capability/scope/targets/page size/内容 SHA-256（不含 revision 字段，revision 在页头 `observation_revision`），拼接后校验摘要；`if_hash` 同样只比较内容 |
| `project.get_details` / `read_details` | 索引之外的完整详情 | `keyframe` / `location` / `location_image` / `character` 按 1–20 个 ID 读取，`director_plan` 读取原始导演方案，`project_experience` 读取经验板；超长时同样分块 |
| `project.get_workflow_state` / `get_handoff` | 主流程与人类交接 | 见 [外部 Agent 接入](external-agents.md#主流程读取) |
| `project.get_request` / `run.get_status` | 恢复 | 只返回紧凑状态与恢复入口，不重复展开大型工作集 |
| `project.list_candidates` / `get_dependencies` / `preview_impact` | 候选、依赖、影响预览 | `preview_impact` 复用正式 parser 与影响计算，与同 revision 真实执行结果一致 |
| `project.get_asset_manifest` + Asset content | 实际媒体字节 | 仅 PNG/JPEG/WebP/WAV/MP3，单项 ≤ 8 MiB，核对 MIME/长度/SHA-256 |

- 只读命令不做 revision CAS：省略或给出 `expected_revision` 都读取当前快照，响应给出本次观察的 revision。
- 通用读取受 128 KiB / 500 对象信封约束，不截断字段内容。`read_story` 的页超限时 Core 从页尾折半收缩条目，
  余下节点经 `next_cursor` 续读；单个节点本身超限或其它读取超限才返回 `result_too_large`。
- cursor 绑定完整查询与它所分页的内容：工作集/契约/详情绑定内容 SHA-256，`read_story` 绑定有序节点 ID 列表，
  无关写入推进 revision 时仍可续读，内容变化后必须从第一页重读；`task_discovery` 的 cursor 仍绑定 observation revision。
  cursor 不是授权 token。

## 10. 启动与恢复

```mermaid
flowchart TB
    start[python -m server] --> lease[获取 .stories 单写租约]
    lease --> assemble[装配 Provider 插件与全局设置]
    assemble --> serve[开始服务]
    serve --> open[首次访问某项目 → 创建 Service]
    open --> recover[Store.recover_interrupted_submissions<br/>submitting → submission_uncertain]
    recover --> ready[项目就绪]
    ready --> agentreconnect[Agent 重连：read_workflow / handoff.task_discovery<br/>→ read_request / read_run 细查]
```

恢复原则：

1. 业务事实只从 `project.json` 恢复；外部 Agent 会话丢失不等于业务任务丢失。
2. 先读原 request / run / Generation，再决定下一步；丢响应只用**原参数、原 revision、原幂等键**重放取得 Core 原回执。
3. 写请求不得换 revision 自动重试；未知提交不得盲目重提。
4. 协议层取消（MCP 请求取消、进程退出）只终止等待，不是业务取消；业务取消必须显式调用对应命令。
