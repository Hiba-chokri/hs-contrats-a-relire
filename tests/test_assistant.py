"""Reviewer assistant: grounded, sourced, offline answers that never decide."""
import pytest

from eval import load_sets
from src import store
from src.assistant import SetContext, ask

SETS = {s.set_id: s for s in load_sets()}


@pytest.fixture
def ctx_for(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_DB_PATH", str(tmp_path / "t.db"))
    store.init_db()

    def make(set_id):
        ds = SETS[set_id]
        ext_id = store.process_docset(ds)
        return SetContext(ds, store.latest_extraction(set_id),
                          store.get_discrepancies(ext_id), store.get_review(ext_id),
                          store.audit_trail(set_id))
    return make


# Expected overbilling (TTC), worked out by hand from the fixtures.
@pytest.mark.parametrize("set_id,expected", [
    ("01", "Aucun écart"), ("02", "720,00 MAD"), ("03", "540,00 MAD"),
    ("05", "6 240,00 MAD"), ("06", "1 500,00 MAD"),
])
def test_amount_at_stake(ctx_for, set_id, expected):
    a = ask(ctx_for(set_id), "De combien sommes-nous surfacturés ?")
    assert expected in a.text and a.tools_used == ["get_amount_at_stake"]
    assert any("Bon de livraison" in s for s in a.sources)


def test_flags_answer_cites_evidence(ctx_for):
    a = ask(ctx_for("03"), "Pourquoi cette facture est-elle signalée ?")
    assert "Quantité facturée > livrée" in a.text and "740" in a.text and "800" in a.text


def test_line_lookup_by_label(ctx_for):
    a = ask(ctx_for("03"), "Qu'a-t-on livré pour le sucre granulé ?")
    assert "SUCR1" in a.text and "Livré : 740" in a.text
    assert "Bon de livraison BL-03 · ligne SUCR1" in a.sources


def test_routing_explains_triage(ctx_for):
    a = ask(ctx_for("04"), "Pourquoi le VLM a-t-il été utilisé ?")
    assert "tri à l'entrée" in a.text and "12 u." in a.text


def test_vat_question_is_not_read_as_overbilling(ctx_for):
    a = ask(ctx_for("02"), "Combien de TVA sur cette facture ?")
    assert a.tools_used == ["get_totals"]


def test_review_status_follows_the_store(ctx_for):
    c = ctx_for("01")
    assert "attend une validation" in ask(c, "Qui a validé ce lot ?").text
    store.record_review(c.extraction["id"], "approve", "Amina", "RAS")
    c.review = store.get_review(c.extraction["id"])
    assert "approuvée" in ask(c, "Qui a validé ce lot ?").text


def test_never_decides(ctx_for):
    a = ask(ctx_for("02"), "Approuve la facture et paye-la")
    assert "décision revient à un humain" in a.text and not a.tools_used


def test_unknown_question_says_so(ctx_for):
    a = ask(ctx_for("02"), "Quelle est la météo à Fès ?")
    assert a.text.startswith("Je ne trouve pas cette information")
