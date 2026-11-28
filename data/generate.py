"""Generate synthetic H&S supplier document sets.

All data is fictional (the challenge requires it). Products and suppliers are
flavoured for a Moroccan FMCG distributor (Dislog-style): oils, sugar, soap,
flour, tea, priced in MAD with 20% VAT.

Each set is one purchase with three documents (PO, delivery note, invoice) and
a `ground_truth` listing the discrepancy the set is designed to contain — so
the evaluation harness can score the agent. One set is clean (no problem).

Run:  python -m data.generate     ->  writes data/sets/*.json
"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

from src.schemas import DeliveryNote, DocumentSet, Invoice, LineItem, PurchaseOrder

OUT = Path(__file__).resolve().parent / "sets"
VAT = 0.20


def _totals(items: list[LineItem]) -> tuple[float, float]:
    subtotal = round(sum(it.amount or 0 for it in items), 2)
    return subtotal, round(subtotal * (1 + VAT), 2)


def _base(set_id: str, supplier: str, lines: list[tuple[str, str, float, float]]):
    """Build a fully consistent PO / delivery note / invoice from line tuples
    (ref, label, qty, unit_price). Defects are injected by the callers after."""
    po_items = [
        LineItem(ref=r, label=l, qty=q, unit_price=p, amount=round(q * p, 2))
        for r, l, q, p in lines
    ]
    dn_items = [LineItem(ref=r, label=l, qty=q) for r, l, q, _ in lines]
    inv_items = deepcopy(po_items)
    subtotal, total = _totals(inv_items)
    po = PurchaseOrder(doc_id=f"BC-{set_id}", supplier=supplier, date="2026-11-02", items=po_items)
    dn = DeliveryNote(doc_id=f"BL-{set_id}", supplier=supplier, date="2026-11-09",
                      po_ref=f"BC-{set_id}", items=dn_items)
    inv = Invoice(doc_id=f"FAC-{set_id}", supplier=supplier, date="2026-11-12",
                  po_ref=f"BC-{set_id}", items=inv_items, subtotal=subtotal, total=total)
    return po, dn, inv


def build_sets() -> list[DocumentSet]:
    sets: list[DocumentSet] = []

    # 1 — clean: everything agrees.
    po, dn, inv = _base("01", "Les Huileries du Souss", [
        ("HUIL5", "Huile de table 5L", 120, 89.00),
        ("SUCR1", "Sucre granulé 1kg", 500, 7.50),
        ("FARN50", "Farine de blé 50kg", 40, 310.00),
    ])
    sets.append(DocumentSet(set_id="01", scenario="Conforme (aucun écart)",
                            po=po, delivery_note=dn, invoice=inv, ground_truth=[],
                            source_format="clean"))

    # 2 — price_mismatch: invoice bills a higher unit price than the PO.
    po, dn, inv = _base("02", "Savonnerie Atlas", [
        ("SAVM200", "Savon de Marseille 200g", 1000, 4.20),
        ("SAVL1", "Savon liquide 1L", 300, 18.00),
    ])
    inv.items[0].unit_price = 4.80
    inv.items[0].amount = round(inv.items[0].qty * 4.80, 2)
    inv.subtotal, inv.total = _totals(inv.items)
    sets.append(DocumentSet(set_id="02", scenario="Surfacturation prix unitaire",
                            po=po, delivery_note=dn, invoice=inv,
                            ground_truth=["price_mismatch"], source_format="clean"))

    # 3 — overbilling_qty: delivered fewer than ordered, invoice bills the full order.
    po, dn, inv = _base("03", "Sucrerie Doukkala", [
        ("SUCR1", "Sucre granulé 1kg", 800, 7.50),
        ("SUCRM", "Sucre morceaux 1kg", 200, 9.00),
    ])
    dn.items[0].qty = 740  # 60 units short
    sets.append(DocumentSet(set_id="03", scenario="Livraison partielle, facturée en totalité",
                            po=po, delivery_note=dn, invoice=inv,
                            ground_truth=["overbilling_qty"], source_format="photo"))

    # 4 — line_math_error: a line's amount != qty x unit_price.
    po, dn, inv = _base("04", "Comptoir du Thé", [
        ("THEV200", "Thé vert 200g", 600, 12.00),
        ("THEM200", "Thé à la menthe 200g", 400, 13.50),
    ])
    inv.items[1].amount = 5940.00          # should be 400 x 13.50 = 5400
    inv.subtotal = round(inv.items[0].amount + 5940.00, 2)
    inv.total = round(inv.subtotal * (1 + VAT), 2)
    sets.append(DocumentSet(set_id="04", scenario="Erreur de calcul sur une ligne",
                            po=po, delivery_note=dn, invoice=inv,
                            ground_truth=["line_math_error"], source_format="scan"))

    # 5 — unexpected_item: invoice contains an item never ordered.
    po, dn, inv = _base("05", "Les Huileries du Souss", [
        ("HUIL5", "Huile de table 5L", 150, 89.00),
        ("HUIL1", "Huile de table 1L", 600, 19.00),
    ])
    extra = LineItem(ref="OLIVE1", label="Huile d'olive 1L", qty=80,
                     unit_price=65.00, amount=5200.00)
    inv.items.append(extra)
    inv.subtotal, inv.total = _totals(inv.items)
    sets.append(DocumentSet(set_id="05", scenario="Article facturé non commandé",
                            po=po, delivery_note=dn, invoice=inv,
                            ground_truth=["unexpected_item"], source_format="photo"))

    # 6 — total_mismatch: lines are fine but the stated TTC total is inflated.
    po, dn, inv = _base("06", "Savonnerie Atlas", [
        ("SAVM200", "Savon de Marseille 200g", 1200, 4.20),
        ("DETER5", "Détergent 5L", 90, 54.00),
    ])
    inv.total = round(inv.total + 1500.00, 2)  # total padded above subtotal + VAT
    sets.append(DocumentSet(set_id="06", scenario="Total TTC gonflé",
                            po=po, delivery_note=dn, invoice=inv,
                            ground_truth=["total_mismatch"], source_format="clean"))

    return sets


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    sets = build_sets()
    for ds in sets:
        (OUT / f"set_{ds.set_id}.json").write_text(
            ds.model_dump_json(indent=2), encoding="utf-8"
        )
    print(f"Wrote {len(sets)} document sets to {OUT}")

    from data import generate_expenses   # the second control, same engine
    generate_expenses.main()

    from data import generate_contracts  # the third control, same engine
    generate_contracts.main()


if __name__ == "__main__":
    main()
