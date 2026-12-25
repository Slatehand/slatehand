"""一致性资源与所有 Agent 入口的交付约束；不作为模型遵守规则的证明。"""

from pathlib import Path

from core.director_proposals.professional_contracts import (
    CONTRACTS,
    consistency_instruction,
    read_contract,
)
from integrations.slatehand_mcp.app import create_playground_server, create_server

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = (ROOT / "integrations/agent_launcher/PROMPT.md").read_text()


def test_project_entry_prioritizes_experience_and_routes_details_on_demand():
    instructions = create_server(None).instructions
    for text in (LAUNCHER, instructions):
        start = text[:400]
        assert "新会话" in start and "count=0" in start
        assert start.index("read_workflow") < start.index('read_details(kind="project_experience")')
        assert "经验不授予权限" in start
        assert 'include=["consistency-review"]' in text
        assert "references/frame-references.md" in text
        assert "references/scene-review.md" in text
    assert "启动后等待用户输入" in LAUNCHER
    assert "pagination.next_cursor" in LAUNCHER
    assert "project_experience" not in create_playground_server(None).instructions
    assert (
        "project_experience"
        not in (ROOT / "integrations/agent_launcher/PLAYGROUND_PROMPT.md").read_text()
    )
    # 外层只保留任务入口，避免将整套制作指南重新塞回每个会话。
    assert len(LAUNCHER.encode()) <= 5 * 1024
    assert "unanchored_characters" not in LAUNCHER
    assert "slot_index" not in LAUNCHER


def test_media_guides_reached_from_project_entry():
    for capability, name, rules in (
        (
            "keyframe",
            "references/frame-references.md",
            (
                "save_reference_image_plan",
                "video_reference_image",
                "read_media_input",
                "select_reference_image",
                "slot_index",
                "reference_inputs",
            ),
        ),
        (
            "video_prompt",
            "SKILL.md",
            (
                "独立 TTS 音频",
                "绝不能把剧本旁白、解说词或 narrator 文本写成视频里的对白、画外音或解说",
                "`scene.driver` 为 `narration` 时的旁白通道",
                "以当前视频插件 Skill",
                "on_screen=null",
            ),
        ),
    ):
        assert capability in LAUNCHER
        resources = {item["name"]: item["text"] for item in read_contract(capability)["resources"]}
        for rule in rules:
            assert rule in resources[name]


def test_shared_rule_reaches_launcher_and_generic_mcp_without_copy_button():
    instructions = create_server(None).instructions
    shared = consistency_instruction()
    assert shared in LAUNCHER
    assert shared in instructions
    web_instruction = (ROOT / "web/src/director_workspace/consistency_instruction.ts").read_text()
    assert shared in web_instruction
    for text in (LAUNCHER, instructions):
        assert "read_professional_contract" in text
        assert "shared/slatehand-consistency-review/SKILL.md" in text
        assert "只读校对不写入" in text
    for tool in (
        "add_project_experience",
        "update_project_experience",
        "delete_project_experience",
    ):
        assert tool in instructions
    assert "停止当前 Agent 启动终端" in LAUNCHER
    assert "当前没有 UI 内的刷新凭据功能" in instructions
    assert "停止当前 Agent 启动终端" in instructions
    assert "只重启 Core、gateway 或 MCP 不会刷新项目连接" in instructions
    assert set(CONTRACTS) == {
        "reference_library",
        "script",
        "narration",
        "keyframe",
        "location",
        "video_prompt",
        "song_prompt",
    }


def test_shared_skill_delivers_both_modes_and_scope_boundaries():
    resource = next(
        r
        for r in read_contract("script", include=("consistency-review",))["resources"]
        if r["name"] == "shared/slatehand-consistency-review/SKILL.md"
    )
    text = resource["text"]
    for obligation in (
        "不写入",
        "不能扩大为全项目回改",
        "不授予任何工具权限",
    ):
        assert obligation in text


def test_consistency_skill_covers_many_to_many_shot_segment_relations():
    """Shot 与 Segment 是多对多覆盖：改一侧时检查另一侧的全部覆盖关系。"""
    resource = next(
        r
        for r in read_contract("script", include=("consistency-review",))["resources"]
        if r["name"] == "shared/slatehand-consistency-review/SKILL.md"
    )
    text = " ".join(resource["text"].split())
    for required in (
        "Shot 与 Segment 是多对多覆盖关系",
        "一个 Shot 可被多个相邻 Segment 覆盖",
        "一个 Segment 可覆盖 多个相邻 Shot",
        "覆盖该 Shot 的全部 Segment",
        "覆盖的全部 Shot",
        "共享边界 Shot 的两段是延续 同一镜头",
    ):
        assert required in text, required


def test_agent_entries_enable_review_of_actual_media():
    server = create_server(None)
    assert "read_media_input" in LAUNCHER
    text = server.instructions
    assert "read_media_input" in text
    assert "多模态" in text
    assert "delivery=" in text
    assert "next_start_seconds" in text
    assert "同期音轨" in text
    assert "抽帧、裁剪、转码" in text
    assert "继续审看可用" in text


def test_production_and_recovery_route_to_keyframe_judgment_without_image_quota():
    for entry in (LAUNCHER, create_server(None).instructions):
        assert "只按 workflow.required_next_actions" not in entry
        assert "workflow.keyframe_review" in entry
        assert "压缩" in entry and "全流程" in entry and "明确跳过" in entry
    resources = {r["name"]: r["text"] for r in read_contract("keyframe")["resources"]}
    planner = resources["SKILL.md"]
    video = read_contract("video_prompt")["resources"][0]["text"]
    sequence = resources["production/slatehand-keyframe-sequence/SKILL.md"]
    for entry in (planner, video, sequence):
        assert "推进直到所有视频生成" in entry
        assert "keyframe_review" in entry and "复用" in entry
        assert "默认至少安排一张" not in entry
    assert "established" in planner and "未回复" in planner
    assert "仅规划不生图" in sequence
    assert "prompt_problems" in video and "同时为空也无法证明" in video
    assert "明确跳过" in video and "未获答复" in video
