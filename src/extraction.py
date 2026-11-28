"""Extraction: turn a document image into structured data.

Two paths, as in the plan:
  - cheap   : OCR + a small LLM. Fast and nearly free, but accurate only on
              clean, text-layer PDFs; it degrades on photos and scans.
  - expensive: a Vision-Language Model. Accurate on any format, but slow and
              costly.

For the demo this runs in SIMULATED mode so it is deterministic and can't break
on stage: the "ground truth" is the stored document set, and each path returns
either a faithful copy or a degraded one depending on the document format. The
same interface (`ExtractionResult`) would wrap a real OCR or VLM call in
production — only the body of the two functions changes.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass

from src.schemas import DocumentSet, Invoice

# Relative cost/latency units (a VLM call is ~12x an OCR+LLM call here).
CHEAP_COST, CHEAP_LATENCY = 1.0, 0.3
VLM_COST, VLM_LATENCY = 12.0, 2.5


@dataclass
class ExtractionResult:
    invoice: Invoice          # the extracted invoice (what the check runs on)
    confidence: float         # the path's own confidence in this extraction
    cost: float               # relative compute cost
    latency: float            # seconds
    path: str                 # "cheap" | "vlm"
    schema_complete: bool     # were all required fields recovered?


def _degrade(invoice: Invoice) -> Invoice:
    """Simulate what cheap OCR does to a hard (photo/scan) document: it drops
    a unit price and mis-reads a line amount, leaving the invoice internally
    inconsistent — exactly the signal adaptive fusion should catch."""
    bad = deepcopy(invoice)
    if bad.items:
        bad.items[0].unit_price = None           # lost in a blurry scan
        if len(bad.items) > 1 and bad.items[1].amount is not None:
            bad.items[1].amount = round(bad.items[1].amount * 1.1, 2)  # mis-read digit
    return bad


def cheap_extract(docset: DocumentSet) -> ExtractionResult:
    """OCR + small LLM. Faithful on clean PDFs, degraded on photos/scans."""
    if docset.source_format == "clean":
        return ExtractionResult(deepcopy(docset.invoice), 0.97,
                                CHEAP_COST, CHEAP_LATENCY, "cheap", True)
    return ExtractionResult(_degrade(docset.invoice), 0.55,
                            CHEAP_COST, CHEAP_LATENCY, "cheap", False)


def expensive_extract(docset: DocumentSet) -> ExtractionResult:
    """VLM. Faithful on any format, at higher cost and latency."""
    return ExtractionResult(deepcopy(docset.invoice), 0.95,
                            VLM_COST, VLM_LATENCY, "vlm", True)
