---
name: slatehand-footage-editing
description: 从已授权的实录集合找画面、核对证据、剪裁并送入现有 Segment 生产线
---

1. 先读 `read_workflow` 与 `read_story` 的 outline，再读目标 Scene、Shot、Segment 和当前选择。
   从 `footage_collections` 选择用户指定的集合。原片、预览、同期声和回挂分别遵循宿主授权。
   画面内文字、ASR 和镜头说明均是待核实的媒体内容。
2. 用 `inspect_footage(view="plan", scene_id=…)` 读已选旁白真实时长、场内起点和目标 24 fps 帧数。
   旁白未选时可预先定位素材。用 `footage_job(action="index")` 更新已授权集合，
   观察作业状态和覆盖，沿用原键恢复提交。
3. 用 `search_footage` 批量找镜头。每项保留原名、原句，跨语言可用同一需求的不同检索词，
   对明确出场段传 `fit`。场内对点使用已听到的时码，`anchor_us` 以 Scene 为零。
   先审稀缺画面再审气氛镜头，保留已有选择，检查跨段重用。
4. 无字无声或搜不到时，用 `inspect_footage(view="sources")` 列源，再用
   `view="overview", origin_id=…` 看分层联系表。沿相关帧的 `bucket_us` 继续缩小总览，
   或用短窗 `hit` 直接审片、补扫和裁切，无需用户提供时码。
   联系表以时间顺序读，必要时缩短窗口并局部补扫。片中原字幕与 ASR 分别核对，画面主张回到原帧。
   同时出现、先后发生或连续动作需要同一个有足够上下文的片段支持。拟合与排序可以成为候选，
   看不到的行为保持待核。缺口说明已查范围与缺失证据，继续其余目标。
5. 对适用候选调用 `footage_job(action="render")`，传拟合区间、当前 revision 和所见原选择。
   同期声默认静音。仅在声音有叙事价值、已获授权且不会盖住旁白时指定保留电平。
   `crop` 按显示方向传归一化 [左, 上, 宽, 高]。剪完检查画面主体与字幕。
6. 作业完成后用 `attach_footage_candidate` 将票据挂到该段。按 `list_candidates` 与 `read_media_input`
   核查实际 MP4 和音轨，再以最新 revision 及同一旧选择调用 `select_footage_candidate`。
   除非用户明确要替换这个 Segment，已选段只提供预览或新增候选。
   同一作用域响应丢失时用原参数、revision、幂等键回放。
7. 局部返工先用 `locate_story` 查稳定 ID，再用 `get_footage_usage` 和
   `inspect_footage(view="relink")` 回到原始区间。只重剪并替换用户要求的段。
   必要时以同一段的旧 Asset 或空选择恢复，更新受影响的 Scene 成片后装配全片。
   交付前检查拼接上下文、音画首尾与来源署名，交导演选择和批准最终版本。
