"""JobManager.verify_corrected: the batch verification of review corrections."""

from __future__ import annotations

import asyncio

import pytest

from openbooktranslation.pipeline.jobs import JobAlreadyRunning, JobSpec, VerifyTimeout
from tests.helpers.engines import JsonEngine

from .conftest import ManagerFactory

BOLD = "0000-00001"
PLAIN = "0000-00002"


async def translated(project, manager_factory: ManagerFactory) -> None:
    manager = manager_factory(JsonEngine(lambda *_: {}))
    await manager.start(project)
    await manager.wait(project)


async def _make_verifiable(project, block_ids: list[str], job_id: int) -> None:
    for block_id in block_ids:
        block = await project.repo.get_block(block_id)
        await project.repo.revise_translations(
            {block_id: (block.translation or "", f"{block.translation} fixed")},
            "fake",
            "m",
            job_id,
        )


async def test_verify_corrected_saves_ok_and_flagged_verdicts(
    md_project, make_manager: ManagerFactory
) -> None:
    await translated(md_project, make_manager)
    job = (
        await md_project.repo.create_job(
            JobSpec(pipeline=md_project.load_pipeline(), scope=[0], blocks=[BOLD, PLAIN])
        )
    ).id
    await _make_verifiable(md_project, [BOLD, PLAIN], job)

    def respond(system: str, user: str, schema: type[object]) -> object:
        return {
            "verifications": [
                {"id": BOLD, "ok": True, "reason": ""},
                {"id": PLAIN, "ok": False, "reason": "muito literal"},
            ]
        }

    engine = JsonEngine(respond)
    manager = make_manager(engine)
    outcome = await manager.verify_corrected(md_project)

    assert outcome.verified == [BOLD, PLAIN]
    assert outcome.failed == []
    assert outcome.error is None
    by_block = await md_project.repo.verifications_for([BOLD, PLAIN])
    assert by_block[BOLD].verdict == "ok"
    assert by_block[BOLD].dismissed_at is None
    assert by_block[PLAIN].verdict == "flagged"
    assert by_block[PLAIN].reason == "muito literal"
    assert len(engine.json_log) == 1


async def test_verify_corrected_skips_uncorrected_and_edited_blocks(
    md_project, make_manager: ManagerFactory
) -> None:
    await translated(md_project, make_manager)
    job = (
        await md_project.repo.create_job(
            JobSpec(pipeline=md_project.load_pipeline(), scope=[0], blocks=[BOLD, PLAIN])
        )
    ).id
    await _make_verifiable(md_project, [BOLD, PLAIN], job)
    # PLAIN is edited by hand: a verification must not be saved for it.
    await md_project.repo.edit_translation(PLAIN, "Beta edited by hand")

    def respond(system: str, user: str, schema: type[object]) -> object:
        return {"verifications": [{"id": BOLD, "ok": True, "reason": ""}]}

    engine = JsonEngine(respond)
    manager = make_manager(engine)
    outcome = await manager.verify_corrected(md_project)

    assert outcome.verified == [BOLD]
    assert outcome.failed == []
    by_block = await md_project.repo.verifications_for([BOLD, PLAIN])
    assert set(by_block) == {BOLD}


async def test_verify_corrected_raises_while_a_job_runs(
    md_project, make_manager: ManagerFactory
) -> None:
    await translated(md_project, make_manager)
    manager = make_manager(JsonEngine(lambda *_: {}))
    await manager.start(md_project)
    with pytest.raises(JobAlreadyRunning):
        await manager.verify_corrected(md_project)


async def test_verify_corrected_times_out(md_project, make_manager: ManagerFactory) -> None:
    await translated(md_project, make_manager)
    job = (
        await md_project.repo.create_job(
            JobSpec(pipeline=md_project.load_pipeline(), scope=[0], blocks=[BOLD, PLAIN])
        )
    ).id
    await _make_verifiable(md_project, [BOLD, PLAIN], job)

    gate = asyncio.Event()

    async def hold(_call: int, _req: object) -> None:
        await gate.wait()

    engine = JsonEngine(lambda *_: {}, hook=hold)
    manager = make_manager(engine)
    task = asyncio.create_task(manager.verify_corrected(md_project, timeout=0.01))
    await asyncio.sleep(0.1)
    with pytest.raises(VerifyTimeout):
        await task
    gate.set()
