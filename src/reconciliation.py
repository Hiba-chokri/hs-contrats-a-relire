"""The three-way match: the deterministic core of the agent's check.

Given a purchase order, a delivery note and an invoice, this finds every way
the three disagree. It is pure Python and does all arithmetic itself — the
LLM is never asked to compute a number, which is what makes the result exact
and auditable.

Each problem is returned as a `Discrepancy` carrying the evidence (the two
values and their gap) so a human can trust the flag in seconds.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from src.schemas import DocumentSet, LineItem

# A line amount within this many MAD is treated as a rounding match, not a flag.
PRICE_TOLERANCE = 0.01


@dataclass
class Discrepancy:
    kind: str           # machine code, e.g. "overbilling_qty"
    ref: str            # product reference it concerns ("" for whole-doc)
    message: str        # human-readable, French-facing
    expected: float | str | None
    actual: float | str | None
    severity: str       # "high" | "medium" | "low"
    delta: float | None = None


@dataclass
class ReconResult:
    set_id: str
    discrepancies: list[Discrepancy] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.discrepancies

    @property
    def kinds(self) -> set[str]:
        return {d.kind for d in self.discrepancies}


def _by_ref(items: list[LineItem]) -> dict[str, LineItem]:
    return {it.ref: it for it in items}


def reconcile(docset: DocumentSet) -> ReconResult:
    """Run the full three-way match and return every discrepancy found."""
    po, dn, inv = docset.po, docset.delivery_note, docset.invoice
    res = ReconResult(set_id=docset.set_id)
    add = res.discrepancies.append

    po_items = _by_ref(po.items)
    dn_items = _by_ref(dn.items)
    inv_items = _by_ref(inv.items)

    # --- Line-level checks, driven by what was invoiced (that's what we pay) ---
    for ref, inv_it in inv_items.items():
        po_it = po_items.get(ref)
        dn_it = dn_items.get(ref)

        # Item billed but never ordered.
        if po_it is None:
            add(Discrepancy(
                "unexpected_item", ref,
                f"Article facturé mais absent du bon de commande : {inv_it.label}",
                expected="(non commandé)", actual=inv_it.qty, severity="high",
            ))
            continue

        # Price billed above the agreed PO price.
        if inv_it.unit_price is not None and po_it.unit_price is not None:
            gap = round(inv_it.unit_price - po_it.unit_price, 2)
            if gap > PRICE_TOLERANCE:
                add(Discrepancy(
                    "price_mismatch", ref,
                    f"Prix unitaire facturé supérieur au bon de commande : {inv_it.label}",
                    expected=po_it.unit_price, actual=inv_it.unit_price,
                    severity="high", delta=gap,
                ))

        # Billed more units than were delivered.
        if dn_it is not None:
            qty_gap = round(inv_it.qty - dn_it.qty, 3)
            if qty_gap > 0:
                add(Discrepancy(
                    "overbilling_qty", ref,
                    f"Quantité facturée supérieure à la quantité livrée : {inv_it.label}",
                    expected=dn_it.qty, actual=inv_it.qty,
                    severity="high", delta=qty_gap,
                ))
        else:
            add(Discrepancy(
                "not_delivered", ref,
                f"Article facturé mais absent du bon de livraison : {inv_it.label}",
                expected="(non livré)", actual=inv_it.qty, severity="high",
            ))

        # Arithmetic: does qty x unit_price equal the stated line amount?
        if inv_it.unit_price is not None and inv_it.amount is not None:
            computed = round(inv_it.qty * inv_it.unit_price, 2)
            if abs(computed - inv_it.amount) > PRICE_TOLERANCE:
                add(Discrepancy(
                    "line_math_error", ref,
                    f"Montant de ligne incohérent (qté x PU) : {inv_it.label}",
                    expected=computed, actual=inv_it.amount,
                    severity="medium", delta=round(inv_it.amount - computed, 2),
                ))

    # --- Ordered but missing from the invoice (short delivery / under-billing) ---
    for ref, po_it in po_items.items():
        if ref not in inv_items:
            add(Discrepancy(
                "missing_from_invoice", ref,
                f"Article commandé mais non facturé : {po_it.label}",
                expected=po_it.qty, actual="(absent)", severity="low",
            ))

    # --- Invoice total consistency (subtotal + VAT) ---
    computed_subtotal = round(sum(
        (it.amount if it.amount is not None else (it.qty * (it.unit_price or 0)))
        for it in inv.items
    ), 2)
    if abs(computed_subtotal - inv.subtotal) > PRICE_TOLERANCE:
        add(Discrepancy(
            "subtotal_mismatch", "",
            "Sous-total facturé incohérent avec la somme des lignes",
            expected=computed_subtotal, actual=inv.subtotal,
            severity="high", delta=round(inv.subtotal - computed_subtotal, 2),
        ))

    computed_total = round(inv.subtotal * (1 + inv.tax_rate), 2)
    if abs(computed_total - inv.total) > PRICE_TOLERANCE:
        add(Discrepancy(
            "total_mismatch", "",
            "Total TTC incohérent avec sous-total + TVA",
            expected=computed_total, actual=inv.total,
            severity="high", delta=round(inv.total - computed_total, 2),
        ))

    # --- Delivery timing: delivered after the order's agreed window ---
    if dn.date < po.date:
        add(Discrepancy(
            "delivery_before_order", "",
            "Bon de livraison daté avant le bon de commande",
            expected=f">= {po.date}", actual=dn.date, severity="medium",
        ))

    return res


def count_checks(docset: DocumentSet) -> int:
    """How many elementary comparisons `reconcile` makes on this set — the
    work a person would otherwise do by eye (used for the time-saved view).

    Mirrors the branches above: per invoiced line, "was it ordered?" and, when
    it was, price vs PO, quantity vs delivery, and qty x price = amount; then
    one "was it invoiced?" per ordered line, plus subtotal, total and dates."""
    po = _by_ref(docset.po.items)
    n = 0
    for it in docset.invoice.items:
        n += 1                                    # ordered?
        p = po.get(it.ref)
        if p is None:
            continue
        n += int(it.unit_price is not None and p.unit_price is not None)  # price
        n += 1                                    # delivered quantity
        n += int(it.unit_price is not None and it.amount is not None)     # line math
    n += len(docset.po.items)                     # invoiced at all?
    return n + 3                                  # subtotal, total, dates
