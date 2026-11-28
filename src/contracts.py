"""Third control on the same engine: a contract checked against the legal
team's clause checklist — plus a summary that cannot invent a clause.

    read the contract -> find each clause and its key value, WITH the exact
    sentence it comes from -> check it against the CHECKLIST -> flag every
    problem with its quote -> grounded summary, verified by code -> a lawyer
    approves or rejects -> hand over -> audit log

Why it matters for a holding: before acquiring a company, its key contracts
must be reviewed (change-of-control clauses, exclusivity, liability caps...).

Grounding rules (the guard-rails asked for: cite a source, show uncertainty,
keep a human in control):
  - every value found carries its clause number and the exact sentence quoted;
  - each topic has a status: found / unclear (clause there, value not
    readable -> a lawyer must read it) / absent;
  - the summary is built ONLY from those findings, and `verify_summary` checks
    that every quote really is in the contract and every number in a sentence
    appears in its quote. A sentence that fails is a summary that is blocked.

Simulated reader: clauses are located by their titles and values read with
fixed patterns (deterministic, offline). In production an LLM would do this
step, but it must return the quote too, and the same `verify_summary` rejects
anything it cannot find in the text. All contracts and parties are fictional.
"""

from __future__ import annotations

import glob
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

from src.extraction import CHEAP_COST, CHEAP_LATENCY
from src.reconciliation import Discrepancy

CTR_DIR = Path(__file__).resolve().parent.parent / "data" / "contracts"


class Clause(BaseModel):
    clause_id: str            # "Art. 3" — what flags and summary lines cite
    title: str
    text: str


class Contract(BaseModel):
    contract_id: str          # "CTR-01"
    title: str
    contract_type: str
    counterparty: str         # fictional
    our_entity: str
    annual_value: float       # MAD HT
    start_date: str
    clauses: list[Clause]
    scenario: str = ""
    ground_truth: list[str] = Field(default_factory=list)


class Checklist(BaseModel):
    """The legal team's reference. Change this file, change the control."""
    name: str
    version: str
    required_topics: list[str]
    max_payment_days: int
    max_notice_days: int
    max_tacit_renewal_months: int
    min_liability_cap_pct: float
    allowed_courts: list[str]
    flag_if_present: list[str]


# topic -> (words in the clause TITLE that identify it, French label)
TOPICS = {
    "object":          (["objet"], "Objet et parties"),
    "renewal":         (["durée", "reconduction"], "Durée et reconduction"),
    "payment":         (["paiement"], "Conditions de paiement"),
    "penalties":       (["pénalités"], "Pénalités de retard"),
    "liability":       (["responsabilité"], "Responsabilité"),
    "termination":     (["résiliation"], "Résiliation et préavis"),
    "confidentiality": (["confidentialité"], "Confidentialité"),
    "data_protection": (["données personnelles"], "Protection des données (loi 09-08)"),
    "jurisdiction":    (["litiges", "droit applicable"], "Litiges et juridiction"),
}
# Risky clauses can hide inside any article: searched in every clause's TEXT.
SPECIAL = {
    "change_of_control": (["changement de contrôle"], "Changement de contrôle"),
    "exclusivity":       (["exclusivité"], "Exclusivité"),
}
LABEL = {k: v[1] for k, v in {**TOPICS, **SPECIAL}.items()}

KIND_FR = {
    "missing_clause": "Clause obligatoire absente",
    "unclear_clause": "Clause à lire par un juriste",
    "payment_terms_too_long": "Délai de paiement trop long",
    "notice_too_long": "Préavis trop long",
    "tacit_renewal_too_long": "Reconduction tacite trop longue",
    "liability_cap_too_low": "Plafond de responsabilité trop bas",
    "foreign_jurisdiction": "Tribunaux hors Maroc",
    "change_of_control": "Clause de changement de contrôle",
    "exclusivity": "Clause d'exclusivité",
}
STATUS_FR = {"found": "✅ trouvée", "unclear": "⚠️ incertaine", "absent": "❌ absente"}


@dataclass
class Finding:
    topic: str
    status: str                       # found | unclear | absent
    value: Optional[float | str] = None   # normalised: days, months, %, city...
    display: str = ""                 # the value exactly as written ("6 mois")
    clause_id: str = ""
    quote: str = ""                   # the exact sentence it comes from


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.;])\s+", text) if s.strip()]


def _search(clause: Clause, pattern: str):
    """First sentence of the clause matching `pattern` -> (match, sentence)."""
    for s in _sentences(clause.text):
        m = re.search(pattern, s, flags=re.IGNORECASE)
        if m:
            return m, s
    return None, ""


def _to_days(n: int, unit: str) -> int:
    return n * 30 if unit.lower().startswith("mois") else n


def _to_months(n: int, unit: str) -> int:
    return n * 12 if unit.lower().startswith("an") else n


def _read_topic(topic: str, c: Clause) -> Finding:
    """Read the key value of one clause, keeping its quote."""
    first = _sentences(c.text)[0]
    f = Finding(topic, "found", clause_id=c.clause_id)
    if topic == "payment":
        m, s = _search(c, r"payables? à (\d+)\s*jours")
        if m:
            f.value, f.display, f.quote = int(m.group(1)), f"{m.group(1)} jours", s
    elif topic == "termination":
        m, s = _search(c, r"préavis de (\d+)\s*(jours|mois)")
        if m:
            f.value = _to_days(int(m.group(1)), m.group(2))
            f.display, f.quote = f"{m.group(1)} {m.group(2)}", s
    elif topic == "renewal":
        m, s = _search(c, r"reconduit tacitement par périodes?(?: successives)? de "
                          r"(\d+)\s*(mois|ans?)")
        if m:
            f.value = _to_months(int(m.group(1)), m.group(2))
            f.display, f.quote = f"{m.group(1)} {m.group(2)}", s
        elif "tacite" not in c.text.lower():
            f.value, f.display, f.quote = 0, "", first     # no tacit renewal
    elif topic == "liability":
        m, s = _search(c, r"limitée à (\d+)\s*%")
        if m:
            f.value, f.display, f.quote = float(m.group(1)), f"{m.group(1)} %", s
    elif topic == "jurisdiction":
        m, s = _search(c, r"tribunaux de commerce de ([A-ZÀ-Ý][\wÀ-ÿ-]+)")
        if m:
            f.value = f.display = m.group(1)
            f.quote = s
    elif topic == "object":
        m, s = _search(c, r"pour objet")
        f.value, f.quote = "présente", s or first
    else:                                   # presence is what matters
        f.value, f.display, f.quote = "présente", "", first
    if not f.quote:                         # clause there, value not readable
        f.status, f.quote = "unclear", first
    return f


def read_contract(contract: Contract) -> dict[str, Finding]:
    """One Finding per topic (found / unclear / absent), each with its source."""
    out: dict[str, Finding] = {}
    for topic, (words, _) in TOPICS.items():
        clause = next((c for c in contract.clauses
                       if any(w in c.title.lower() for w in words)), None)
        out[topic] = _read_topic(topic, clause) if clause else Finding(topic, "absent")
    for topic, (words, _) in SPECIAL.items():
        out[topic] = Finding(topic, "absent")
        for c in contract.clauses:
            s = next((s for s in _sentences(c.text)
                      if any(w in s.lower() for w in words)), None)
            if s:
                out[topic] = Finding(topic, "found", "présente", "", c.clause_id, s)
                break
    return out


# --------------------------------------------------------------------------
# The check
# --------------------------------------------------------------------------

HIGH_IF_MISSING = {"liability", "confidentiality", "data_protection", "jurisdiction"}


def check_contract(contract: Contract, checklist: Checklist,
                   findings: Optional[dict[str, Finding]] = None) -> list[Discrepancy]:
    fd = findings or read_contract(contract)
    out: list[Discrepancy] = []

    def quoted(f: Finding) -> str:
        return f" « {f.quote} »"

    for topic in checklist.required_topics:
        if fd[topic].status == "absent":
            out.append(Discrepancy(
                "missing_clause", "", f"Aucune clause « {LABEL[topic]} » dans le contrat.",
                "présente", "absente", "high" if topic in HIGH_IF_MISSING else "medium"))
    for f in fd.values():
        if f.status == "unclear" and f.topic in checklist.required_topics + ["renewal"]:
            out.append(Discrepancy(
                "unclear_clause", f.clause_id,
                f"{LABEL[f.topic]} : clause présente mais sans valeur lisible — "
                f"à lire par un juriste.{quoted(f)}", "valeur chiffrée", "non lisible", "low"))

    def over(topic, kind, limit, unit, severity="medium"):
        f = fd[topic]
        if f.status == "found" and isinstance(f.value, (int, float)) and f.value > limit:
            out.append(Discrepancy(
                kind, f.clause_id,
                f"{LABEL[topic]} : {f.display}, au-delà de la grille ({limit} {unit}).{quoted(f)}",
                limit, f.value, severity, f.value - limit))

    over("payment", "payment_terms_too_long", checklist.max_payment_days, "jours")
    over("termination", "notice_too_long", checklist.max_notice_days, "jours")
    over("renewal", "tacit_renewal_too_long", checklist.max_tacit_renewal_months, "mois")

    li = fd["liability"]
    if li.status == "found" and li.value < checklist.min_liability_cap_pct:
        out.append(Discrepancy(
            "liability_cap_too_low", li.clause_id,
            f"Responsabilité plafonnée à {li.display} de la valeur annuelle, minimum "
            f"{checklist.min_liability_cap_pct:.0f} %.{quoted(li)}",
            checklist.min_liability_cap_pct, li.value, "high",
            li.value - checklist.min_liability_cap_pct))

    ju = fd["jurisdiction"]
    if ju.status == "found" and ju.value not in checklist.allowed_courts:
        out.append(Discrepancy(
            "foreign_jurisdiction", ju.clause_id,
            f"Litiges soumis aux tribunaux de {ju.value}, hors des juridictions "
            f"admises.{quoted(ju)}", "Maroc", ju.value, "high"))

    for topic in checklist.flag_if_present:
        f = fd[topic]
        if f.status == "found":
            out.append(Discrepancy(
                topic, f.clause_id, f"{LABEL[topic]} : à évaluer avant toute signature "
                f"ou opération sur la société.{quoted(f)}", "absente", "présente",
                "high" if topic == "change_of_control" else "medium"))
    return out


def count_checks(checklist: Checklist) -> int:
    """Required clauses + the 5 value rules + the risky-clause searches."""
    return len(checklist.required_topics) + 5 + len(checklist.flag_if_present)


# --------------------------------------------------------------------------
# Grounded summary + its verification
# --------------------------------------------------------------------------

@dataclass
class SummaryLine:
    text: str
    status: str           # found | unclear | absent
    topic: str = ""
    clause_id: str = ""
    quote: str = ""


TEMPLATES = {
    "payment": "Paiement des factures à {d}.",
    "termination": "Résiliation possible avec un préavis de {d}.",
    "liability": "Responsabilité plafonnée à {d} de la valeur annuelle.",
    "jurisdiction": "Litiges : tribunaux de commerce de {d}.",
    "confidentiality": "Une clause de confidentialité est prévue.",
    "data_protection": "Une clause de protection des données personnelles est prévue.",
    "penalties": "Des pénalités de retard sont prévues.",
    "change_of_control": "⚠️ Le contrat contient une clause de changement de contrôle.",
    "exclusivity": "⚠️ Le contrat contient une clause d'exclusivité.",
}


def summarize(contract: Contract, findings: Optional[dict[str, Finding]] = None
              ) -> list[SummaryLine]:
    """Summary built only from findings: every sentence carries its source."""
    fd = findings or read_contract(contract)
    lines = []
    for topic, f in fd.items():
        if f.status == "absent":
            if topic in ("object", "penalties", *SPECIAL):
                continue          # optional: absence is not news
            lines.append(SummaryLine(f"❌ Aucune clause « {LABEL[topic]} » trouvée.",
                                     "absent", topic))
        elif f.status == "unclear":
            lines.append(SummaryLine(
                f"⚠️ {LABEL[topic]} : clause présente mais valeur non lisible — "
                "à vérifier par un juriste.", "unclear", topic, f.clause_id, f.quote))
        elif topic == "object":
            lines.append(SummaryLine(f.quote, "found", topic, f.clause_id, f.quote))
        elif topic == "renewal":
            text = (f"Reconduction tacite par périodes de {f.display}." if f.value
                    else "Pas de reconduction tacite.")
            lines.append(SummaryLine(text, "found", topic, f.clause_id, f.quote))
        else:
            lines.append(SummaryLine(TEMPLATES[topic].format(d=f.display), "found",
                                     topic, f.clause_id, f.quote))
    return lines


def verify_summary(contract: Contract, lines: list[SummaryLine]) -> list[str]:
    """Problems found; an empty list means every sentence is backed by the
    contract. Checks: the cited clause exists, the quote is in it word for
    word, and every number in the sentence appears in the quote. A sentence
    saying a clause is absent is checked by reading the contract again."""
    clauses = {c.clause_id: c.text for c in contract.clauses}
    fresh = read_contract(contract)
    problems = []
    for ln in lines:
        nums = re.findall(r"\d+", ln.text)
        if not ln.clause_id:
            if ln.status != "absent" or fresh.get(ln.topic, Finding("", "found")).status != "absent":
                problems.append(f"Phrase sans source : « {ln.text} »")
            continue
        if ln.clause_id not in clauses:
            problems.append(f"Clause citée inexistante ({ln.clause_id}) : « {ln.text} »")
        elif ln.quote not in clauses[ln.clause_id]:
            problems.append(f"Citation introuvable dans {ln.clause_id} : « {ln.text} »")
        elif not set(nums) <= set(re.findall(r"\d+", ln.quote)):
            problems.append(f"Chiffre absent de la citation {ln.clause_id} : « {ln.text} »")
    return problems


# --------------------------------------------------------------------------
# Loading and storing
# --------------------------------------------------------------------------

def load_checklist() -> Checklist:
    return Checklist.model_validate_json(
        (CTR_DIR / "checklist.json").read_text(encoding="utf-8"))


def load_contracts() -> list[Contract]:
    return [Contract.model_validate_json(Path(p).read_text(encoding="utf-8"))
            for p in sorted(glob.glob(str(CTR_DIR / "CTR-*.json")))]


def process_contract(contract: Contract, checklist: Optional[Checklist] = None,
                     path=None) -> int:
    """Run the clause check and persist it through the SAME store."""
    from src import store

    checklist = checklist or load_checklist()
    flags = check_contract(contract, checklist)
    read = store.ReadInfo(path="cheap", confidence=0.95, cost=CHEAP_COST,
                          latency=CHEAP_LATENCY, escalated_to_human=False,
                          reason="contract text read directly")
    return store.save_case(contract.contract_id, "contract", contract.contract_id,
                           contract.counterparty, "clean", contract.model_dump_json(),
                           read, flags, f"clause_check:{checklist.version}", path)
