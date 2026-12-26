import asyncio
import json
import threading
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest
from structured_director_fixtures import RecordingProvider
from test_director_commands import _visual_project

from core.media_assets import read_mp4_video_frames, read_mp4_video_size
from core.media_tools.ffmpeg import FFmpeg
from core.media_tools.seam import apply_seam_windows, center_frame, prepare_seam_window
from core.model_providers.manifest import (
    Capability,
    PluginManifest,
    Recipe,
    Role,
    Slot,
    aspect_ratio_field,
    seed_field,
)
from core.model_providers.registry import PluginInstance
from core.structured_director.assembly_timeline import (
    _build_scene_final_plan,
    scene_final_input_asset_ids,
)
from core.structured_director.http_api import StructuredDirectorHttpApi
from core.structured_director.models.script import SegmentBoundary, SegmentBoundaryReason
from core.structured_director.seam_repair import require_boundary, selected_seam
from core.structured_director.store.pipeline import MutationResult, commit_mutation


class SeamRecordingProvider(RecordingProvider):
    def seam_video_canvas(self, _aspect_ratio, _settings):
        return 1280, 704


def _clip(ff: FFmpeg, folder: Path, name: str, color: str, *, frames=96, size="128x72"):
    output = folder / f"{name}.mp4"
    ff.run(
        [
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color={color}:s={size}:r=24",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=400:sample_rate=48000",
            "-t",
            str(frames / 24),
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            str(output),
        ],
        threading.Event(),
        log=output.with_suffix(".log"),
    )
    return output.read_bytes()


@pytest.fixture
def ff():
    binary = FFmpeg.discover()
    if binary is None:
        pytest.skip("requires FFmpeg")
    return binary


@pytest.mark.parametrize("blend", [False, True])
def test_repair_overlay_keeps_frame_count_and_copies_audio(ff, tmp_path, blend):
    left = _clip(ff, tmp_path, "left", "brown")
    right = _clip(ff, tmp_path, "right", "green")
    model = _clip(ff, tmp_path, "model", "blue", frames=124)
    baseline = prepare_seam_window(
        ff, tmp_path, ((left, 4), (right, 4)), (864, 480), blend, threading.Event()
    )
    dur = read_mp4_video_frames(baseline.read_bytes())
    assert dur.frame_count == 124
    repaired = tmp_path / "repaired.mp4"
    apply_seam_windows(ff, baseline, repaired, ((56, model),), 864, 480, threading.Event())
    assert read_mp4_video_frames(repaired.read_bytes()) == dur

    def packet_hashes(path):
        return ff.probe(
            path,
            "-select_streams",
            "a:0",
            "-show_packets",
            "-show_data_hash",
            "sha256",
            "-show_entries",
            "packet=pts,duration,data_hash",
        )["packets"]

    assert packet_hashes(baseline) == packet_hashes(repaired)

    def pixel(path, frame):
        target = tmp_path / "pixel.yuv"
        ff.run(
            [
                "-v",
                "error",
                "-y",
                "-i",
                str(path),
                "-an",
                "-vf",
                f"select=eq(n\\,{frame}),scale=2:2",
                "-pix_fmt",
                "yuv420p",
                "-frames:v",
                "1",
                "-f",
                "rawvideo",
                str(target),
            ],
            threading.Event(),
            log=tmp_path / "pixel.log",
        )
        return target.read_bytes()

    assert pixel(baseline, 55) == pixel(repaired, 55)
    assert pixel(baseline, 68) == pixel(repaired, 68)
    assert pixel(baseline, 62) != pixel(repaired, 62)
    assert center_frame(4 - (0.1 if blend else 0), 0.1 if blend else 0) in {95, 96}


def test_scene_action_can_generate_choose_and_invalidate_repair(ff, tmp_path):
    async def run():
        store, service, document, _ = await _visual_project(str(tmp_path))
        scene = document.director_script.scenes[0]
        left, right = scene.segments
        right = replace(
            right,
            shot_ids=left.shot_ids,
            boundary_from_previous=SegmentBoundary(
                SegmentBoundaryReason.CONTINUITY_ANCHOR, "继续动作。"
            ),
        )
        scene = replace(scene, shots=scene.shots[:1], segments=(left, right))
        script = replace(
            document.director_script, scenes=(scene,), production_baseline_scenes=(scene,)
        )
        assets = []
        for name, color in (("left", "black"), ("right", "green"), ("replacement", "yellow")):
            document, asset = store._ingest_asset(
                document,
                "video/mp4",
                _clip(ff, tmp_path, name, color),
                duration_seconds=4,
                directory="videos/segments",
                label=name,
            )
            assets.append(asset)
        plan = replace(
            document.video_plan,
            segments=tuple(
                replace(item, selected_asset_id=asset.id)
                for item, asset in zip(document.video_plan.segments, assets[:2], strict=True)
            ),
        )
        document = replace(
            document, revision=document.revision + 1, director_script=script, video_plan=plan
        )
        store._atomic_write(document)

        recipe = Recipe(
            "test_seam.repair",
            Capability.VIDEO_SEAM_REPAIR,
            "接缝修复",
            slots=(
                Slot("window", Role.SOURCE_VIDEO, "窗口", minimum=1, media_types=("video/mp4",)),
            ),
            params=(seed_field(), aspect_ratio_field()),
        )
        provider = SeamRecordingProvider(
            media_type="video/mp4",
            content=_clip(ff, tmp_path, "output", "blue", frames=124, size="1280x704"),
        )
        service._registry.install(
            PluginInstance(
                PluginManifest("test_seam", 1, "接缝修复", (recipe,)),
                recipes={recipe.id: provider},
            )
        )
        api = StructuredDirectorHttpApi(service, resource_path="/structured-director", store=store)
        url = f"{api.resource_path}/scenes/{scene.id}/seams/{right.id}"

        async def post(action, data):
            result = await api.handle("POST", f"{url}/{action}", json.dumps(data).encode())
            assert result.status in {200, 202}, result
            return result

        preview = await post("preview", {"generation_id": None})
        assert preview.body["video_base64"]
        await post("generate", {"expected_revision": store.read().revision})
        queued = store.read().generations[-1]
        assert queued.phase.value == "queued", (queued.phase, queued.error_code, queued.message)
        assert queued.input_asset_ids == (assets[0].id, assets[1].id)
        assert queued.provider_snapshot.summary == "1280×704"
        assert read_mp4_video_size(provider.requests[0].single("window").content) == (1280, 704)
        for _ in range(2):
            result = await api.handle(
                "POST", f"{api.resource_path}/generations/{queued.id}/refresh", b"{}"
            )
            assert result.status == 200, result
        completed = store.read()
        generation = completed.generations[-1]
        assert generation.output_asset_id == sha256(provider.content).hexdigest()[:32], (
            generation.phase,
            generation.message,
            generation.error_code,
        )
        assert not completed.seam_repair_choices
        await post("choose", {"expected_revision": completed.revision, "generation_id": queued.id})
        adopted = store.read()
        assert dict(adopted.seam_repair_choices)[right.id] == queued.id
        assert selected_seam(adopted, require_boundary(adopted, right.id)) == generation
        assembly = _build_scene_final_plan(adopted, scene.id, adopted.narration_languages[0])
        assert scene_final_input_asset_ids(assembly) == (
            *queued.input_asset_ids,
            generation.output_asset_id,
        )
        await post("choose", {"expected_revision": adopted.revision, "generation_id": None})
        withdrawn = store.read()
        assert not withdrawn.seam_repair_choices
        assembly = _build_scene_final_plan(withdrawn, scene.id, withdrawn.narration_languages[0])
        assert scene_final_input_asset_ids(assembly) == queued.input_asset_ids
        await post("choose", {"expected_revision": withdrawn.revision, "generation_id": queued.id})

        def change(current):
            videos = replace(
                current.video_plan,
                segments=(
                    current.video_plan.segments[0],
                    replace(current.video_plan.segments[1], selected_asset_id=assets[2].id),
                ),
            )
            return MutationResult(
                replace(current, revision=current.revision + 1, video_plan=videos), None
            )

        changed, _ = commit_mutation(store, loader=store.read, mutator=change)
        assert not changed.seam_repair_choices
        assert selected_seam(changed, require_boundary(changed, right.id)) is None

    asyncio.run(run())
