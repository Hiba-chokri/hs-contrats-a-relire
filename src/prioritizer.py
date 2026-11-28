"""Rank a review queue from a labelled history — challenges 05 and 06.

    labelled history -> model (logistic regression: simple, explainable; it
                        beat gradient boosting and random forest on ch. 06)
                     -> decision threshold chosen to maximise macro F1 in
                        cross-validation on the history only
    evaluation inputs -> probability + yes/no + priority band + points de
                         vigilance (what pushes this case up), ranked

Validation, since the evaluation labels are not given:
  - 5-fold cross-validation on the history (macro F1);
  - a TIME hold-out: train on the earlier dates, test on the latest ones —
    the evaluation set is later in time, so this is the honest estimate;
  - always next to a simple-rule baseline, so the model has to earn its place.

No automatic legal (or purchasing) opinion: the output is an ORDER of review
with reasons; the expert reads and decides.

Everything is driven by `config.json` in the challenge folder (columns,
positive label, reason wording, baseline rule), so challenge 05 is the same
code with another folder. Offline, free (scikit-learn).

Run:  python -m src.prioritizer data/challenges/c06
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import confusion_matrix, f1_score
from sklearn.model_selection import StratifiedKFold, cross_val_predict
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

ROOT = Path(__file__).resolve().parent.parent
CHALLENGES = ROOT / "data" / "challenges"
OUTPUTS = ROOT / "outputs"
HOLDOUT_SHARE = 0.2          # latest 20% of dates = the time hold-out


@dataclass
class Challenge:
    folder: Path
    config: dict
    history: pd.DataFrame
    eval_inputs: pd.DataFrame
    eval_labels: Optional[pd.DataFrame]     # not given for challenge 06

    @property
    def features(self) -> list[str]:
        return self.config["features"]

    @property
    def categorical(self) -> list[str]:
        return self.config.get("categorical", [])

    @property
    def label(self) -> str:
        return self.config["label"]

    @property
    def id(self) -> str:
        return self.config["id"]

    def y(self, df: pd.DataFrame) -> np.ndarray:
        pos = self.config.get("positive", 1)
        return (df[self.label] == pos).astype(int).to_numpy()


def load(folder) -> Challenge:
    folder = Path(folder)
    cfg = json.loads((folder / "config.json").read_text(encoding="utf-8"))
    f = cfg["files"]
    labels = folder / f["eval_labels"] if f.get("eval_labels") else None
    ch = Challenge(folder, cfg, pd.read_csv(folder / f["history"]),
                   pd.read_csv(folder / f["eval_inputs"]),
                   pd.read_csv(labels) if labels and labels.exists() else None)
    cols = [ch.id, *ch.features, *ch.categorical]
    missing = [c for c in cols + [ch.label] if c not in ch.history.columns]
    missing += [c for c in cols if c not in ch.eval_inputs.columns]
    if missing:
        raise ValueError(f"missing columns {sorted(set(missing))} — adjust config.json")
    return ch


def baseline(df: pd.DataFrame, rule: str) -> np.ndarray:
    """The simple-rule comparison (what a team could do without a model)."""
    return df.eval(rule).astype(int).to_numpy()


def make_model(ch: Challenge):
    pre = ColumnTransformer(
        [("num", StandardScaler(), ch.features)]
        + ([("cat", OneHotEncoder(handle_unknown="ignore"), ch.categorical)]
           if ch.categorical else []))
    return make_pipeline(pre, LogisticRegression(max_iter=2000))


@dataclass
class Result:
    threshold: float
    cv_macro_f1: float
    cv_baseline_f1: float
    time_macro_f1: Optional[float]           # latest dates of the history
    time_baseline_f1: Optional[float]
    time_split: Optional[str]                # first date of the hold-out
    eval_macro_f1: Optional[float]
    eval_baseline_f1: Optional[float]
    confusion: Optional[list]                # [[tn, fp], [fn, tp]] (time hold-out)
    queue: pd.DataFrame                      # ranked evaluation inputs
    weights: dict                            # coefficient per (encoded) feature
    band_stats: list                         # per priority: cases, share that needed changes
    n_extra: int = 0                         # reviewers' labels added to the history
    manual: list = None                      # evaluation rows refused by the guard
    first_third: dict = None                 # share of risky cases in the first third


BANDS = ("Haute", "Moyenne", "Basse")


def _bands(proba, threshold) -> np.ndarray:
    return np.select([proba >= max(threshold, 0.7), proba >= threshold],
                     ["Haute", "Moyenne"], "Basse")


def _best_threshold(y, proba) -> tuple[float, float]:
    grid = np.round(np.arange(0.20, 0.81, 0.01), 2)
    scores = [f1_score(y, (proba >= t).astype(int), average="macro") for t in grid]
    i = int(np.argmax(scores))
    return float(grid[i]), float(scores[i])


def _contributions(ch: Challenge, model, df: pd.DataFrame) -> list[dict]:
    """Per case: how much each input pushes the score up (log-odds)."""
    pre, lr = model[0], model[1]
    coef = lr.coef_[0]
    z = pre.named_transformers_["num"].transform(df[ch.features])
    out = [dict(zip(ch.features, row)) for row in z * coef[:len(ch.features)]]
    if ch.categorical:
        enc = pre.named_transformers_["cat"]
        k = len(ch.features)
        for col, cats in zip(ch.categorical, enc.categories_):
            w = dict(zip(cats, coef[k:k + len(cats)]))
            mean = float(np.mean(list(w.values())))
            for d, v in zip(out, df[col]):
                d[col] = w.get(v, mean) - mean        # relative to an average segment
            k += len(cats)
    return out


def _reasons(row, contrib: dict, cfg: dict, top: int = 2) -> str:
    pos = sorted(((v, f) for f, v in contrib.items() if v > 0.15), reverse=True)[:top]
    return " ; ".join(cfg["reasons_fr"][f].format(v=row[f]) for _, f in pos) or "—"


def _weights(ch: Challenge, model) -> dict:
    pre, lr = model[0], model[1]
    names = list(ch.features)
    if ch.categorical:
        for col, cats in zip(ch.categorical, pre.named_transformers_["cat"].categories_):
            names += [f"{col}={c}" for c in cats]
    return dict(zip(names, lr.coef_[0].round(3)))


def extra_labels(ch: Challenge, decisions: dict) -> pd.DataFrame:
    """Evaluation cases a reviewer has decided, turned into labelled rows:
    {sample_id: True if changes were needed}."""
    ev = ch.eval_inputs[ch.eval_inputs[ch.id].isin(decisions)].copy()
    ev[ch.label] = [ch.config.get("positive", 1) if decisions[i]
                    else ch.config.get("negative", 0) for i in ev[ch.id]]
    return ev


def run(ch: Challenge, extra: Optional[pd.DataFrame] = None) -> Result:
    """`extra`: reviewers' decisions on evaluation cases, added to the history
    (the feedback loop). They never enter the time hold-out, which stays the
    original labelled data."""
    original = ch.history
    X = pd.concat([original, extra], ignore_index=True) if extra is not None and len(extra) else original
    y = ch.y(X)
    rule = ch.config["baseline_rule"]

    # 1. Threshold + cross-validated score, on the history only.
    cv = StratifiedKFold(5, shuffle=True, random_state=0)
    oof = cross_val_predict(make_model(ch), X, y, cv=cv, method="predict_proba")[:, 1]
    threshold, cv_f1 = _best_threshold(y, oof)
    cv_base = f1_score(y, baseline(X, rule), average="macro")

    # 2. Time hold-out: train on earlier dates, test on the latest ones.
    t_f1 = t_base = split = conf = first_third = None
    bands = []
    date = ch.config.get("date")
    if date:
        dates = sorted(original[date].unique())
        split = dates[int(len(dates) * (1 - HOLDOUT_SHARE))]
        old, new = original[original[date] < split], original[original[date] >= split]
        m = make_model(ch).fit(old, ch.y(old))
        proba = m.predict_proba(new)[:, 1]
        pred = (proba >= threshold).astype(int)
        t_f1 = f1_score(ch.y(new), pred, average="macro")
        t_base = f1_score(ch.y(new), baseline(new, rule), average="macro")
        conf = confusion_matrix(ch.y(new), pred).tolist()
        # How reliable is each priority level? (cases the model had never seen)
        b, yt = _bands(proba, threshold), ch.y(new)
        # Business KPI: share of the contracts that needed changes found in the
        # first third of the queue — ranked by the model vs in arrival order.
        k3, tot = len(new) // 3, max(int(yt.sum()), 1)
        arrival = yt[np.argsort(new[date].to_numpy(), kind="stable")][:k3].sum() / tot
        ranked = yt[np.argsort(-proba, kind="stable")][:k3].sum() / tot
        first_third = {"cases": len(new), "needing_changes": int(yt.sum()),
                       "arrival": float(arrival), "model": float(ranked)}
        bands = [{"band": k, "cases": int((b == k).sum()),
                  "needed_changes": float(yt[b == k].mean()) if (b == k).any() else None}
                 for k in BANDS]

    # 3. Final model on the whole history, applied to the evaluation inputs.
    model = make_model(ch).fit(X, y)
    # Same guard-rails as for a single case (src/guard.py): only contract
    # fields are kept (privacy), and incomplete / out-of-domain rows are not
    # scored — they go to a manual-review list with their reasons.
    from src import guard
    dom = guard.domain(ch)
    keep, manual, seen = [], [], set()
    for rec in ch.eval_inputs.to_dict("records"):
        clean, problems, _ = guard.check(rec, ch, dom)
        if rec.get(ch.id) in seen:
            problems = problems + ["identifiant en double dans le fichier : seule la "
                                   "première ligne est classée"]
        seen.add(rec.get(ch.id))
        (manual.append({ch.id: rec.get(ch.id), "raisons": " ; ".join(problems)})
         if problems else keep.append(clean))
    ev = pd.DataFrame(keep, columns=[c for c in ch.eval_inputs.columns
                                     if c in {ch.id, *ch.features, *ch.categorical,
                                              ch.config.get("date")}])
    ev["probabilite"] = model.predict_proba(ev)[:, 1]
    ev["prediction"] = np.where(ev["probabilite"] >= threshold,
                                ch.config.get("positive", 1), ch.config.get("negative", 0))
    ev["a_relire"] = (ev["probabilite"] >= threshold).astype(int)
    ev["points_de_vigilance"] = [_reasons(row, c, ch.config) for (_, row), c
                                 in zip(ev.iterrows(), _contributions(ch, model, ev))]
    ev["priorite"] = _bands(ev["probabilite"].to_numpy(), threshold)
    ev = ev.sort_values("probabilite", ascending=False).reset_index(drop=True)
    ev.insert(0, "rang", range(1, len(ev) + 1))

    e_f1 = e_base = None
    if ch.eval_labels is not None:
        m = ev.merge(ch.eval_labels, on=ch.id)
        e_f1 = f1_score(ch.y(m), m["a_relire"], average="macro")
        e_base = f1_score(ch.y(m), baseline(m, rule), average="macro")
    return Result(threshold, cv_f1, cv_base, t_f1, t_base, split, e_f1, e_base, conf,
                  ev, _weights(ch, model), bands, len(X) - len(original), manual,
                  first_third)


def export(ch: Challenge, res: Result) -> tuple[Path, Path]:
    """The deliverables: the ranked list with points of vigilance, and the
    plain predictions (one row per evaluation sample)."""
    OUTPUTS.mkdir(exist_ok=True)
    name = ch.folder.name
    ranked = OUTPUTS / f"{name}_liste_a_relire.csv"
    cols = ["rang", ch.id, "priorite", "probabilite", "points_de_vigilance",
            *ch.categorical, *ch.features]
    res.queue[cols].round({"probabilite": 3}).to_csv(ranked, index=False)
    preds = OUTPUTS / f"{name}_predictions.csv"
    (res.queue.sort_values(ch.id)[[ch.id, "prediction", "probabilite"]]
     .rename(columns={"prediction": ch.label}).round({"probabilite": 3})
     .to_csv(preds, index=False))
    return ranked, preds


def main(folder: str) -> None:
    ch = load(folder)
    res = run(ch)
    print(ch.config["challenge"] + ("  [PLACEHOLDER DATA]" if ch.config.get("placeholder") else ""))
    print(f"  history {len(ch.history)} rows, evaluation {len(ch.eval_inputs)} rows, "
          f"threshold {res.threshold:.2f}")
    print(f"  macro F1, cross-validation : model {res.cv_macro_f1:.3f} | "
          f"rule {res.cv_baseline_f1:.3f}")
    if res.time_macro_f1 is not None:
        print(f"  macro F1, time hold-out (from {res.time_split}): model "
              f"{res.time_macro_f1:.3f} | rule {res.time_baseline_f1:.3f}")
    if res.eval_macro_f1 is not None:
        print(f"  macro F1, evaluation set   : model {res.eval_macro_f1:.3f} | "
              f"rule {res.eval_baseline_f1:.3f}")
    print(f"  to review: {int(res.queue['a_relire'].sum())}/{len(res.queue)}")
    for b in res.band_stats:
        if b["cases"]:
            print(f"  {b['band']:8s}: {b['cases']:3d} recent cases, "
                  f"{b['needed_changes']:.0%} needed changes")
    print(f"  weights: {res.weights}")
    for p in export(ch, res):
        print(f"  -> {p}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else str(CHALLENGES / "c06"))
