# Documentation AlirPunkto

La documentation est bilingue ; **la version française fait référence**,
la version anglaise suit.

## Où trouver quoi

| Besoin | Aller à |
|---|---|
| Comprendre l'architecture actuelle | `fr/architecture/00_vue_d_ensemble.md` |
| Flux métier courants | `fr/specifications_fonctionnelles/` |
| Décisions et leurs raisons | `fr/architecture/decisions_architecture.md` |
| Journal des décisions au fil de l'eau | `fr/Journal de conception.md` |
| Audits de sécurité et revues de code | `fr/audits/` |
| Déployer (Docker ou hôte nu) | `../docker/README.md` |
| Interroger la ZODB ou supprimer une candidature | [Administration ZODB](fr/architecture/16_administration_zodb.md) |
| Intention initiale du projet (non normatif) | `fr/specifications_historiques/` |

## Principe de vérité

1. le code et les tests font foi ;
2. `architecture/` décrit le fonctionnement courant ;
3. `specifications_fonctionnelles/` décrit les flux métier retenus ;
4. `specifications_historiques/` garde l'intention initiale, **sans valeur
   normative** ;
5. les journaux de conception expliquent les changements de cap.

Le plan directeur de cette organisation est
`fr/Plan de refonte documentaire.md`
(traduction : `en/Documentation Refactoring Plan.md`).

---

# AlirPunkto documentation (English)

Documentation is bilingual; **the French version is authoritative** — in
case of divergence, `docs/fr/` prevails.

## Where to find what

| Need | Go to |
|---|---|
| Understand the current architecture | `en/architecture/00_overview.md` |
| Current business flows | `en/functional_specifications/` |
| Decisions and their rationale | `en/architecture/architecture_decisions.md` |
| Running design journal | `en/DesignJournal.md` |
| Security audits and code reviews | `fr/audits/` (French) |
| Deploy (Docker or bare metal) | `../docker/README.md` |
| Query the ZODB or delete a candidature | [ZODB administration](en/architecture/16_zodb_administration.md) |
| Initial intent of the project (non-normative) | `en/historical_specifications/`, `fr/specifications_historiques/` |

The master plan of this layout is `en/Documentation Refactoring Plan.md`
(original: `fr/Plan de refonte documentaire.md`).
