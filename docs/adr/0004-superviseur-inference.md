# ADR 0004 — Superviseur des instances RustingStrata

**Statut :** acceptée (2026-12-06)

## Contexte

Le README (§6, §8) prévoit RustingStrata comme moteur d'inférence (GGUF, avec MMProj pour la vision). Il ne
précise pas son interface. L'hôte actuel n'a ni GPU ni binaire RustingStrata.

## Décision

- **Interface supposée :** API compatible OpenAI (`POST /v1/chat/completions`, `GET /health`), contenu
  multimodal `image_url` en `data:` URI. La ligne de commande est un gabarit configurable (`STRATA_ARGS`) avec
  les variables `{model}`, `{port}`, `{host}`, `{ctx}`, `{gpu_layers}`, `{parallel}`, `{threads}` et
  `{mmproj}`. Il est découpé avant substitution et lancé sans shell.
- **Pilotage par état souhaité :** le tableau de bord ne lance aucun processus. Il fixe `desired_state`, et le
  conteneur `inference` réalise cet état :
  - copie vérifiée des fichiers dans le cache ;
  - allocation d'un port ;
  - lancement avec un environnement minimal, sans aucun secret de Y-GPU ;
  - contrôle de santé ;
  - redémarrage au plus `max_restarts` fois ;
  - arrêt par SIGTERM, puis SIGKILL, ce qui libère la mémoire GPU.
- **Admission :** avant chaque démarrage, l'estimation (poids + cache KV) est comparée à la VRAM disponible,
  déduction faite des réservations. Sinon, le démarrage est refusé avec la raison.

## Conséquences

- Remplacer le moteur ou en changer la syntaxe ne demande qu'un réglage (`YGPU_STRATA_ARGS`) ou un nouveau
  module dans `engines/`.
- La validation réelle de l'inférence attend le dépôt du binaire et un GPU. Les chemins sans GPU (moteur local,
  503 et repli des clients) sont testés.
