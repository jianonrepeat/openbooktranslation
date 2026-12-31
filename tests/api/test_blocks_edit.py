"""Manual edits (placeholder validation, ``edited`` wins) and single-block retranslation."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from openbooktranslation.engines.base import TranslationRequest, render_user_message
from openbooktranslation.engines.errors import AuthRequired, EngineUnavailable, RateLimited
from openbooktranslation.pipeline.jobs import JobSpec, VerifyOutcome
from openbooktranslation.pipeline.stages.verify import VerificationAnswer, VerifyResult
from openbooktranslation.storage.project import Project

from .conftest import Api, wait_until_idle

BOLD = "0000-00001"  # "Alpha ⟦1⟧bold⟦/1⟧ word."
PLAIN = "0000-00002"  # "Beta paragraph."


def block_url(project: Project, block_id: str) -> str:
    return f"/api/projects/{project.slug}/blocks/{block_id}"


# ---------------------------------------------------------------- PATCH


async def test_a_valid_edit_sets_edited(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)

    response = await api.client.patch(
        block_url(project, BOLD), json={"text": "Alfa palavra ⟦1⟧negrito⟦/1⟧."}
    )

    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["translation"]) == ("edited", "Alfa palavra ⟦1⟧negrito⟦/1⟧.")
    record = await project.repo.get_translation(BOLD)
    assert (record.status, record.text) == ("edited", "Alfa palavra ⟦1⟧negrito⟦/1⟧.")


async def test_broken_placeholders_are_a_422_with_problems(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)

    response = await api.client.patch(block_url(project, BOLD), json={"text": "Alfa negrito."})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "invalid_placeholders"
    # The opening and the closing placeholder of span 1 are both missing.
    assert {(p["kind"], p["n"]) for p in error["problems"]} == {("missing", 1)}
    assert (await project.repo.get_translation(BOLD)).status == "pending"


async def test_unknown_placeholders_are_refused_too(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)

    response = await api.client.patch(block_url(project, PLAIN), json={"text": "Beta ⟦3/⟧."})

    assert response.status_code == 422
    assert response.json()["error"]["problems"][0]["kind"] == "unknown"


async def test_an_edit_body_is_validated(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)

    missing = await api.client.patch(block_url(project, PLAIN), json={})
    extra = await api.client.patch(block_url(project, PLAIN), json={"text": "x", "status": "done"})
    unknown = await api.client.patch(block_url(project, "9999-00000"), json={"text": "x"})

    assert (missing.status_code, extra.status_code, unknown.status_code) == (422, 422, 404)
    assert [f["path"] for f in missing.json()["error"]["fields"]] == ["text"]


async def test_an_edited_block_is_untouched_by_a_later_job(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)
    await api.client.patch(block_url(project, PLAIN), json={"text": "Meu parágrafo."})

    await api.client.post(f"/api/projects/{project.slug}/jobs")
    await wait_until_idle(api, project)

    record = await project.repo.get_translation(PLAIN)
    assert (record.status, record.text) == ("edited", "Meu parágrafo.")
    assert PLAIN not in api.engine.sent_ids()
    assert (await project.repo.get_translation(BOLD)).text == "[xx] Alpha ⟦1⟧bold⟦/1⟧ word."


async def test_an_edit_during_a_job_wins(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)
    release = asyncio.Event()
    reached = asyncio.Event()

    async def hold(call: int, _req: TranslationRequest) -> None:
        if call == 1:
            reached.set()
            await release.wait()

    api.engine.hook = hold
    await api.client.post(f"/api/projects/{project.slug}/jobs")
    await reached.wait()

    response = await api.client.patch(block_url(project, PLAIN), json={"text": "À mão."})
    release.set()
    await wait_until_idle(api, project)

    assert response.status_code == 200
    assert (await project.repo.get_translation(PLAIN)).text == "À mão."


# ---------------------------------------------------------------- retranslate


async def translate_all(api: Api, project: Project) -> None:
    await api.client.post(f"/api/projects/{project.slug}/jobs")
    await wait_until_idle(api, project)


async def test_retranslate_returns_the_new_translation(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)
    await translate_all(api, project)
    api.engine.prefix = "[v2] "
    calls_before = len(api.engine.log)

    response = await api.client.post(f"{block_url(project, BOLD)}/retranslate")

    assert response.status_code == 200
    body = response.json()
    assert body["block"]["status"] == "done"
    assert body["block"]["translation"] == "[v2] Alpha ⟦1⟧bold⟦/1⟧ word."
    assert body["block"]["attempts"] == 2
    assert body["job"]["status"] == "completed"
    assert body["job"]["blocks"] == [BOLD]
    assert body["job"]["scope"] == [0]
    # Exactly one request, with only that block; the neighbours are untouched.
    assert [req.block_ids for req in api.engine.log[calls_before:]] == [[BOLD]]
    assert (await project.repo.get_translation(PLAIN)).text == "[xx] Beta paragraph."


NOTE = "Too literal: 'word' is slang here, use 'termo'."


async def test_retranslate_with_a_note_and_another_model(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)
    await translate_all(api, project)
    calls_before = len(api.engine.log)
    pipeline_before = project.paths.pipeline.read_bytes()

    response = await api.client.post(
        f"{block_url(project, BOLD)}/retranslate",
        json={"note": f"  {NOTE}  ", "model": "claude-haiku-5-5"},
    )

    assert response.status_code == 200, response.text
    [request] = api.engine.log[calls_before:]
    assert [(block.id, block.note) for block in request.blocks] == [(BOLD, NOTE)]
    assert request.model == "claude-haiku-5-5"
    assert f"Reviewer guidance for block {BOLD}" in render_user_message(request)
    assert response.json()["job"]["model"] == "claude-haiku-5-5"
    # The note is never stored, and the project keeps its model.
    assert project.paths.pipeline.read_bytes() == pipeline_before
    assert project.load_pipeline().engine.model == "claude-opus-5-5"
    for path in project.paths.root.rglob("*"):
        if path.is_file():
            assert NOTE.encode() not in path.read_bytes(), path
    jobs = (await api.client.get(f"/api/projects/{project.slug}/jobs")).text
    assert NOTE not in jobs
    # Without a note, nothing is sent.
    await api.client.post(f"{block_url(project, PLAIN)}/retranslate", json={"note": "  "})
    assert [block.note for block in api.engine.log[-1].blocks] == [None]


async def test_retranslate_note_and_model_are_validated(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)
    url = f"{block_url(project, BOLD)}/retranslate"

    too_long = await api.client.post(url, json={"note": "n" * 2001})
    empty_model = await api.client.post(url, json={"model": ""})

    assert too_long.status_code == empty_model.status_code == 422
    assert too_long.json()["error"]["fields"][0]["path"] == "note"
    assert empty_model.json()["error"]["fields"][0]["path"] == "model"


async def test_retranslate_of_a_pending_block_works_too(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)

    response = await api.client.post(f"{block_url(project, PLAIN)}/retranslate", json={})

    assert response.status_code == 200
    assert response.json()["block"]["translation"] == "[xx] Beta paragraph."
    assert (await project.repo.progress()).overall.pending == 6


async def test_retranslate_is_a_409_while_a_job_runs(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)
    release = asyncio.Event()

    async def hold(_call: int, _req: TranslationRequest) -> None:
        await release.wait()

    api.engine.hook = hold
    await api.client.post(f"/api/projects/{project.slug}/jobs")

    response = await api.client.post(f"{block_url(project, BOLD)}/retranslate")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "job_running"
    release.set()
    await wait_until_idle(api, project)


async def test_a_job_start_is_a_409_while_retranslating(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)
    release = asyncio.Event()
    reached = asyncio.Event()

    async def hold(_call: int, _req: TranslationRequest) -> None:
        reached.set()
        await release.wait()

    api.engine.hook = hold
    retranslate = asyncio.create_task(api.client.post(f"{block_url(project, BOLD)}/retranslate"))
    await reached.wait()

    response = await api.client.post(f"/api/projects/{project.slug}/jobs")
    release.set()

    assert response.status_code == 409
    assert (await asyncio.wait_for(retranslate, 10)).status_code == 200


async def test_an_edited_block_needs_force(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)
    await api.client.patch(block_url(project, PLAIN), json={"text": "Meu texto."})

    refused = await api.client.post(f"{block_url(project, PLAIN)}/retranslate")
    record = await project.repo.get_translation(PLAIN)
    sent_before_force = list(api.engine.log)
    forced = await api.client.post(f"{block_url(project, PLAIN)}/retranslate", json={"force": True})

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "block_edited"
    assert (record.status, record.text) == ("edited", "Meu texto.")
    assert sent_before_force == []  # nothing was sent for the refused request
    assert forced.status_code == 200
    assert forced.json()["block"]["status"] == "done"
    assert forced.json()["block"]["translation"] == "[xx] Beta paragraph."


async def test_an_engine_failure_is_a_502_and_the_block_is_failed(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)
    await translate_all(api, project)

    async def fail(_call: int, _req: TranslationRequest) -> None:
        raise EngineUnavailable("the engine crashed")

    api.engine.hook = fail

    response = await api.client.post(f"{block_url(project, BOLD)}/retranslate")

    assert response.status_code == 502
    assert response.json()["error"] == {
        "code": "translation_failed",
        "message": "the engine crashed",
    }
    record = await project.repo.get_translation(BOLD)
    assert (record.status, record.error) == ("failed", "the engine crashed")
    # The previous text is kept until a new translation replaces it.
    assert record.text == "[xx] Alpha ⟦1⟧bold⟦/1⟧ word."


async def test_a_rate_limit_is_a_429_and_the_block_goes_back_to_pending(
    api: Api, tmp_path: Path
) -> None:
    project = await api.import_md(tmp_path)

    async def limited(_call: int, _req: TranslationRequest) -> None:
        raise RateLimited("usage limit reached", retry_after=90.4)

    api.engine.hook = limited

    response = await api.client.post(f"{block_url(project, BOLD)}/retranslate")

    assert response.status_code == 429
    assert response.json()["error"]["code"] == "rate_limited"
    assert response.headers["retry-after"] == "90"
    assert (await project.repo.get_translation(BOLD)).status == "pending"
    [job] = await project.repo.jobs()
    assert job.status == "failed"
    # The failed retranslation is not a paused job that a resume would pick up.
    assert not api.manager.is_running(project)


async def test_an_auth_error_is_a_503_with_the_hint(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)

    async def logged_out(_call: int, _req: TranslationRequest) -> None:
        raise AuthRequired("not logged in", hint="run `claude`, then /login")

    api.engine.hook = logged_out

    response = await api.client.post(f"{block_url(project, BOLD)}/retranslate")

    assert response.status_code == 503
    assert response.json()["error"] == {
        "code": "auth_required",
        "message": "not logged in",
        "hint": "run `claude`, then /login",
    }


async def test_retranslate_of_an_unknown_block_is_a_404(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)

    response = await api.client.post(f"{block_url(project, '9999-00000')}/retranslate")

    assert response.status_code == 404
    assert await project.repo.jobs() == []
    # The project lock was released: a job can start.
    assert (await api.client.post(f"/api/projects/{project.slug}/jobs")).status_code == 201
    await wait_until_idle(api, project)


async def test_retranslate_blocks_translates_every_listed_block_in_one_job(
    api: Api, tmp_path: Path
) -> None:
    project = await api.import_md(tmp_path)
    await translate_all(api, project)
    api.engine.prefix = "[v2] "
    calls_before = len(api.engine.log)
    url = f"/api/projects/{project.slug}/blocks/retranslate"

    response = await api.client.post(url, json={"block_ids": [BOLD, PLAIN]})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["failed"] == []
    assert body["error"] is None
    assert [b["id"] for b in body["blocks"]] == [BOLD, PLAIN]
    assert [b["translation"] for b in body["blocks"]] == [
        "[v2] Alpha ⟦1⟧bold⟦/1⟧ word.",
        "[v2] Beta paragraph.",
    ]
    assert body["job"]["status"] == "completed"
    assert body["job"]["blocks"] == [BOLD, PLAIN]
    assert [req.block_ids for req in api.engine.log[calls_before:]] == [[BOLD, PLAIN]]


async def test_retranslate_blocks_chunks_lists_longer_than_chunk_tokens(
    api: Api, tmp_path: Path
) -> None:
    project = await api.import_md(tmp_path)
    await translate_all(api, project)
    config = project.load_pipeline()
    config = config.model_copy(
        update={
            "stages": config.stages.model_copy(
                update={"translate": config.stages.translate.model_copy(update={"chunk_tokens": 1})}
            )
        }
    )
    await project.save_pipeline(config)
    calls_before = len(api.engine.log)

    response = await api.client.post(
        f"/api/projects/{project.slug}/blocks/retranslate", json={"block_ids": [BOLD, PLAIN]}
    )

    assert response.status_code == 200, response.text
    assert [req.block_ids for req in api.engine.log[calls_before:]] == [[BOLD], [PLAIN]]
    assert response.json()["job"]["blocks"] == [BOLD, PLAIN]


async def test_retranslate_blocks_sends_a_note_and_model_to_every_block(
    api: Api, tmp_path: Path
) -> None:
    project = await api.import_md(tmp_path)
    await translate_all(api, project)
    calls_before = len(api.engine.log)

    response = await api.client.post(
        f"/api/projects/{project.slug}/blocks/retranslate",
        json={"block_ids": [BOLD, PLAIN], "note": f"  {NOTE}  ", "model": "claude-haiku-5-5"},
    )

    assert response.status_code == 200, response.text
    [request] = api.engine.log[calls_before:]
    assert [(block.id, block.note) for block in request.blocks] == [
        (BOLD, NOTE),
        (PLAIN, NOTE),
    ]
    assert request.model == "claude-haiku-5-5"
    assert response.json()["job"]["model"] == "claude-haiku-5-5"


async def test_retranslate_blocks_validates_refuses_edits_and_reports_partial_failure(
    api: Api, tmp_path: Path
) -> None:
    project = await api.import_md(tmp_path)
    await translate_all(api, project)
    url = f"/api/projects/{project.slug}/blocks/retranslate"

    empty = await api.client.post(url, json={"block_ids": []})
    unknown = await api.client.post(url, json={"block_ids": ["9999-00000"]})
    assert empty.status_code == 422
    assert empty.json()["error"]["fields"][0]["path"] == "block_ids"
    assert unknown.status_code == 404

    await api.client.patch(block_url(project, PLAIN), json={"text": "Meu texto."})
    refused = await api.client.post(url, json={"block_ids": [BOLD, PLAIN]})
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "block_edited"
    assert await project.repo.jobs()  # only the initial translate job so far
    forced = await api.client.post(url, json={"block_ids": [PLAIN], "force": True})
    assert forced.status_code == 200
    assert forced.json()["blocks"][0]["status"] == "done"

    config = project.load_pipeline()
    config = config.model_copy(
        update={
            "stages": config.stages.model_copy(
                update={"translate": config.stages.translate.model_copy(update={"chunk_tokens": 1})}
            )
        }
    )
    await project.save_pipeline(config)

    async def fail_plain(_call: int, req: TranslationRequest) -> None:
        if req.block_ids == [PLAIN]:
            raise EngineUnavailable("the engine crashed")

    api.engine.hook = fail_plain
    partial = await api.client.post(url, json={"block_ids": [BOLD, PLAIN]})
    assert partial.status_code == 200, partial.text
    body = partial.json()
    assert body["failed"] == [PLAIN]
    assert body["error"] == "the engine crashed"
    assert {b["id"]: b["status"] for b in body["blocks"]} == {BOLD: "done", PLAIN: "failed"}


async def test_retranslate_blocks_is_a_409_while_a_job_runs(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)
    release = asyncio.Event()

    async def hold(_call: int, _req: TranslationRequest) -> None:
        await release.wait()

    api.engine.hook = hold
    await api.client.post(f"/api/projects/{project.slug}/jobs")

    response = await api.client.post(
        f"/api/projects/{project.slug}/blocks/retranslate", json={"block_ids": [BOLD]}
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "job_running"
    release.set()
    await wait_until_idle(api, project)


async def _make_verifiable(project: Project, block_ids: list[str]) -> None:
    job = (
        await project.repo.create_job(JobSpec(pipeline=project.load_pipeline(), blocks=block_ids))
    ).id
    for block_id in block_ids:
        block = await project.repo.get_block(block_id)
        await project.repo.revise_translations(
            {block_id: (block.translation or "", f"{block.translation} fixed")}, "fake", "m", job
        )


async def test_verify_verifies_every_corrected_block_in_one_batch(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)
    await translate_all(api, project)
    await _make_verifiable(project, [BOLD, PLAIN])

    from collections import deque

    api.engine.mode = "scripted"
    api.engine.script = deque(
        [
            VerifyResult(
                verifications=[
                    VerificationAnswer(id=BOLD, ok=True, reason=""),
                    VerificationAnswer(id=PLAIN, ok=False, reason="muito literal"),
                ]
            )
        ]
    )

    url = f"/api/projects/{project.slug}/blocks/verify"
    response = await api.client.post(url)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["failed"] == []
    assert body["error"] is None
    assert [b["id"] for b in body["blocks"]] == [BOLD, PLAIN]
    by_block = await project.repo.verifications_for([BOLD, PLAIN])
    assert by_block[BOLD].verdict == "ok"
    assert by_block[BOLD].reason == ""
    assert by_block[BOLD].dismissed_at is None
    assert by_block[PLAIN].verdict == "flagged"
    assert by_block[PLAIN].reason == "muito literal"


async def test_verify_skips_blocks_without_a_revision_or_an_edit(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)
    await translate_all(api, project)
    await _make_verifiable(project, [BOLD, PLAIN])
    # PLAIN is edited by hand: it must not be verified.
    await api.client.patch(block_url(project, PLAIN), json={"text": "Beta edited by hand"})

    from collections import deque

    api.engine.mode = "scripted"
    api.engine.script = deque(
        [VerifyResult(verifications=[VerificationAnswer(id=BOLD, ok=True, reason="")])]
    )

    url = f"/api/projects/{project.slug}/blocks/verify"
    response = await api.client.post(url)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["failed"] == []
    assert [b["id"] for b in body["blocks"]] == [BOLD]
    by_block = await project.repo.verifications_for([BOLD, PLAIN])
    assert set(by_block) == {BOLD}


async def test_verify_reports_partial_failure(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)
    await translate_all(api, project)
    await _make_verifiable(project, [BOLD, PLAIN])
    config = project.load_pipeline()
    config = config.model_copy(
        update={
            "stages": config.stages.model_copy(
                update={"translate": config.stages.translate.model_copy(update={"chunk_tokens": 1})}
            )
        }
    )
    await project.save_pipeline(config)

    from collections import deque

    api.engine.mode = "scripted"
    api.engine.script = deque(
        [
            VerifyResult(verifications=[VerificationAnswer(id=BOLD, ok=True, reason="")]),
            EngineUnavailable("the engine crashed"),
        ]
    )

    url = f"/api/projects/{project.slug}/blocks/verify"
    response = await api.client.post(url)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["failed"] == [PLAIN]
    assert body["error"] == "the engine crashed"
    assert {b["id"]: b["status"] for b in body["blocks"]} == {BOLD: "done"}
    by_block = await project.repo.verifications_for([BOLD, PLAIN])
    assert set(by_block) == {BOLD}


async def test_verify_passes_the_batch_timeout(
    api: Api, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The verify route bounds the batch (``timeout x chunks`` -> 504 in the manager); a hung
    engine request must not hold the project lock forever."""
    project = await api.import_md(tmp_path)
    await translate_all(api, project)
    await _make_verifiable(project, [BOLD])
    manager = api.app.state.obt.manager  # type: ignore[attr-defined]
    captured: dict[str, float | None] = {}

    async def spy(
        _manager: object,
        project: Project,
        *,
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> VerifyOutcome:
        captured["timeout"] = timeout
        return VerifyOutcome(verified=[], failed=[])

    monkeypatch.setattr(type(manager), "verify_corrected", spy)

    response = await api.client.post(f"/api/projects/{project.slug}/blocks/verify")

    assert response.status_code == 200, response.text
    assert captured["timeout"] == api.app.state.obt.options.retranslate_timeout  # type: ignore[attr-defined]


async def test_verify_is_a_409_while_a_job_runs(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)
    await translate_all(api, project)
    await _make_verifiable(project, [BOLD])

    release = asyncio.Event()

    async def hold(_call: int, _req: TranslationRequest) -> None:
        await release.wait()

    api.engine.hook = hold
    await api.client.post(f"/api/projects/{project.slug}/jobs")

    response = await api.client.post(f"/api/projects/{project.slug}/blocks/verify")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "job_running"
    release.set()
    await wait_until_idle(api, project)


async def test_verifications_listing_and_dismiss(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path)
    await translate_all(api, project)
    await _make_verifiable(project, [BOLD, PLAIN])

    from collections import deque

    api.engine.mode = "scripted"
    api.engine.script = deque(
        [
            VerifyResult(
                verifications=[
                    VerificationAnswer(id=BOLD, ok=True, reason=""),
                    VerificationAnswer(id=PLAIN, ok=False, reason="muito literal"),
                ]
            )
        ]
    )
    await api.client.post(f"/api/projects/{project.slug}/blocks/verify")

    # Only PLAIN is flagged.
    response = await api.client.get(f"/api/projects/{project.slug}/verifications?verdict=flagged")
    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["block_id"] == PLAIN

    # Dismiss the flag: it no longer counts.
    response = await api.client.put(
        f"/api/projects/{project.slug}/blocks/{PLAIN}/verification/dismiss"
    )
    assert response.status_code == 200
    assert response.json()["verification"]["dismissed"] is True
    response = await api.client.get(f"/api/projects/{project.slug}/verifications?verdict=flagged")
    assert response.json()["total"] == 0

    # Undo the dismissal.
    response = await api.client.delete(
        f"/api/projects/{project.slug}/blocks/{PLAIN}/verification/dismiss"
    )
    assert response.status_code == 200
    assert response.json()["verification"]["dismissed"] is False
    response = await api.client.get(f"/api/projects/{project.slug}/verifications?verdict=flagged")
    assert response.json()["total"] == 1
