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


## Révision du 2026-12-06 : interface réelle de RustingStrata, GPU obligatoire

- **Interface réelle** (dépôt RustingStudio/RustingStrata, version 1.5.2) : `rustingstrata serve --model F --addr
  hôte:port --ctx N --parallel N --alias NOM --no-webui --gpu --backend cuda --vram-margin MO [--mmproj F]`.
  `/health` renvoie 503 pendant le chargement. La clé d'accès de chaque instance (`STRATA_API_KEY`, dérivée du
  secret du serveur, jamais stockée) passe par l'environnement et protège `/v1/*` sur le réseau interne.
- **Jamais d'inférence sur le CPU** (exigence du propriétaire). RustingStrata place sur le CPU les experts qui ne
  tiennent pas en VRAM, et il n'a pas d'option pour l'interdire. Y-GPU l'empêche donc lui-même :
  - l'instance est toujours lancée en `--gpu --backend cuda`, donc jamais de repli Vulkan vers le GPU intégré ;
  - l'admission refuse le démarrage sans GPU NVIDIA ;
  - elle le refuse aussi si poids + cache KV + tampons + marge dépassent la VRAM libre ;
  - les options CPU (`--fast-cpu`, `--prefill-cpu`, `--cpu-frac`, `--host-share`, `--arena`, `--no-fused`,
    `--threads`, `--backend`) sont refusées dans `STRATA_ARGS` ;
  - les paramètres `gpu_layers` et `threads` sont supprimés.
- **Image** `dockerfiles/Dockerfile.inference` : base `nvidia/cuda` avec NVRTC 12, qui sert à compiler les noyaux
  au premier lancement. Le service a `gpus: all` et demande sur l'hôte le pilote NVIDIA et
  `nvidia-container-toolkit`.
