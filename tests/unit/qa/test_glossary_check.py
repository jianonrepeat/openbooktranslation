"""QA check: glossary violations."""

from __future__ import annotations

from openbooktranslation.pipeline.glossary import GlossaryEntry
from openbooktranslation.qa import QAContext, QAInput
from openbooktranslation.qa.glossary import check_glossary

GLOSSARY = [
    GlossaryEntry(term="Mr. Fox", translation="Senhor Raposo"),
    GlossaryEntry(term="Grimwood", translation="Bosque Sombrio", note="a place"),
    GlossaryEntry(term="ent", translation="ent"),
    GlossaryEntry(term="Kept", translation=""),
]


def context(glossary: list[GlossaryEntry] = GLOSSARY) -> QAContext:
    return QAContext(target_language="pt-BR", source_language="en", glossary=glossary)


def item(source: str, translation: str) -> QAInput:
    return QAInput(block_id="0000-00007", source=source, translation=translation)


def test_rendering_present_passes() -> None:
    text = item("Mr. Fox walked into Grimwood.", "O Senhor Raposo entrou no Bosque Sombrio.")

    assert check_glossary(text, context()) == []


def test_missing_rendering_is_a_warning_per_term() -> None:
    text = item("Mr. Fox walked into Grimwood.", "O Sr. Raposa entrou no bosque.")

    findings = check_glossary(text, context())

    assert [f.check for f in findings] == ["glossary", "glossary"]
    assert {f.severity for f in findings} == {"warning"}
    assert findings[0].message == (
        "\u201cMr. Fox\u201d should be translated as \u201cSenhor Raposo\u201d."
    )
    assert findings[0].data == {"term": "Mr. Fox", "rendering": "Senhor Raposo"}
    assert findings[1].data["term"] == "Grimwood"


def test_matching_is_case_insensitive_and_ignores_placeholders() -> None:
    text = item("⟦1⟧GRIMWOOD⟦/1⟧ was dark.", "O ⟦1⟧bosque sombrio⟦/1⟧ era escuro.")

    assert check_glossary(text, context()) == []


def test_terms_match_whole_words_in_the_source() -> None:
    # "ent" occurs inside "went" and "entered", but not as a word.
    text = item("He went in and entered the hall.", "Ele foi e entrou no salão.")

    assert check_glossary(text, context()) == []


def test_terms_absent_from_the_source_are_not_checked() -> None:
    assert check_glossary(item("A quiet morning.", "Uma manhã tranquila."), context()) == []


def test_entries_without_a_rendering_are_ignored() -> None:
    assert check_glossary(item("Kept it.", "Guardou."), context()) == []


def test_nested_shorter_term_is_not_flagged_when_only_longer_appears() -> None:
    # "check-raising range" and "raising range" differ in meaning: the shorter
    # must not raise a "needs attention" finding when only the longer phrase
    # occurs in the source.
    glossary = [
        GlossaryEntry(term="raising range", translation="range de relance"),
        GlossaryEntry(term="check-raising range", translation="range de check-relance"),
    ]
    text = item(
        "My check-raising range is tight.",
        "Minha range de check-relance está apertada.",
    )
    assert check_glossary(text, context(glossary)) == []


def test_hyphenated_and_spaced_phrase_are_checked_independently() -> None:
    # "in position" and "in-position" differ in separator; neither matches
    # inside the other, so each is checked on its own occurrences.
    glossary = [
        GlossaryEntry(term="in position", translation="em posição"),
        GlossaryEntry(term="in-position", translation="em-position"),
    ]
    # Only "in position" appears: "in-position" is not flagged (absent).
    assert (
        check_glossary(item("He played in position.", "Ele jogou em posição."), context(glossary))
        == []
    )
    # Only "in-position" appears: "in position" is not flagged (absent).
    assert (
        check_glossary(item("He played in-position.", "Ele jogou em-position."), context(glossary))
        == []
    )


def test_singular_term_is_not_flagged_when_only_plural_appears() -> None:
    # Whole-word boundary protects "value bet" from matching inside
    # "value bets"; only the plural entry is checked.
    glossary = [
        GlossaryEntry(term="value bet", translation="aposta de valor"),
        GlossaryEntry(term="value bets", translation="apostas de valor"),
    ]
    assert (
        check_glossary(item("Two value bets.", "Duas apostas de valor."), context(glossary)) == []
    )
    assert check_glossary(item("A value bet.", "Uma aposta de valor."), context(glossary)) == []


def test_marginal_hand_singular_vs_plural() -> None:
    glossary = [
        GlossaryEntry(term="marginal hand", translation="mão marginal"),
        GlossaryEntry(term="marginal hands", translation="mãos marginais"),
    ]
    assert check_glossary(item("A marginal hand.", "Uma mão marginal."), context(glossary)) == []
    assert check_glossary(item("Marginal hands.", "Mãos marginais."), context(glossary)) == []


def test_short_term_contained_in_longer_is_not_flagged() -> None:
    # "raise" nests inside "check-raise" but means something different; only
    # the longer term is checked when that's what appears in the source.
    glossary = [
        GlossaryEntry(term="raise", translation="aposta"),
        GlossaryEntry(term="check-raise", translation="check-aposta"),
    ]
    assert (
        check_glossary(item("A check-raise bluff.", "Um blefe de check-aposta."), context(glossary))
        == []
    )


def test_empty_glossary() -> None:
    assert check_glossary(item("Mr. Fox", "Sr. Raposa"), context([])) == []


def test_a_leading_article_of_the_rendering_is_not_required() -> None:
    glossary = [GlossaryEntry(term="Anderer", translation="El Otro")]
    ctx = QAContext(target_language="es", source_language="en", glossary=glossary)

    assert check_glossary(item("He spoke to the Anderer.", "Habló al Otro."), ctx) == []
    missing = check_glossary(item("He spoke to the Anderer.", "Habló al extranjero."), ctx)
    assert [f.data["rendering"] for f in missing] == ["El Otro"]


def test_only_names_places_and_the_users_entries_are_enforced() -> None:
    glossary = [
        GlossaryEntry(term="Anna", translation="Ana", kind="name", source="analyze"),
        GlossaryEntry(term="Burg", translation="Castelo", kind="place", source="analyze"),
        GlossaryEntry(term="Helm", translation="elmo", kind="term", source="analyze"),
        GlossaryEntry(term="Ross", translation="cavalo", kind=None, source="analyze"),
        GlossaryEntry(term="Mutter", translation="mãe", kind="term", source="user"),
        GlossaryEntry(term="Vater", translation="pai", kind=None, source="user"),
    ]
    text = item("Anna, Burg, Helm, Ross, Mutter, Vater.", "Nada disso.")

    findings = check_glossary(text, context(glossary))

    assert [f.data["term"] for f in findings] == ["Anna", "Burg", "Mutter", "Vater"]
