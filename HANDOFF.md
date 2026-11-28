# Handoff — continue building this

This project is the H&S AI Talent Challenge solution. The **core engine is done
and tested**; two visible pieces remain. Read this, then finish the two tasks.

## The concept (one paragraph)

One reusable **document-control agent**: read a document with the right tool
(cheap OCR+LLM for clean PDFs, a VLM only when the document demands it), check it
against a reference, flag problems with evidence, and keep a human in control.
Demoed on supplier-invoice reconciliation (purchase order ↔ delivery note ↔
invoice). The three goals held together are **accuracy, efficiency, and cost** —
cost is one of them, not the headline.

## What's already built and working

- **Data model** (`src/schemas.py`) — PO / delivery note / invoice, MAD, French.
- **The check** (`src/reconciliation.py`) — deterministic three-way match. Tested:
  catches all 6 planted problems (overbilling, short delivery, price mismatch,
  line math error, unexpected item, inflated total) with no false alarms.
- **Agent harness** (`src/orchestrator.py`) — hybrid routing (RouteLLM +
  FrugalGPT): front-door triage sends hard pages straight to the VLM; clean
  pages take the cheap path and must pass a deterministic exit check, else
  escalate to VLM → escalate to human.
- **Eval harness** (`eval.py`) — router vs always-cheap vs always-expensive.
  Result: router = 100% accuracy at ~46% less cost than always-expensive (39 vs 72).
- **Synthetic data** (`data/generate.py`) — 6 labeled sets, mixed formats
  (clean / photo / scan) so routing has real work.

Run `python -m data.generate && python -m eval` to see it.

## Task 1 — add the storage layer (SQLite)

Keep the two stores separate:

- **Labeled test set** stays as the immutable fixtures in `data/sets/*.json`
  (do NOT move these into the database — the eval must stay reproducible).
- **Live application data** goes in a new **SQLite** database `hs_control.db`:
  - `extractions` — per invoice: extracted fields (JSON), path taken, confidence,
    cost, latency.
  - `discrepancies` — per flagged problem: kind, ref, expected, actual, severity.
  - `reviews` — the human decision: approve / reject, reviewer, timestamp.
  - `audit_log` — append-only: every decision the agent and the human made.

  Add `src/store.py` with `init_db()` and functions to persist a processed
  document set and record a human decision. Production note to keep in the code:
  swapping SQLite → PostgreSQL in H&S's cloud is only a connection change.

## Task 2 — build the demo web UI (Streamlit)

`app.py`, two tabs:

1. **Review** — pick a supplier set → show the three documents side by side →
   show the flagged discrepancies with the exact gap (expected vs actual) →
   **Approve / Reject** buttons that write to the `reviews` + `audit_log` tables.
   Show which path handled the invoice (cheap / VLM) and why.
2. **Evaluation** — render the `eval.py` comparison as a small table + a short
   caption: same accuracy as the big model, ~46% less cost.

Run with `streamlit run app.py`. Keep it clean and in French where it faces the
user (the judges are H&S). Nothing should require network or API keys.

## Optional polish (only if time)

- `data/render_pdfs.py` using reportlab to turn each set into real-looking
  invoice/PO/delivery PDFs for the Review tab.
- A one-page pitch (problem → architecture → the eval numbers → ROI).

## The pitch line (for reference)

"Every support team at H&S does the same thing by hand — read a document, check
it, approve it. We built one agent that reads it with the right tool, gets it
right, and keeps a human in control. On supplier invoices it's as accurate as a
big model, faster and cheaper — and the same engine extends to contracts,
expenses and HR."
