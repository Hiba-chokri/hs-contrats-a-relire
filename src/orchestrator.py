"""The agent harness: a hybrid routing strategy (RouteLLM + FrugalGPT).

Two proven ideas combined, so we never waste a model call:

  Front door (RouteLLM style)   — predict difficulty UP FRONT from structural
                                  cues. A visibly degraded / handwritten /
                                  chart-heavy page goes straight to the VLM, with
                                  no wasted cheap attempt.
  Fast path                     — a clean text page goes to OCR + small LLM.
  Exit check (FrugalGPT style)  — grade the cheap output with deterministic
                                  checks (confidence, schema, math reconciliation);
                                  if it fails, escalate (in production: crop the
                                  failing region and send only that to the VLM).
  Escalate to human             — if even the VLM isn't confident, hand it over.

So we spend the expensive model only where it changes the answer: either because
triage already knew the page was hard, or because the exit check caught a bad read.

`route()` returns everything the demo and the eval harness need: the final
extraction, the path taken, and the cost/latency actually spent.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.extraction import ExtractionResult, cheap_extract, expensive_extract
from src.schemas import DocumentSet

CONFIDENCE_FLOOR = 0.80   # below this, the cheap output isn't trusted
ESCALATE_FLOOR = 0.90     # below this even after the VLM, send to a human

# Formats a front-door triage recognizes as hard without trying the cheap path.
HARD_FORMATS = {"photo", "scan", "handwritten", "chart"}


@dataclass
class RouteResult:
    extraction: ExtractionResult
    path: str            # "cheap" | "vlm"
    escalated_to_human: bool
    cost: float          # total cost spent (cheap + vlm only if both ran)
    latency: float
    reason: str          # why the decision went this way (for the audit log)


def triage(docset: DocumentSet) -> bool:
    """Front-door difficulty prediction (RouteLLM style).

    Returns True when structural cues say the cheap path will fail, so we route
    straight to the VLM. In production these cues are: no text layer, low image
    resolution/quality, detected handwriting, or chart/table-dominant layout.
    Here they are summarized by `source_format`.
    """
    return docset.source_format in HARD_FORMATS


def _internally_consistent(ext: ExtractionResult) -> bool:
    """Exit-check signal (FrugalGPT style): do the invoice's own line amounts add
    up to its stated subtotal? A degraded extraction usually fails this."""
    inv = ext.invoice
    total = 0.0
    for it in inv.items:
        if it.amount is not None:
            total += it.amount
        elif it.unit_price is not None:
            total += it.qty * it.unit_price
        else:
            return False  # a required field was lost
    return abs(round(total, 2) - inv.subtotal) <= 0.01


def _to_human_or_vlm(vlm: ExtractionResult, cost: float, latency: float,
                     reason: str) -> RouteResult:
    if vlm.confidence < ESCALATE_FLOOR:
        return RouteResult(vlm, "vlm", True, cost, latency,
                           reason + "; low VLM confidence — escalated to human")
    return RouteResult(vlm, "vlm", False, cost, latency, reason)


def route(docset: DocumentSet) -> RouteResult:
    # Front door: if triage already knows the page is hard, skip the cheap try.
    if triage(docset):
        vlm = expensive_extract(docset)
        return _to_human_or_vlm(vlm, vlm.cost, vlm.latency,
                                "front-door triage sent hard page straight to VLM")

    # Fast path: clean page → cheap OCR + small LLM.
    cheap = cheap_extract(docset)

    # Exit check: trust the cheap output only if it is confident, complete, and
    # internally consistent.
    if (cheap.confidence >= CONFIDENCE_FLOOR
            and cheap.schema_complete
            and _internally_consistent(cheap)):
        return RouteResult(cheap, "cheap", False, cheap.cost, cheap.latency,
                           "cheap output passed exit check")

    # Exit check failed on a page triage thought was clean — escalate.
    # In production: crop the failing region and send only that to the VLM.
    vlm = expensive_extract(docset)
    return _to_human_or_vlm(vlm, cheap.cost + vlm.cost, cheap.latency + vlm.latency,
                            "exit check failed — escalated to VLM (crop region in prod)")
