# Déploiement de Y-GPU Server

## Machine locale ou serveur GPU (vast.ai « VM », serveur dédié)

```bash
git clone … && cd GPUServeur
sudo ./deploy/vastai/setup.sh
```

Le script est idempotent : on peut le relancer sans risque. Il enchaîne les étapes suivantes :

1. **GPU NVIDIA et pilote.** Il détecte les GPU (`lspci`, `nvidia-smi`) et installe le pilote s'il manque : `ubuntu-drivers` sur Ubuntu, `nvidia-driver` sur Debian. Après l'installation, redémarrer la machine puis relancer le script.
2. **Docker et accès GPU des conteneurs.** Il installe Docker et `nvidia-container-toolkit`, puis vérifie que les conteneurs voient le GPU (`docker run --gpus all … nvidia-smi`).
3. **RustingStrata.** Il installe la version officielle (`STRATA_VERSION`) et contrôle son empreinte SHA-256.
4. **Configuration.** Il crée le `.env` avec des secrets aléatoires, jamais affichés. Le mot de passe administrateur est écrit dans `.admin-password`, en mode 600.
5. **Démarrage.** Il lance `docker compose --profile inference --profile training up -d --build`, puis `ygpu cons-plan`.

Sur vast.ai, choisir une offre de type **VM**. Une instance « conteneur » n'a ni Docker ni accès au pilote, alors que Y-GPU est une composition Docker. Il faut au moins 12 Go de VRAM pour l'ensemble du plan, et 24 Go pour garder de la marge pendant les entraînements.

## Plan des modèles Cons (réglages « cons », Inference Manager)

| Rôle | Modèle | Applications | Instance |
|---|---|---|---|
| Validation d'images et de documents | Qwen3.5-4B Q8_0 avec MMProj F16 (`unsloth/Qwen3.5-4B-GGUF`) | toutes : efood, eshops, emotors, etune, etransit, daraji | `validation-qwen35-4b`, partagée |
| Conversation | Qwen3.5-0.8B Q8_0, **un modèle distinct par application** | efood, eshops, emotors, etune | `conversation-<app>`, dédiée |
| Base d'entraînement | `Qwen/Qwen3.5-0.8B` (safetensors) | — | — |

**Spécialiser le modèle d'une application** (tableau de bord) :

1. **Datasets.** Importer les données de l'application, puis préparer la version.
2. **Training Studio.** Lancer un entraînement complet :
   - méthode `full` ;
   - application concernée ;
   - base : `Qwen3.5-0.8B — base d'entraînement Cons` la première fois, puis la dernière version de « <app> Conversation Model ».
3. **Évaluation.** Elle est faite automatiquement, en comparaison avec la version précédente.
4. **Export GGUF.** Il est produit par le convertisseur llama.cpp intégré, et la version devient servable.
5. **Mise en service.** Sur l'Inference Manager, ouvrir l'instance `conversation-<app>`, l'arrêter, choisir la nouvelle version et la redémarrer.

**Politique CPU** (réglages « Inférence ») :
- l'inférence se fait sur GPU par défaut (`gpu_required`) ;
- RustingStrata peut placer en mémoire vive ce qui ne tient pas en VRAM (`cpu_offload`, part minimale des poids en VRAM `min_gpu_share`) ;
- l'inférence entièrement sur CPU n'est possible qu'en désactivant `gpu_required`.

## Accès des projets

- **Même machine :** les projets rejoignent le réseau Docker `opencore-ygpu` et utilisent `YGPU_BASE_URL=http://ygpu:8000/api/v1` avec `YGPU_ALLOW_HTTP=true`.
- **Par Internet :**
  1. Renseigner `YGPU_DOMAIN` dans `.env`.
  2. Lancer `docker compose --profile public up -d ygpu-proxy` : HTTPS automatique, seule l'API `/api/v1/*` est publiée.
  3. Dans les projets, régler `YGPU_BASE_URL=https://<domaine>/api/v1` et `YGPU_ALLOW_HTTP=false`.

  Les images à valider sont transmises par des liens signés à durée courte (`YGPU_MEDIA_BASE_URL`). Les projets doivent donc être joignables en HTTPS par Y-GPU.
- **Clés des applications :** elles se trouvent dans le tableau de bord, fiche de l'application, avec génération et révocation. Chaque projet garde sa clé dans `YGPU_API_KEY` et son secret de rappel dans `YGPU_CALLBACK_SECRET`.
- **Tableau de bord :** il reste privé. Y accéder par `ssh -L 5000:127.0.0.1:5000 <machine>`.
