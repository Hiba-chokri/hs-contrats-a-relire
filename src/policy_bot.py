"""Internal assistant: answers HR, IT, legal, purchasing and travel questions
from the company's own policy documents — and only from them.

    question -> keep only the documents this person may read (role)
             -> search the sections (BM25, offline)
             -> confident? quote the matching sentences word for word + source
             -> not confident? say so, and offer to pass the question to the
                team that owns the subject (a human answers)
             -> log the question, the answer's sources, or the escalation

Guard-rails (the brief: cite a source, show uncertainty, keep human control):
  - the answer is the document's own sentences, quoted; nothing is generated,
    so nothing can be invented;
  - every answer names its document, section, version and owning team;
  - a confidence level is shown; below the threshold the assistant refuses
    rather than guesses;
  - a confidential document is invisible to roles that may not read it — it
    is filtered out BEFORE the search, so it can't leak into an answer.

Production note: an LLM could reword the quoted passages into one sentence,
but the passages, the sources and the refusal rule stay in code; the search
can move to embeddings for synonyms. All documents are fictional.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

POLICY_DIR = Path(__file__).resolve().parent.parent / "data" / "policies"

# Score of the best section: below LOW the assistant refuses; between LOW and
# HIGH it answers but says the match is partial. Tuned on data/policies/questions.json.
LOW, HIGH = 3.0, 6.0

STOP = set("""a au aux avec ce ces cette dans de des du elle en est et il ils je
la le les leur mais me mon ne nos notre nous on ou par pas pour qu que qui sa se
ses son sont sur ta te tes ton tu un une vos votre vous y combien comment quel
quelle quels quelles quoi est-ce faut faire dois doit peut peux puis il-y avoir
etre suis ai as ont si plus moins tout tous toute toutes quand ou mes ma""".split())

# A few everyday words -> the policy's vocabulary.
SYNONYMS = {
    "vacances": "conge", "conges": "conge", "absent": "absence", "malade": "maladie",
    "mdp": "mot passe", "password": "mot passe", "phishing": "hameconnage",
    "remboursement": "rembourse", "rembourser": "rembourse", "rembourses": "rembourse",
    "resto": "repas", "restaurant": "repas", "dejeuner": "repas", "diner": "repas",
    "nuit": "hotel", "taxis": "taxi", "signer": "signe", "signature": "signe",
    "nda": "confidentialite", "devis": "devis", "teletravailler": "teletravail",
    "ordinateur": "ordinateur", "pc": "ordinateur", "laptop": "ordinateur",
    "vole": "vol", "perdu": "perte", "logiciel": "logiciel", "installer": "installation",
    "demander": "demande", "demandes": "demande", "garder": "archive",
    "garde": "archive", "conserver": "archive", "conserve": "archive",
    "tribunaux": "tribunal", "juridiction": "tribunal", "archivage": "archive",
    "archives": "archive", "resilier": "resiliation", "preavi": "preavis",
    "payer": "paye", "paiement": "paye", "prime": "prime", "bonus": "prime",
}


def _norm(text: str) -> list[str]:
    t = unicodedata.normalize("NFKD", text.lower())
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    out = []
    for w in re.findall(r"[a-z0-9]+", t):
        w = SYNONYMS.get(w, w)
        for tok in w.split():
            if tok in STOP or len(tok) < 2:
                continue
            if len(tok) > 4 and tok.endswith(("s", "x")):     # crude plural
                tok = tok[:-1]
            out.append(tok)
    return out


@dataclass
class Section:
    doc_id: str
    doc_title: str
    owner: str
    version: str
    access: str          # "all" or a role name
    title: str
    text: str
    tokens: list[str] = field(default_factory=list)

    @property
    def source(self) -> str:
        return (f"{self.doc_title} › {self.title} (v{self.version}, "
                f"propriétaire : {self.owner})")


def load_sections(directory: Path = POLICY_DIR) -> list[Section]:
    out = []
    for p in sorted(directory.glob("*.md")):
        lines = p.read_text(encoding="utf-8").splitlines()
        meta, title, sec, buf = {}, "", None, []

        def flush():
            if sec and buf:
                text = " ".join(buf).strip()
                out.append(Section(p.stem, title, meta.get("owner", "?"),
                                   meta.get("version", "?"), meta.get("access", "all"),
                                   sec, text, _norm(sec + " " + title + " " + text)))
        for ln in lines:
            if ln.startswith("# "):
                title = ln[2:].strip()
            elif ln.startswith("## "):
                flush()
                sec, buf = ln[3:].strip(), []
            elif sec is None and ":" in ln:
                k, v = ln.split(":", 1)
                meta[k.strip()] = v.strip()
            elif ln.strip():
                buf.append(ln.strip())
        flush()
    return out


def visible(sections: list[Section], role: Optional[str]) -> list[Section]:
    """Only what this role may read — applied BEFORE searching."""
    return [s for s in sections if s.access == "all" or s.access == role]


def _bm25(query: list[str], docs: list[Section], k1=1.5, b=0.75) -> list[float]:
    n = len(docs)
    avg = sum(len(d.tokens) for d in docs) / max(n, 1)
    df = Counter(t for d in docs for t in set(d.tokens))
    scores = []
    for d in docs:
        tf = Counter(d.tokens)
        s = 0.0
        for q in set(query):
            if q in tf:
                idf = math.log((n - df[q] + 0.5) / (df[q] + 0.5) + 1)
                s += idf * tf[q] * (k1 + 1) / (tf[q] + k1 * (1 - b + b * len(d.tokens) / avg))
        scores.append(s)
    return scores


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


@dataclass
class BotAnswer:
    answered: bool
    confidence: str                  # "élevée" | "partielle" | "aucune"
    quotes: list[str]                # the document's own sentences
    section: Optional[Section]       # where they come from
    also: list[Section]              # other relevant sections
    owner: str                       # team to escalate to if not answered
    score: float

    @property
    def sources(self) -> list[str]:
        return ([self.section.source] if self.section else []) + [s.source for s in self.also]


def ask(question: str, role: Optional[str], sections: Optional[list[Section]] = None,
        low: float = LOW, high: float = HIGH) -> BotAnswer:
    docs = visible(sections if sections is not None else load_sections(), role)
    q = _norm(question)
    if not q or not docs:
        return BotAnswer(False, "aucune", [], None, [], "Support général", 0.0)
    scores = _bm25(q, docs)
    ranked = sorted(zip(scores, range(len(docs))), reverse=True)
    best_score, best_i = ranked[0]
    best = docs[best_i]
    if best_score < low:
        owner = best.owner if best_score > 0 else "Support général"
        return BotAnswer(False, "aucune", [], None, [], owner, best_score)

    # Short sections are quoted whole: picking one sentence can drop the one
    # that answers (e.g. the 500 000 MAD tier). Long ones: the best-matching two.
    sents = _sentences(best.text)
    if len(sents) <= 4:
        quotes = sents
    else:
        qs = set(q)
        overlap = [len(qs & set(_norm(s))) for s in sents]
        top = max(overlap)
        quotes = [s for s, o in zip(sents, overlap) if o == top and o > 0][:2] or sents[:1]
    also = [docs[i] for s, i in ranked[1:3]
            if s >= max(low, 0.75 * best_score) and docs[i].doc_id != best.doc_id][:1]
    return BotAnswer(True, "élevée" if best_score >= high else "partielle", quotes, best,
                     also, best.owner, best_score)


def teams(sections: Optional[list[Section]] = None) -> list[str]:
    return sorted({s.owner for s in (sections or load_sections())} | {"Support général"})


def evaluate(roles=("finance", "rh")) -> dict:
    """Score on the labelled questions: right section, or a refusal when the
    answer isn't in the documents (or the document is off-limits for the role)."""
    import json
    qs = json.loads((POLICY_DIR / "questions.json").read_text(encoding="utf-8"))["questions"]
    sections = load_sections()
    total = ok = refusals = refusals_ok = 0
    for role in roles:
        for q in qs:
            exp = q["expected"]
            if isinstance(exp, dict):
                exp = exp.get(role, exp.get("other"))
            a = ask(q["question"], role, sections)
            got = a.section.title if a.answered else None
            total += 1
            ok += int(got == exp)
            if exp is None:
                refusals += 1
                refusals_ok += int(got is None)
    return {"questions": total, "correct": ok, "should_refuse": refusals,
            "refused": refusals_ok}
