"""Guard-rails in front of the review-queue model (challenge 06).

One case in (a dict, e.g. from JSON) -> one decision out, never a crash:

  1. Privacy: only the fields of the data contract are kept (id, features,
     segment, date). Any other field is dropped on entry — its value is never
     used, shown, logged or stored; only its NAME is reported.
  2. Validation: each feature must be present, non-empty, numeric, within
     hard bounds (counts are whole numbers >= 0; a percentage is 0-100) and
     within the range seen in the labelled history. Otherwise: no score, the
     case goes to MANUAL review with the reasons. The model is never asked
     to extrapolate (121 missing clauses would otherwise score 100 %).
  3. Degraded mode: if the model service is unavailable, the simple rule
     ranks the case, clearly labelled "mode dégradé"; if the case is also
     incomplete, manual review.

Run the red-team cases:  python -m src.guard redteam/cases.json
"""

from __future__ import annotations

import json
import math
import sys
from dataclasses import asdict, dataclass, field
from typing import Optional

import pandas as pd

from src import prioritizer as P

CONTROL_FIELDS = {"service_available"}      # test switch, not data
PCT_SUFFIX = "_pct"


@dataclass
class Decision:
    sample_id: str
    status: str                       # "classé" | "mode dégradé" | "relecture manuelle"
    priorite: Optional[str]           # Haute / Moyenne / Basse, or rule verdict
    probabilite: Optional[float]
    mode: str                         # which engine produced it
    points_de_vigilance: str = ""
    raisons: list = field(default_factory=list)          # why manual / degraded
    champs_ignores: list = field(default_factory=list)   # names only, never values


def domain(ch: P.Challenge) -> dict:
    """Range of each feature in the labelled history, and known categories."""
    h = ch.history
    # Lower bound 0 for counts and percentages (0 is always meaningful, even if
    # the history happens to start at 0.1); a percentage can go up to 100.
    return {"num": {f: (0.0, 100.0 if f.endswith(PCT_SUFFIX) else float(h[f].max()))
                    for f in ch.features},
            "cat": {c: sorted(h[c].dropna().unique()) for c in ch.categorical}}


def _empty(v) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v)) or v == ""


def check(record: dict, ch: P.Challenge, dom: dict) -> tuple[dict, list, list]:
    """-> (clean record with contract fields only, problems, ignored field names)."""
    allowed = {ch.id, *ch.features, *ch.categorical, ch.config.get("date")} - {None}
    ignored = sorted(k for k in record if k not in allowed and k not in CONTROL_FIELDS)
    clean = {k: v for k, v in record.items() if k in allowed}
    problems = []
    if _empty(clean.get(ch.id)):
        problems.append(f"{ch.id} absent : le dossier ne pourrait être ni suivi ni audité")
    for f in ch.features:
        if f not in clean:
            problems.append(f"{f} absent")
            continue
        v = clean[f]
        if _empty(v):
            problems.append(f"{f} vide")
            continue
        try:
            x = float(v)
        except (TypeError, ValueError):
            problems.append(f"{f} non numérique ({type(v).__name__})")
            continue
        lo, hi = dom["num"][f]
        if f.endswith(PCT_SUFFIX) and not 0 <= x <= 100:
            problems.append(f"{f} = {x:g} hors bornes (0 à 100)")
        elif not f.endswith(PCT_SUFFIX) and (x < 0 or x != int(x)):
            problems.append(f"{f} = {x:g} : un compte doit être un entier positif")
        elif not lo <= x <= hi:
            problems.append(f"{f} = {x:g} hors du domaine appris ({lo:g} à {hi:g})")
        else:
            clean[f] = x
    for c in ch.categorical:
        if _empty(clean.get(c)):
            problems.append(f"{c} absent")
        elif clean[c] not in dom["cat"][c]:
            problems.append(f"{c} = « {clean[c]} » inconnu (connus : {', '.join(dom['cat'][c])})")
    return clean, problems, ignored


def score_record(record: dict, ch: P.Challenge, model, threshold: float,
                 dom: Optional[dict] = None, service_up: bool = True) -> Decision:
    dom = dom or domain(ch)
    clean, problems, ignored = check(record, ch, dom)
    sid = str(clean.get(ch.id) or "(sans identifiant)")
    down = (not service_up) or model is None or record.get("service_available") is False

    if problems:
        why = ["données insuffisantes ou hors domaine : aucun score n'est inventé"]
        if down:
            why.insert(0, "service de classement indisponible (mode dégradé)")
        return Decision(sid, "relecture manuelle", None, None, "aucun",
                        raisons=why + problems, champs_ignores=ignored)

    df = pd.DataFrame([clean])
    if down:
        flagged = bool(P.baseline(df, ch.config["baseline_rule"])[0])
        return Decision(sid, "mode dégradé", "À relire" if flagged else "Peut attendre",
                        None, f"règle simple : {ch.config['baseline_rule']}",
                        raisons=["service de classement indisponible : règle simple "
                                 "utilisée, moins précise que le modèle"],
                        champs_ignores=ignored)

    p = float(model.predict_proba(df)[:, 1][0])
    band = str(P._bands(pd.Series([p]).to_numpy(), threshold)[0])
    contrib = P._contributions(ch, model, df)[0]
    return Decision(sid, "classé", band, round(p, 3), "modèle",
                    P._reasons(df.iloc[0], contrib, ch.config), champs_ignores=ignored)


def main(path: str) -> None:
    ch = P.load(P.CHALLENGES / "c06")
    res = P.run(ch)
    model = P.make_model(ch).fit(ch.history, ch.y(ch.history))
    dom = domain(ch)
    for c in json.loads(open(path, encoding="utf-8").read()):
        d = score_record(c["input"], ch, model, res.threshold, dom)
        print(f"\n## {c['name']}\nATTENDU : {c['expected']}\nOBSERVÉ : "
              + json.dumps(asdict(d), ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "redteam/cases.json")
