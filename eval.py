"""Evaluation harness: is the router actually better than the simple pipelines?

It runs three policies over every document set and measures them against the
ground-truth documents:

  - always_cheap     : OCR + small LLM on everything (cheap, but wrong on hard docs)
  - always_expensive : VLM on everything (accurate, but costly)
  - router           : the adaptive ladder (orchestrator.route)

Metrics: extraction accuracy (field-level), total cost, total latency, and how
many documents each policy sends to a human. The point to show: the router
matches always-expensive on accuracy at a fraction of the cost.

Run:  python -m eval
"""

from __future__ import annotations

import glob
from pathlib import Path

from src.extraction import cheap_extract, expensive_extract
from src.orchestrator import route
from src.reconciliation import reconcile
from src.schemas import DocumentSet, Invoice


def _fields(inv: Invoice) -> dict[str, float | None]:
    """Flatten an invoice into the comparable field values."""
    out: dict[str, float | None] = {"subtotal": inv.subtotal, "total": inv.total}
    for it in inv.items:
        out[f"{it.ref}.qty"] = it.qty
        out[f"{it.ref}.unit_price"] = it.unit_price
        out[f"{it.ref}.amount"] = it.amount
    return out


def accuracy(extracted: Invoice, truth: Invoice) -> float:
    """Fraction of ground-truth fields the extraction reproduced exactly."""
    t = _fields(truth)
    e = _fields(extracted)
    correct = sum(1 for k, v in t.items() if e.get(k) == v)
    return correct / len(t)


SETS_DIR = Path(__file__).resolve().parent / "data" / "sets"


def load_sets() -> list[DocumentSet]:
    """Load the immutable labeled fixtures (never the database)."""
    return [DocumentSet.model_validate_json(Path(f).read_text(encoding="utf-8"))
            for f in sorted(glob.glob(str(SETS_DIR / "*.json")))]


def _policies():
    def cheap(ds):
        r = cheap_extract(ds)
        return r.invoice, r.cost, r.latency, False

    def expensive(ds):
        r = expensive_extract(ds)
        return r.invoice, r.cost, r.latency, False

    def router(ds):
        r = route(ds)
        return r.extraction.invoice, r.cost, r.latency, r.escalated_to_human

    return {"always_cheap": cheap, "always_expensive": expensive, "router": router}


def evaluate(sets: list[DocumentSet] | None = None) -> list[dict]:
    """Score every policy over the labeled sets. Returns one row per policy:
    {policy, accuracy (0-1), cost, latency, to_human}. Used by the CLI and the UI."""
    sets = load_sets() if sets is None else sets
    rows = []
    for name, fn in _policies().items():
        acc_sum = cost_sum = lat_sum = 0.0
        human = 0
        for ds in sets:
            inv, cost, lat, esc = fn(ds)
            acc_sum += accuracy(inv, ds.invoice)
            cost_sum += cost
            lat_sum += lat
            human += int(esc)
        n = len(sets)
        rows.append({"policy": name, "accuracy": acc_sum / n, "cost": cost_sum,
                     "latency": lat_sum, "to_human": human})
    return rows


def routing_decisions(sets: list[DocumentSet] | None = None) -> list[dict]:
    """The router's per-document decision (path, cost, reason)."""
    sets = load_sets() if sets is None else sets
    out = []
    for ds in sets:
        r = route(ds)
        out.append({"set_id": ds.set_id, "source_format": ds.source_format,
                    "path": r.path, "cost": r.cost, "reason": r.reason})
    return out


def detection_scores() -> list[dict]:
    """Did each control flag exactly the planted problems — no more, no less?

    Supplier invoices are checked on what the ROUTER extracted (end to end);
    expense reports on the digital form. Same engine, two references."""
    from src.expenses import check_expense, load_policy, load_reports

    inv_ok = 0
    sets = load_sets()
    for ds in sets:
        extracted = ds.model_copy(update={"invoice": route(ds).extraction.invoice})
        inv_ok += int(reconcile(extracted).kinds == set(ds.ground_truth))
    policy = load_policy()
    reports = load_reports()
    exp_ok = sum(int({d.kind for d in check_expense(r, policy)} == set(r.ground_truth))
                 for r in reports)
    from src.contracts import check_contract, load_checklist, load_contracts
    checklist = load_checklist()
    contracts = load_contracts()
    ctr_ok = sum(int({d.kind for d in check_contract(c, checklist)} == set(c.ground_truth))
                 for c in contracts)
    return [{"control": "supplier_invoice", "reference": "bon de commande + bon de livraison",
             "cases": len(sets), "exact": inv_ok},
            {"control": "expense_report", "reference": f"politique de frais {policy.version}",
             "cases": len(reports), "exact": exp_ok},
            {"control": "contract", "reference": f"grille de revue juridique {checklist.version}",
             "cases": len(contracts), "exact": ctr_ok}]


def run() -> None:
    sets = load_sets()
    print(f"{'policy':18s} {'accuracy':>9s} {'cost':>7s} {'latency':>8s} {'→human':>7s}")
    print("-" * 54)
    for row in evaluate(sets):
        print(f"{row['policy']:18s} {row['accuracy']:>8.0%} {row['cost']:>7.0f} "
              f"{row['latency']:>7.1f}s {row['to_human']:>7d}")

    print("\nPer-document routing decision:")
    for d in routing_decisions(sets):
        print(f"  set {d['set_id']} [{d['source_format']:5s}] → {d['path']:5s}"
              f"  (cost {d['cost']:>4.0f}, {d['reason']})")

    print("\nProblem detection (exactly the planted problems, no false alarm):")
    for s in detection_scores():
        print(f"  {s['control']:17s} vs {s['reference']:34s} {s['exact']}/{s['cases']}")

    from src.policy_bot import evaluate as evaluate_bot
    b = evaluate_bot()
    print(f"\nInternal assistant: {b['correct']}/{b['questions']} labelled questions "
          f"(right section quoted, or refusal: {b['refused']}/{b['should_refuse']})")


if __name__ == "__main__":
    run()
