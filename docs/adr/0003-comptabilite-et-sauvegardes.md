# ADR 0003 — Comptabilité de l'usage IA et sauvegarde de la base comptable isolée

**Statut :** acceptée (2026-12-06)

## Contexte

Exigence commune Cons : une comptabilité de type Y-Shops partout. Elle comprend :
- une outbox opérationnelle ;
- un service comptable indépendant, avec sa propre base ;
- la partie double ;
- un journal chaîné SHA-256 ;
- des clôtures journalières signées HMAC.

`readme_cons` §12.2 exige aussi des sauvegardes quotidiennes de toutes les bases.

## Décision

### Plan comptable propre au centre de calcul

| Compte | Contenu |
|---|---|
| 411 / 706 | usage IA facturé aux projets |
| 7097 | avoirs |
| 611 / 4012 | calcul sous-traité aux contributeurs et rémunérations à reverser |
| 6061 / 613 / 62 | énergie, hébergement, autres charges |
| 2183 / 28183 / 6811 | matériel GPU et amortissements |
| 521 / 5215 / 5216 / 571 | trésorerie |
| 101 | apports |

### Facturation

- Seules les requêtes réussies sur un moteur réel sont facturées.
- Le tarif est versionné, par 1 000 tokens pour la conversation, par requête et par image pour la validation.
- Un relevé journalier par application (`usage.invoiced`) est émis une seule fois, sur une ligne verrouillée.
- Les règlements, reversements, charges et acquisitions sont saisis par l'administrateur, avec une
  justification obligatoire.

### Sauvegarde

- La base comptable est sur le réseau interne `accounting`, inaccessible au worker applicatif (qui détient les
  secrets applicatifs).
- Le **worker comptable** sauvegarde donc lui-même sa base chaque jour : pg_dump compressé, SHA-256,
  vérification, rétention. Les archives vont dans le volume `accounting_backups`.
- L'API comptable les liste et les vérifie à la demande, en lecture seule et sur un nom simple uniquement.
- Le worker applicatif sauvegarde la base opérationnelle et les paramètres (pg_dump, SHA-256, vérification,
  rétention, copie S3 facultative).

## Conséquences

- L'isolation de la base comptable est conservée sans renoncer à sa sauvegarde.
- La restauration reste manuelle et documentée : jamais automatique sur une base en service.
