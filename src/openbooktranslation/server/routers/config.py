"""A project's pipeline configuration and glossary."""

from __future__ import annotations

from fastapi import APIRouter

from openbooktranslation.pipeline.config import (
    AUTO_LANGUAGE,
    PipelineConfig,
    valid_output_formats,
)
from openbooktranslation.pipeline.glossary import count_occurrences
from openbooktranslation.pipeline.glossary_recommendations import refine_glossary
from openbooktranslation.server.errors import ERROR_RESPONSES, ApiError, FieldError
from openbooktranslation.server.schemas import (
    CountsOut,
    GlossaryDoc,
    GlossaryRefineCandidate,
    RefineOut,
)
from openbooktranslation.server.state import ProjectDep, StateDep
from openbooktranslation.storage.project import Project

router = APIRouter(tags=["configuration"], responses=ERROR_RESPONSES)


@router.get("/projects/{slug}/pipeline")
async def get_pipeline(project: ProjectDep) -> PipelineConfig:
    """The project's ``pipeline.yaml``."""
    return project.load_pipeline()


@router.put("/projects/{slug}/pipeline")
async def put_pipeline(project: ProjectDep, config: PipelineConfig) -> PipelineConfig:
    """Replace ``pipeline.yaml``. Invalid fields give a 422 with their paths in ``fields``.

    A running job keeps the configuration it started with; a resumed job uses the new one.
    """
    info = await project.repo.project_info()
    valid = valid_output_formats(info.source_format)
    if config.output.format not in valid:
        message = (
            f"cannot write a {info.source_format} book as {config.output.format};"
            f" valid: {', '.join(valid)}"
        )
        field = FieldError(path="output.format", message=message, type="value_error")
        raise ApiError(422, "validation_error", message, fields=[field])
    await project.save_pipeline(config)
    return project.load_pipeline()


@router.get("/projects/{slug}/glossary")
async def get_glossary(project: ProjectDep) -> GlossaryDoc:
    """The project's glossary."""
    return GlossaryDoc(entries=project.load_glossary())


@router.put("/projects/{slug}/glossary")
async def put_glossary(project: ProjectDep, glossary: GlossaryDoc) -> GlossaryDoc:
    """Replace the glossary. Terms must be unique (case-insensitive)."""
    seen: dict[str, int] = {}
    for index, entry in enumerate(glossary.entries):
        key = entry.term.casefold()
        if key in seen:
            message = f"duplicate term {entry.term!r} (also entry {seen[key]})"
            field = FieldError(path=f"entries.{index}.term", message=message, type="value_error")
            raise ApiError(422, "validation_error", message, fields=[field])
        seen[key] = index
    project.save_glossary(glossary.entries)
    return GlossaryDoc(entries=project.load_glossary())


async def _book_texts(project: Project) -> list[str]:
    """All block source text of the project's book, in reading order."""
    return await project.repo.book_texts()


@router.get("/projects/{slug}/glossary/counts")
async def glossary_counts(project: ProjectDep) -> CountsOut:
    """How many times each glossary term occurs in the book (whole word, case-insensitive)."""
    glossary = project.load_glossary()
    counts = count_occurrences(glossary, await _book_texts(project))
    return CountsOut(counts=counts)


@router.post("/projects/{slug}/glossary/recommend")
async def glossary_recommend(project: ProjectDep, state: StateDep) -> RefineOut:
    """Refine the glossary: add similar entries, refine existing notes, remove redundancies.

    For every existing glossary entry, the engine proposes additions (new similar terms that
    occur in the book), refinements (note only — translations are never touched), and
    removals (redundant entries). Each candidate carries its occurrence count. Nothing is
    added, changed, or removed: the caller chooses which to stage via ``PUT .../glossary``.
    409 ``job_running`` while an analysis runs (it rewrites the glossary).
    """
    if state.manager.is_analyzing(project):
        raise ApiError(
            409, "job_running", "an analysis is running: wait for it to end, then try again"
        )
    config = project.load_pipeline()
    engine = state.registry.get(config.engine.id).create()
    info = await project.repo.project_info()
    glossary = project.load_glossary()
    candidates = await refine_glossary(
        engine,
        glossary,
        await _book_texts(project),
        info.source_language or AUTO_LANGUAGE,
        config.target_language,
        model=config.engine.model,
        effort=config.engine.effort,
    )
    return RefineOut(
        candidates=[GlossaryRefineCandidate.model_validate(c.model_dump()) for c in candidates]
    )
