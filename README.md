# Contrats à relire en priorité — H&S AI Talent Challenge, challenge 06

**User:** the legal team. **Problem:** contracts are reviewed in arrival order,
so the ones that will need changes (44 % in the history) aren't read first.
**Solution:** rank the incoming contracts by the risk they need changes after
review, with the reasons; the lawyer reviews in that order and records the
finding. No automatic legal opinion.

| Page | What it does |
|---|---|
| File de revue | Next contract to review, its reasons, the lawyer's finding (✏️ / ✔️); full ranked list with filters; CSV export; recalculation with the lawyers' findings |
| Contrats analysés | A contract read clause by clause against the legal checklist, each point quoted; sourced summary verified by code; decision + follow-ups |
| Assistant juridique | Answers only from the contracts, checklist, signing policy and queue, quoting the source; refuses verdicts and non-legal questions (`src/legal_bot.py`, 22/22 test questions) |
| Fiabilité du classement | Macro F1 0.777 vs 0.702 for the best simple rule (latest dates); risky contracts in the first third of the queue 64 % vs 34 % in arrival order; reliability per priority level; limits |
| Journal | Append-only audit log (audit roles) |

Red team: `redteam/REPORT.md` — 14 scenarios, expected written before running,
raw outputs kept, fixes and retests (`python -m src.guard redteam/cases.json`).

```bash
pip install -r requirements.txt
streamlit run app.py                         # opens as the lawyer, no password
python -m src.prioritizer data/challenges/c06   # ranked list + predictions in outputs/
python -m pytest tests -q
```

The sections below describe the wider engine the prototype grew from
(invoices, expense reports); those screens are no longer in the app.

---

# H&S Document-Control Agent

A reusable agent for H&S support functions (AI Talent Challenge — *Fonctions
Support & Corporate AI*). It reads a document with the **right tool** (cheap
OCR+LLM for clean PDFs, a VLM only when needed), checks it against a
**reference**, flags what's wrong **with evidence**, keeps a **human in
control**, and prepares the **hand-over to the next team**.

## How it answers the brief

| The brief | This agent |
|---|---|
| Support functions: HR, finance, legal, procurement, IT | Finance + procurement (supplier invoices) and HR/finance (expense reports) |
| Documents, approvals and checks spread across tools and **teams** | Brings together documents from procurement (PO), the warehouse (delivery note) and the supplier (invoice); after the decision, drafts the message for the team that must act next (supplier, buyer, warehouse, treasury, payroll, employee) and logs the hand-over |
| All data fictional | All suppliers, people, identifiers and amounts are made up; every PDF says so |
| A simple task **with human validation** | "Can this document be paid / reimbursed?" — always ends with a person clicking Approve or Reject |
| *Faire gagner du temps* | The agent does the comparisons, arithmetic and drafts; the reviewer's decision time is **measured** in the demo; a calculator turns it into hours per month under **stated, editable assumptions** |

The goal is three things at once: **accuracy, efficiency, and cost** — not just
cheapness.

## One engine, three controls

```
read the document → check it against a REFERENCE → flag every problem with its
evidence → a human approves or rejects → hand over to the next team → audit log
```

| Control | Document | Reference | Code |
|---|---|---|---|
| Supplier invoice | invoice (PDF, photo or scan) | purchase order + delivery note | `src/reconciliation.py` |
| Expense report | expense report (digital form) | expense policy (`data/expenses/policy.json`) | `src/contracts.py` | **The contract check** — clauses vs the legal checklist (change of control, exclusivity, liability cap, payment terms, notice, renewal, courts, required clauses); each value quotes its sentence; a **sourced summary** verified by code (no invented clause, no number without its quote) |
| `src/expenses.py` |
| Contract | contract text | legal clause checklist (`data/contracts/checklist.json`) | `src/contracts.py` |

Both go through the same storage (`store.save_case`), the same human gate, the
same follow-ups and the same append-only audit log. Swapping the reference is
the only real change — the same pattern extends to contracts (vs. a clause
checklist) or HR documents (vs. a policy).

## What's inside

| File | Role |
|---|---|
| `src/schemas.py` | Typed data model (PO, delivery note, invoice) in MAD, FR |
| `src/reconciliation.py` | **The invoice check** — deterministic three-way match, exact arithmetic |
| `src/expenses.py` | **The expense check** — same engine, the expense policy as reference |
| `src/extraction.py` | Cheap (OCR+LLM) and expensive (VLM) extractors, simulated mode |
| `src/orchestrator.py` | **The agent harness** — hybrid routing (RouteLLM + FrugalGPT): front-door triage → cheap path + exit check → VLM → human |
| `src/followup.py` | **Closing the loop** — after the decision: which team acts next, with a ready-to-send French draft (nothing is sent automatically) |
| `src/assistant.py` | **Reviewer assistant** ("Demander à l'agent") — grounded Q&A on one set: numbers computed in code, sources listed, never decides. Offline |
| `src/auth.py` | **Who may do what** — login, roles (finance, HR, auditor, admin), permissions checked in the storage layer, account lock, every login / refusal / account change in the audit log |
| `src/policy_bot.py` | **Internal assistant** (HR, IT, legal, purchasing, travel) — searches the company's policy documents (`data/policies/`, offline), answers only by quoting them with document, section, version and owner; refuses when not found and offers to pass the question to the owning team; confidential documents are filtered by role before the search; questions and escalations are logged |
| `src/prioritizer.py` | **Challenge 06 — contracts to review first** (same code for 05). Official data in `data/challenges/c06/` (1 800 labelled, 600 to rank). Logistic regression with segment; threshold tuned in cross-validation on the history only; macro F1 **0.807** (cross-validation) and **0.777** on the latest dates, vs 0.732 / 0.702 for the best simple rule. Reliability per priority level on recent cases: High 85% needed changes, Medium 49%, Low 18%. The "File de revue" tab is the legal team's landing page: review in order, record the finding (role-checked, audited, `queue_reviews` table), retrain with those findings. `python -m src.prioritizer data/challenges/c06` writes `outputs/c06_liste_a_relire.csv` (ranked, with points of vigilance) and `outputs/c06_predictions.csv` |
| `src/store.py` | SQLite storage — cases of any control type, flags, human reviews (with measured decision time), hand-overs, append-only audit log (`hs_control.db`) |
| `data/generate.py` | 6 synthetic invoice sets + (via `data/generate_expenses.py`) the expense policy and 4 expense reports, all with ground truth |
| `data/render_pdfs.py` | Real-looking PDFs in `data/pdfs/` — photo/scan invoices are image-only (no text layer), as the router's triage expects |
| `eval.py` | **The eval harness** — routing (router vs always-cheap vs always-expensive) and problem detection on both controls |
| `app.py` | Streamlit demo UI (FR) — Factures fournisseurs · Notes de frais · Évaluation |
| `tests/` | Store, router, both checks, follow-ups, assistant, PDF rendering, and headless UI flows |

## Run it

```bash
pip install -r requirements.txt
python -m data.generate     # writes data/sets/*.json and data/expenses/*.json
python -m eval              # routing comparison + problem detection
python -m data.render_pdfs  # real-looking PDFs for the invoice tab (optional)
python -m pytest tests -q   # tests
streamlit run app.py        # demo UI (creates hs_control.db on first run)
```

Expected results:
- the **router matches always-expensive accuracy (100%) at ~46% less cost**
  (39 vs 72 units): front-door triage sends the hard (photo/scan) pages straight
  to the VLM with no wasted cheap attempt, and clean pages are read cheaply and
  accepted only if they pass the deterministic exit check;
- **problem detection 6/6 invoices, 4/4 expense reports and 4/4 contracts**;
- **internal assistant 42/42 labelled questions** (right section quoted, or a refusal when the answer isn't in the documents — a small demo set, to be widened with real questions) — exactly the
  planted problems, no false alarm.

## Time saved — what is measured and what is assumed

- **Measured**: the number of elementary checks the agent makes per case
  (`count_checks`), and each reviewer's time from opening a case to deciding
  (`reviews.seconds_to_decision`).
- **Assumed**: how long the same check takes by hand, and monthly volumes. The
  Évaluation tab shows these as editable inputs, labelled as example
  assumptions — replace them with real figures from the teams before quoting
  any number.

## Login and roles

Everyone logs in with their own account (fictional demo accounts in
`data/demo_users.json`). The name on a decision comes from the account.

| Role | Can |
|---|---|
| Comptabilité fournisseurs | approve / reject supplier invoices |
| Juridique — contrats | approve / reject contracts |
| RH — notes de frais | approve / reject expense reports |
| Audit interne | read everything, including the global audit log; change nothing |
| Administrateur | manage accounts and roles; approves nothing (separation of duties) |

Permissions are checked again when saving, not only hidden in the screen.
Logins, failed attempts, locks, refused actions and account changes all go to
the append-only audit log. Passwords are stored as salted hashes. In production
this is replaced by the company's SSO (with MFA); the roles and checks stay.

## The simulated mode

Extraction runs deterministically (no API keys, no network, no paid service) so
it can't break on stage: the stored document set is the ground truth, and each
path returns a faithful or degraded copy depending on the document format.
Swapping in a real OCR or VLM call only changes the body of the two functions
in `extraction.py` — the interface and everything downstream stay the same.

## Reviewer assistant

The "Demander à l'agent" panel answers a reviewer's questions about the selected
invoice set (why it is flagged, how much is overbilled, what was delivered for a
line, why the VLM was used, who approved it). It is fully offline and
deterministic: it picks the right lookup over the stored data, every number is
computed in code, each answer lists its sources, and it never approves or pays.
In production, an LLM could word the answers on top of the same lookup tools,
with the facts still coming from code.
