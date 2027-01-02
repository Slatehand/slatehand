"""HTTP translation for the optional project footage operations."""

from core.application.caller import AccessDenied, strict_json
from core.model_providers.footage import FootageError
from core.structured_director.errors import RevisionConflictError
from core.structured_director.footage import access as access
from core.structured_director.footage import execute
from core.structured_director.http_requests import JsonResponse
from core.structured_director.reads.workflow_state import StagePrerequisiteError
from slatehand_contracts.errors import error_payload
from slatehand_contracts.footage import SCHEMAS, validate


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
