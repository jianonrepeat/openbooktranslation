"""Repository: LLM verification of review corrections."""

from __future__ import annotations

import hashlib

import pytest

from openbooktranslation.storage.errors import UnknownBlockError
from openbooktranslation.storage.repository import Repository


async def translate_done(repo: Repository, texts: dict[str, str]) -> int:
    job = (await repo.create_job({"engine": "fake"})).id
    await repo.mark_in_progress(list(texts), job)
    await repo.save_translations(texts, "fake", "m", job)
    return job


async def revise_async(repo: Repository, changes: dict[str, tuple[str, str]], job: int) -> None:
    await repo.revise_translations(changes, "fake", "m", job)


def h(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


async def test_save_verifications_guarded_by_text_hash(repo: Repository) -> None:
    await translate_done(repo, {"0000-00001": "Alpha", "0000-00002": "Beta"})
    job = (await repo.create_job({"engine": "fake"})).id
    await revise_async(repo, {"0000-00001": ("s", "Alpha"), "0000-00002": ("s", "Beta")}, job)

    # Wrong hashes -> nothing saved, both reported as changed.
    saved, changed = await repo.save_verifications(
        {
            "0000-00001": ("ok", "", "wrong-hash"),
            "0000-00002": ("flagged", "bad wording", "wrong-hash"),
        },
        "fake",
        "m",
    )
    assert saved == []
    assert changed == ["0000-00001", "0000-00002"]
    assert await repo.verifications_for(["0000-00001", "0000-00002"]) == {}


async def test_save_verifications_saves_ok_and_flagged(repo: Repository) -> None:
    await translate_done(repo, {"0000-00001": "Alpha", "0000-00002": "Beta"})
    job = (await repo.create_job({"engine": "fake"})).id
    await revise_async(repo, {"0000-00001": ("s", "Alpha"), "0000-00002": ("s", "Beta")}, job)

    saved, changed = await repo.save_verifications(
        {
            "0000-00001": ("ok", "", h("Alpha")),
            "0000-00002": ("flagged", "too literal", h("Beta")),
        },
        "fake",
        "m",
    )
    assert saved == ["0000-00001", "0000-00002"]
    assert changed == []

    by_block = await repo.verifications_for(["0000-00001", "0000-00002"])
    assert by_block["0000-00001"].verdict == "ok"
    assert by_block["0000-00001"].reason == ""
    assert by_block["0000-00001"].engine == "fake"
    assert by_block["0000-00001"].model == "m"
    assert by_block["0000-00001"].dismissed_at is None
    assert by_block["0000-00002"].verdict == "flagged"
    assert by_block["0000-00002"].reason == "too literal"
    assert by_block["0000-00002"].dismissed_at is None


async def test_save_verifications_replaces_previous_and_clears_dismissal(repo: Repository) -> None:
    await translate_done(repo, {"0000-00001": "Alpha"})
    job = (await repo.create_job({"engine": "fake"})).id
    await revise_async(repo, {"0000-00001": ("s", "Alpha")}, job)
    digest = h("Alpha")

    await repo.save_verifications({"0000-00001": ("flagged", "r", digest)}, "fake", "m")
    assert await repo.dismiss_verification("0000-00001") is True
    assert (await repo.verifications_for(["0000-00001"]))["0000-00001"].dismissed_at is not None

    saved, _ = await repo.save_verifications({"0000-00001": ("ok", "", digest)}, "fake", "m")
    assert saved == ["0000-00001"]
    assert (await repo.verifications_for(["0000-00001"]))["0000-00001"].dismissed_at is None


async def test_dismiss_and_undismiss_verification(repo: Repository) -> None:
    await translate_done(repo, {"0000-00001": "Alpha"})
    job = (await repo.create_job({"engine": "fake"})).id
    await revise_async(repo, {"0000-00001": ("s", "Alpha")}, job)
    digest = h("Alpha")
    await repo.save_verifications({"0000-00001": ("flagged", "r", digest)}, "fake", "m")

    assert await repo.dismiss_verification("0000-00001") is True
    assert await repo.dismiss_verification("0000-00001") is False  # already dismissed
    assert await repo.undismiss_verification("0000-00001") is True
    assert await repo.undismiss_verification("0000-00001") is False  # nothing to undo
    assert (await repo.verifications_for(["0000-00001"]))["0000-00001"].dismissed_at is None


async def test_dismiss_verification_unknown_block(repo: Repository) -> None:
    with pytest.raises(UnknownBlockError):
        await repo.dismiss_verification("9999-00000")


async def test_verifications_listing_filters_paginates_totals(repo: Repository) -> None:
    await translate_done(repo, {"0000-00001": "Alpha", "0000-00002": "Beta", "0001-00001": "Gamma"})
    job = (await repo.create_job({"engine": "fake"})).id
    await revise_async(
        repo,
        {
            "0000-00001": ("s", "Alpha"),
            "0000-00002": ("s", "Beta"),
            "0001-00001": ("s", "Gamma"),
        },
        job,
    )
    digests = {
        bid: h(t)
        for bid, t in {"0000-00001": "Alpha", "0000-00002": "Beta", "0001-00001": "Gamma"}.items()
    }

    await repo.save_verifications(
        {
            "0000-00001": ("flagged", "a", digests["0000-00001"]),
            "0000-00002": ("ok", "", digests["0000-00002"]),
            "0001-00001": ("flagged", "b", digests["0001-00001"]),
        },
        "fake",
        "m",
    )
    await repo.dismiss_verification("0000-00001")  # leaves one open flagged + one ok

    items, total = await repo.verifications("flagged", 0, 500)
    assert total == 1  # 0000-00001 dismissed, 0000-00002 is "ok"
    assert items[0]["block_id"] == "0001-00001"

    items, total = await repo.verifications("ok", 0, 500)
    assert total == 1
    assert items[0]["block_id"] == "0000-00002"


async def test_text_change_clears_verification(repo: Repository) -> None:
    await translate_done(repo, {"0000-00001": "Alpha"})
    job = (await repo.create_job({"engine": "fake"})).id
    await revise_async(repo, {"0000-00001": ("s", "Alpha")}, job)
    await repo.save_verifications({"0000-00001": ("flagged", "r", h("Alpha"))}, "fake", "m")

    # Editing the block changes its text -> verification goes.
    await repo.edit_translation("0000-00001", "Alpha edited")
    assert await repo.verifications_for(["0000-00001"]) == {}


async def test_verifiable_blocks_excludes_non_corrected_and_changed(repo: Repository) -> None:
    # 0000-00001: done + revision + unchanged text -> verifiable
    # 0000-00002: done, no revision -> not verifiable
    # 0001-00001: done + revision but text changed since -> not verifiable
    await translate_done(repo, {"0000-00001": "Alpha", "0000-00002": "Beta", "0001-00001": "Gamma"})
    job = (await repo.create_job({"engine": "fake"})).id
    await revise_async(
        repo,
        {"0000-00001": ("Alpha", "Alpha corrected"), "0001-00001": ("Gamma", "Gamma corrected")},
        job,
    )
    # Change 0001-00001's text after the revision.
    await repo.edit_translation("0001-00001", "Gamma changed")

    blocks = await repo.verifiable_blocks()
    assert [block.id for block, _ in blocks] == ["0000-00001"]
