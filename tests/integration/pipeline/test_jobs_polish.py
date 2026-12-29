"""JobManager.polish: the polish run as a resumable background job (continue after crash,
rate-limit pause/resume, manual pause/resume) and revert."""

from __future__ import annotations

import json
from typing import Any

from openbooktranslation.engines.errors import RateLimited
from openbooktranslation.pipeline.stages.review import ReviewResult
from openbooktranslation.storage.repository import JobStatus
from tests.helpers.engines import JsonEngine

from .conftest import ManagerFactory
from .test_quality_stages import ALPHA, BETA, DELTA, EPSILON, translate_all

# md_project done blocks (headings included): One, Alpha, Beta, Gamma, Two, Delta, Epsilon
ALL_BLOCKS = {ALPHA, BETA, DELTA, EPSILON, "0000-00000", "0000-00003", "0001-00000"}


def set_review(project, chunk_tokens: int = 60) -> None:
    from .test_quality_stages import set_stages

    set_stages(
        project,
        review={"enabled": True, "llm_pass": True, "llm_scope": "all"},
        translate={"chunk_tokens": chunk_tokens},
    )


def polished(system: str, user: str, schema: type[Any]) -> Any:
    assert schema is ReviewResult
    blocks = json.loads(user)["blocks"]
    return {
        "blocks": [
            {
                "id": b["id"],
                "edits": [
                    {
                        "quote": b["translation"],
                        "fix": b["translation"] + " (polished)",
                        "category": "mistranslation",
                        "severity": "minor",
                        "reason": "Polished for review.",
                    }
                ],
                "false_alarms": [],
            }
            for b in blocks
        ]
    }


def sent_ids(engine: JsonEngine) -> list[str]:
    ids: list[str] = []
    for _system, payload, _schema in engine.json_log:
        blocks = payload["blocks"] if isinstance(payload, dict) else json.loads(payload)["blocks"]
        ids.extend(b["id"] for b in blocks)
    return ids


async def _run_polish(manager, md_project):
    job = await manager.polish(md_project)
    record = await manager.wait(md_project)
    assert record is not None
    return job, record


async def test_polish_revises_all_blocks_and_reports_progress(
    md_project, make_manager: ManagerFactory
) -> None:
    await translate_all(md_project)
    set_review(md_project)
    engine = JsonEngine(polished)
    manager = make_manager(engine)
    with manager.bus.subscribe() as sub:
        job, record = await _run_polish(manager, md_project)
        events = [event for event in iter(sub.get_nowait, None)]
    assert record.status is JobStatus.COMPLETED
    progress = [event for event in events if event.type == "review.progress"]
    assert progress, "review.progress events should be streamed"
    assert progress[-1].data["done"] == progress[-1].data["total"]
    completed = [event for event in events if event.type == "job.completed"]
    assert completed
    assert set(completed[0].data["revised"]) == ALL_BLOCKS
    revisions = await md_project.repo.revisions_for(sorted(ALL_BLOCKS))
    assert {r[0].job_id for r in revisions.values()} == {job.id}
    assert (await md_project.repo.get_block(BETA)).translation.endswith(" (polished)")


async def test_polish_skips_blocks_revised_by_an_earlier_run(
    md_project, make_manager: ManagerFactory
) -> None:
    """Continue: a fresh polish run skips every block that already has a revision, so a
    crashed run is picked up where it left off instead of re-reviewing the book."""
    await translate_all(md_project)
    set_review(md_project)
    engine = JsonEngine(polished)
    manager = make_manager(engine)
    job, record = await _run_polish(manager, md_project)
    assert record.status is JobStatus.COMPLETED
    assert len(engine.json_log) > 0

    # A second polish run (a new manager, like after a crash) must not re-send anything.
    engine2 = JsonEngine(polished)
    manager2 = make_manager(engine2)
    _job2, record2 = await _run_polish(manager2, md_project)
    assert record2.status is JobStatus.COMPLETED
    assert len(engine2.json_log) == 0, "already-polished blocks must not be re-sent"
    revisions = await md_project.repo.revisions_for(sorted(ALL_BLOCKS))
    assert {r[0].job_id for r in revisions.values()} == {job.id}


async def test_polish_pause_and_resume(md_project, make_manager: ManagerFactory) -> None:
    await translate_all(md_project)
    set_review(md_project, chunk_tokens=60)
    engine = JsonEngine(polished)
    gate = engine.hold_json()  # hold the first chunk in flight
    manager = make_manager(engine)

    await manager.polish(md_project)
    await engine.json_waiting.wait()  # first chunk is held
    await manager.pause(md_project)
    gate.set()  # let the held chunk finish; the pause takes effect between chunks
    record = await manager.wait(md_project)
    assert record is not None
    assert record.status is JobStatus.PAUSED
    revised_before = await md_project.repo.revised_in_job(record.id)
    assert revised_before, "the first chunk should have been revised before the pause"

    await manager.resume_polish(md_project)
    record = await manager.wait(md_project)
    assert record is not None
    assert record.status is JobStatus.COMPLETED

    sent = sent_ids(engine)
    assert len(sent) == len(set(sent)), "no block may be sent twice across pause/resume"
    assert set(sent) == ALL_BLOCKS
    revisions = await md_project.repo.revisions_for(sorted(ALL_BLOCKS))
    assert {r[0].job_id for r in revisions.values()} == {record.id}


async def test_polish_rate_limited_pauses_and_resumes(
    md_project, make_manager: ManagerFactory
) -> None:
    await translate_all(md_project)
    set_review(md_project)

    def rate_limited(system: str, user: str, schema: type[Any]) -> Any:
        raise RateLimited("slow down", retry_after=1.0)

    manager = make_manager(JsonEngine(rate_limited))
    await manager.polish(md_project)
    record = await manager.wait(md_project)
    assert record is not None
    assert record.status is JobStatus.PAUSED
    assert record.reason == "rate_limited"
    assert record.resume_after is not None

    # Once the limit clears, resume finishes the polish.
    engine = JsonEngine(polished)
    manager2 = make_manager(engine)
    await manager2.resume_polish(md_project)
    record = await manager2.wait(md_project)
    assert record is not None
    assert record.status is JobStatus.COMPLETED
    sent = sent_ids(engine)
    assert set(sent) == ALL_BLOCKS


async def test_polish_revert_restores_the_previous_text(
    md_project, make_manager: ManagerFactory
) -> None:
    await translate_all(md_project)
    set_review(md_project)
    engine = JsonEngine(polished)
    manager = make_manager(engine)
    await manager.polish(md_project)
    record = await manager.wait(md_project)
    assert record is not None
    assert record.status is JobStatus.COMPLETED

    before = {b.id: b.translation for b in await md_project.repo.translated_blocks()}
    assert before
    assert all(t.endswith(" (polished)") for t in before.values())

    reverted = await manager.revert_polish(md_project)
    assert set(reverted) == set(before)

    after = {b.id: b.translation for b in await md_project.repo.translated_blocks()}
    assert after == {k: v[: -len(" (polished)")] for k, v in before.items()}
    assert not await md_project.repo.revisions_for(sorted(before))


async def test_polish_with_nothing_translated_completes(
    md_project, make_manager: ManagerFactory
) -> None:
    set_review(md_project)
    manager = make_manager(JsonEngine(polished))
    await manager.polish(md_project)
    record = await manager.wait(md_project)
    assert record is not None
    assert record.status is JobStatus.COMPLETED
