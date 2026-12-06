# ADR 0001 — Contrat des clients YGPUClient et repli sur le moteur local

**Statut :** acceptée (2026-12-06)

## Contexte

Le README (§10) décrit une API enveloppée `{success, code, message, data, error, request_id}`. Les applications
déjà livrées (Y-Food, Y-Motors, Daaradji, Y-Shops, Y-Tioune) embarquent un client `YGPUClient` qui lit un
**objet à plat** :
- pour la validation : `analysis_status`, `coherence`, `findings`, `confidence`, `request_id`, `entity_id`,
  `entity_version` ;
- pour la conversation : `reply`, `model`, `search`.

Ces applications disposent aussi d'un moteur local de repli lorsque Y-GPU est indisponible.

## Décision

- Les routes appelées par ces clients répondent à plat, exactement au format qu'ils lisent :
  - `POST /conversations` et `POST /conversations/<id>/messages` ;
  - `POST /validation/requests` et `GET /validation/requests/<id>`.
- Toutes les autres routes (§10) utilisent l'enveloppe. `/inference/chat` et `/inference/validate` offrent le
  même service avec l'enveloppe.
- Le résultat de validation contient **à la fois** :
  - les champs du README : `status` (accepted / rejected / review_required), `category_match`,
    `image_description_match`, `detected_issues`, `observations` ;
  - les champs attendus par les clients.
- Sans instance disponible, Y-GPU répond **503** au lieu de produire une réponse dégradée : chaque client
  bascule alors sur son propre moteur local, qui connaît ses données. Le moteur local de Y-GPU (`engine=local`)
  ne sert qu'aux tests et n'est jamais facturé.
- Les validations restent idempotentes par `(application, request_id)` : un rejeu renvoie le même résultat, sans
  nouveau traitement ni nouvelle facturation. Le résultat est aussi poussé par rappel signé
  (`X-YGPU-Timestamp`, `X-YGPU-Signature` = HMAC-SHA256 de `timestamp.corps`, fenêtre de 300 s).

## Conséquences

- Aucune modification des applications livrées n'est nécessaire.
- Le contrat à plat est figé : toute évolution doit rester rétrocompatible (champs ajoutés seulement).
