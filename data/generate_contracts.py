"""Generate the contract fixtures: one clause checklist + 4 labeled contracts.

All companies and contracts are fictional (the challenge requires it). Each
contract carries `ground_truth`: the problem kinds it was built to contain.

Run:  python -m data.generate_contracts   (also run by python -m data.generate)
"""

from __future__ import annotations

from pathlib import Path

from src.contracts import Checklist, Clause, Contract

OUT = Path(__file__).resolve().parent / "contracts"
US = "Société Marocaine de Distribution Démo SA"

CHECKLIST = Checklist(
    name="Grille de revue des contrats — Juridique (fictive)",
    version="2026.1",
    required_topics=["payment", "termination", "liability", "jurisdiction",
                     "confidentiality", "data_protection"],
    max_payment_days=60,
    max_notice_days=90,
    max_tacit_renewal_months=12,
    min_liability_cap_pct=100,
    allowed_courts=["Casablanca", "Rabat", "Marrakech", "Tanger", "Fès", "Agadir"],
    flag_if_present=["change_of_control", "exclusivity"],
)


def build(cid, title, ctype, cp, value, start, objet, *, pay=60, notice="60 jours",
          renewal="12 mois", liability="à 100 % de la valeur annuelle du contrat",
          law="marocain", court="Casablanca", confidentiality=True, data=True,
          penalties=True, exclusivity=False, change_of_control=False,
          scenario="", truth=()):
    v = f"{value:,.0f}".replace(",", " ")
    arts = [("Objet et parties",
             f"Le présent contrat est conclu entre {US} et {cp}. Il a pour objet {objet}. "
             f"La valeur annuelle estimée est de {v} MAD HT."
             + (" La Société s'engage à s'approvisionner en exclusivité auprès du "
                "Fournisseur pour l'ensemble des produits visés." if exclusivity else "")),
            ("Durée et reconduction",
             f"Le contrat prend effet le {start} pour une durée initiale de 12 mois. "
             f"Il est ensuite reconduit tacitement par périodes successives de {renewal}, "
             "sauf dénonciation dans les conditions de l'article Résiliation."),
            ("Prix et conditions de paiement",
             "Les prix sont fermes pour la durée initiale du contrat. "
             f"Les factures sont payables à {pay} jours à compter de leur date de réception.")]
    if penalties:
        arts.append(("Pénalités de retard",
                     "En cas de retard de livraison, le Fournisseur est redevable de "
                     "pénalités égales à 1 % du montant de la commande par semaine de "
                     "retard, plafonnées à 10 %."))
    arts.append(("Responsabilité",
                 f"La responsabilité de chaque partie est limitée {liability}, "
                 "sauf faute lourde ou dolosive."))
    arts.append(("Résiliation",
                 f"Chaque partie peut résilier le contrat moyennant un préavis de {notice} "
                 "notifié par lettre recommandée avec accusé de réception."
                 + (" Le Fournisseur peut en outre résilier le contrat de plein droit, "
                    "sans indemnité, en cas de changement de contrôle de la Société."
                    if change_of_control else "")))
    if confidentiality:
        arts.append(("Confidentialité",
                     "Chaque partie garde strictement confidentielles les informations "
                     "reçues de l'autre partie, pendant le contrat et 3 ans après son terme."))
    if data:
        arts.append(("Protection des données personnelles",
                     "Les parties traitent les données à caractère personnel conformément "
                     "à la loi n° 09-08 et aux délibérations de la CNDP."))
    arts.append(("Droit applicable et litiges",
                 f"Le contrat est régi par le droit {law}. Tout litige relève de la "
                 f"compétence des tribunaux de commerce de {court}."))
    clauses = [Clause(clause_id=f"Art. {i}", title=t, text=x)
               for i, (t, x) in enumerate(arts, 1)]
    return Contract(contract_id=cid, title=title, contract_type=ctype, counterparty=cp,
                    our_entity=US, annual_value=value, start_date=start, clauses=clauses,
                    scenario=scenario, ground_truth=list(truth))


CONTRACTS = [
    build("CTR-01", "Contrat-cadre de fourniture d'emballages", "Fourniture",
          "Atlas Emballages SARL", 1_200_000, "01/01/2027",
          "la fourniture d'emballages carton pour les entrepôts de la Société",
          scenario="Conforme à la grille (aucun écart)"),
    build("CTR-02", "Contrat de prestations logistiques", "Prestation de services",
          "Transports Sahel Express SA", 3_600_000, "01/02/2027",
          "le transport et la livraison des marchandises entre les entrepôts régionaux",
          pay=90, notice="6 mois", renewal="36 mois", penalties=False,
          scenario="Conditions défavorables : paiement, préavis, reconduction",
          truth=["payment_terms_too_long", "notice_too_long", "tacit_renewal_too_long"]),
    build("CTR-03", "Contrat d'abonnement logiciel (SaaS)", "Services informatiques",
          "Nuvola Cloud Services SAS", 840_000, "15/01/2027",
          "la mise à disposition d'un logiciel de gestion des stocks en ligne",
          liability="aux sommes effectivement versées au cours du dernier mois "
                    "précédant le fait générateur",
          law="français", court="Paris", data=False, penalties=False,
          scenario="Tribunaux étrangers, pas de clause données, responsabilité floue",
          truth=["foreign_jurisdiction", "missing_clause", "unclear_clause"]),
    build("CTR-04", "Contrat de distribution — société cible", "Distribution",
          "Oasis Boissons SARL", 5_000_000, "01/03/2027",
          "l'achat pour revente des boissons du Fournisseur dans le réseau de la Société",
          liability="à 20 % de la valeur annuelle du contrat", confidentiality=False,
          exclusivity=True, change_of_control=True,
          scenario="Revue d'acquisition : changement de contrôle, exclusivité, "
                   "responsabilité faible, pas de confidentialité",
          truth=["change_of_control", "exclusivity", "liability_cap_too_low",
                 "missing_clause"]),
]


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "checklist.json").write_text(CHECKLIST.model_dump_json(indent=2), encoding="utf-8")
    for c in CONTRACTS:
        (OUT / f"{c.contract_id}.json").write_text(c.model_dump_json(indent=2),
                                                   encoding="utf-8")
    print(f"Wrote the checklist and {len(CONTRACTS)} contracts to {OUT}")


if __name__ == "__main__":
    main()
