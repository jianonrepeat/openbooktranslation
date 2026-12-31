"""Pipeline verify stage: rendering, chunking and verdict handling."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast

import pytest

from openbooktranslation.engines.errors import (
    AuthRequired,
    EngineError,
    InvalidOutput,
    InvalidOutputReason,
    RateLimited,
)
from openbooktranslation.engines.fake import FakeEngine
from openbooktranslation.pipeline.config import PipelineConfig
from openbooktranslation.pipeline.prompts import render_verify_system
from openbooktranslation.pipeline.stages.verify import (
    VerificationAnswer,
    VerifyResult,
    VerifyStage,
    render_verify_user,
)
from openbooktranslation.storage.db import text_hash
from openbooktranslation.storage.repository import BlockRecord, Repository, TranslationStatus

S = TranslationStatus


def make_block(block_id: str, source: str, translation: str) -> BlockRecord:
    return BlockRecord(
        id=block_id,
        document_idx=0,
        document_href="/0.xhtml",
        seq=0,
        locator="/p[1]",
        kind="paragraph",
        source=source,
        spans=[],
        tokens=10,
        status=S.DONE,
        translation=translation,
        engine="fake",
        model="m",
        job_id=1,
        attempts=1,
        error=None,
        updated_at=datetime(2026, 12, 4, 10, 0, tzinfo=UTC),
    )


def make_config() -> PipelineConfig:
    return PipelineConfig(target_language="pt-BR")


class RepoSpy:
    """Minimal repository stand-in recording what save_verifications was asked to store."""

    def __init__(self) -> None:
        self.saved: list[dict[str, tuple[str, str, str]]] = []
        self.fail_these: set[str] = set()

    async def save_verifications(
        self,
        results: dict[str, tuple[str, str, str]],
        engine: str,
        model: str | None,
    ) -> tuple[list[str], list[str]]:
        self.saved.append(dict(results))
        saved = [bid for bid in results if bid not in self.fail_these]
        changed = [bid for bid in results if bid in self.fail_these]
        return saved, changed


def test_render_verify_system_mentions_the_verdicts() -> None:
    text = render_verify_system(
        source_language="en",
        target_language="pt-BR",
        style_notes="Plain prose.",
    )
    assert "verifications" in text
    assert "flagged" in text
    assert "before" in text


def test_render_verify_user_passes_source_before_and_translation() -> None:
    block = make_block("0000-00001", "The fox ran.", "A raposa correu.")
    payload = render_verify_user([(block, "The fox ran quickly.")])
    assert '"id": "0000-00001"' in payload
    assert '"before": "The fox ran quickly."' in payload
    assert '"translation": "A raposa correu."' in payload


async def test_run_saves_ok_and_flagged_verdicts() -> None:
    repo = RepoSpy()
    engine = FakeEngine(
        mode="scripted",
        script=[
            VerifyResult(
                verifications=[
                    VerificationAnswer(id="0000-00001", ok=True, reason=""),
                    VerificationAnswer(id="0000-00002", ok=False, reason="muito literal"),
                ]
            )
        ],
    )
    stage = VerifyStage(
        repo=cast("Repository", repo), engine=engine, config=make_config(), glossary=[]
    )
    items = [
        (make_block("0000-00001", "s", "t1"), "before1"),
        (make_block("0000-00002", "s", "t2"), "before2"),
    ]
    result = await stage.run(items)
    assert result.verified == ["0000-00001", "0000-00002"]
    assert result.failed == []
    assert result.error is None
    assert repo.saved[0]["0000-00001"] == ("ok", "", text_hash("t1"))
    assert repo.saved[0]["0000-00002"] == ("flagged", "muito literal", text_hash("t2"))


async def test_run_reports_invalid_output_chunk_as_failed() -> None:
    repo = RepoSpy()
    engine = FakeEngine(
        mode="scripted",
        script=[InvalidOutput(InvalidOutputReason.BAD_SHAPE, "nope")],
    )
    stage = VerifyStage(
        repo=cast("Repository", repo), engine=engine, config=make_config(), glossary=[]
    )
    items = [(make_block("0000-00001", "s", "t1"), "before1")]
    result = await stage.run(items)
    assert result.verified == []
    assert result.failed == ["0000-00001"]
    assert result.error is not None


async def test_run_reports_bad_id_set_as_failed() -> None:
    repo = RepoSpy()
    engine = FakeEngine(
        mode="scripted",
        script=[
            VerifyResult(verifications=[VerificationAnswer(id="0000-00009", ok=True, reason="")])
        ],
    )
    stage = VerifyStage(
        repo=cast("Repository", repo), engine=engine, config=make_config(), glossary=[]
    )
    items = [(make_block("0000-00001", "s", "t1"), "before1")]
    result = await stage.run(items)
    assert result.verified == []
    assert result.failed == ["0000-00001"]


async def test_run_propagates_rate_limited_and_auth_required() -> None:
    repo = RepoSpy()
    for exc in (RateLimited("slow", retry_after=5), AuthRequired("sign in")):
        engine = FakeEngine(mode="scripted", script=[exc])
        stage = VerifyStage(
            repo=cast("Repository", repo), engine=engine, config=make_config(), glossary=[]
        )
        items = [(make_block("0000-00001", "s", "t1"), "before1")]
        with pytest.raises(type(exc)):
            await stage.run(items)


async def test_run_engine_error_marks_chunk_failed_and_continues() -> None:
    repo = RepoSpy()
    # chunk_tokens=3 < 10 tokens per block, so each block is its own chunk.
    translate_cfg = make_config().stages.translate.model_copy(update={"chunk_tokens": 3})
    config = make_config().model_copy(
        update={"stages": make_config().stages.model_copy(update={"translate": translate_cfg})}
    )
    engine = FakeEngine(
        mode="scripted",
        script=[
            EngineError("boom"),
            VerifyResult(verifications=[VerificationAnswer(id="0000-00002", ok=True)]),
        ],
    )
    stage = VerifyStage(repo=cast("Repository", repo), engine=engine, config=config, glossary=[])
    items = [
        (make_block("0000-00001", "s", "t1"), "before1"),
        (make_block("0000-00002", "s", "t2"), "before2"),
    ]
    result = await stage.run(items)
    assert result.failed == ["0000-00001"]
    assert result.verified == ["0000-00002"]
    assert result.error == "boom"


async def test_run_chunks_by_one_third_of_chunk_tokens() -> None:
    repo = RepoSpy()
    engine = FakeEngine(
        mode="scripted",
        script=[
            VerifyResult(verifications=[]),
            VerifyResult(verifications=[]),
            VerifyResult(verifications=[]),
        ],
    )
    translate_cfg = make_config().stages.translate.model_copy(update={"chunk_tokens": 3})
    config = make_config().model_copy(
        update={"stages": make_config().stages.model_copy(update={"translate": translate_cfg})}
    )
    stage = VerifyStage(repo=cast("Repository", repo), engine=engine, config=config, glossary=[])
    blocks = [make_block(f"0000-0000{i}", "s", f"t{i}") for i in (1, 2, 3)]
    items = [(b, "before") for b in blocks]
    await stage.run(items)
    assert len(engine.json_calls) == 3


async def test_run_reports_progress_per_chunk() -> None:
    # chunk_tokens=3 < 10 tokens per block, so each block is its own chunk: 3 chunks total.
    repo = RepoSpy()
    translate_cfg = make_config().stages.translate.model_copy(update={"chunk_tokens": 3})
    config = make_config().model_copy(
        update={"stages": make_config().stages.model_copy(update={"translate": translate_cfg})}
    )
    engine = FakeEngine(
        mode="scripted",
        script=[
            VerifyResult(verifications=[VerificationAnswer(id="0000-00001", ok=True)]),
            VerifyResult(verifications=[VerificationAnswer(id="0000-00002", ok=True)]),
            VerifyResult(verifications=[VerificationAnswer(id="0000-00003", ok=True)]),
        ],
    )
    stage = VerifyStage(repo=cast("Repository", repo), engine=engine, config=config, glossary=[])
    items = [
        (make_block("0000-00001", "s", "t1"), "before1"),
        (make_block("0000-00002", "s", "t2"), "before2"),
        (make_block("0000-00003", "s", "t3"), "before3"),
    ]
    progress: list[tuple[int, int]] = []
    result = await stage.run(items, on_progress=lambda done, total: progress.append((done, total)))
    assert progress == [(1, 3), (2, 3), (3, 3)]
    assert result.verified == ["0000-00001", "0000-00002", "0000-00003"]


async def test_run_progress_counts_blocks_not_chunks() -> None:
    """``done`` and ``total`` are both in blocks, even when one chunk carries many."""
    repo = RepoSpy()
    engine = FakeEngine(
        mode="scripted",
        script=[VerifyResult(verifications=[VerificationAnswer(id="0000-00001", ok=True)])],
    )
    config = make_config()  # default chunk_tokens keeps all three blocks in one chunk
    stage = VerifyStage(repo=cast("Repository", repo), engine=engine, config=config, glossary=[])
    blocks = [make_block(f"0000-0000{i}", "s", f"t{i}") for i in (1, 2, 3)]
    items = [(b, "before") for b in blocks]
    progress: list[tuple[int, int]] = []
    await stage.run(items, on_progress=lambda done, total: progress.append((done, total)))
    assert progress == [(3, 3)]
