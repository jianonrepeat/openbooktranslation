"""Refine the glossary: add similar entries, refine existing notes, remove redundant entries.

For every entry the user already has, the engine proposes:

- **Additions** — similar source-language forms (plurals, verb conjugations, gender variants,
  spelling variants) worth adding as new glossary entries. Only terms that actually occur in
  the book are offered, each with its occurrence count.
- **Refinements** — improved **note only** for an existing entry (notes carry guidance such as
  gender, register, context and are sent with every translation request). The translation is
  never touched: the manual or analyze version stays.
- **Removals** — existing entries that look redundant or near-duplicate of another entry, and
  could be removed. The engine may suggest any entry; terms that do not occur in the book are
  marked with count 0 (truly safe), terms that do occur are shown with their count so you can
  judge.

Nothing is added, changed, or removed without the user selecting it — all picks stage unsaved
edits to the glossary table until the user saves.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from openbooktranslation.engines.base import Effort, Engine
from openbooktranslation.pipeline.glossary import GlossaryEntry, count_occurrences, count_term
from openbooktranslation.pipeline.prompts import render_refine_glossary_system

logger = logging.getLogger(__name__)


class GlossaryAddition(BaseModel):
    """A new glossary entry the engine proposes adding."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source_term: str = Field(default="", max_length=200)
    """The glossary entry this form is derived from (empty for a standalone suggestion)."""
    term: str = Field(min_length=1, max_length=200)
    """The proposed source-language term."""
    translation: str = Field(min_length=1, max_length=200)
    """How to render ``term`` in the target language."""
    note: str = Field(default="", max_length=1000)
    """Guidance for the translator (gender, register, context)."""
    reason: str = Field(default="", max_length=1000)
    """Why this form is worth adding (plural, variant, ...)."""


class GlossaryRefinement(BaseModel):
    """A proposed improvement to an existing glossary entry's note only."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    term: str = Field(min_length=1, max_length=200)
    """The existing glossary entry term to refine."""
    new_note: str | None = Field(default=None, max_length=1000)
    """Proposed replacement note (``null``: keep the current one)."""
    reason: str = Field(default="", max_length=1000)
    """Why this entry's note should be refined."""


class GlossaryRemoval(BaseModel):
    """An existing glossary entry the engine suggests considering for removal."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    term: str = Field(min_length=1, max_length=200)
    """The existing glossary entry term to consider removing."""
    reason: str = Field(default="", max_length=1000)
    """Why this entry may be redundant or near-duplicate of another."""


def _drop_invalid[T: BaseModel](value: object, item: type[T]) -> list[T]:
    """``value`` as a list of ``item``, dropping the entries that do not validate one by one.

    Lenient like the analyze stage: one slip of a model does not waste the whole call. A
    missing list (``None``) is "none"; a list whose every entry is invalid is empty too (the
    engine simply said nothing usable for that kind).
    """
    if not isinstance(value, list):
        return []
    kept: list[T] = []
    for entry in cast(list[object], value):
        try:
            kept.append(item.model_validate(entry))
        except ValidationError:
            continue
    return kept


class GlossaryRefineResult(BaseModel):
    """The engine's answer: additions, refinements, and removals.

    Lenient: a list that is missing is "none", and entries that do not validate (a wrong
    shape, an unknown field) are dropped one by one.
    """

    model_config = ConfigDict(
        json_schema_extra={"required": ["additions", "refinements", "removals"]}
    )

    additions: list[GlossaryAddition] = Field(default_factory=list[GlossaryAddition])
    refinements: list[GlossaryRefinement] = Field(default_factory=list[GlossaryRefinement])
    removals: list[GlossaryRemoval] = Field(default_factory=list[GlossaryRemoval])

    @field_validator("additions", mode="before")
    @classmethod
    def _additions(cls, value: object) -> object:
        return _drop_invalid(value, GlossaryAddition)

    @field_validator("refinements", mode="before")
    @classmethod
    def _refinements(cls, value: object) -> object:
        return _drop_invalid(value, GlossaryRefinement)

    @field_validator("removals", mode="before")
    @classmethod
    def _removals(cls, value: object) -> object:
        return _drop_invalid(value, GlossaryRemoval)


class RefineCandidate(BaseModel):
    """One actionable refinement the user can select."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: Literal["add", "refine", "remove"]
    """What kind of change this candidate represents."""
    source_term: str = ""
    """For ``add``: the entry this is derived from. For ``refine``/``remove``: the entry itself."""
    term: str = ""
    """The source-language term (new term for ``add``, existing term for ``refine``/``remove``)."""
    translation: str = ""
    """Proposed translation (for ``add`` only)."""
    note: str = ""
    """Proposed note (for ``add``/``refine``)."""
    reason: str = ""
    """Why this change is suggested."""
    count: int = 0
    """For all kinds: occurrences of ``term`` in the book text. 0 means removal is safe."""
    current_translation: str = ""
    """For ``refine``/``remove``: the entry's current translation."""
    current_note: str = ""
    """For ``refine``/``remove``: the entry's current note."""


MAX_PAYLOAD_ENTRIES = 100
"""Most glossary entries sent to the engine in one refine call (occuring ones first)."""
MAX_ADDITIONS = 20
"""Most additions accepted from one refine answer (the prompt asks for 12)."""
MAX_REFINEMENTS = 10
"""Most note refinements accepted from one refine answer (the prompt asks for 8)."""
MAX_REMOVALS = 5
"""Most removals accepted from one refine answer (the prompt asks for 5)."""


async def refine_glossary(
    engine: Engine,
    entries: Sequence[GlossaryEntry],
    book_texts: Sequence[str],
    source_language: str,
    target_language: str,
    *,
    model: str | None = None,
    effort: Effort | None = None,
) -> list[RefineCandidate]:
    """Propose additions, note refinements, and removals for the glossary.

    Additions already in the glossary (case-insensitive) or not occurring in the book are
    dropped. Refinements change notes only (translation never changes). Removals may target
    any entry; each candidate carries its occurrence count so you can judge safety.
    Bounded for token spend: at most :data:`MAX_PAYLOAD_ENTRIES` entries go out (occurring
    ones first), and the answer is truncated to at most 20 additions, 10 refinements and 5
    removals. Nothing is applied here — the caller decides which candidates to stage.
    """
    if not entries:
        return []
    known = {entry.term.casefold() for entry in entries}
    entry_by_term = {e.term.casefold(): e for e in entries}

    counts = {
        term.casefold(): n for term, n in count_occurrences(entries, book_texts).items() if n > 0
    }

    # Occurring entries first (they matter for additions and refinements), then the rest
    # (the removal candidates), each in glossary order; trim to the payload cap.
    ordered = sorted(
        range(len(entries)),
        key=lambda i: (entries[i].term.casefold() not in counts, i),
    )[:MAX_PAYLOAD_ENTRIES]
    if len(ordered) < len(entries):
        logger.info("refine: trimmed the payload to %d of %d entries", len(ordered), len(entries))
    payload = {
        "source_language": source_language,
        "target_language": target_language,
        "entries": [
            {
                "term": (entry := entries[i]).term,
                "translation": entry.translation,
                "note": entry.note,
            }
            for i in ordered
        ],
    }
    system = render_refine_glossary_system()
    user = json.dumps(payload, ensure_ascii=False)
    result = await engine.complete_json(
        system, user, GlossaryRefineResult, model=model, effort=effort
    )
    result.additions = result.additions[:MAX_ADDITIONS]
    result.refinements = result.refinements[:MAX_REFINEMENTS]
    result.removals = result.removals[:MAX_REMOVALS]

    candidates: list[RefineCandidate] = []
    seen_adds = set(known)

    for rec in result.additions:
        key = rec.term.casefold()
        if key in seen_adds:
            continue
        count = count_term(rec.term, book_texts)
        if count == 0:
            continue
        seen_adds.add(key)
        candidates.append(
            RefineCandidate(
                kind="add",
                source_term=rec.source_term,
                term=rec.term,
                translation=rec.translation,
                note=rec.note,
                reason=rec.reason,
                count=count,
            )
        )

    seen_refinements: set[str] = set()
    for rec in result.refinements:
        key = rec.term.casefold()
        if key not in entry_by_term or key in seen_refinements:
            continue
        if rec.new_note is None:
            continue
        seen_refinements.add(key)
        entry = entry_by_term[key]
        candidates.append(
            RefineCandidate(
                kind="refine",
                source_term=entry.term,
                term=entry.term,
                translation=entry.translation,
                note=rec.new_note,
                reason=rec.reason,
                count=counts.get(key, 0),
                current_translation=entry.translation,
                current_note=entry.note,
            )
        )

    seen_removals: set[str] = set()
    for rec in result.removals:
        key = rec.term.casefold()
        if key not in entry_by_term or key in seen_removals:
            continue
        seen_removals.add(key)
        entry = entry_by_term[key]
        candidates.append(
            RefineCandidate(
                kind="remove",
                source_term=entry.term,
                term=entry.term,
                reason=rec.reason,
                count=counts.get(key, 0),
                current_translation=entry.translation,
                current_note=entry.note,
            )
        )

    def sort_key(c: RefineCandidate) -> tuple[str, str, int, str]:
        order = {"add": 0, "refine": 1, "remove": 2}
        return (
            str(order[c.kind]),
            c.source_term.casefold(),
            -c.count if c.kind == "add" else 0,
            c.term.casefold(),
        )

    candidates.sort(key=sort_key)
    return candidates
