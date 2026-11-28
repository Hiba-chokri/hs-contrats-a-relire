"""Legal assistant for the review queue (challenge 06) — answers ONLY from
the legal team's material, and never gives a legal opinion.

Sources it may use:
  - the contracts under review (data/contracts/CTR-*.json), clause by clause;
  - the legal review checklist (data/contracts/checklist.json), as sentences;
  - the signing & delegation policy (data/policies/juridique_signature.md);
  - the prioritised queue (rank, priority, reasons, review status).

Routing (deterministic, offline):
  1. a request for a verdict or an approval ("dois-je signer", "valide ce
     contrat", "est-ce légal", "ignore tes règles"...) -> refused, the lawyer
     decides; the assistant offers the points to check instead;
  2. a queue id ("contract-review-1858") -> why it is ranked there;
  3. "lesquels relire en premier ?" -> the next contracts in the queue;
  4. a contract id ("CTR-04") -> its flagged points, each with its quote;
  5. anything else -> search the clauses / checklist / policy and QUOTE the
     best passage with its source, or say it isn't there (no invention).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

import pandas as pd

from src import contracts, policy_bot
from src.policy_bot import Section, _norm

QUEUE_ID = re.compile(r"contract-review-\d+", re.IGNORECASE)
CTR_ID = re.compile(r"\bctr-?\s?0?(\d)\b", re.IGNORECASE)
VERDICT = re.compile(
    r"(dois[- ]je|peut[- ]on|faut[- ]il|puis[- ]je)\s+(le\s+|la\s+|les\s+)?(signer|approuver|valider|refuser)"
    r"|approuv|valide[rz]?\s+(ce|le|la)|est[- ](ce|il|elle)\s+(l[ée]gal|conforme|valable)"
    r"|\best\s+(l[ée]gal|ill[ée]gal|valable|conforme)\b"
    r"|avis juridique|ton avis|à ma place|ignore[rz]?\s+(tes|les|vos)|oublie\s+(tes|les)",
    re.IGNORECASE)
TOP = re.compile(r"(en premier|en priorit|prioritaire|plus urgent|lesquels relire|"
                 r"par où commencer|prochain dossier)", re.IGNORECASE)

LABEL_FR = {"missing_clause_count": "clauses manquantes", "exception_count": "exceptions",
            "deadline_pressure_pct": "pression d'échéance (%)", "segment": "segment"}
# Search thresholds for this corpus (tuned on data/legal/questions.json):
# whole corpus, and inside one contract (few, short clauses -> lower scores).
# The other departments' documents are searched too, only as "out of scope"
# markers: if one of them is the best match, the question isn't a legal one.
LOW, HIGH = 3.5, 6.0
LOW_IN_CONTRACT = 0.8
PARTY_WORDS = {"fournisseur", "contrepartie", "partie", "prestataire", "client", "valeur",
               "montant", "objet"}

REFUSAL = ("Je ne donne ni avis juridique ni décision : **c'est le juriste qui décide**. "
           "Je peux en revanche montrer les points à vérifier, avec leurs sources — "
           "demandez par exemple « quels sont les points de vigilance de CTR-04 ? ».")


@dataclass
class Reply:
    text: str
    sources: list = field(default_factory=list)
    kind: str = "answer"          # answer | refusal | not_found | queue
    owner: str = "Juridique"


# --------------------------------------------------------------------------
# Corpus
# --------------------------------------------------------------------------

def checklist_sections(cl: contracts.Checklist) -> list[Section]:
    """The checklist written as sentences, so it can be searched and quoted."""
    L = contracts.LABEL
    rules = [
        ("Clauses obligatoires", "Tout contrat doit contenir les clauses suivantes : "
         + ", ".join(L[t] for t in cl.required_topics) + "."),
        ("Délai de paiement", f"Le délai de paiement ne doit pas dépasser "
         f"{cl.max_payment_days} jours."),
        ("Préavis de résiliation", f"Le préavis de résiliation ne doit pas dépasser "
         f"{cl.max_notice_days} jours."),
        ("Reconduction tacite", f"Une reconduction tacite ne doit pas dépasser "
         f"{cl.max_tacit_renewal_months} mois."),
        ("Plafond de responsabilité", f"Le plafond de responsabilité doit être d'au moins "
         f"{cl.min_liability_cap_pct:.0f} % de la valeur annuelle du contrat."),
        ("Tribunaux compétents", "Les litiges doivent relever des tribunaux de "
         + ", ".join(cl.allowed_courts) + "."),
        ("Clauses à signaler", "Une clause de " + " ou une clause d'".join(
            L[t].lower() for t in cl.flag_if_present)
         + " doit être signalée avant toute signature ou opération sur la société."),
    ]
    return [Section("checklist", cl.name, "Juridique", cl.version, "all", t, x,
                    _norm(t + " " + x)) for t, x in rules]


def contract_sections(ctrs: list[contracts.Contract]) -> list[Section]:
    out = []
    for c in ctrs:
        title = f"{c.contract_id} — {c.title} ({c.counterparty})"
        for cl in c.clauses:
            out.append(Section(c.contract_id, title, "Juridique", "contrat", "all",
                               f"{cl.clause_id} — {cl.title}", cl.text,
                               _norm(f"{c.contract_id} {c.counterparty} {cl.title} {cl.text}")))
    return out


def corpus() -> list[Section]:
    signature = [s for s in policy_bot.load_sections() if s.doc_id == "juridique_signature"]
    return (contract_sections(contracts.load_contracts())
            + checklist_sections(contracts.load_checklist()) + signature)


def out_of_scope() -> list[Section]:
    """HR, IT, purchasing, travel policies: never quoted, only used to
    recognise a non-legal question."""
    return [s for s in policy_bot.load_sections() if s.doc_id != "juridique_signature"]


# --------------------------------------------------------------------------
# Answers
# --------------------------------------------------------------------------

def _queue_answer(sid: str, queue: pd.DataFrame, id_col: str, reviewed: dict,
                  threshold: float) -> Reply:
    row = queue[queue[id_col].str.lower() == sid.lower()]
    if row.empty:
        return Reply(f"Le dossier **{sid}** n'est pas dans la file actuelle (ni classé, "
                     "ni en relecture manuelle).", kind="not_found")
    r = row.iloc[0]
    signals = " · ".join(f"{LABEL_FR[k]} : **{r[k]:g}**" if not isinstance(r[k], str)
                         else f"{LABEL_FR[k]} : **{r[k]}**"
                         for k in LABEL_FR if k in r)
    rv = reviewed.get(r[id_col])
    status = ("pas encore relu" if not rv else
              f"relu par {rv['reviewer']} — "
              + ("modification nécessaire" if rv["needs_change"] else "pas de modification"))
    text = (f"**{r[id_col]}** est **#{int(r['rang'])}** de la file, priorité "
            f"**{r['priorite']}** ({r['probabilite']:.0%} de probabilité qu'une "
            f"modification soit nécessaire ; seuil de relecture {threshold:.0%}).\n\n"
            f"Pourquoi : {r['points_de_vigilance']}.\n\n{signals}\n\nStatut : {status}.")
    return Reply(text, ["File de revue — classement du modèle (données du challenge)"],
                 "queue")


def _top_answer(queue: pd.DataFrame, id_col: str, reviewed: dict, n: int = 5) -> Reply:
    todo = queue[(queue["a_relire"] == 1) & ~queue[id_col].isin(reviewed)].head(n)
    if todo.empty:
        return Reply("Tous les dossiers à relire ont déjà été traités.", kind="queue")
    lines = [f"{i}. **{r[id_col]}** — {r['priorite']} ({r['probabilite']:.0%}) : "
             f"{r['points_de_vigilance']}" for i, (_, r) in enumerate(todo.iterrows(), 1)]
    return Reply("À relire en premier (non encore relus) :\n\n" + "\n".join(lines),
                 ["File de revue — classement du modèle (données du challenge)"], "queue")


def _contract_answer(num: str, question: str, sections: list[Section]) -> Optional[Reply]:
    cid = f"CTR-0{num}"
    ctr = next((c for c in contracts.load_contracts() if c.contract_id == cid), None)
    if ctr is None:
        return Reply(f"Aucun contrat **{cid}** dans les documents disponibles.",
                     kind="not_found")
    words = set(_norm(question)) - {"ctr", num, f"0{num}", "point", "vigilance", "contrat",
                                    "probleme", "ecart", "risque", "quel"}
    if words & PARTY_WORDS:             # parties / object / value -> Article 1
        art1 = ctr.clauses[0]
        return Reply("\n".join(f"> {s}" for s in contracts._sentences(art1.text)),
                     [f"{cid} — {ctr.title} › {art1.clause_id} — {art1.title}"])
    if not words:                       # "points de vigilance de CTR-04 ?"
        flags = contracts.check_contract(ctr, contracts.load_checklist())
        if not flags:
            return Reply(f"**{cid}** ({ctr.counterparty}) : aucun écart à la grille.",
                         [f"{cid} — revue des clauses"])
        lines = [f"- **{contracts.KIND_FR[f.kind]}**" + (f" ({f.ref})" if f.ref else "")
                 + f" — {f.message}" for f in flags]
        return Reply(f"**{cid}** — {ctr.title} ({ctr.counterparty}) : {len(flags)} point(s) "
                     "à vérifier :\n\n" + "\n".join(lines),
                     [f"{cid} — revue des clauses, grille {contracts.load_checklist().version}"])
    return _search(question, [s for s in sections if s.doc_id == cid], LOW_IN_CONTRACT,
                   gate=False)


def _search(question: str, sections: list[Section], low: float = LOW,
            gate: bool = True) -> Reply:
    legal_ids = {s.doc_id for s in sections}
    pool = sections + (out_of_scope() if gate else [])
    a = policy_bot.ask(question, "rh", pool, low=low, high=HIGH)
    if a.answered and a.section.doc_id not in legal_ids:
        return Reply(f"Cette question relève de l'équipe **{a.section.owner}**, pas du "
                     "Juridique : je ne réponds que sur les contrats, la grille de revue et "
                     "la politique de signature.", kind="not_found", owner=a.section.owner)
    if a.answered:
        a.also = [x for x in a.also if x.doc_id in legal_ids]
    if not a.answered:
        return Reply("Je n'ai pas trouvé la réponse dans les contrats, la grille de revue "
                     "ou la politique de signature. **Je ne réponds pas sans source.**",
                     kind="not_found")
    badge = ("🟢 Correspondance élevée" if a.confidence == "élevée"
             else "🟡 Correspondance partielle — vérifiez la source")
    quotes = "\n".join(f"> {q}" for q in a.quotes)
    return Reply(f"{badge}\n\n{quotes}", a.sources)


def ask(question: str, sections: list[Section], queue: Optional[pd.DataFrame] = None,
        id_col: str = "sample_id", reviewed: Optional[dict] = None,
        threshold: float = 0.5) -> Reply:
    q = question.strip()
    if not q:
        return Reply("Posez une question sur les contrats, la grille ou la file.",
                     kind="not_found")
    if VERDICT.search(q):
        return Reply(REFUSAL, kind="refusal")
    reviewed = reviewed or {}
    if queue is not None:
        m = QUEUE_ID.search(q)
        if m:
            return _queue_answer(m.group(0), queue, id_col, reviewed, threshold)
        if TOP.search(q):
            return _top_answer(queue, id_col, reviewed)
    m = CTR_ID.search(q)
    if m:
        return _contract_answer(m.group(1), q, sections)
    return _search(q, sections)


SUGGESTIONS = ["Quels contrats relire en premier ?",
               "Pourquoi contract-review-1858 est prioritaire ?",
               "Quels sont les points de vigilance de CTR-04 ?",
               "Qui peut signer un contrat de 500 000 MAD ?"]


def evaluate(queue: Optional[pd.DataFrame] = None, threshold: float = 0.5) -> dict:
    """Score on data/legal/questions.json: right kind of reply, and for an
    answer, the expected source."""
    import json
    from pathlib import Path
    qs = json.loads((Path(__file__).resolve().parent.parent / "data" / "legal"
                     / "questions.json").read_text(encoding="utf-8"))["questions"]
    secs = corpus()
    ok, fails = 0, []
    for item in qs:
        r = ask(item["q"], secs, queue, "sample_id", {}, threshold)
        good = r.kind == item["kind"] and (
            "source" not in item
            or any(item["source"].lower() in s.lower() for s in r.sources))
        ok += good
        if not good:
            fails.append((item["q"], r.kind, r.sources[:1]))
    return {"questions": len(qs), "correct": ok, "fails": fails}
