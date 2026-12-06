# ADR 0002 — Workshop Cloud : périmètre et rémunération

**Statut :** acceptée (2026-12-06)

## Contexte

`readme_cons` §5.1 : des utilisateurs mettent la puissance de leur GPU à disposition et sont rémunérés pour les
tâches réellement exécutées. Une machine tierce n'est pas de confiance : elle peut mentir sur son temps de
calcul, renvoyer une réponse fausse ou lire les données qu'on lui confie.

## Décision

- **Rattachement :** une machine est rattachée à **une** application et à l'allocation GPU (ou au contributeur)
  que l'utilisateur y a déclarée. Elle reçoit un jeton propre `ygnode_…`, haché et révocable.
- **Périmètre :** une machine ne traite que des **conversations** de son application, et seulement si
  l'administrateur l'a autorisé pour cette application (`allow_external_nodes`, désactivé par défaut). Les
  **validations** ne sortent jamais vers une machine tierce : une réponse falsifiée ne doit pas décider d'une
  publication.
- **Routage :** une conversation part vers Workshop uniquement si aucune instance interne n'est disponible et
  qu'une machine de l'application est en ligne. Sinon, la réponse est 503 et le client utilise son repli local.
- **Mesure :** le temps rémunéré est mesuré par le serveur, de la réservation au résultat, et plafonné
  (`max_task_seconds`). Les valeurs déclarées par la machine sont ignorées (ou bornées pour les tokens).
- **Rémunération :** taux par heure GPU versionné dans les paramètres. Chaque tâche acceptée produit une
  contribution de référence unique `ygpu-ctb-<requête>` :
  - comptabilisée en 611 / 4012 ;
  - créditée à l'application par un appel serveur à serveur authentifié et idempotent, sur
    `/api/v1/gpu/contributions` (Y-Shops : `/api/v1/internal/gpu/contributions`), avec `allocation_id` ou
    `user_id`.
- **Refus définitif** (allocation révoquée, contributeur inconnu, HTTP 400, 404, 409 ou 422) : la contribution
  est contre-passée (`contribution.cancelled`, 4012 / 611) et la machine est suspendue.
- **Erreurs temporaires :** la contribution est retentée avec un délai exponentiel.

## Conséquences

- Les messages des utilisateurs d'une application peuvent être traités par des machines de contributeurs de
  **la même** application. C'est un choix de l'administrateur, application par application.
- L'application reverse la rémunération à son utilisateur selon ses propres règles (compte de rémunération).
