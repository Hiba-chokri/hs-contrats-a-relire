"""Contract control: clause check, grounded summary and its verification."""
import pytest

from src import auth, contracts, followup, store

CTRS = {c.contract_id: c for c in contracts.load_contracts()}
CHECKLIST = contracts.load_checklist()


@pytest.mark.parametrize("cid", list(CTRS))
def test_finds_exactly_the_planted_problems(cid):
    c = CTRS[cid]
    assert {d.kind for d in contracts.check_contract(c, CHECKLIST)} == set(c.ground_truth)


@pytest.mark.parametrize("cid", list(CTRS))
def test_every_summary_sentence_is_backed_by_the_contract(cid):
    c = CTRS[cid]
    assert contracts.verify_summary(c, contracts.summarize(c)) == []


def test_an_invented_number_or_quote_is_caught():
    c = CTRS["CTR-01"]
    lines = contracts.summarize(c)
    pay = next(ln for ln in lines if ln.topic == "payment")
    pay.text = "Paiement des factures à 30 jours."          # 60 in the contract
    lines.append(contracts.SummaryLine("Pénalité de 5 % par jour.", "found",
                                       "penalties", "Art. 4", "texte inventé"))
    lines.append(contracts.SummaryLine("❌ Aucune clause « Confidentialité » trouvée.",
                                       "absent", "confidentiality"))   # it exists
    assert len(contracts.verify_summary(c, lines)) == 3


def test_flags_quote_their_clause():
    flags = contracts.check_contract(CTRS["CTR-02"], CHECKLIST)
    pay = next(f for f in flags if f.kind == "payment_terms_too_long")
    assert pay.ref == "Art. 3" and pay.delta == 30 and "payables à 90 jours" in pay.message


def test_unclear_value_is_shown_as_uncertain_not_guessed():
    f = contracts.read_contract(CTRS["CTR-03"])["liability"]
    assert f.status == "unclear" and f.value is None


def test_changing_the_checklist_changes_the_control():
    strict = CHECKLIST.model_copy(update={"max_payment_days": 45})
    assert {d.kind for d in contracts.check_contract(CTRS["CTR-01"], strict)} == {
        "payment_terms_too_long"}


def test_change_of_control_alerts_m_and_a():
    c = CTRS["CTR-04"]
    flags = [vars(d) for d in contracts.check_contract(c, CHECKLIST)]
    teams = [f.team for f in followup.contract_followups(
        c, flags, {"decision": "reject", "reviewer": "Y.", "comment": ""}, CHECKLIST)]
    assert teams == ["Contrepartie — Oasis Boissons SARL", "Direction M&A / Corporate"]


def test_only_legal_can_review_contracts(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_DB_PATH", str(tmp_path / "t.db"))
    import json
    store.init_db()
    import secrets
    pw = {u["username"]: secrets.token_urlsafe(12)   # throwaway test passwords
          for u in json.loads(auth.DEMO_USERS_FILE.read_text())["users"]}
    auth.seed_demo_users(passwords=pw)
    ext_id = contracts.process_contract(CTRS["CTR-02"], CHECKLIST)
    assert store.latest_extraction("CTR-02")["doc_type"] == "contract"
    with pytest.raises(auth.AccessDenied):
        store.record_review(ext_id, "reject", user=auth.authenticate("amina", pw["amina"]))
    store.record_review(ext_id, "reject", user=auth.authenticate("youssef", pw["youssef"]))
    assert store.get_review(ext_id)["reviewer"] == "Youssef Kettani"
