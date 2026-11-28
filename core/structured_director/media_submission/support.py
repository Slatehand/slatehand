"""媒体提交的共用提交收尾。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from core.model_providers.boundary import ProviderHandle

from ..generation_lifecycle import _link_generation_retry, _submission_failure
from ..models import ReferenceGeneration, ReferenceGenerationPhase, transition_generation

_ASSEMBLY_TRANSITION_SECONDS = 0.1


async def _commit_submission(
    owner,
    document,
    generation: ReferenceGeneration,
    *,
    expected_revision: int,
    submit: Callable[[], ProviderHandle],
    capability: str,
    queued_message: str,
    retry_of: ReferenceGeneration | None,
) -> object:
    generation = _link_generation_retry(document, generation, retry_of)
    owner._store.create_generation(generation, expected_revision=expected_revision)
    return await _finish_submission(
        owner,
        generation,
        submit=submit,
        capability=capability,
        queued_message=queued_message,
    )


async def _finish_submission(
    owner,
    generation: ReferenceGeneration,
    *,
    submit: Callable[[], ProviderHandle],
    capability: str,
    queued_message: str,
    lock_updates: bool = False,
) -> object:
    """完成已经持久化为 submitting 的一次 Provider 提交。"""
    submission = asyncio.create_task(asyncio.to_thread(submit))
    interrupted: asyncio.CancelledError | None = None
    failure: Exception | None = None
    try:
        try:
            handle = await asyncio.shield(submission)
        except asyncio.CancelledError as exc:
            # Cancelling an await on ``to_thread`` does not stop its HTTP request.
            # Finish collecting the bounded submit result so the durable Generation
            # receives its external handle instead of remaining in ``submitting``.
            interrupted = exc
            handle = await submission
    except Exception as exc:
        failure = exc
        result = _submission_failure(generation, exc, capability=capability)
    else:
        result = transition_generation(
            generation,
            ReferenceGenerationPhase.QUEUED,
            message=queued_message,
            plugin_id=handle.plugin_id,
            plugin_version=handle.plugin_version,
            external_id=handle.external_id,
        )
    if lock_updates:
        async with owner._lock:
            updated = owner._store.update_generation(result)
    else:
        updated = owner._store.update_generation(result)
    if interrupted is not None:
        raise interrupted from failure
    return updated
