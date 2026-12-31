"""Glossary API: counts and refine."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from openbooktranslation.pipeline.glossary_recommendations import (
    GlossaryAddition,
    GlossaryRefineResult,
)
from openbooktranslation.pipeline.jobs import JobManager
from tests.helpers.engines import JsonEngine

from .conftest import Api


class Answers:
    """What the JSON engine answers for the refine call."""

    def __init__(self) -> None:
        self.refine: Any = GlossaryRefineResult(
            additions=[
                GlossaryAddition(
                    source_term="Fox",
                    term="Foxes",
                    translation="Raposas",
                    note="plural",
                    reason="plural",
                ),
            ]
        )

    def __call__(self, _system: str, user: str, schema: type[BaseModel]) -> Any:
        return self.refine


def _register_fake_engine(api: Api, engine: JsonEngine) -> None:
    """Register ``engine`` as the ``fake`` engine in the app's registry so routes pick it up."""
    from openbooktranslation.engines.base import EngineCapabilities
    from openbooktranslation.engines.registry import EngineInfo

    api.app.state.obt.registry._engines["fake"] = EngineInfo(  # type: ignore[attr-defined]
        id="fake",
        display_name="Fake (testing)",
        subscription_based=False,
        setup_hint="testing",
        capabilities=EngineCapabilities(
            structured_output=True,
            reports_usage=True,
            supports_effort=False,
            subscription_based=False,
        ),
        factory=lambda **kwargs: engine,
    )


# MD with Fox, Foxes, Beta so counts/refine endpoints have something to match.
MD_WITH_TERMS = (
    "# One\n\nThe Fox ran across the field.\n\nThe Fox slept.\n\n"
    "The Foxes slept in the den.\n\nBeta is a name.\n\n"
    "# Two\n\nDelta paragraph.\n\nEpsilon paragraph.\n"
)


async def test_glossary_counts_counts_occurrences(api: Api, tmp_path: Path) -> None:
    project = await api.import_md(tmp_path, text=MD_WITH_TERMS)
    await api.client.put(
        f"/api/projects/{project.slug}/glossary",
        json={"entries": [{"term": "Fox", "translation": "Raposa"}]},
    )

    response = await api.client.get(f"/api/projects/{project.slug}/glossary/counts")

    assert response.status_code == 200
    assert response.json() == {"counts": {"Fox": 2}}  # "The Fox ran", "The Fox slept"


async def test_glossary_refine_returns_in_book_new_terms(api: Api, tmp_path: Path) -> None:
    answers = Answers()
    engine = JsonEngine(answers)
    _register_fake_engine(api, engine)
    project = await api.import_md(tmp_path, text=MD_WITH_TERMS)
    await api.client.put(
        f"/api/projects/{project.slug}/glossary",
        json={
            "entries": [
                {"term": "Fox", "translation": "Raposa"},
                {"term": "Beta", "translation": "Beta"},
            ]
        },
    )

    response = await api.client.post(f"/api/projects/{project.slug}/glossary/recommend")

    assert response.status_code == 200
    body = response.json()
    terms = {c["term"] for c in body["candidates"]}
    # "Foxes" occurs in the book and is new -> returned.
    assert terms == {"Foxes"}, f"got {body}"
    candidate = next(c for c in body["candidates"] if c["term"] == "Foxes")
    assert candidate["source_term"] == "Fox"
    assert candidate["translation"] == "Raposas"
    assert candidate["kind"] == "add"
    assert candidate["count"] == 1
    # The engine was called once.
    assert len(engine.json_log) == 1


async def test_glossary_refine_refused_while_an_analysis_runs(
    api: Api, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The analysis rewrites the glossary; refining against it mid-flight would stage
    edits against a stale glossary, so the route refuses like the analyze route does."""
    project = await api.import_md(tmp_path, text=MD_WITH_TERMS)
    monkeypatch.setattr(JobManager, "is_analyzing", lambda self, _project: True)

    response = await api.client.post(f"/api/projects/{project.slug}/glossary/recommend")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "job_running"


async def test_glossary_refine_empty_glossary(api: Api, tmp_path: Path) -> None:
    answers = Answers()
    engine = JsonEngine(answers)
    _register_fake_engine(api, engine)
    project = await api.import_md(tmp_path, text=MD_WITH_TERMS)
    response = await api.client.post(f"/api/projects/{project.slug}/glossary/recommend")
    assert response.status_code == 200
    assert response.json() == {"candidates": []}
