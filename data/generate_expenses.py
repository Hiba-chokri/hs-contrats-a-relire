"""Generate the expense-report fixtures: one policy + 4 labeled reports.

All people, missions and amounts are fictional (the challenge requires it).
Like the invoice sets, each report carries a `ground_truth` list of the policy
breaches it was built to contain, so the check can be scored against reality.

Run:  python -m data.generate_expenses   (also run by python -m data.generate)
"""

from __future__ import annotations

import json
from pathlib import Path

from src.expenses import ExpenseLine as L
from src.expenses import ExpensePolicy, ExpenseReport

OUT = Path(__file__).resolve().parent / "expenses"

POLICY = ExpensePolicy(
    name="Politique de frais de déplacement (fictive)",
    version="2026.1",
    meal_cap_per_person=250,
    hotel_cap_per_night={"Casablanca": 1200, "Rabat": 1200, "Marrakech": 1100,
                         "default": 900},
    taxi_cap_per_day=300,
    receipt_required_above=200,
    non_reimbursable=["alcool", "amende", "minibar"],
    submission_deadline_days=30,
)


def _report(rid, employee, eid, dept, mission, start, end, submitted, lines,
            scenario, truth, declared=None) -> ExpenseReport:
    total = round(sum(ln.amount for ln in lines), 2)
    return ExpenseReport(report_id=rid, employee=employee, employee_id=eid,
                         department=dept, mission=mission, mission_start=start,
                         mission_end=end, submitted=submitted, lines=lines,
                         declared_total=total if declared is None else declared,
                         scenario=scenario, ground_truth=truth)


def build_reports() -> list[ExpenseReport]:
    return [
        _report("NDF-01", "Yasmine El Amrani", "E-2041", "Achats",
                "Audit fournisseur — Marrakech", "2026-11-03", "2026-11-05", "2026-11-10", [
                    L(line_id="L1", date="2026-11-03", category="train",
                      description="Casablanca → Marrakech", amount=210),
                    L(line_id="L2", date="2026-11-03", category="taxi",
                      description="Gare → hôtel", amount=60),
                    L(line_id="L3", date="2026-11-03", category="hotel", city="Marrakech",
                      nights=2, description="Hôtel, 2 nuits", amount=2100),
                    L(line_id="L4", date="2026-11-04", category="repas", attendees=2,
                      description="Déjeuner avec le fournisseur", amount=420),
                    L(line_id="L5", date="2026-11-04", category="taxi",
                      description="Visite du site", amount=150),
                    L(line_id="L6", date="2026-11-05", category="train",
                      description="Marrakech → Casablanca", amount=210),
                ], "Conforme (aucun écart)", []),

        _report("NDF-02", "Omar Benjelloun", "E-3310", "Commercial",
                "Salon professionnel — Casablanca", "2026-11-09", "2026-11-11", "2026-11-14", [
                    L(line_id="L1", date="2026-11-09", category="carburant",
                      description="Plein aller-retour", amount=450),
                    L(line_id="L2", date="2026-11-09", category="hotel", city="Casablanca",
                      nights=2, description="Hôtel, 2 nuits", amount=2900),
                    L(line_id="L3", date="2026-11-10", category="repas", attendees=2,
                      description="Dîner client", amount=380, has_receipt=False),
                    L(line_id="L4", date="2026-11-10", category="parking",
                      description="Parking du salon", amount=80),
                    L(line_id="L5", date="2026-11-11", category="repas",
                      description="Déjeuner", amount=140),
                ], "Hôtel trop cher + justificatif manquant",
                ["hotel_over_cap", "missing_receipt"]),

        _report("NDF-03", "Nadia Chraibi", "E-1187", "Direction financière",
                "Comité filiale — Rabat", "2026-11-12", "2026-11-13", "2026-11-18", [
                    L(line_id="L1", date="2026-11-12", category="train",
                      description="Casablanca → Rabat", amount=95),
                    L(line_id="L2", date="2026-11-12", category="repas", attendees=4,
                      description="Dîner d'équipe", amount=1400),
                    L(line_id="L3", date="2026-11-12", category="alcool",
                      description="Vin — dîner d'équipe", amount=450),
                    L(line_id="L4", date="2026-11-12", category="hotel", city="Rabat",
                      nights=1, description="Hôtel, 1 nuit", amount=1050),
                    L(line_id="L5", date="2026-11-13", category="taxi",
                      description="Hôtel → siège", amount=90),
                    L(line_id="L6", date="2026-11-13", category="train",
                      description="Rabat → Casablanca", amount=95),
                ], "Repas au-dessus du plafond + alcool",
                ["meal_over_cap", "non_reimbursable"]),

        _report("NDF-04", "Karim Alaoui", "E-4022", "Logistique",
                "Inspection entrepôt — Tanger", "2026-11-16", "2026-11-17", "2026-11-20", [
                    L(line_id="L1", date="2026-11-16", category="carburant",
                      description="Plein aller", amount=520),
                    L(line_id="L2", date="2026-11-16", category="peage",
                      description="Autoroute Casablanca → Tanger", amount=140),
                    L(line_id="L3", date="2026-11-16", category="hotel", city="Tanger",
                      nights=1, description="Hôtel, 1 nuit", amount=850),
                    L(line_id="L4", date="2026-11-17", category="repas",
                      description="Déjeuner", amount=160),
                    L(line_id="L5", date="2026-11-17", category="repas",
                      description="Déjeuner", amount=160),
                    L(line_id="L6", date="2026-11-19", category="repas",
                      description="Déjeuner", amount=180),
                ], "Doublon + dépense hors mission + total gonflé",
                ["duplicate_expense", "outside_mission_dates", "total_mismatch"],
                declared=2100),
    ]


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "policy.json").write_text(POLICY.model_dump_json(indent=2), encoding="utf-8")
    reports = build_reports()
    for r in reports:
        (OUT / f"{r.report_id}.json").write_text(r.model_dump_json(indent=2),
                                                 encoding="utf-8")
    print(f"Wrote the expense policy and {len(reports)} expense reports to {OUT}")


if __name__ == "__main__":
    main()
