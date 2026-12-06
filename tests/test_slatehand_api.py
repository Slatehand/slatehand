from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from media_samples import png_bytes

from core.application.caller import AccessDenied, AccessPolicy, Caller
from core.director_proposals import (
    CharacterCardProposal,
    ReferenceLibraryProposal,
)
from core.model_providers.contracts import SubtitleStyle
from core.project_settings import ProjectAspectRatio
from core.project_settings.subtitles import SubtitleSettings
from core.project_workspaces import ProjectWorkspaceStore
from core.structured_director import (
    StructuredDirectorService,
)
from core.structured_director.models import ImageAssetCategory, NarrationLanguage
from server.api import SlatehandApi
from server.http import (
    _MAX_APPLICATION_COMMAND_REQUEST_BYTES,
    _accepts_gzip,
    _parse_byte_range,
    _request_body_limit,
)

DIRECTOR_PLAN = "# 完整导演方案\n\n小满带着红色行李箱，在雨夜等待末班车。"


class RecordingReferenceProposer:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def propose(self, *, director_plan_markdown: str, **_kwargs: object):
        self.calls.append(director_plan_markdown)
        return ReferenceLibraryProposal(
            characters=(CharacterCardProposal("小满", "短发，蓝色外套", "年轻、克制"),)
        )


class DebugRuntime:
    async def read_thread(self, thread_id: str):
        return SimpleNamespace(
            thread={
                "id": thread_id,
                "status": {"type": "idle"},
                "turns": [],
            }
        )


class SlatehandApiTests(unittest.IsolatedAsyncioTestCase):
    def make_api(self, root: Path, proposer: RecordingReferenceProposer):
        workspaces = ProjectWorkspaceStore(root)

        def service(project_id: str) -> StructuredDirectorService:
            return StructuredDirectorService(workspaces.structured_director_store(project_id))

        return workspaces, SlatehandApi(workspaces, service)

    async def test_create_is_atomic_does_not_wait_for_agent_and_restores(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            proposer = RecordingReferenceProposer()
            workspaces, api = self.make_api(Path(directory), proposer)
            created = await api.handle(
                "POST",
                "/api/projects",
                json.dumps(
                    {
                        "title": "雨夜末班车",
                        "aspect_ratio": "9:16",
                        "director_plan_markdown": DIRECTOR_PLAN,
                        "narration_languages": ["zh", "en"],
                    }
                ).encode(),
            )
            project_id = created.body["project"]["id"]

            self.assertEqual(created.status, 201)
            self.assertEqual(proposer.calls, [])
            self.assertEqual(created.body["project"]["title"], "雨夜末班车")
            self.assertNotIn("stage", created.body["project"])
            self.assertEqual(
                created.body["structured_director"]["status"],
                "awaiting_reference_proposal",
            )

            restarted = SlatehandApi(
                ProjectWorkspaceStore(Path(directory)),
                lambda candidate: StructuredDirectorService(
                    workspaces.structured_director_store(candidate)
                ),
            )
            opened = await restarted.handle(
                "GET", f"/api/projects/{project_id}/structured-director"
            )
            self.assertEqual(opened.body["director_plan_markdown"], DIRECTOR_PLAN)
            self.assertEqual((await restarted.handle("GET", "/api/projects")).status, 200)

    async def test_subtitle_style_is_global_and_font_download_is_optional(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = SubtitleSettings(root / ".runtime" / "subtitles.json")
            workspaces = ProjectWorkspaceStore(root)
            api = SlatehandApi(workspaces, lambda _project_id: None, subtitle_settings=settings)
            route = "/api/settings/subtitles"
            initial = await api.handle("GET", route)
            self.assertEqual(initial.body["style"], asdict(SubtitleStyle()))
            self.assertEqual((await api.handle("GET", route + "/font")).status, 404)

            style = SubtitleStyle(font_size=62, color="#F3C05B")
            response = await api.handle("PUT", route, json.dumps({"style": asdict(style)}).encode())
            self.assertEqual(response.status, 200)
            self.assertEqual(settings.read(), style)
            self.assertEqual(workspaces.list(), ())
            bad = {"style": {**asdict(style), "font_size": -4}}
            self.assertEqual((await api.handle("PUT", route, json.dumps(bad).encode())).status, 400)
            self.assertEqual(settings.read(), style)

    async def test_subtitle_preview_uses_the_authorized_project_canvas_and_asset(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspaces, api = self.make_api(root, RecordingReferenceProposer())
            project = workspaces.create(
                "字幕预览",
                DIRECTOR_PLAN,
                aspect_ratio=ProjectAspectRatio.PORTRAIT,
                narration_languages=(NarrationLanguage.ZH,),
            )
            store = workspaces.structured_director_store(project.id)
            source = png_bytes("subtitle-preview")
            document = store.import_image_asset(
                media_type="image/png",
                content=source,
                category=ImageAssetCategory.CHARACTER_REFERENCE,
                expected_revision=store.read().revision,
            )
            style = SubtitleStyle(font_size=67)
            route = "/api/settings/subtitles/preview"
            payload = json.dumps(
                {
                    "project_id": project.id,
                    "background_asset_id": document.assets[-1].id,
                    "style": asdict(style),
                }
            ).encode()

            authorized = Caller(
                "human",
                "human",
                frozenset({project.id}),
                frozenset({"workspace.manage", "project.read"}),
                2**62,
            )
            policy = AccessPolicy.parse(b'{"version":2,"external_mutations":false,"callers":[]}')
            policy.authorize(authorized, "POST", route, payload)
            with self.assertRaises(AccessDenied):
                policy.authorize(
                    Caller("other", "human", frozenset(), authorized.capabilities, 2**62),
                    "POST",
                    route,
                    payload,
                )

            def render(_ff, _directory, ratio, preview_style, background):
                self.assertEqual(ratio, "9:16")
                self.assertEqual(preview_style, style)
                self.assertEqual(background.read_bytes(), source)
                return b"preview-png"

            with (
                patch("server.api.FFmpeg.discover", return_value=object()),
                patch("server.api.render_subtitle_preview", side_effect=render),
            ):
                response = await api.handle("POST", route, payload)
            self.assertEqual(response.status, 200)
            self.assertEqual(response.body, b"preview-png")
            self.assertEqual(store.read().revision, document.revision)

    async def test_create_schema_is_strict(self) -> None:
        invalid_requests = (
            {},
            {"title": "项目", "aspect_ratio": "16:9"},
            {
                "title": "项目",
                "aspect_ratio": "16:9",
                "director_plan_markdown": DIRECTOR_PLAN,
                "extra": True,
                "narration_languages": ["zh", "en"],
            },
            {
                "title": "",
                "aspect_ratio": "16:9",
                "director_plan_markdown": DIRECTOR_PLAN,
                "narration_languages": ["zh", "en"],
            },
            {
                "title": "项目",
                "aspect_ratio": "1:1",
                "director_plan_markdown": DIRECTOR_PLAN,
                "narration_languages": ["zh", "en"],
            },
            {
                "title": "项目",
                "aspect_ratio": "16:9",
                "director_plan_markdown": "",
                "narration_languages": ["zh", "en"],
            },
            {
                "title": "项目",
                "aspect_ratio": "16:9",
                "director_plan_markdown": "a" * 50_001,
                "narration_languages": ["zh", "en"],
            },
        )
        with tempfile.TemporaryDirectory() as directory:
            _, api = self.make_api(Path(directory), RecordingReferenceProposer())
            for request in invalid_requests:
                response = await api.handle("POST", "/api/projects", json.dumps(request).encode())
                self.assertEqual(response.status, 400, request)

    async def test_human_can_update_director_plan_with_strict_cas(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            workspaces, api = self.make_api(Path(directory), RecordingReferenceProposer())
            created = await api.handle(
                "POST",
                "/api/projects",
                json.dumps(
                    {
                        "title": "项目",
                        "aspect_ratio": "16:9",
                        "director_plan_markdown": DIRECTOR_PLAN,
                        "narration_languages": ["zh"],
                    }
                ).encode(),
            )
            project_id = created.body["project"]["id"]
            revision = created.body["structured_director"]["revision"]
            path = f"/api/projects/{project_id}/structured-director/director-plan"
            updated_plan = "# 补全导演方案\n\n新增一个结尾 Scene。"

            updated = await api.handle(
                "PUT",
                path,
                json.dumps(
                    {
                        "expected_revision": revision,
                        "director_plan_markdown": updated_plan,
                    }
                ).encode(),
            )
            self.assertEqual(updated.status, 200)
            self.assertEqual(updated.body["revision"], revision + 1)
            self.assertEqual(updated.body["director_plan_markdown"], updated_plan)
            self.assertIn("edit_director_plan", updated.body["allowed_actions"])
            self.assertEqual(
                workspaces.structured_director_store(project_id).read().director_plan_markdown,
                updated_plan,
            )

            stale = await api.handle(
                "PUT",
                path,
                json.dumps(
                    {
                        "expected_revision": revision,
                        "director_plan_markdown": "# 过期覆盖",
                    }
                ).encode(),
            )
            self.assertEqual(stale.status, 409)
            self.assertEqual(stale.body["error"]["code"], "revision_conflict")

            invalid = await api.handle(
                "PUT",
                path,
                json.dumps(
                    {
                        "expected_revision": revision + 1,
                        "director_plan_markdown": "   ",
                        "extra": True,
                    }
                ).encode(),
            )
            self.assertEqual(invalid.status, 400)
            self.assertEqual(invalid.body["error"]["code"], "invalid_request")

    async def test_project_experience_is_initialized_and_persists_per_project(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            workspaces, api = self.make_api(Path(directory), RecordingReferenceProposer())
            project_request = json.dumps(
                {
                    "title": "项目",
                    "aspect_ratio": "16:9",
                    "director_plan_markdown": DIRECTOR_PLAN,
                    "narration_languages": ["zh"],
                }
            ).encode()
            created = await api.handle("POST", "/api/projects", project_request)
            project_id = created.body["project"]["id"]
            resource = f"/api/projects/{project_id}/structured-director"
            path = f"{resource}/project-experience"
            store = workspaces.structured_director_store(project_id)
            original = json.loads(store.path.read_bytes())
            self.assertEqual(original["project_experience"], [])
            self.assertEqual(created.body["structured_director"]["project_experience"], [])

            async def write(method: str, url: str, revision: int, **fields):
                return await api.handle(
                    method, url, json.dumps({"expected_revision": revision, **fields}).encode()
                )

            self.assertEqual((await write("POST", path, 1, text="   ")).status, 400)
            self.assertEqual((await write("POST", path, 1, text="字" * 4001)).status, 400)
            self.assertEqual((await write("POST", path, 1, text="经验", extra=True)).status, 400)

            added = await write("POST", path, 1, text="  锁定色温后再生成下一场。\n检查接缝。  ")
            self.assertEqual(added.status, 200)
            self.assertEqual(added.body["revision"], 2)
            entry = added.body["project_experience"][0]
            self.assertEqual(entry["text"], "锁定色温后再生成下一场。\n检查接缝。")
            entry_path = f"{path}/{entry['id']}"
            replay = await write("POST", path, 1, text=entry["text"])
            self.assertEqual(replay.status, 409)

            updated = await write("PUT", entry_path, 2, text="验证跨场色温。")
            self.assertEqual(updated.status, 200)
            self.assertEqual(
                updated.body["project_experience"], [{**entry, "text": "验证跨场色温。"}]
            )
            stale = await write("DELETE", entry_path, 2)
            self.assertEqual(stale.status, 409)

            second = await api.handle("POST", "/api/projects", project_request)
            self.assertEqual(second.body["structured_director"]["project_experience"], [])
            _, reopened_api = self.make_api(Path(directory), RecordingReferenceProposer())
            persisted = await reopened_api.handle("GET", resource)
            self.assertEqual(
                persisted.body["project_experience"], updated.body["project_experience"]
            )
            self.assertEqual(
                persisted.body["status"], created.body["structured_director"]["status"]
            )

            deleted = await write("DELETE", entry_path, updated.body["revision"])
            self.assertEqual(deleted.status, 200)
            self.assertEqual(deleted.body["project_experience"], [])
            self.assertEqual(json.loads(store.path.read_bytes()), {**original, "revision": 4})

    async def test_removed_stage_routes_return_404(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            _, api = self.make_api(Path(directory), RecordingReferenceProposer())
            created = await api.handle(
                "POST",
                "/api/projects",
                json.dumps(
                    {
                        "title": "项目",
                        "aspect_ratio": "16:9",
                        "director_plan_markdown": DIRECTOR_PLAN,
                        "narration_languages": ["zh", "en"],
                    }
                ).encode(),
            )
            project_id = created.body["project"]["id"]
            for suffix in ("creative-intake", "story-development", "director-plan"):
                response = await api.handle("GET", f"/api/projects/{project_id}/{suffix}")
                self.assertEqual(response.status, 404)

    async def test_delete_moves_project_to_trash(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, api = self.make_api(root, RecordingReferenceProposer())
            created = await api.handle(
                "POST",
                "/api/projects",
                json.dumps(
                    {
                        "title": "项目",
                        "aspect_ratio": "16:9",
                        "director_plan_markdown": DIRECTOR_PLAN,
                        "narration_languages": ["zh", "en"],
                    }
                ).encode(),
            )
            project_id = created.body["project"]["id"]
            deleted = await api.handle("DELETE", f"/api/projects/{project_id}")
            self.assertEqual(deleted.body, {"deleted_project_id": project_id})
            self.assertEqual(len(tuple((root / ".trash").iterdir())), 1)

    def test_project_creation_uses_json_request_limit(self) -> None:
        self.assertEqual(_request_body_limit("/api/projects"), 256 * 1024)
        self.assertEqual(
            _request_body_limit(
                "/api/projects/" + "a" * 32 + "/structured-director/application/commands"
            ),
            _MAX_APPLICATION_COMMAND_REQUEST_BYTES,
        )
        self.assertEqual(
            _request_body_limit(
                "/api/projects/" + "a" * 32 + "/structured-director/director-script"
            ),
            _MAX_APPLICATION_COMMAND_REQUEST_BYTES,
        )
        self.assertEqual(
            _request_body_limit("/api/projects/" + "a" * 32 + "/structured-director/director-plan"),
            256 * 1024,
        )
        self.assertEqual(
            _request_body_limit(
                "/api/projects/" + "a" * 31 + "/structured-director/application/commands"
            ),
            64 * 1024,
        )

    def test_http_content_encoding_negotiates_gzip(self) -> None:
        self.assertTrue(_accepts_gzip("gzip, deflate, br"))
        self.assertTrue(_accepts_gzip("br, *;q=0.5"))
        self.assertFalse(_accepts_gzip("br"))
        self.assertFalse(_accepts_gzip("gzip; q=0, br"))

    def test_http_byte_range_supports_media_streaming(self) -> None:
        self.assertEqual(_parse_byte_range("bytes=0-1023", 10_000), (0, 1023))
        self.assertEqual(_parse_byte_range("bytes=9000-", 10_000), (9000, 9999))
        self.assertEqual(_parse_byte_range("bytes=-500", 10_000), (9500, 9999))
        with self.assertRaises(ValueError):
            _parse_byte_range("bytes=10000-", 10_000)
        with self.assertRaises(ValueError):
            _parse_byte_range("bytes=0-1,3-4", 10_000)


if __name__ == "__main__":
    unittest.main()
