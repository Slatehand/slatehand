"""Agent 的镜头复查线索。只看当前计划和输入，不能据此认定创作意图或实图内容。"""

from collections import Counter, defaultdict

from .models import ImageAssetCategory, ReferenceGenerationKind, ReferenceGenerationPhase

_MATERIAL = {
    ImageAssetCategory.CHARACTER_REFERENCE,
    ImageAssetCategory.LOCATION_IMAGE,
    ImageAssetCategory.PANORAMA_CAPTURE,
}


def _image_index(document):
    # 任意项目图都可选作造型、地点或关键帧。优先识别资料用途，不能只信导入分类。
    categories = {
        a.id: a.image_category for a in document.assets if a.media_type.startswith("image/")
    }
    for location in document.location_library.locations:
        for image in location.images:
            if image.selected_asset_id in categories:
                categories[image.selected_asset_id] = ImageAssetCategory.LOCATION_IMAGE
    for card in document.reference_library.characters:
        for look in card.looks:
            if look.selected_asset_id in categories:
                categories[look.selected_asset_id] = ImageAssetCategory.CHARACTER_REFERENCE

    # 槽位可换图。只沿已选帧或真实产物追溯人物声明，不能把旧计划套到新绑定上。
    declared = defaultdict(set)
    if document.keyframe_plan:
        for frame in document.keyframe_plan.keyframes:
            if frame.selected_asset_id:
                declared[frame.selected_asset_id].update(frame.visible_character_ids)
    plans = {
        image.id: image
        for video in document.video_plan.segments
        for image in video.reference_images
    }
    for generation in document.generations:
        if (
            generation.kind is ReferenceGenerationKind.VIDEO_REFERENCE_IMAGE
            and generation.phase is ReferenceGenerationPhase.SUCCEEDED
            and generation.output_asset_id in categories
            and generation.target_id in plans
        ):
            declared[generation.output_asset_id].update(
                plans[generation.target_id].visible_character_ids
            )
    return categories, declared


def _segments(document, scope):
    script, plan = document.director_script, document.keyframe_plan
    if script is None or document.video_plan is None:
        return
    categories, declared = _image_index(document)
    videos = {v.segment_id: v for v in document.video_plan.segments}
    boundaries = {b.segment_id: b for b in plan.segments} if plan else {}
    frames = {f.id: f for f in plan.keyframes} if plan else {}
    for scene in script.scenes:
        shots = {shot.id: shot.visible_character_ids for shot in scene.shots}
        for segment in scene.segments:
            if scope is not None and segment.id not in scope:
                continue
            video = videos.get(segment.id)
            if video is None or video.is_rendered:
                continue
            visible = {cid for sid in segment.shot_ids for cid in shots[sid]}
            planned = [
                image.id
                for image in video.reference_images
                if image.recipe_id == video.active_recipe and image.strict_keyframe
            ]
            inputs = []
            boundary = boundaries.get(segment.id)
            if boundary:
                for role, enabled, fid in (
                    ("start", boundary.start_enabled, boundary.start_keyframe_id),
                    ("end", boundary.end_enabled, boundary.end_keyframe_id),
                ):
                    if not enabled:
                        continue
                    frame = frames[fid]
                    if (
                        frame.prompt_text.strip()
                        or frame.extraction_suggested
                        or frame.reuse_keyframe_id
                    ):
                        planned.append(fid)
                    if frame.selected_asset_id in categories:
                        inputs.append((role, frame.selected_asset_id))
            image_sources = set()
            for _, bindings in video.recipe_inputs.bindings:
                for item in bindings:
                    if item.asset_id in categories:
                        image_sources.add(categories[item.asset_id])
                        if item.strict_keyframe:
                            inputs.append(("strict_keyframe", item.asset_id))
            image_sources.update(categories[aid] for _, aid in inputs)

            missing = visible.copy()
            for _, asset_id in inputs:
                if categories[asset_id] not in _MATERIAL:
                    missing.difference_update(declared.get(asset_id, ()))
            yield (
                scene,
                segment,
                visible,
                {
                    "segment_id": segment.id,
                    "planned_ids": planned,
                    "material_images_only": bool(image_sources) and image_sources <= _MATERIAL,
                    "frame_inputs": [
                        {"role": role, "asset_id": aid, "source": categories[aid] or "unknown"}
                        for role, aid in inputs
                    ],
                    "unverified_character_ids": sorted(missing),
                },
            )


def scoped_keyframe_review(document, segment_ids):
    """与工作集同范围；不进入 proposal 冻结事实或过期比较。"""
    return {
        "instruction": (
            "established 仅表示槽位已建。planned_ids 是当前端点或段内严格计划，"
            "frame_inputs 是实际绑定。空白不能推断已决定省略。"
            "unverified_character_ids 缺乏入镜线索，先查已有候选。"
            "material_images_only 表示图片仅有造型或地点资料。"
            "用 read_media_input 核对人物、机位和动作时机。程序化渲染不列入。"
        ),
        "segments": [row for *_, row in _segments(document, set(segment_ids))],
    }


def project_keyframe_review(document, *, compact=False):
    """全片计数有界返回。按场次和角色查重复出镜，按 Shot 查拆段交接。"""
    total = people = missing = planned = bound = material_only = 0
    appearances, shot_counts = Counter(), Counter()
    anchors, shot_inputs = set(), set()
    examples = []
    for scene, segment, visible, row in _segments(document, None):
        total += 1
        planned += bool(row["planned_ids"])
        inputs = row["frame_inputs"]
        bound += bool(inputs)
        shot_counts.update(segment.shot_ids)
        if inputs and (not visible or any(i["source"] not in _MATERIAL for i in inputs)):
            shot_inputs.update(segment.shot_ids)
        if not visible:
            continue
        people += 1
        material_only += row["material_images_only"]
        appearances.update((scene.id, cid) for cid in visible)
        evidenced = visible.difference(row["unverified_character_ids"])
        anchors.update((scene.id, cid) for cid in evidenced)
        if not evidenced:
            missing += 1
            if len(examples) < 3:
                examples.append(segment.id)
    if not total:
        return {}
    repeated = sum(n > 1 and key not in anchors for key, n in appearances.items())
    split = sum(n > 1 and sid not in shot_inputs for sid, n in shot_counts.items())
    signals = []
    if people and not planned and not bound:
        signals.append("empty_frame_plan")
    if people and material_only == people:
        signals.append("only_character_and_location_materials")
    if people >= 5 and missing / people >= 0.8:
        signals.append("sparse_character_frames")
    if repeated:
        signals.append("repeated_character_without_anchor")
    if split:
        signals.append("split_shot_review")
    result = {
        "character_segments": people,
        "without_character_frame_evidence": missing,
        "signals": signals,
        "instruction": "视频前按 keyframe 复查镜头与连续性，按意图制作或省略，尊重明确跳过。",
    }
    if not compact:
        result.update(
            segments=total,
            with_frame_plan=planned,
            with_frame_input=bound,
            character_segments_with_material_images_only=material_only,
            repeated_scene_characters_without_evidence=repeated,
            split_shots_to_review=split,
            example_segment_ids=examples,
            instruction=(
                "视频前读 keyframe 契约和工作集 keyframe_review。人物段缺少入镜线索时，"
                "造型图和地点空镜不能代替本镜表演。用 read_media_input 审看实图，"
                "同场回切、同 Shot 拆段先查共享、复用或真实抽帧。"
                "仅提示，按意图制作或省略，尊重明确跳过。"
            ),
        )
    return {"keyframe_review": result}
