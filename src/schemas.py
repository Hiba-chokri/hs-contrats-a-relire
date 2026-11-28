"""Data model for the H&S document-control agent.

Three documents describe one purchase and must agree:
  - PurchaseOrder  (PO)  : what H&S ordered
  - DeliveryNote   (BL)  : what the supplier delivered
  - Invoice              : what the supplier billed

Every amount is in MAD (Moroccan dirham). Line items are matched across the
three documents by their product reference (`ref`). Keeping this as typed
Pydantic models means extraction output is validated before the check runs —
if a required field is missing, we know immediately rather than silently
comparing against None.
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class LineItem(BaseModel):
    ref: str = Field(..., description="Product reference, the key we match on")
    label: str = Field(..., description="Product name, as printed (FR/AR)")
    qty: float = Field(..., description="Quantity on this document")
    unit_price: Optional[float] = Field(
        None, description="Unit price in MAD; delivery notes often omit it"
    )
    amount: Optional[float] = Field(
        None, description="Line total in MAD; present on PO and invoice"
    )


class PurchaseOrder(BaseModel):
    doc_id: str
    supplier: str
    date: str  # ISO yyyy-mm-dd
    currency: str = "MAD"
    items: list[LineItem]


class DeliveryNote(BaseModel):
    doc_id: str
    supplier: str
    date: str
    po_ref: str  # the PO this delivery fulfils
    items: list[LineItem]


class Invoice(BaseModel):
    doc_id: str
    supplier: str
    date: str
    po_ref: str
    currency: str = "MAD"
    items: list[LineItem]
    subtotal: float
    tax_rate: float = 0.20  # Moroccan standard VAT
    total: float
    due_days: int = 60  # payment terms; also used for late-delivery context


class DocumentSet(BaseModel):
    """One purchase: the three documents plus the known-correct answer.

    `ground_truth` lists the discrepancy types that SHOULD be found, so the
    evaluation harness can score the agent against reality.
    """

    set_id: str
    scenario: str
    po: PurchaseOrder
    delivery_note: DeliveryNote
    invoice: Invoice
    ground_truth: list[str] = Field(default_factory=list)
    # How the invoice image was acquired. Drives the routing decision:
    # "clean" digital PDFs have a text layer (cheap path works); "photo" and
    # "scan" are visually degraded (cheap OCR struggles, need the VLM).
    source_format: str = "clean"
