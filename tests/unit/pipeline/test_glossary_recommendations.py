"""Glossary refine: additions (note only), refinements (note only), removals."""

from __future__ import annotations

import json

from openbooktranslation.engines.fake import FakeEngine
from openbooktranslation.pipeline.glossary import GlossaryEntry
from openbooktranslation.pipeline.glossary_recommendations import (
    GlossaryAddition,
    GlossaryRefinement,
    GlossaryRefineResult,
    GlossaryRemoval,
    refine_glossary,
)


def _entry(term: str, translation: str = "x", note: str = "") -> GlossaryEntry:
    return GlossaryEntry(term=term, translation=translation, note=note)


async def test_refine_glossary_keeps_only_in_book_and_new_terms() -> None:
    result = GlossaryRefineResult(
        additions=[
            GlossaryAddition(
                source_term="Fox",
                term="Foxes",
                translation="Raposas",
                note="plural",
                reason="plural",
            ),
            GlossaryAddition(
                source_term="Fox",
                term="Vixen",
                translation="Raposa fêmea",
                note="feminine",
                reason="feminine",
            ),
            GlossaryAddition(
                source_term="Beta", term="Beta", translation="Beta", note="same", reason="same"
            ),
        ],
        refinements=[
            GlossaryRefinement(term="Fox", new_note="a fox", reason="clarify"),
        ],
        removals=[
            GlossaryRemoval(term="Ghost", reason="not in book"),
        ],
    )
    engine = FakeEngine(mode="scripted", script=[result])
    entries = [
        _entry("Fox", "Raposa"),
        _entry("Beta", "Beta"),
        _entry("Ghost", "Fantasma"),
    ]
    texts = ["The Foxes slept.", "Beta is here."]
    candidates = await refine_glossary(engine, entries, texts, "en", "pt-BR")
    kinds = [c.kind for c in candidates]
    # Foxes added (in book, new). Vixen dropped (not in book). Beta skipped (already in glossary).
    # Fox refined (note only). Ghost removed (count 0).
    assert kinds == ["add", "refine", "remove"]
    add = candidates[0]
    assert add.kind == "add"
    assert add.term == "Foxes"
    assert add.count == 1
    refine = candidates[1]
    assert refine.kind == "refine"
    assert refine.note == "a fox"
    assert refine.current_translation == "Raposa"  # translation untouched
    remove = candidates[2]
    assert remove.kind == "remove"
    assert remove.count == 0


async def test_refine_glossary_dedupes_repeated_candidates() -> None:
    """An engine repeating itself (same term twice per kind) yields one candidate per term."""
    result = GlossaryRefineResult(
        refinements=[
            GlossaryRefinement(term="Fox", new_note="first", reason="r"),
            GlossaryRefinement(term="fox", new_note="second", reason="r"),
        ],
        removals=[
            GlossaryRemoval(term="Fox", reason="r"),
            GlossaryRemoval(term="FOX", reason="r"),
        ],
    )
    engine = FakeEngine(mode="scripted", script=[result])
    candidates = await refine_glossary(
        engine, [_entry("Fox", "Raposa")], ["Fox here."], "en", "pt-BR"
    )
    kinds = [(c.kind, c.term) for c in candidates]
    assert kinds == [("refine", "Fox"), ("remove", "Fox")]
    assert candidates[0].note == "first"


async def test_refine_glossary_empty_glossary_is_empty() -> None:
    engine = FakeEngine(mode="scripted", script=[GlossaryRefineResult()])
    assert await refine_glossary(engine, [], ["text"], "en", "pt-BR") == []


async def test_refine_glossary_translation_never_changed() -> None:
    result = GlossaryRefineResult(
        refinements=[
            GlossaryRefinement(term="Fox", new_note="better note", reason="clarify"),
        ]
    )
    engine = FakeEngine(mode="scripted", script=[result])
    entries = [_entry("Fox", "Raposa", "old note")]
    texts = ["Fox here."]
    candidates = await refine_glossary(engine, entries, texts, "en", "pt-BR")
    assert len(candidates) == 1
    assert candidates[0].kind == "refine"
    assert candidates[0].note == "better note"
    assert candidates[0].translation == "Raposa"  # unchanged
    assert candidates[0].current_translation == "Raposa"
    assert candidates[0].current_note == "old note"


async def test_refine_result_drops_invalid_entries() -> None:
    """An engine slip (an unknown field, a wrong shape) drops that entry, not the whole call."""
    from pydantic import BaseModel

    from openbooktranslation.engines.output import validate_json_payload

    raw = {
        "additions": [
            {"source_term": "Fox", "term": "Foxes", "translation": "Raposas", "note": "plural"},
            {"term": "Empty", "translation": ""},  # a translation is required
            {"term": "Bad", "bogus": True},
        ],
        "refinements": [
            {"term": "Fox", "new_note": "the asked-for field"},
            {"term": "Fox", "proposed_new_note": "a field the prompt never asks for"},
            {"term": "Fox", "unknown_field": "?"},
            "not even an object",
        ],
        "removals": [{"term": "Ghost", "reason": "unused"}],
    }
    result = validate_json_payload(raw, GlossaryRefineResult)  # type: ignore[arg-type]
    assert isinstance(result, BaseModel)
    assert [a.term for a in result.additions] == ["Foxes"]
    assert [r.new_note for r in result.refinements] == ["the asked-for field"]
    assert [r.term for r in result.removals] == ["Ghost"]


async def test_refine_answer_is_truncated() -> None:
    """An over-eager engine is cut to the caps: 20 additions, 10 refinements, 5 removals."""
    additions = [
        GlossaryAddition(
            source_term="Wolf", term=f"Fox{i}", translation=f"t{i}", note="n", reason="r"
        )
        for i in range(30)
    ]
    refinements = [GlossaryRefinement(term=f"Wolf{i}", new_note="n", reason="r") for i in range(15)]
    removals = [GlossaryRemoval(term=f"Wolf{i}", reason="r") for i in range(8)]
    engine = FakeEngine(
        mode="scripted",
        script=[
            GlossaryRefineResult(additions=additions, refinements=refinements, removals=removals)
        ],
    )
    entries = [_entry(f"Wolf{i}", "t", "n") for i in range(15)]
    texts = " ".join([f"Wolf{i}" for i in range(15)] + [f"Fox{i}" for i in range(30)])
    candidates = await refine_glossary(engine, entries, [texts], "en", "pt-BR")
    adds = [c for c in candidates if c.kind == "add"]
    refs = [c for c in candidates if c.kind == "refine"]
    rems = [c for c in candidates if c.kind == "remove"]
    assert len(adds) == 20
    assert len(refs) == 10
    assert len(rems) == 5


async def test_refine_payload_is_capped_and_prioritized() -> None:
    """At most 100 entries go out; entries occurring in the book go first."""
    engine = FakeEngine(mode="scripted", script=[GlossaryRefineResult()])
    entries = [_entry(f"Term{i}", "t") for i in range(150)]
    # Only Term0 and Term149 occur in the book.
    texts = ["Term0 here.", "Term149 there."]
    await refine_glossary(engine, entries, texts, "en", "pt-BR")
    assert len(engine.json_calls) == 1
    user = engine.json_calls[0][1]
    payload = json.loads(user)
    sent = payload["entries"]
    assert len(sent) == 100
    assert sent[0]["term"] == "Term0"  # occurring first
    assert sent[1]["term"] == "Term149"


async def test_refine_passes_model_and_effort() -> None:
    """The book's model and effort reach the engine (recorded via a capturing engine)."""
    from typing import Any

    from pydantic import BaseModel

    from openbooktranslation.engines.base import Effort

    calls: list[dict[str, Any]] = []

    class RecordingEngine(FakeEngine):
        async def complete_json[M: BaseModel](
            self,
            system: str,
            user: str,
            schema: type[M],
            *,
            model: str | None = None,
            effort: Effort | None = None,
        ) -> M:
            calls.append({"model": model, "effort": effort})
            return await super().complete_json(system, user, schema, model=model, effort=effort)

    engine = RecordingEngine(mode="scripted", script=[GlossaryRefineResult()])
    await refine_glossary(
        engine, [_entry("Fox")], ["Fox"], "en", "pt-BR", model="gemini-2.5-flash", effort="low"
    )
    assert calls == [{"model": "gemini-2.5-flash", "effort": "low"}]
