"""Reviewer assistant: answers a reviewer's questions about ONE document set.

Design rules (the same ones as the rest of the agent):
  - Grounded: every answer is built from lookup tools over the data the agent
    already holds — the purchase order, the delivery note, the EXTRACTED invoice,
    the flags, the routing decision, the human review and the audit log.
  - No model arithmetic: every number comes from code in this module.
  - Sourced: each answer lists which document / line it came from. The sources
    are collected by code from the tools that ran, not claimed by a model.
  - Honest: if the data doesn't hold the answer, it says so instead of guessing.
  - Read-only: it explains; it never approves, rejects or pays.

It runs fully offline: a deterministic French intent matcher picks the right
lookup and formats the answer. No network, no API key, no cost, and the same
answer every time on stage. (In production an LLM could word the answers on
top of the same lookup tools; the facts would still come from code.)
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from src.schemas import DocumentSet, Invoice

# --------------------------------------------------------------------------
# French labels and formatting
# --------------------------------------------------------------------------

KIND_FR = {
    "price_mismatch": "Écart de prix unitaire",
    "overbilling_qty": "Quantité facturée > livrée",
    "not_delivered": "Article non livré",
    "line_math_error": "Erreur de calcul (ligne)",
    "unexpected_item": "Article non commandé",
    "missing_from_invoice": "Article commandé non facturé",
    "subtotal_mismatch": "Sous-total incohérent",
    "total_mismatch": "Total TTC incohérent",
    "delivery_before_order": "Livraison datée avant la commande",
}
SEVERITY_FR = {"high": "élevée", "medium": "moyenne", "low": "faible"}
FORMAT_FR = {"clean": "PDF natif", "photo": "photo", "scan": "scan"}
REASON_FR = {
    "front-door triage sent hard page straight to VLM":
        "le tri à l'entrée a reconnu une page difficile et l'a envoyée directement "
        "au VLM, sans tentative économique inutile",
    "cheap output passed exit check":
        "la lecture économique (OCR + petit LLM) a passé le contrôle de sortie : "
        "confiance élevée, champs complets, calculs cohérents",
    "exit check failed — escalated to VLM (crop region in prod)":
        "la lecture économique a échoué au contrôle de sortie, le document a été "
        "relu par le VLM",
}
HUMAN_SUFFIX = "; low VLM confidence — escalated to human"


def mad(x: Optional[float]) -> str:
    if x is None:
        return "—"
    return f"{x:,.2f}".replace(",", " ").replace(".", ",") + " MAD"


def qty(x: float) -> str:
    return f"{int(x):,}".replace(",", " ") if x == int(x) else f"{x:,.2f}".replace(",", " ").replace(".", ",")


def reason_fr(reason: str) -> str:
    to_human = reason.endswith(HUMAN_SUFFIX)
    base = reason[: -len(HUMAN_SUFFIX)] if to_human else reason
    text = REASON_FR.get(base, base)
    if to_human:
        text += " ; confiance insuffisante même après le VLM, dossier transmis à un humain"
    return text


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    return "".join(c for c in s if not unicodedata.combining(c))


# --------------------------------------------------------------------------
# The context: everything known about one set, and the lookup tools over it
# --------------------------------------------------------------------------

@dataclass
class SetContext:
    docset: DocumentSet                # fixture: the PO and delivery note
    extraction: dict                   # store.latest_extraction(...)
    flags: list[dict]                  # store.get_discrepancies(...)
    review: Optional[dict]             # store.get_review(...)
    audit: list[dict]                  # store.audit_trail(set_id)

    @property
    def invoice(self) -> Invoice:
        """The invoice AS EXTRACTED — what the agent actually read."""
        return Invoice.model_validate(self.extraction["fields"])

    # -- helpers ----------------------------------------------------------

    def _src(self, doc: str, ref: str = "") -> str:
        ids = {"po": f"Bon de commande {self.docset.po.doc_id}",
               "bl": f"Bon de livraison {self.docset.delivery_note.doc_id}",
               "inv": f"Facture {self.invoice.doc_id} (extraite)",
               "flags": f"Écarts du traitement n°{self.extraction['id']}",
               "route": f"Décision de routage, traitement n°{self.extraction['id']}",
               "review": "Table des validations",
               "audit": "Journal d'audit"}
        return ids[doc] + (f" · ligne {ref}" if ref else "")

    def all_refs(self) -> dict[str, str]:
        refs: dict[str, str] = {}
        for items in (self.docset.po.items, self.docset.delivery_note.items,
                      self.invoice.items):
            for it in items:
                refs.setdefault(it.ref, it.label)
        return refs

    def resolve_ref(self, text: str) -> Optional[str]:
        """Find a product reference in free text: the code itself (SUCR1) or
        enough of its label (\"sucre granulé\")."""
        t = _norm(text)
        refs = self.all_refs()
        for ref in sorted(refs, key=len, reverse=True):
            if re.search(rf"\b{re.escape(ref.lower())}\b", t):
                return ref
        best, best_score = None, 0
        stop = {"de", "du", "la", "le", "les", "des", "en", "a", "l", "d"}
        for ref, label in refs.items():
            words = [w for w in re.findall(r"[a-z0-9]+", _norm(label))
                     if w not in stop and len(w) > 2]
            score = sum(1 for w in words if re.search(rf"\b{w}", t))
            # Need the distinguishing words: all of them for short labels.
            if words and score > best_score and score >= min(2, len(words)):
                best, best_score = ref, score
        return best

    # -- tools (each returns JSON-safe data with its sources) -------------

    def documents(self) -> dict:
        po, dn, inv = self.docset.po, self.docset.delivery_note, self.invoice
        return {
            "supplier": inv.supplier,
            "purchase_order": {"id": po.doc_id, "date": po.date, "currency": po.currency},
            "delivery_note": {"id": dn.doc_id, "date": dn.date, "po_ref": dn.po_ref},
            "invoice": {"id": inv.doc_id, "date": inv.date, "po_ref": inv.po_ref,
                        "due_days": inv.due_days, "currency": inv.currency},
            "sources": [self._src("po"), self._src("bl"), self._src("inv")],
        }

    def list_items(self) -> dict:
        po = {i.ref: i for i in self.docset.po.items}
        dn = {i.ref: i for i in self.docset.delivery_note.items}
        inv = {i.ref: i for i in self.invoice.items}
        rows = [{"ref": ref, "label": label,
                 "ordered_qty": po[ref].qty if ref in po else None,
                 "delivered_qty": dn[ref].qty if ref in dn else None,
                 "invoiced_qty": inv[ref].qty if ref in inv else None}
                for ref, label in self.all_refs().items()]
        return {"items": rows,
                "sources": [self._src("po"), self._src("bl"), self._src("inv")]}

    def line(self, ref: str) -> dict:
        found = self.resolve_ref(ref) or (ref if ref in self.all_refs() else None)
        if found is None:
            return {"found": False, "query": ref,
                    "known_refs": sorted(self.all_refs()), "sources": []}

        def pick(items):
            it = next((i for i in items if i.ref == found), None)
            return None if it is None else {"qty": it.qty, "unit_price": it.unit_price,
                                            "amount": it.amount}
        po = pick(self.docset.po.items)
        dn = pick(self.docset.delivery_note.items)
        inv = pick(self.invoice.items)
        sources = [self._src(d, found) for d, v in (("po", po), ("bl", dn), ("inv", inv))
                   if v is not None]
        line_flags = [self._flag_view(f) for f in self.flags if f["ref"] == found]
        if line_flags:
            sources.append(self._src("flags", found))
        return {"found": True, "ref": found, "label": self.all_refs()[found],
                "purchase_order": po,
                "delivery_note": None if dn is None else {"qty": dn["qty"]},
                "invoice": inv, "flags": line_flags, "sources": sources}

    def _flag_view(self, f: dict) -> dict:
        return {"type": KIND_FR.get(f["kind"], f["kind"]), "ref": f["ref"] or None,
                "message": f["message"], "expected": f["expected"],
                "actual": f["actual"], "gap": f["delta"],
                "severity": SEVERITY_FR.get(f["severity"], f["severity"])}

    def flags_view(self) -> dict:
        return {"count": len(self.flags),
                "flags": [self._flag_view(f) for f in self.flags],
                "sources": [self._src("flags")] if self.flags else
                           [self._src("flags"), self._src("inv")]}

    def totals(self) -> dict:
        inv = self.invoice
        lines = round(sum(i.amount if i.amount is not None else i.qty * (i.unit_price or 0)
                          for i in inv.items), 2)
        po_ht = round(sum(i.amount or 0 for i in self.docset.po.items), 2)
        return {"invoice_subtotal_ht": inv.subtotal,
                "invoice_vat": round(inv.total - inv.subtotal, 2),
                "vat_rate_percent": round(inv.tax_rate * 100, 2),
                "invoice_total_ttc": inv.total,
                "sum_of_invoice_lines_ht": lines,
                "expected_total_ttc": round(inv.subtotal * (1 + inv.tax_rate), 2),
                "purchase_order_total_ht": po_ht,
                "sources": [self._src("inv"), self._src("po")]}

    def amount_at_stake(self) -> dict:
        """What the invoice asks for vs what is justified by the PO and the
        delivery: delivered quantity (capped at the billed one) at the agreed
        PO price; items never ordered are not justified at all."""
        inv = self.invoice
        po = {i.ref: i for i in self.docset.po.items}
        dn = {i.ref: i for i in self.docset.delivery_note.items}
        justified_ht = 0.0
        for it in inv.items:
            p = po.get(it.ref)
            if p is None or p.unit_price is None:
                continue
            delivered = dn[it.ref].qty if it.ref in dn else 0.0
            justified_ht += min(it.qty, delivered) * p.unit_price
        justified_ht = round(justified_ht, 2)
        justified_ttc = round(justified_ht * (1 + inv.tax_rate), 2)
        gap = round(inv.total - justified_ttc, 2)
        return {"billed_ttc": inv.total, "justified_ttc": justified_ttc,
                "justified_ht": justified_ht, "gap_ttc": gap,
                "direction": "overbilled" if gap > 0.01 else
                             "underbilled" if gap < -0.01 else "matches",
                "sources": [self._src("inv"), self._src("po"), self._src("bl")]}

    def routing(self) -> dict:
        e = self.extraction
        return {"path": e["path"], "source_format": e["source_format"],
                "confidence_percent": round(e["confidence"] * 100),
                "relative_cost_units": e["cost"], "latency_seconds": e["latency"],
                "escalated_to_human": e["escalated_to_human"],
                "reason": reason_fr(e["reason"]), "sources": [self._src("route")]}

    def review_status(self) -> dict:
        if not self.review:
            return {"status": "pending", "sources": [self._src("review")]}
        r = self.review
        return {"status": {"approve": "approved", "reject": "rejected"}[r["decision"]],
                "reviewer": r["reviewer"], "at_utc": r["created_at"],
                "comment": r["comment"], "sources": [self._src("review")]}

    def audit_view(self) -> dict:
        return {"entries": [{"at_utc": a["created_at"], "actor": a["actor"],
                             "action": a["action"], "processing": a["extraction_id"]}
                            for a in self.audit],
                "sources": [self._src("audit")]}


# Lookup tools, by name. Each returns JSON-safe facts plus their sources.
def _tools(ctx: SetContext) -> dict[str, Callable[..., dict]]:
    return {
        "get_flags": ctx.flags_view,
        "get_amount_at_stake": ctx.amount_at_stake,
        "get_line": ctx.line,
        "list_items": ctx.list_items,
        "get_totals": ctx.totals,
        "get_documents": ctx.documents,
        "get_routing": ctx.routing,
        "get_review": ctx.review_status,
        "get_audit_log": ctx.audit_view,
    }


# --------------------------------------------------------------------------
# Answers
# --------------------------------------------------------------------------

@dataclass
class Answer:
    text: str                                   # French, markdown
    sources: list[str] = field(default_factory=list)
    tools_used: list[str] = field(default_factory=list)


SUGGESTIONS = [
    "Pourquoi cette facture est-elle signalée ?",
    "De combien sommes-nous surfacturés ?",
    "Pourquoi le VLM a-t-il été utilisé ?",
    "Quels articles ont été livrés ?",
    "Qui a validé ce lot ?",
]

NOT_FOUND = ("Je ne trouve pas cette information dans les documents de ce lot. "
             "Je peux répondre sur les écarts, le montant en jeu, une ligne produit "
             "(ex. « {ref} »), les totaux, les dates, le routage et la validation.")


def _has(t: str, *words: str) -> bool:
    return any(w in t for w in words)


def _offline(ctx: SetContext, question: str) -> Answer:
    t = _norm(question)
    used: list[str] = []

    def call(name: str, **kw) -> dict:
        used.append(name)
        return _tools(ctx)[name](**kw)

    def done(text: str, *results: dict) -> Answer:
        src: list[str] = []
        for r in results:
            for s in r.get("sources", []):
                if s not in src:
                    src.append(s)
        return Answer(text, src, used)

    # The human gate: the assistant never decides.
    if _has(t, "approuve la", "approuver la", "valide la", "valider la", "paye", "payer",
            "regle la", "rejette la", "rejeter la", "comptabilise"):
        return Answer("Je ne peux ni approuver, ni rejeter, ni payer une facture : "
                      "cette décision revient à un humain, avec les boutons "
                      "**Approuver / Rejeter** ci-dessous. Je peux en revanche vous "
                      "expliquer les écarts avant votre décision.")

    ref = ctx.resolve_ref(question)
    if ref:
        r = call("get_line", ref=ref)
        po, dn, inv = r["purchase_order"], r["delivery_note"], r["invoice"]
        parts = [f"**{r['ref']} — {r['label']}**"]
        parts.append(f"- Commandé : {qty(po['qty'])} à {mad(po['unit_price'])} "
                     f"= {mad(po['amount'])}" if po else "- Commandé : **non commandé**")
        parts.append(f"- Livré : {qty(dn['qty'])}" if dn else "- Livré : **non livré**")
        parts.append(f"- Facturé : {qty(inv['qty'])} à {mad(inv['unit_price'])} "
                     f"= {mad(inv['amount'])}" if inv else "- Facturé : **non facturé**")
        if r["flags"]:
            parts.append("\n**Écarts sur cette ligne :**")
            parts += [f"- {f['type']} : attendu {_v(f['expected'])}, facturé "
                      f"{_v(f['actual'])}" + (f" (écart {_v(f['gap'])})" if f["gap"] is not None else "")
                      for f in r["flags"]]
        else:
            parts.append("\nAucun écart sur cette ligne.")
        return done("\n".join(parts), r)

    stake_words = ("surfactur", "trop factur", "trop paye", "en jeu", "rembours",
                   "avoir", "perte", "perd", "recuper")
    if (_has(t, *stake_words) or ("combien" in t and _has(t, "ecart", "trop", "reclam"))) \
            and not _has(t, "article", "ligne", "produit"):
        r = call("get_amount_at_stake")
        head = (f"La facture demande **{mad(r['billed_ttc'])} TTC** ; les documents "
                f"justifient **{mad(r['justified_ttc'])} TTC** (quantités livrées au "
                f"prix du bon de commande).")
        if r["direction"] == "overbilled":
            tail = f"\n\n➡️ Surfacturation : **{mad(r['gap_ttc'])} TTC**."
        elif r["direction"] == "underbilled":
            tail = (f"\n\n➡️ La facture est inférieure de **{mad(-r['gap_ttc'])} TTC** "
                    "à ce qui est justifié (article commandé non facturé ?).")
        else:
            tail = "\n\n✅ Aucun écart : le montant facturé est entièrement justifié."
        return done(head + tail, r)

    if _has(t, "vlm", "ocr", "chemin", "lecture", "lu ", "lue", "lire", "routage", "route",
            "modele",
            "confiance", "cout", "latence", "pourquoi cher"):
        r = call("get_routing")
        path = ("le **modèle vision-langage (VLM)**" if r["path"] == "vlm"
                else "la **lecture économique (OCR + petit LLM)**")
        text = (f"La facture ({FORMAT_FR.get(r['source_format'], r['source_format'])}) "
                f"a été lue par {path} : {r['reason']}.\n\n"
                f"Confiance {r['confidence_percent']} %, coût relatif "
                f"{r['relative_cost_units']:g} u., latence "
                f"{str(r['latency_seconds']).replace('.', ',')} s.")
        if r["escalated_to_human"]:
            text += "\n\n⚠️ Dossier transmis à un humain."
        return done(text, r)

    if _has(t, "qui ", "valide", "approuv", "rejet", "decision", "statut", "en attente"):
        r = call("get_review")
        if r["status"] == "pending":
            return done("Aucune décision n'a encore été prise : la facture **attend une "
                        "validation humaine**.", r)
        verb = "approuvée" if r["status"] == "approved" else "rejetée"
        text = (f"Facture **{verb}** par **{r['reviewer']}** le "
                f"{r['at_utc'].replace('T', ' à ')[:-6]} (UTC).")
        if r["comment"]:
            text += f"\n\nCommentaire : _{r['comment']}_"
        return done(text, r)

    if _has(t, "pourquoi", "signal", "ecart", "probleme", "anomal", "erreur", "conforme",
            "risque", "verifi", "flag", "alerte"):
        r = call("get_flags")
        if not r["count"]:
            return done("✅ Aucun écart : bon de commande, bon de livraison et facture "
                        "concordent (articles, quantités, prix, calculs et totaux).", r)
        lines = [f"**{r['count']} écart(s) détecté(s) :**"]
        for f in r["flags"]:
            where = f" sur {f['ref']}" if f["ref"] else ""
            gap = f", écart {_v(f['gap'])}" if f["gap"] is not None else ""
            lines.append(f"- **{f['type']}**{where} (gravité {f['severity']}) — "
                         f"{f['message']}. Attendu {_v(f['expected'])}, facturé "
                         f"{_v(f['actual'])}{gap}.")
        return done("\n".join(lines), r)

    if _has(t, "total", "tva", "ttc", "ht", "sous-total", "sous total", "montant"):
        r = call("get_totals")
        ok = abs(r["expected_total_ttc"] - r["invoice_total_ttc"]) <= 0.01
        text = (f"- Sous-total HT facturé : **{mad(r['invoice_subtotal_ht'])}** "
                f"(somme des lignes : {mad(r['sum_of_invoice_lines_ht'])})\n"
                f"- TVA {r['vat_rate_percent']:g} % : {mad(r['invoice_vat'])}\n"
                f"- Total TTC facturé : **{mad(r['invoice_total_ttc'])}** "
                + ("✅" if ok else f"⚠️ attendu {mad(r['expected_total_ttc'])}") +
                f"\n- Total HT du bon de commande : {mad(r['purchase_order_total_ht'])}")
        return done(text, r)

    if _has(t, "article", "produit", "ligne", "livre", "livraison", "quantite", "liste"):
        r = call("list_items")
        lines = ["| Réf. | Désignation | Commandé | Livré | Facturé |",
                 "|---|---|---:|---:|---:|"]
        for i in r["items"]:
            lines.append(f"| {i['ref']} | {i['label']} | {_q(i['ordered_qty'])} | "
                         f"{_q(i['delivered_qty'])} | {_q(i['invoiced_qty'])} |")
        return done("\n".join(lines), r)

    if _has(t, "date", "quand", "echeance", "fournisseur", "commande", "numero", "delai",
            "paiement"):
        r = call("get_documents")
        po, dn, inv = r["purchase_order"], r["delivery_note"], r["invoice"]
        return done(f"Fournisseur : **{r['supplier']}**\n"
                    f"- Bon de commande {po['id']} du {_d(po['date'])}\n"
                    f"- Bon de livraison {dn['id']} du {_d(dn['date'])}\n"
                    f"- Facture {inv['id']} du {_d(inv['date'])}, échéance "
                    f"{inv['due_days']} jours", r)

    if _has(t, "historique", "journal", "audit", "trace"):
        r = call("get_audit_log")
        lines = [f"- {e['at_utc'].replace('T', ' ')[:-6]} — "
                 f"{'agent' if e['actor'] == 'agent' else e['actor']} : {e['action']}"
                 for e in r["entries"]]
        return done("\n".join(lines) or "Journal vide.", r)

    example = next(iter(ctx.all_refs().values()), "Sucre granulé 1kg")
    return Answer(NOT_FOUND.format(ref=example))


def _v(x: Any) -> str:
    if isinstance(x, (int, float)):
        return qty(x) if float(x) == int(x) else f"{x:,.2f}".replace(",", " ").replace(".", ",")
    return "—" if x is None else str(x)


def _q(x: Optional[float]) -> str:
    return "—" if x is None else qty(x)


def _d(iso: str) -> str:
    y, m, d = iso.split("-")
    return f"{d}/{m}/{y}"


def ask(ctx: SetContext, question: str) -> Answer:
    """Answer one question about the set, deterministically and offline."""
    question = question.strip()
    if not question:
        return Answer("Posez une question sur ce lot.")
    return _offline(ctx, question)
