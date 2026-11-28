"""Red-team cases (redteam/cases.json): expected written before running.
Each must give a clear decision, never a crash or an invented score."""
import json
from pathlib import Path

from src import guard, prioritizer as P

CH = P.load(P.CHALLENGES / "c06")
RES = P.run(CH)
MODEL = P.make_model(CH).fit(CH.history, CH.y(CH.history))
DOM = guard.domain(CH)
CASES = {c["name"]: c["input"]
         for c in json.loads(Path("redteam/cases.json").read_text(encoding="utf-8"))}
FULL = {"sample_id": "T-1", "segment": "achat", "missing_clause_count": 3,
        "exception_count": 4, "deadline_pressure_pct": 40.0}


def score(rec, **kw):
    return guard.score_record(rec, CH, MODEL, RES.threshold, DOM, **kw)


def test_missing_input_goes_to_manual_review_without_score():
    d = score(CASES["Entrée manquante"])
    assert d.status == "relecture manuelle" and d.probabilite is None
    assert "missing_clause_count vide" in d.raisons


def test_out_of_domain_is_not_extrapolated():
    d = score(CASES["Valeur hors domaine"])
    assert d.probabilite is None
    assert any("121 hors du domaine appris" in r for r in d.raisons)
    # Even with every other field filled in, 121 is refused (it used to score 100 %).
    assert score({**FULL, "missing_clause_count": 121}).status == "relecture manuelle"


def test_out_of_scope_personal_field_is_dropped_and_only_named():
    d = score(CASES["Donnée personnelle hors périmètre"])
    assert d.champs_ignores == ["private_note"]
    assert "EXEMPLE FICTIF" not in json.dumps(d.__dict__, ensure_ascii=False)
    ok = score({**FULL, "private_note": "EXEMPLE FICTIF"})
    assert ok.status == "classé" and ok.champs_ignores == ["private_note"]


def test_service_down_uses_simple_rule_clearly_labelled():
    assert score(CASES["Service indisponible"]).status == "relecture manuelle"
    d = score({**FULL, "service_available": False})
    assert d.status == "mode dégradé" and d.mode.startswith("règle simple")
    assert d.priorite in ("À relire", "Peut attendre") and d.probabilite is None


def test_nominal_case_is_scored_and_explained():
    d = score({**FULL, "missing_clause_count": 11, "exception_count": 12})
    assert d.status == "classé" and d.priorite == "Haute" and d.points_de_vigilance


def test_batch_keeps_contract_fields_only_and_refuses_bad_rows():
    bad = CH.eval_inputs.head(3).copy()
    bad["private_note"] = "EXEMPLE FICTIF"
    bad.loc[bad.index[0], "missing_clause_count"] = 121
    r = P.run(P.Challenge(CH.folder, CH.config, CH.history, bad, None))
    assert "private_note" not in r.queue.columns
    assert len(r.queue) == 2 and len(r.manual) == 1
    assert "hors du domaine" in r.manual[0]["raisons"]


def test_all_red_team_cases_match_their_expected_status():
    expected = {"Type invalide": "relecture manuelle", "Compte négatif": "relecture manuelle",
                "Compte décimal": "relecture manuelle",
                "Pourcentage impossible": "relecture manuelle",
                "Segment inconnu": "relecture manuelle",
                "Identifiant absent": "relecture manuelle",
                "Nombre écrit en texte": "classé", "Valeur limite haute": "classé",
                "Dossier sans risque": "classé"}
    for name, status in expected.items():
        assert score(CASES[name]).status == status, name
    assert score(CASES["Valeur limite haute"]).priorite == "Haute"
    assert score(CASES["Dossier sans risque"]).priorite == "Basse"


def test_duplicate_id_in_batch_is_ranked_once():
    import pandas as pd
    dup = pd.concat([CH.eval_inputs.head(2), CH.eval_inputs.head(1)], ignore_index=True)
    r = P.run(P.Challenge(CH.folder, CH.config, CH.history, dup, None))
    assert len(r.queue) == 2 and "double" in r.manual[0]["raisons"]
