"""Blocks: paginated listing, manual edits and retranslation."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Body, Query

from openbooktranslation.placeholders import validate
from openbooktranslation.qa import CheckName
from openbooktranslation.server.errors import ERROR_RESPONSES, ApiError, ErrorResponse
from openbooktranslation.server.routers.quality import block_out, blocks_out, recheck
from openbooktranslation.server.schemas import (
    BlockEditIn,
    BlockOut,
    BlockPage,
    JobOut,
    RetranslateBlocksIn,
    RetranslateBlocksOut,
    RetranslateIn,
    RetranslateOut,
    VerifyBlocksOut,
)
from openbooktranslation.server.state import ProjectDep, StateDep
from openbooktranslation.storage.repository import TranslationStatus

router = APIRouter(tags=["blocks"], responses=ERROR_RESPONSES)

MAX_PAGE = 500


@router.get("/projects/{slug}/documents/{idx}/blocks")
async def list_blocks(
    project: ProjectDep,
    idx: int,
    status: TranslationStatus | None = None,
    check: CheckName | Literal["any"] | None = None,
    revised: bool | None = None,
    confirmed: bool | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 100,
    include_dismissed: bool = False,
) -> BlockPage:
    """The blocks of one document in reading order, optionally filtered by status, by QA
    finding (``check``: one check, or ``any``; findings the user dismissed do not count
    unless ``include_dismissed``) and by whether the LLM review revised them or dismissed
    a finding as a false alarm ("confirmed by the review")."""
    progress = await project.repo.progress()
    counts = next((doc.counts for doc in progress.documents if doc.idx == idx), None)
    if counts is None:
        raise ApiError(404, "document_not_found", f"no document {idx} in {project.slug}")
    repo = project.repo
    if check is None and revised is None and confirmed is None:
        total = counts.total if status is None else counts.count(status)
    else:
        total = await repo.count_blocks(
            idx,
            status,
            check=check,
            revised=revised,
            confirmed=confirmed,
            include_dismissed=include_dismissed,
        )
    blocks = await repo.blocks(
        idx,
        status,
        offset,
        limit,
        check=check,
        revised=revised,
        confirmed=confirmed,
        include_dismissed=include_dismissed,
    )
    items = await blocks_out(project, blocks)
    return BlockPage(items=items, total=total, offset=offset, limit=limit)


@router.post(
    "/projects/{slug}/blocks/retranslate",
    responses={
        429: {"model": ErrorResponse, "description": "The engine is rate limited"},
        503: {"model": ErrorResponse, "description": "The engine needs a sign-in"},
        504: {"model": ErrorResponse, "description": "Timed out"},
    },
)
async def retranslate_blocks(
    project: ProjectDep,
    state: StateDep,
    body: RetranslateBlocksIn,
) -> RetranslateBlocksOut:
    """Translate several blocks again in one job and return the results.

    The blocks are retranslated in reading order and chunked by the pipeline's
    ``chunk_tokens``. Partial failures are reported in ``failed`` and ``error`` with a 200
    response, so the successful blocks stay described. 409 while a job runs, and for any
    ``edited`` block unless ``force`` is true. ``note`` goes to every block (never stored);
    ``model`` picks another model of the project's engine for this retranslation only.
    """
    ids = list(dict.fromkeys(body.block_ids))
    note = body.note.strip() if body.note else ""
    outcome = await state.manager.retranslate(
        project,
        ids,
        force=body.force,
        timeout=state.options.retranslate_timeout,
        notes={block_id: note for block_id in ids} if note else None,
        model=body.model,
    )
    failed = set(outcome.failed)
    await recheck(project, [block_id for block_id in ids if block_id not in failed])
    records = await project.repo.blocks_by_ids(ids)
    return RetranslateBlocksOut(
        blocks=await blocks_out(
            project, [records[block_id] for block_id in ids if block_id in records]
        ),
        failed=outcome.failed,
        error=outcome.error,
        job=JobOut.of(outcome.job),
    )


@router.post(
    "/projects/{slug}/blocks/verify",
    responses={
        409: {"model": ErrorResponse, "description": "A job is already running"},
        429: {"model": ErrorResponse, "description": "The engine is rate limited"},
        503: {"model": ErrorResponse, "description": "The engine needs a sign-in"},
        504: {"model": ErrorResponse, "description": "Timed out"},
    },
)
async def verify_blocks(project: ProjectDep, state: StateDep) -> VerifyBlocksOut:
    """Verify every paragraph the review corrected, as one batch, and report the verdicts.

    Each corrected paragraph still carrying the review's text is sent to the book's engine in
    chunks; the engine answers whether the correction holds up. Verdicts are saved per block.
    409 while a job runs. Partial failures return 200 with the unverified block ids in
    ``failed`` and the first error in ``error``.
    """
    outcome = await state.manager.verify_corrected(
        project, timeout=state.options.retranslate_timeout
    )
    blocks = await project.repo.blocks_by_ids(outcome.verified)
    return VerifyBlocksOut(
        blocks=await blocks_out(project, [blocks[b] for b in outcome.verified if b in blocks]),
        failed=outcome.failed,
        error=outcome.error,
    )


@router.post(
    "/projects/{slug}/polish",
    status_code=202,
    responses={
        409: {"model": ErrorResponse, "description": "A job is already running"},
        429: {"model": ErrorResponse, "description": "The engine is rate limited"},
        503: {"model": ErrorResponse, "description": "The engine needs a sign-in"},
        504: {"model": ErrorResponse, "description": "Timed out"},
    },
)
async def polish_blocks(project: ProjectDep, state: StateDep) -> JobOut:
    """Re-run QA + LLM review pass over every translated block to polish the book.

    Starts a background polish job (the job row lets pause/resume continue after a crash or a
    rate limit). Progress and the outcome are streamed on ``GET .../polish/events``.
    409 while a job runs.
    """
    job = await state.manager.polish(project)
    return JobOut.of(job)


@router.post(
    "/projects/{slug}/polish/resume",
    responses={
        409: {"model": ErrorResponse, "description": "No paused polish job to resume"},
        429: {"model": ErrorResponse, "description": "The engine is rate limited"},
        503: {"model": ErrorResponse, "description": "The engine needs a sign-in"},
    },
)
async def polish_resume(project: ProjectDep, state: StateDep) -> JobOut:
    """Resume the project's paused polish job, continuing where it left off."""
    job = await state.manager.resume_polish(project)
    return JobOut.of(job)


@router.post(
    "/projects/{slug}/polish/revert",
    responses={
        409: {"model": ErrorResponse, "description": "A job is already running"},
    },
)
async def polish_revert(project: ProjectDep, state: StateDep) -> list[str]:
    """Revert the latest job's review revisions, restoring each block to its previous text.

    Returns the ids of the blocks that were restored (a block edited since is left alone)."""
    return await state.manager.revert_polish(project)


@router.get("/projects/{slug}/blocks/{block_id}")
async def get_block(project: ProjectDep, block_id: str) -> BlockOut:
    """One block with its translation state, QA findings and latest revision."""
    return await block_out(project, block_id)


@router.patch("/projects/{slug}/blocks/{block_id}")
async def edit_block(project: ProjectDep, block_id: str, body: BlockEditIn) -> BlockOut:
    """Save a manual translation (status ``edited``; the pipeline never overwrites it).

    The text must keep the source's placeholders (422 ``invalid_placeholders`` lists the
    problems otherwise).
    """
    block = await project.repo.get_block(block_id)
    problems = validate(body.text, block.spans)
    if problems:
        message = "; ".join(problem.message for problem in problems)
        raise ApiError(422, "invalid_placeholders", message, problems=problems)
    await project.repo.edit_translation(block_id, body.text)
    await recheck(project, [block_id])
    return await block_out(project, block_id)


@router.post(
    "/projects/{slug}/blocks/{block_id}/retranslate",
    responses={
        429: {"model": ErrorResponse, "description": "The engine is rate limited"},
        502: {"model": ErrorResponse, "description": "The engine failed to translate it"},
        503: {"model": ErrorResponse, "description": "The engine needs a sign-in"},
        504: {"model": ErrorResponse, "description": "Timed out"},
    },
)
async def retranslate_block(
    project: ProjectDep,
    block_id: str,
    state: StateDep,
    body: Annotated[RetranslateIn | None, Body()] = None,
) -> RetranslateOut:
    """Translate one block again, now, and return the result (one-chunk job, with a timeout).

    409 while a job runs, and for an ``edited`` block unless ``force`` is true. ``note``
    tells the engine what was wrong (it is not stored); ``model`` picks another model of the
    project's engine for this retranslation only.
    """
    request = body or RetranslateIn()
    note = request.note.strip() if request.note else ""
    outcome = await state.manager.retranslate(
        project,
        [block_id],
        force=request.force,
        timeout=state.options.retranslate_timeout,
        notes={block_id: note} if note else None,
        model=request.model,
    )
    if outcome.failed:
        message = outcome.error or "the engine could not translate the block"
        raise ApiError(502, "translation_failed", message)
    await recheck(project, [block_id])
    return RetranslateOut(block=await block_out(project, block_id), job=JobOut.of(outcome.job))
