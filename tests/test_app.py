"""End-to-end flows of the challenge-06 app, run headlessly (AppTest)."""
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from src import store

APP = Path(__file__).resolve().parent.parent / "app.py"


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_DB_PATH", str(tmp_path / "t.db"))


def open_app(user=None, page=None):
    at = AppTest.from_file(str(APP), default_timeout=120).run()
    assert not at.exception, at.exception
    if user:
        at.sidebar.selectbox[0].select(user).run()
    if page:
        at.sidebar.radio[0].set_value(page).run()
    assert not at.exception, at.exception
    return at


def btn(at, label):
    return [b for b in at.button if b.label == label][0]


def test_opens_on_the_queue_as_the_lawyer_without_password(db):
    at = open_app()
    assert at.sidebar.selectbox[0].value == "youssef"
    assert not [t for t in at.text_input if t.label == "Mot de passe"]
    assert "session.user" in [a["action"] for a in store.audit_trail()]
    # No code or raw variable names on the main page.
    page = " ".join(m.value for m in at.markdown)
    assert "missing_clause_count" not in page and ">=" not in page


def test_lawyer_records_a_finding_then_recalculates(db):
    at = open_app()
    btn(at, "✏️ Modification nécessaire").click().run()
    assert not at.exception, at.exception
    [rv] = store.queue_reviews("c06")
    assert rv["sample_id"] == "contract-review-1858" and rv["needs_change"] == 1
    assert rv["reviewer"] == "Youssef Kettani"
    btn(at, "🔁 Recalculer avec 1 constat(s)").click().run()
    assert not at.exception, at.exception
    assert any("recalculé avec **1**" in s.value for s in at.success)


def test_auditor_is_read_only_and_sees_the_journal(db):
    at = open_app("salma")
    assert not [b for b in at.button if b.label == "✏️ Modification nécessaire"]
    assert "🗂️ Journal" in at.sidebar.radio[0].options
    at.sidebar.radio[0].set_value("🗂️ Journal").run()
    assert not at.exception, at.exception


def test_contract_reject_gives_follow_ups(db):
    at = open_app(page="📄 Contrats analysés")
    [s for s in at.selectbox if s.label == "Contrat"][0].select("CTR-04").run()
    btn(at, "❌ Refuser en l'état").click().run()
    assert not at.exception, at.exception
    assert any("Direction M&A" in e.label for e in at.expander)
    ext = store.latest_extraction("CTR-04")
    assert store.get_review(ext["id"])["decision"] == "reject"


def test_assistant_quotes_or_refuses(db):
    at = open_app(page="💬 Assistant juridique")
    btn(at, "Qui peut signer un contrat de 500 000 MAD ?").click().run()
    assert not at.exception, at.exception
    text = " ".join(m.value for m in at.markdown)
    assert "directeur administratif et financier" in text


def test_reliability_page_shows_kpis(db):
    at = open_app(page="📊 Fiabilité du classement")
    text = " ".join(m.value for m in at.markdown)
    assert "64 %" in text and "34 %" in text
