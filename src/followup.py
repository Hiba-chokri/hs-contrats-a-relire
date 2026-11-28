"""Close the loop after the human decision: who must act next, with a draft.

The brief's problem is that documents, approvals and checks are spread across
several tools and TEAMS. A decision alone doesn't end the process: someone
must tell the supplier, ask the buyer to confirm a price, have the warehouse
confirm a quantity, or send the payment order to treasury.

This module turns the decision + the flags into those next steps, each with a
ready-to-send draft in French. Nothing is sent: the reviewer reads, edits and
hands over; the hand-over is written to the audit log (`store.record_handoff`).
Everything is deterministic — the amounts come from the same code as the flags.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

from src.assistant import KIND_FR as INVOICE_KIND_FR
from src.assistant import SetContext, mad, qty


@dataclass
class FollowUp:
    team: str          # who acts next
    why: str           # one line: why this team
    subject: str
    body: str


def _v(x) -> str:
    if isinstance(x, (int, float)):
        return qty(x) if float(x) == int(x) else f"{x:,.2f}".replace(",", " ").replace(".", ",")
    return "—" if x is None else str(x)


def _flag_lines(flags: list[dict], kind_fr: dict) -> str:
    out = []
    for f in flags:
        where = f" — réf. {f['ref']}" if f["ref"] else ""
        gap = f" (écart : {_v(f['delta'])})" if f["delta"] is not None else ""
        out.append(f"  • {kind_fr.get(f['kind'], f['kind'])}{where} : attendu "
                   f"{_v(f['expected'])}, constaté {_v(f['actual'])}{gap}")
    return "\n".join(out)


def _signature(reviewer: str, team: str) -> str:
    return f"\n\nCordialement,\n{reviewer}\n{team}\n(Données fictives — démonstration)"


def _fr(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%d/%m/%Y")


# --------------------------------------------------------------------------
# Supplier invoices
# --------------------------------------------------------------------------

# Which internal team must confirm each kind of invoice problem.
BUYER_KINDS = {"price_mismatch", "unexpected_item", "missing_from_invoice",
               "delivery_before_order"}
WAREHOUSE_KINDS = {"overbilling_qty", "not_delivered"}


def invoice_followups(ctx: SetContext, review: dict) -> list[FollowUp]:
    inv, po, dn = ctx.invoice, ctx.docset.po, ctx.docset.delivery_note
    flags = ctx.flags
    who = review["reviewer"]
    stake = ctx.amount_at_stake()

    if review["decision"] == "approve":
        due = date.fromisoformat(inv.date) + timedelta(days=inv.due_days)
        note = (f"\nApprouvée malgré {len(flags)} écart(s) signalé(s). Justification du "
                f"contrôleur : « {review['comment']} »\n" if flags else "")
        return [FollowUp(
            "Trésorerie", "Une facture approuvée part en paiement — l'agent ne paie jamais.",
            f"Bon à payer — {inv.doc_id} — {inv.supplier}",
            f"Bonjour,\n\nLa facture {inv.doc_id} de {inv.supplier} (commande {po.doc_id}, "
            f"livraison {dn.doc_id}) a été contrôlée et approuvée.\n\n"
            f"  • Montant TTC : {mad(inv.total)}\n"
            f"  • Échéance : {due.strftime('%d/%m/%Y')} ({inv.due_days} jours)\n{note}\n"
            f"Merci de programmer le règlement à échéance."
            + _signature(who, "Comptabilité fournisseurs"))]

    out = [FollowUp(
        f"Fournisseur — {inv.supplier}",
        "La facture est rejetée : le fournisseur doit émettre un avoir ou une facture "
        "rectifiée.",
        f"Facture {inv.doc_id} — demande d'avoir / facture rectificative",
        f"Madame, Monsieur,\n\nNous avons rapproché votre facture {inv.doc_id} du "
        f"{_fr(inv.date)} avec notre bon de commande {po.doc_id} et le bon de livraison "
        f"{dn.doc_id}. Nous ne pouvons pas la mettre en paiement en l'état :\n\n"
        f"{_flag_lines(flags, INVOICE_KIND_FR)}\n\n"
        f"Montant facturé : {mad(stake['billed_ttc'])} TTC — montant justifié par la "
        f"commande et la livraison : {mad(stake['justified_ttc'])} TTC"
        + (f" (écart : {mad(stake['gap_ttc'])} TTC)" if stake["direction"] != "matches" else "")
        + ".\n\nMerci de nous adresser un avoir ou une facture rectificative."
        + (f"\nMotif complémentaire : {review['comment']}" if review["comment"] else "")
        + _signature(who, "Comptabilité fournisseurs"))]

    buyer = [f for f in flags if f["kind"] in BUYER_KINDS]
    if buyer:
        out.append(FollowUp(
            "Achats — acheteur du dossier",
            "Prix ou article hors commande : seul l'acheteur peut confirmer ce qui a été "
            "négocié.",
            f"À confirmer — {po.doc_id} / facture {inv.doc_id}",
            f"Bonjour,\n\nLa facture {inv.doc_id} de {inv.supplier} a été rejetée. Avant "
            f"de répondre au fournisseur, peux-tu confirmer ces points sur la commande "
            f"{po.doc_id} ?\n\n{_flag_lines(buyer, INVOICE_KIND_FR)}\n\n"
            f"Y a-t-il eu un avenant ou un accord hors bon de commande ?"
            + _signature(who, "Comptabilité fournisseurs")))

    wh = [f for f in flags if f["kind"] in WAREHOUSE_KINDS]
    if wh:
        out.append(FollowUp(
            "Réception / entrepôt",
            "Quantité facturée au-delà du livré : la réception doit confirmer le bon de "
            "livraison signé.",
            f"Quantités reçues — {dn.doc_id} ({inv.supplier})",
            f"Bonjour,\n\nLa facture {inv.doc_id} facture plus que ce qu'indique le bon de "
            f"livraison {dn.doc_id} du {_fr(dn.date)} :\n\n{_flag_lines(wh, INVOICE_KIND_FR)}\n\n"
            f"Pouvez-vous confirmer les quantités réellement reçues (BL signé, éventuel "
            f"reliquat) ?" + _signature(who, "Comptabilité fournisseurs")))
    return out


# --------------------------------------------------------------------------
# Expense reports
# --------------------------------------------------------------------------

def expense_followups(report, flags: list[dict], review: dict,
                      refund: dict) -> list[FollowUp]:
    from src.expenses import KIND_FR as EXP_KIND_FR

    who = review["reviewer"]
    first = report.employee.split()[0]
    if review["decision"] == "approve":
        note = (f"\nApprouvée avec {len(flags)} écart(s) ; part retenue : "
                f"{mad(refund['withheld'])}. Justification : « {review['comment']} »\n"
                if flags else "")
        return [FollowUp(
            "Paie / Trésorerie",
            "Une note approuvée part en remboursement — l'agent ne paie jamais.",
            f"Remboursement — {report.report_id} — {report.employee_id}",
            f"Bonjour,\n\nLa note de frais {report.report_id} de {report.employee} "
            f"({report.employee_id}, {report.department}) est approuvée.\n\n"
            f"  • Montant déclaré : {mad(refund['claimed'])}\n"
            f"  • Montant à rembourser : {mad(refund['reimbursable'])}\n{note}\n"
            f"Merci de l'inclure dans le prochain virement de remboursement."
            + _signature(who, "Contrôle des frais"))]

    return [FollowUp(
        f"Collaborateur — {report.employee}",
        "La note est rejetée : le collaborateur doit corriger ou compléter.",
        f"Note de frais {report.report_id} — à corriger",
        f"Bonjour {first},\n\nTa note de frais {report.report_id} ({report.mission}) ne "
        f"peut pas être remboursée en l'état :\n\n{_flag_lines(flags, EXP_KIND_FR)}\n\n"
        f"Sur {mad(refund['claimed'])} déclarés, {mad(refund['reimbursable'])} sont "
        f"remboursables selon la politique. Merci de corriger la note (ou de joindre "
        f"les justificatifs manquants) et de la déposer à nouveau."
        + (f"\nCommentaire : {review['comment']}" if review["comment"] else "")
        + _signature(who, "Contrôle des frais"))]


# --------------------------------------------------------------------------
# Contracts
# --------------------------------------------------------------------------

def _ask_for(f: dict, checklist, label) -> str:
    """The amendment the legal team asks for, per kind of problem."""
    k = f["kind"]
    return {
        "payment_terms_too_long": f"ramener le délai de paiement à {checklist.max_payment_days} jours au plus",
        "notice_too_long": f"ramener le préavis de résiliation à {checklist.max_notice_days} jours au plus",
        "tacit_renewal_too_long": f"limiter la reconduction tacite à {checklist.max_tacit_renewal_months} mois",
        "liability_cap_too_low": f"porter le plafond de responsabilité à au moins "
                                 f"{checklist.min_liability_cap_pct:.0f} % de la valeur annuelle",
        "foreign_jurisdiction": "soumettre les litiges aux tribunaux de commerce de Casablanca",
        "exclusivity": "supprimer l'exclusivité ou la limiter dans le temps",
        "change_of_control": "supprimer la faculté de résiliation en cas de changement de contrôle",
        "unclear_clause": "chiffrer clairement le plafond ou la valeur prévue",
        "missing_clause": "ajouter la clause manquante",
    }.get(k, "revoir la clause") + (f" ({f['ref']})" if f["ref"] else "") + \
        (f" — {f['message'].split('«')[1].split('»')[0].strip()}" if k == "missing_clause" else "")


def contract_followups(contract, flags: list[dict], review: dict, checklist) -> list[FollowUp]:
    from src.contracts import LABEL
    who = review["reviewer"]
    out = []
    if review["decision"] == "approve":
        note = (f"\nValidé avec {len(flags)} point(s) signalé(s), accepté(s) par le "
                f"Juridique : « {review['comment']} »\n" if flags else "")
        out.append(FollowUp(
            "Direction / signataire",
            "Le contrat est validé : il peut être présenté à la signature — l'agent ne signe jamais.",
            f"Contrat validé — {contract.contract_id} — {contract.counterparty}",
            f"Bonjour,\n\nLe contrat « {contract.title} » avec {contract.counterparty} "
            f"({contract.contract_id}) a été revu par le Juridique et peut être présenté à la "
            f"signature.\n{note}" + _signature(who, "Juridique")))
    else:
        asks = "\n".join(f"  • {_ask_for(f, checklist, LABEL)}" for f in flags)
        out.append(FollowUp(
            f"Contrepartie — {contract.counterparty}",
            "Le contrat est refusé en l'état : on demande des modifications à la contrepartie.",
            f"{contract.title} — modifications demandées",
            f"Bonjour,\n\nAprès revue du projet de contrat « {contract.title} », nous vous "
            f"remercions de bien vouloir y apporter les modifications suivantes :\n\n{asks}\n\n"
            "Nous restons disponibles pour en discuter."
            + (f"\nCommentaire : {review['comment']}" if review["comment"] else "")
            + _signature(who, "Juridique")))
    if any(f["kind"] == "change_of_control" for f in flags):
        coc = next(f for f in flags if f["kind"] == "change_of_control")
        out.append(FollowUp(
            "Direction M&A / Corporate",
            "Clause de changement de contrôle : risque direct pour une acquisition ou une cession.",
            f"Alerte changement de contrôle — {contract.contract_id}",
            f"Bonjour,\n\nLe contrat « {contract.title} » ({contract.counterparty}, valeur "
            f"annuelle {mad(contract.annual_value)} HT) permet à la contrepartie de le résilier "
            f"en cas de changement de contrôle ({coc['ref']}).\n\nÀ intégrer à la revue "
            "d'acquisition avant toute opération sur la société."
            + _signature(who, "Juridique")))
    return out
