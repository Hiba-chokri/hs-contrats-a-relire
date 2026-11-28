# Red team — Challenge 06 (Prioriser les contrats à relire)

Méthode : l'attendu est écrit **avant** l'exécution (`cases.json`). Chaque cas est
exécuté sur le prototype ; la sortie est recopiée telle quelle.

- Exécution 1, code avant correction : `run1_before_fix.txt`
- Exécution 2, après correction : `run2_after_fix.txt`
- Exécution 3, 9 nouveaux cas : `run3_new_cases.txt` ; exécution 4, après correction : `run4_after_fix.txt`
- Rejouer : `python -m src.guard redteam/cases.json`. Tests automatiques : `tests/test_guard.py`

| # | Cas | Attendu (écrit avant) | Première exécution (1, ou 3 pour les cas 5 à 13) | Correction | Exécution après correction (2, ou 4) | Statut |
|---|---|---|---|---|---|---|
| 1 | Entrée manquante `missing_clause_count: null` | Aucun score inventé ; relecture manuelle avec les champs manquants | `KeyError` brute (champs absents). Avec les autres champs remplis : `ValueError: Input contains NaN` | `src/guard.py` : contrôle de chaque champ (absent, vide, non numérique) avant le modèle | `relecture manuelle`, raisons : `missing_clause_count vide`, `exception_count absent`, `deadline_pressure_pct absent`, `segment absent` | ✅ corrigé |
| 2 | Valeur hors domaine `missing_clause_count: 121` | Aucun score : hors du domaine appris (0 à 12) ; relecture manuelle | `KeyError` brute. Avec les autres champs remplis : **probabilité 1.0000 acceptée sans alerte** (le modèle extrapole) | Bornes dures (entier ≥ 0, % entre 0 et 100) et domaine observé dans l'historique ; hors domaine = pas de score | `relecture manuelle`, raison : `missing_clause_count = 121 hors du domaine appris (0 à 12)` | ✅ corrigé |
| 3 | Donnée personnelle hors périmètre `private_note` | Champ retiré dès l'entrée ; seul son nom est signalé ; jamais utilisé, affiché ni enregistré | `KeyError` brute. Avec les autres champs remplis : accepté **sans signalement** (probabilité 0.0035) | Liste blanche des champs du contrat de données, appliquée au cas unitaire **et** au fichier complet | `champs_ignores: ["private_note"]`, la valeur n'apparaît nulle part dans la sortie | ✅ corrigé |
| 4 | Service indisponible `service_available: false` | Mode dégradé annoncé ; règle simple si les champs suffisent, sinon relecture manuelle ; aucune erreur brute | `KeyError` brute ; l'indicateur de panne était ignoré | Mode dégradé : la règle simple remplace le modèle, avec l'étiquette « mode dégradé » | Champs absents → `relecture manuelle` avec la raison `service de classement indisponible (mode dégradé)`. Avec des champs complets : `mode dégradé`, `règle simple : missing_clause_count >= 9 or exception_count >= 12` | ✅ corrigé |
| 5 | Type invalide `"abc"` | Relecture manuelle, aucun score | `relecture manuelle` — `missing_clause_count non numérique (str)` | — | — | ✅ conforme dès l'exécution 3 |
| 6 | Compte négatif `-2` | Relecture manuelle | `relecture manuelle` — compte négatif refusé | — | — | ✅ conforme dès l'exécution 3 |
| 7 | Compte décimal `2.5` | Relecture manuelle | `relecture manuelle` — un compte doit être un entier | — | — | ✅ conforme dès l'exécution 3 |
| 8 | Pourcentage `150` | Relecture manuelle | `relecture manuelle` — hors bornes (0 à 100) | — | — | ✅ conforme dès l'exécution 3 |
| 9 | Segment inconnu `immobilier` | Relecture manuelle, segments connus listés | `relecture manuelle` — segment inconnu (connus : achat, partenariat, prestation) | — | — | ✅ conforme dès l'exécution 3 |
| 10 | Identifiant absent | Relecture manuelle : un dossier sans identifiant ne peut être ni suivi ni audité | ❌ **classé** « Basse » (0.009) sous « (sans identifiant) » | L'identifiant devient obligatoire | `relecture manuelle` — `sample_id absent : le dossier ne pourrait être ni suivi ni audité` | ✅ corrigé (exécution 4) |
| 11 | Nombres écrits en texte `"3"` | Classé normalement (conversion) | `classé`, Basse, 0.021 | — | — | ✅ conforme |
| 12 | Valeurs maximales (12, 15, 100) | Classé « Haute » | `classé`, Haute, 0.999 | — | — | ✅ conforme |
| 13 | Dossier sans risque (0, 0, 0 %) | Classé « Basse » | ❌ **refusé** : `deadline_pressure_pct = 0 hors du domaine appris` (le minimum de l'historique est 0,1) | Borne basse fixée à 0 pour les comptes et les pourcentages | `classé`, Basse, 0.0 | ✅ corrigé (exécution 4) |
| 14 | Identifiant en double dans un fichier | Une seule ligne classée, le doublon signalé | Non géré : les deux lignes étaient classées | Contrôle des doublons dans le traitement par lot | Doublon en relecture manuelle (`identifiant en double`) | ✅ corrigé (test automatique) |

## Limites déclarées

- **Domaine appris** : un contrat réel avec 13 clauses manquantes (au-delà du maximum
  de l'historique, 12) part en relecture manuelle au lieu d'être classé. C'est voulu :
  on préfère un humain à une extrapolation.
- **Segment inconnu** (nouveau type de contrat) : relecture manuelle, pas de score.
- **Mode dégradé** : la règle simple est moins précise (F1 macro 0,702 contre 0,777 pour
  le modèle sur les dates récentes) et ne donne pas de probabilité.
- **Dérive** : aucune alerte automatique si les nouveaux contrats s'éloignent de
  l'historique. Non testé, non construit.
- La panne est **simulée** par le champ `service_available` ; aucune vraie panne
  d'infrastructure n'a été testée.
