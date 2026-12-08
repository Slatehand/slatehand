# 卡片 proposal 契约

## 角色卡

- `character_id` 与 `name` 沿用已确认脚本中的身份。只提交工作集 `pending_character_ids` 所列的角色。
- `visual_description`：跨镜头应保持的外形、服装、物种、年龄感和稳定物件；只写生成形象所需信息；
  非人类角色开头就写明“这是什么生物”与身体结构（肢体数量、体型尺度、质感），设定图据此决定画什么，
  写不清时容易被画成人形；
- `voice_description`：首次 AI 设计音色时原样提交的音色描述，按 [voice-descriptions.md](voice-descriptions.md)
  写；不出声的角色返回空字符串。它不是角色卡公共展示字段，也不能替代用户选择的参考音色 Asset。
- `looks`：出镜角色 1–8 套造型，非出镜声音为空数组。每套：
  - `name`：简短可辨的造型名，如“校服”“受伤后”“加冕礼服”；同一角色内不重复；
  - `appearance`：这套造型的服装、发型、配饰与身体状态（伤痕、污渍、湿透等）；不重复
    `visual_description` 已写的固有外形，不写动作、姿态、表情、场景、所处环境或光线
    （例如不写“伏在蛛网上”“站在雨里”）；
  - `usage`：这套造型用在故事的哪个时期、场合或剧情状态（如“第一幕童年时期”“坠机之后直到结尾”）；
    Keyframe 规划按它为每一帧挑选造型，所以要让读者能据此判断任一镜头该用哪套。

只在导演方案里外观确有可见变化时拆成多套；同一服装的细微差别不拆。没有明确变化时只给一套，
`usage` 写“全片”。

需要统一身份的角色由脚本登记。一次性环境人物可以只留在 Shot 描述中。

## 非出镜声音身份

故事内广播、电话等稳定声音使用 characters 条目，visual_description 为 null，voice_description 非空。
此类型无视觉参考，不可列为可见角色；对白通过同一个 Core ID 引用，参考音频仍由人类选择。
不能填写假外貌、空字符串或把它归入 narrator。

## 旁白音色

画外旁白使用独立的 `narrator`。`needs_narrator=true` 时返回 `name`、`zh_voice_description` 和 `en_voice_description`，其余情况返回 null。
读取工作集 `narration_languages`：已选语言的音色描述非空，未选语言的描述必须为 null：

- `zh_voice_description`：中文旁白的音色描述，按 [voice-descriptions.md](voice-descriptions.md) 写；
- `en_voice_description`：英文旁白的音色描述，与中文保持同一叙述者气质，但按英文朗读需要写明口音
  （如 British RP、General American）等英文特有要求；双语言时两段都必须非空，不能只复制中文描述。

旁白没有视觉描述、参考图或出镜身份，也不能出现在角色数组中。

所有字段都必须返回。不得返回剧本、表演或未声明字段。
