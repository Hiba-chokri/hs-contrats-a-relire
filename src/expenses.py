"""Second control on the same engine: an expense report checked against policy.

This exists to prove the agent is reusable. Supplier invoices and expense
reports look different, but the job is identical:

    read the document -> check it against a REFERENCE -> flag every problem
    with its evidence -> a human approves or rejects -> audit trail

For invoices the reference is the purchase order + delivery note. Here it is
the company's expense policy (`data/expenses/policy.json`). Swapping the
reference is the only real change: storage, flags, the human gate, follow-ups
and the audit log are the same code (see `store.save_case`).

As everywhere else in the agent, all arithmetic is deterministic Python, and
all people, missions and amounts are fictional.
"""

from __future__ import annotations

import glob
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

from src.extraction import CHEAP_COST, CHEAP_LATENCY
from src.reconciliation import Discrepancy

EXP_DIR = Path(__file__).resolve().parent.parent / "data" / "expenses"


class ExpenseLine(BaseModel):
    line_id: str                      # "L1", "L2"... the key flags point to
    date: str                         # ISO yyyy-mm-dd
    category: str                     # repas | hotel | taxi | train | carburant | alcool...
    description: str
    amount: float                     # MAD, TTC
    attendees: int = 1                # people covered by a meal
    nights: int = 0                   # for hotel lines
    city: str = ""
    has_receipt: bool = True


class ExpenseReport(BaseModel):
    report_id: str                    # "NDF-01"
    employee: str                     # fictional
    employee_id: str
    department: str
    mission: str
    mission_start: str
    mission_end: str
    submitted: str
    lines: list[ExpenseLine]
    declared_total: float
    scenario: str = ""
    ground_truth: list[str] = Field(default_factory=list)


class ExpensePolicy(BaseModel):
    """The reference. Change this file and the same engine enforces new rules."""
    name: str
    version: str
    meal_cap_per_person: float
    hotel_cap_per_night: dict[str, float]        # city -> cap, plus "default"
    taxi_cap_per_day: float
    receipt_required_above: float
    non_reimbursable: list[str]
    submission_deadline_days: int

    def hotel_cap(self, city: str) -> float:
        return self.hotel_cap_per_night.get(city, self.hotel_cap_per_night["default"])


CATEGORY_FR = {"repas": "Repas", "hotel": "Hôtel", "taxi": "Taxi", "train": "Train",
               "carburant": "Carburant", "alcool": "Boissons alcoolisées",
               "peage": "Péage", "parking": "Parking"}

KIND_FR = {
    "non_reimbursable": "Dépense non remboursable",
    "meal_over_cap": "Repas au-dessus du plafond",
    "hotel_over_cap": "Hôtel au-dessus du plafond",
    "taxi_over_cap": "Taxi au-dessus du plafond journalier",
    "missing_receipt": "Justificatif manquant",
    "outside_mission_dates": "Dépense hors dates de mission",
    "duplicate_expense": "Dépense en double",
    "total_mismatch": "Total déclaré incohérent",
    "late_submission": "Note déposée hors délai",
}

# Kinds whose line is withheld entirely (vs. only the part above a cap).
WITHHOLD_FULL = {"non_reimbursable", "missing_receipt", "outside_mission_dates",
                 "duplicate_expense"}
WITHHOLD_EXCESS = {"meal_over_cap", "hotel_over_cap"}


def _d(iso: str) -> date:
    return date.fromisoformat(iso)


def check_expense(report: ExpenseReport, policy: ExpensePolicy) -> list[Discrepancy]:
    """Every way the report breaks the policy, with the evidence."""
    out: list[Discrepancy] = []
    add = out.append
    start, end = _d(report.mission_start), _d(report.mission_end)
    seen: dict[tuple, str] = {}
    taxi_by_day: dict[str, list[ExpenseLine]] = defaultdict(list)

    for ln in report.lines:
        label = f"{CATEGORY_FR.get(ln.category, ln.category)} du {ln.date} ({ln.description})"

        if ln.category in policy.non_reimbursable:
            add(Discrepancy("non_reimbursable", ln.line_id,
                            f"Catégorie exclue par la politique : {label}",
                            expected="non remboursable", actual=ln.amount,
                            severity="high", delta=ln.amount))

        if not (start <= _d(ln.date) <= end):
            add(Discrepancy("outside_mission_dates", ln.line_id,
                            f"Dépense en dehors de la mission : {label}",
                            expected=f"{report.mission_start} → {report.mission_end}",
                            actual=ln.date, severity="high", delta=ln.amount))

        key = (ln.date, ln.category, round(ln.amount, 2))
        if key in seen:
            add(Discrepancy("duplicate_expense", ln.line_id,
                            f"Même date, catégorie et montant que la ligne {seen[key]} : {label}",
                            expected=f"une seule ligne ({seen[key]})", actual=ln.amount,
                            severity="high", delta=ln.amount))
        else:
            seen[key] = ln.line_id

        if ln.amount > policy.receipt_required_above and not ln.has_receipt:
            add(Discrepancy("missing_receipt", ln.line_id,
                            f"Justificatif obligatoire au-delà de "
                            f"{policy.receipt_required_above:.0f} MAD : {label}",
                            expected="justificatif", actual="absent", severity="high",
                            delta=ln.amount))

        if ln.category == "repas":
            cap = round(policy.meal_cap_per_person * max(ln.attendees, 1), 2)
            if ln.amount - cap > 0.01:
                add(Discrepancy("meal_over_cap", ln.line_id,
                                f"Plafond de {policy.meal_cap_per_person:.0f} MAD par "
                                f"personne × {ln.attendees} : {label}",
                                expected=cap, actual=ln.amount, severity="medium",
                                delta=round(ln.amount - cap, 2)))

        if ln.category == "hotel":
            cap = round(policy.hotel_cap(ln.city) * max(ln.nights, 1), 2)
            if ln.amount - cap > 0.01:
                add(Discrepancy("hotel_over_cap", ln.line_id,
                                f"Plafond de {policy.hotel_cap(ln.city):.0f} MAD par nuit "
                                f"à {ln.city or 'cette ville'} × {ln.nights} : {label}",
                                expected=cap, actual=ln.amount, severity="medium",
                                delta=round(ln.amount - cap, 2)))

        if ln.category == "taxi":
            taxi_by_day[ln.date].append(ln)

    for day, lines in taxi_by_day.items():
        total = round(sum(ln.amount for ln in lines), 2)
        if total - policy.taxi_cap_per_day > 0.01:
            add(Discrepancy("taxi_over_cap", lines[-1].line_id,
                            f"Taxis du {day} : plafond journalier de "
                            f"{policy.taxi_cap_per_day:.0f} MAD",
                            expected=policy.taxi_cap_per_day, actual=total,
                            severity="medium",
                            delta=round(total - policy.taxi_cap_per_day, 2)))

    computed = round(sum(ln.amount for ln in report.lines), 2)
    if abs(computed - report.declared_total) > 0.01:
        add(Discrepancy("total_mismatch", "",
                        "Total déclaré différent de la somme des lignes",
                        expected=computed, actual=report.declared_total, severity="high",
                        delta=round(report.declared_total - computed, 2)))

    late = (_d(report.submitted) - end).days
    if late > policy.submission_deadline_days:
        add(Discrepancy("late_submission", "",
                        f"Déposée {late} jours après la fin de mission "
                        f"(délai : {policy.submission_deadline_days} jours)",
                        expected=f"≤ {policy.submission_deadline_days} jours",
                        actual=f"{late} jours", severity="low"))
    return out


def count_checks(report: ExpenseReport) -> int:
    """Elementary policy checks `check_expense` makes on this report: per line
    category, dates, duplicate, receipt (+ the cap for meals and hotels); per
    day with taxis, the daily cap; then the total and the deadline."""
    per_line = sum(4 + int(ln.category in ("repas", "hotel")) for ln in report.lines)
    taxi_days = len({ln.date for ln in report.lines if ln.category == "taxi"})
    return per_line + taxi_days + 2


def reimbursable(report: ExpenseReport, flags: list) -> dict:
    """What can be reimbursed under the policy, line by line.

    A line is withheld entirely when it is excluded, outside the mission, a
    duplicate or lacks a required receipt; only the part above the cap is
    withheld for capped meals and hotels. Taxi caps apply per day, so their
    excess is withheld once per day."""
    by_line: dict[str, set] = defaultdict(set)
    excess: dict[str, float] = defaultdict(float)
    for f in flags:
        kind, ref = _get(f, "kind"), _get(f, "ref")
        delta = _get(f, "delta") or 0.0
        if not ref:
            continue
        by_line[ref].add(kind)
        if kind in WITHHOLD_EXCESS or kind == "taxi_over_cap":
            excess[ref] += delta
    withheld = 0.0
    lines = []
    for ln in report.lines:
        kinds = by_line.get(ln.line_id, set())
        if kinds & WITHHOLD_FULL:
            w = ln.amount
        else:
            w = min(ln.amount, excess.get(ln.line_id, 0.0))
        withheld += w
        lines.append({"line_id": ln.line_id, "amount": ln.amount,
                      "withheld": round(w, 2), "paid": round(ln.amount - w, 2)})
    claimed = round(sum(ln.amount for ln in report.lines), 2)
    return {"claimed": claimed, "withheld": round(withheld, 2),
            "reimbursable": round(claimed - withheld, 2), "lines": lines}


def _get(f, key):
    return f[key] if isinstance(f, dict) else getattr(f, key)


# --------------------------------------------------------------------------
# Fixtures and processing
# --------------------------------------------------------------------------

def load_policy() -> ExpensePolicy:
    return ExpensePolicy.model_validate_json(
        (EXP_DIR / "policy.json").read_text(encoding="utf-8"))


def load_reports() -> list[ExpenseReport]:
    return [ExpenseReport.model_validate_json(Path(f).read_text(encoding="utf-8"))
            for f in sorted(glob.glob(str(EXP_DIR / "NDF-*.json")))]


def process_report(report: ExpenseReport, policy: Optional[ExpensePolicy] = None,
                   path=None) -> int:
    """Run the policy check and persist it through the SAME store as invoices."""
    from src import store  # local import: store doesn't depend on this module

    policy = policy or load_policy()
    flags = check_expense(report, policy)
    # Expense reports are submitted as digital forms: the cheap read is
    # complete and exact, so there is nothing to escalate (simulated mode).
    read = store.ReadInfo(path="cheap", confidence=0.97, cost=CHEAP_COST,
                          latency=CHEAP_LATENCY, escalated_to_human=False,
                          reason="digital form read directly")
    return store.save_case(report.report_id, "expense_report", report.report_id,
                           report.employee, "clean", report.model_dump_json(),
                           read, flags, f"policy_check:{policy.version}", path)
