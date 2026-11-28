"""Expense control, follow-ups, hand-overs and decision times."""
import pytest

from eval import detection_scores, load_sets
from src import expenses, followup, store
from src.assistant import SetContext
from src.reconciliation import count_checks

REPORTS = {r.report_id: r for r in expenses.load_reports()}
POLICY = expenses.load_policy()
SETS = {s.set_id: s for s in load_sets()}


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("HS_DB_PATH", str(tmp_path / "t.db"))
    store.init_db()


# --- the expense control ---------------------------------------------------

@pytest.mark.parametrize("rid", list(REPORTS))
def test_policy_check_finds_exactly_the_planted_problems(rid):
    r = REPORTS[rid]
    assert {d.kind for d in expenses.check_expense(r, POLICY)} == set(r.ground_truth)


# Reimbursable amounts worked out by hand from the fixtures.
@pytest.mark.parametrize("rid,expected", [
    ("NDF-01", 3150.0),            # clean
    ("NDF-02", 3950.0 - 500 - 380),  # hotel excess + dinner without receipt
    ("NDF-03", 3180.0 - 400 - 450),  # meal excess + alcohol
    ("NDF-04", 2010.0 - 160 - 180),  # duplicate + outside mission (total is the lines')
])
def test_reimbursable(rid, expected):
    r = REPORTS[rid]
    assert expenses.reimbursable(r, expenses.check_expense(r, POLICY))["reimbursable"] == expected


def test_changing_the_reference_changes_the_control():
    strict = POLICY.model_copy(update={"meal_cap_per_person": 150})
    kinds = {d.kind for d in expenses.check_expense(REPORTS["NDF-01"], strict)}
    assert kinds == {"meal_over_cap"}       # 420 MAD for 2 people > 300


def test_expense_goes_through_the_same_store(db):
    ext_id = expenses.process_report(REPORTS["NDF-02"], POLICY)
    ext = store.latest_extraction("NDF-02")
    assert ext["id"] == ext_id and ext["doc_type"] == "expense_report"
    assert {f["kind"] for f in store.get_discrepancies(ext_id)} == {"hotel_over_cap",
                                                                     "missing_receipt"}
    actions = [a["action"] for a in store.audit_trail("NDF-02")]
    assert actions == ["extraction", "policy_check:2026.1", "awaiting_human_review"]


def test_detection_scores_both_controls():
    assert all(s["exact"] == s["cases"] for s in detection_scores())


# --- follow-ups and hand-overs ---------------------------------------------

def _invoice_ctx(set_id, decision, comment=""):
    ds = SETS[set_id]
    ext_id = store.process_docset(ds)
    store.record_review(ext_id, decision, "Amina B.", comment, seconds_to_decision=30)
    return SetContext(ds, store.latest_extraction(set_id), store.get_discrepancies(ext_id),
                      store.get_review(ext_id), [])


def test_rejected_price_mismatch_goes_to_supplier_and_buyer(db):
    c = _invoice_ctx("02", "reject")
    teams = [f.team for f in followup.invoice_followups(c, c.review)]
    assert teams == ["Fournisseur — Savonnerie Atlas", "Achats — acheteur du dossier"]
    supplier = followup.invoice_followups(c, c.review)[0]
    assert "720,00 MAD TTC" in supplier.body and "avoir" in supplier.body


def test_approved_invoice_goes_to_treasury_with_due_date(db):
    c = _invoice_ctx("01", "approve")
    [fu] = followup.invoice_followups(c, c.review)
    assert fu.team == "Trésorerie" and "11/01/2027" in fu.body   # 12/11 + 60 days


def test_handoff_is_audited_and_needs_a_decision(db):
    ds = SETS["03"]
    ext_id = store.process_docset(ds)
    with pytest.raises(ValueError):
        store.record_handoff(ext_id, "Amina B.", "Trésorerie", "x")   # no decision yet
    store.record_review(ext_id, "reject", "Amina B.", seconds_to_decision=12.3)
    store.record_handoff(ext_id, "Amina B.", "Réception / entrepôt", "Quantités reçues")
    assert store.handoffs(ext_id)[0]["team"] == "Réception / entrepôt"
    assert store.decision_times() == [12.3]


def test_expense_followups(db):
    r = REPORTS["NDF-03"]
    flags = [vars(d) for d in expenses.check_expense(r, POLICY)]
    refund = expenses.reimbursable(r, flags)
    rej = followup.expense_followups(r, flags, {"decision": "reject", "reviewer": "R.",
                                                "comment": ""}, refund)
    assert rej[0].team == "Collaborateur — Nadia Chraibi" and "2 330,00 MAD" in rej[0].body
    ok = followup.expense_followups(r, flags, {"decision": "approve", "reviewer": "R.",
                                               "comment": "Dîner validé par la DG"}, refund)
    assert ok[0].team == "Paie / Trésorerie" and "Dîner validé par la DG" in ok[0].body


def test_count_checks():
    assert count_checks(SETS["01"]) == 18
    assert expenses.count_checks(REPORTS["NDF-01"]) == 4 * 6 + 2 + 2 + 2
