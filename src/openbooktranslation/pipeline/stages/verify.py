"""The verify stage: an independent LLM checks whether each review correction held up.

For each chunk of corrected blocks it sends the source, the translation before the automatic
correction and the current corrected translation, and the engine answers per block whether the
correction holds up (``ok``) or not (``flagged`` plus a short reason). Every chunk's verdicts
are saved before the next chunk is sent, so a rate limit or a failed chunk keeps the earlier
chunks' verdicts; :class:`RateLimited` and :class:`AuthRequired` propagate (the job manager
maps them to 429 / 503) and any other engine error marks that chunk's blocks unverified and
moves on.

A block is only verified while it is still ``done`` with exactly the text that was sent
(``save_verifications`` guards on the translation hash); text changed meanwhile is left
unverified.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal, cast

from pydantic import BaseModel, field_validator

from openbooktranslation.engines.base import Engine
from openbooktranslation.engines.errors import AuthRequired, EngineError, InvalidOutput, RateLimited
from openbooktranslation.pipeline.chunker import make_chunks
from openbooktranslation.pipeline.config import PipelineConfig
from openbooktranslation.pipeline.glossary import GlossaryEntry
from openbooktranslation.pipeline.prompts import filter_glossary, render_verify_system
from openbooktranslation.storage.db import text_hash
from openbooktranslation.storage.repository import BlockRecord, Repository

logger = logging.getLogger(__name__)

MAX_REASON_CHARS = 500


class VerificationAnswer(BaseModel):
    id: str
    ok: bool
    reason: str = ""

    @field_validator("reason")
    @classmethod
    def _trim(cls, value: str) -> str:
        return value.strip()[:MAX_REASON_CHARS]


class VerifyResult(BaseModel):
    """The JSON the engine must answer with."""

    verifications: list[VerificationAnswer]


@dataclass(frozen=True)
class VerifyOutcome:
    """What :class:`VerifyStage` did."""

    verified: list[str]
    """Block ids that received a saved verdict."""
    failed: list[str]
    """Block ids not verified (engine/answer failure or text changed meanwhile)."""
    error: str | None = None
    """The first error message, if any."""


def render_verify_user(items: Sequence[tuple[BlockRecord, str]]) -> str:
    """The verify request: source, pre-correction text and current translation per block."""
    payload = {
        "blocks": [
            {
                "id": block.id,
                "source": block.source,
                "before": old_text,
                "translation": block.translation or "",
            }
            for block, old_text in items
        ]
    }
    return json.dumps(payload, ensure_ascii=False)


class VerifyStage:
    """Verifies chunks of corrected blocks with one engine, saving each verdict as it goes.

    ``on_progress``, when given, is called after every chunk with ``(done, total)`` — the number
    of blocks verified so far and the total number of blocks to verify — so callers can report
    progress (for example over the event bus).
    """

    def __init__(
        self,
        *,
        repo: Repository,
        engine: Engine,
        config: PipelineConfig,
        glossary: Sequence[GlossaryEntry],
    ) -> None:
        self.repo = repo
        self.engine = engine
        self.config = config
        self.glossary = list(glossary)

    async def run(
        self,
        items: Sequence[tuple[BlockRecord, str]],
        *,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> VerifyOutcome:
        verified: list[str] = []
        failed: list[str] = []
        error: str | None = None
        budget = max(1, self.config.stages.translate.chunk_tokens // 3)
        chunks = list(make_chunks([block for block, _ in items], budget))
        total = len(items)
        done = 0
        start = 0
        for chunk in chunks:
            # ``items`` is exactly the sequence make_chunks received: slice out this chunk's
            # (block, old_text) pairs, so a pairing slip cannot pass silently.
            chunk_items = items[start : start + len(chunk.blocks)]
            start += len(chunk.blocks)
            try:
                result = await self.engine.complete_json(
                    render_verify_system(
                        source_language=self.config.source_language,
                        target_language=self.config.target_language,
                        style_prompt=self.config.stages.translate.style_prompt,
                        style_notes=self.config.stages.analyze.style_notes,
                        glossary=filter_glossary(
                            self.glossary, [block.source for block in chunk.blocks]
                        ),
                    ),
                    render_verify_user(chunk_items),
                    VerifyResult,
                    model=self.config.engine.model,
                    effort=self.config.engine.effort,
                )
            except InvalidOutput as exc:
                logger.info(
                    "LLM verify of %s..%s: invalid output (%s)", chunk.ids[0], chunk.ids[-1], exc
                )
                failed.extend(chunk.ids)
                if error is None:
                    error = f"invalid verification output: {exc}"
            except (RateLimited, AuthRequired):
                raise
            except EngineError as exc:
                logger.warning("LLM verify of %s..%s failed: %s", chunk.ids[0], chunk.ids[-1], exc)
                failed.extend(chunk.ids)
                if error is None:
                    error = str(exc)
            else:
                wanted = {block.id for block in chunk.blocks}
                answers = {answer.id: answer for answer in result.verifications}
                if set(answers) != wanted:
                    logger.info("LLM verify of %s..%s: bad id set", chunk.ids[0], chunk.ids[-1])
                    failed.extend(chunk.ids)
                    if error is None:
                        error = "the verification answer did not cover exactly the chunk's blocks"
                else:
                    results: dict[str, tuple[Literal["ok", "flagged"], str, str]] = {}
                    for block in chunk.blocks:
                        answer = answers[block.id]
                        digest = cast(str, text_hash(block.translation or ""))
                        results[block.id] = (
                            "ok" if answer.ok else "flagged",
                            answer.reason,
                            digest,
                        )
                    saved, changed = await self.repo.save_verifications(
                        results, self.engine.id, self.config.engine.model
                    )
                    verified.extend(saved)
                    failed.extend(changed)
            done += len(chunk.blocks)
            if on_progress is not None:
                on_progress(done, total)

        return VerifyOutcome(verified=verified, failed=failed, error=error)
