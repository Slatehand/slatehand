"""HTTP translation for the optional project footage operations."""

import os
import shutil
import subprocess
import sys
import time

from core.application.caller import AccessDenied, current_caller, strict_json
from core.model_providers.footage import FootageError, ProjectFootagePort
from core.structured_director.errors import RevisionConflictError
from core.structured_director.footage import access as access
from core.structured_director.footage import execute
from core.structured_director.http_requests import JsonResponse
from core.structured_director.reads.workflow_state import StagePrerequisiteError
from slatehand_contracts.errors import error_payload
from slatehand_contracts.footage import SCHEMAS, validate

from .request_context import current_http_origin, local_browser_session


def _error(status: int, code: str, message: str, **details) -> JsonResponse:
    return JsonResponse(
        status, error_payload(code, message, recoverable=True, details=details or None)
    )


async def route(service, port, project_id, name, body):
    if name not in SCHEMAS:
        return _error(404, "not_found", "素材操作不存在。")
    try:
        arguments = validate(name, strict_json(body))
    except (ValueError, UnicodeError, RecursionError) as exc:
        return _error(400, "invalid_arguments", str(exc))
    try:
        return JsonResponse(200, await execute(service, port, project_id, name, arguments))
    except AccessDenied as exc:
        return _error(exc.status, exc.code, str(exc))
    except RevisionConflictError as exc:
        return _error(
            409,
            "revision_conflict",
            str(exc),
            current_revision=exc.current_revision,
            expected_revision=exc.expected_revision,
        )
    except FootageError as exc:
        details = {}
        if exc.code == "action_not_allowed":
            current = service.snapshot_required()
            if current.active_director_run:
                details["active_task"] = {"run_id": current.active_director_run.id}
        return _error(409, exc.code, str(exc), **details)
    except StagePrerequisiteError as exc:
        return _error(409, "action_not_allowed", str(exc), reason=exc.reason)
    except (ValueError, FileNotFoundError) as exc:
        return _error(
            409, "footage_rejected", str(exc) if isinstance(exc, ValueError) else "项目素材不可用。"
        )


def _folder_command():
    if sys.platform == "darwin":
        return ["/usr/bin/open", "-a", "Finder"]
    if sys.platform.startswith("linux") and (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        if executable := shutil.which("xdg-open"):
            return [executable]
    return None


def _open_folder(command, directory):
    subprocess.run(
        [*command, str(directory)],
        check=True,
        timeout=8,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def project_panel(workspaces, port, project_id, body, allowed_origins):
    caller = current_caller.get()
    if (
        caller is None
        or caller.role != "human"
        or caller.expires_at <= time.time()
        or "workspace.manage" not in caller.capabilities
        or project_id not in caller.project_ids
        or not local_browser_session.get()
        or current_http_origin.get() not in allowed_origins
    ):
        return _error(403, "footage_local_only", "请从本机 Slatehand 页面管理项目素材。")
    try:
        request = strict_json(body)
        action = request.get("action")
        if set(request) != {"action"} or action not in (
            "status",
            "open",
            "refresh",
            "initialize",
            "start",
            "retry",
        ):
            raise ValueError
    except (ValueError, UnicodeError):
        return _error(400, "invalid_arguments", "素材管理请求不合法。")
    command = _folder_command()
    try:
        directory = workspaces.footage_directory(project_id, create=action in {"open", "refresh"})
        if action == "open":
            if command is None:
                return _error(
                    409, "folder_open_unavailable", "请手动将录像放到项目的 footage 目录。"
                )
            try:
                _open_folder(command, directory)
            except (subprocess.SubprocessError, OSError):
                return _error(
                    409,
                    "folder_open_unavailable",
                    "无法打开文件夹，请手动打开项目的 footage 目录。",
                )
            return JsonResponse(200, {"opened": True})
        if not isinstance(port, ProjectFootagePort):
            result = {"state": "unavailable", "message": "当前 Core 没有安装实录素材 Provider。"}
        else:
            result = port.project_panel(directory, project_id, caller.id, action)
        return JsonResponse(200, {"can_open_directory": command is not None, **result})
    except KeyError:
        return _error(404, "project_not_found", "项目不存在。")
    except FootageError as exc:
        return _error(409, exc.code, str(exc))
    except (ValueError, OSError):
        return _error(
            409, "footage_directory_unavailable", "项目素材目录不可用，请检查权限与同名链接。"
        )
