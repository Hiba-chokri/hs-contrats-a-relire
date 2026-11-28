"""Internal assistant: quotes the documents, refuses without a source,
respects document access, logs questions and escalations."""
from src import policy_bot as bot

SECTIONS = bot.load_sections()


def test_labelled_questions():
    r = bot.evaluate()
    assert r["correct"] == r["questions"] and r["refused"] == r["should_refuse"]


def test_answer_is_quoted_word_for_word_with_its_source():
    a = bot.ask("Qui peut signer un contrat de 500 000 MAD ?", "finance", SECTIONS)
    assert a.answered and a.section.title == "Qui peut signer"
    assert all(q in a.section.text for q in a.quotes)          # nothing generated
    assert "1 000 000 MAD" in " ".join(a.quotes) or "100 000" in " ".join(a.quotes)
    assert "Juridique" in a.section.source and "v2026.1" in a.section.source


def test_refuses_when_not_in_documents():
    a = bot.ask("Quel est le menu de la cantine ?", "finance", SECTIONS)
    assert not a.answered and a.quotes == [] and a.confidence == "aucune"


def test_confidential_document_never_reaches_other_roles():
    q = "Quel est le pourcentage de la prime annuelle des cadres ?"
    assert bot.ask(q, "rh", SECTIONS).answered
    for role in ("finance", "juridique", "auditor", "admin"):
        a = bot.ask(q, role, SECTIONS)
        assert not a.answered and not any("primes" in s for s in a.sources)


def test_unanswered_question_goes_to_the_owning_team():
    a = bot.ask("Comment changer la langue du clavier sur mon ordinateur ?", "rh", SECTIONS)
    assert a.owner in bot.teams(SECTIONS)
