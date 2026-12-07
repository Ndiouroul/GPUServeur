# Y-GPU Server (GPUServeur) — état de l'implémentation

Réécriture complète du cahier des charges `README.md` sur l'architecture commune Cons : Flask 3, SQLAlchemy 2,
PostgreSQL, Redis, et un service comptable indépendant. Y-GPU est le centre de calcul et de gestion de l'IA de
l'écosystème OpenCore. Il gère l'inférence (conversation et validation multimodale), l'entraînement, les modèles,
les datasets, les ressources GPU et la supervision. Il comprend aussi Workshop Cloud et la comptabilité de
l'usage IA. Le code est dans `app/`.

L'ancien prototype n'est plus utilisé : `flask_app/`, `inference/server.py`, `bootstrap/`, `model/`,
`templates/` à la racine et `dockerfiles/Dockerfile` / `inference.Dockerfile`. Il est conservé avec son compose
dans `docker-compose.legacy.yml` (projet compose `gpuserv`). Ses anciens gabarits, fichiers statiques,
dépendances et `.env.example` sont copiés dans `legacy/`.

## Démarrage

```bash
# Les secrets YGPU_* sont déjà générés dans .env (sinon : cp .env.example .env et les remplir).
# Le compte « dash » reprend le mot de passe ADMIN_PASSWORD existant, transmis à la pile sous forme de hash.
docker compose -p gpuserv stop flask   # l'ancienne application occupe le port 5000
docker compose up -d --build           # projet compose « ygpu », distinct de l'ancien « gpuserv »
# Tableau de bord : http://127.0.0.1:${YGPU_APP_PORT:-5000}  (à placer derrière un reverse proxy HTTPS)

docker compose --profile training up -d ygpu-processing    # entraînements (CPU)
docker compose --profile inference up -d ygpu-inference    # superviseur RustingStrata (RUSTINGSTRATA_DIR)
docker compose --profile monitoring up -d             # Prometheus, Alertmanager, Grafana (127.0.0.1:3005)
docker compose --profile s3 up -d                     # SeaweedFS (YGPU_STORAGE_BACKEND=s3)
# Avec un GPU NVIDIA (nvidia-container-toolkit) :
docker compose -f docker-compose.yml -f docker-compose.gpu.yml --profile inference --profile training up -d
```

### Services de la pile

| Service | Rôle |
|---|---|
| `bootstrap` | crée les schémas, les paramètres versionnés, le compte `dash`, les 6 applications initiales, les 2 modèles de base et le rôle `ygpu_outbox_reader` |
| `web` | tableau de bord et API `/api/v1` (gunicorn) ; alias `ygpu` sur le réseau `opencore-ygpu` |
| `worker` | file de validation (4 fils), tâches légères, rappels signés, crédits Workshop, admission des entraînements, alertes, facturation journalière, purge, sauvegardes |
| `processing` (profil `training`) | entraînements Full / LoRA / QLoRA, évaluations, conversions GGUF (image PyTorch) |
| `inference` (profil `inference`) | superviseur : lance, surveille et redémarre les instances RustingStrata |
| `accounting` / `accounting-worker` | API comptable interne et consommateur de l'outbox ; le worker sauvegarde aussi sa propre base |
| `postgres`, `accounting-db`, `redis` | bases opérationnelle et comptable, limites de débit, créneaux et réveils |
| `prometheus`, `alertmanager`, `grafana` (profil `monitoring`) | supervision ; `dcgm-exporter` est dans `docker-compose.gpu.yml` |

### Raccorder une application OpenCore

1. L'application rejoint le réseau externe `opencore-ygpu` et règle `YGPU_BASE_URL=http://ygpu:8000/api/v1`.
2. Dans **Applications**, ouvrez sa fiche :
   - générez une clé et reportez-la dans `YGPU_API_KEY` ;
   - générez un secret de rappel et reportez-le dans `YGPU_CALLBACK_SECRET` ;
   - renseignez son URL interne et son URL de rappel (`/api/v1/ygpu/callback`) ;
   - pour Workshop Cloud, renseignez le jeton de service qu'elle accepte.
3. Variante sans interface : les variables `<CODE>_URL`, `_API_KEY`, `_CALLBACK_SECRET` et `_SERVICE_TOKEN` de
   `.env`, lues au démarrage. Les codes sont ETUNE, EFOOD, ETRANSIT, ESHOPS, DARAJI et EMOTORS.

Tant qu'aucune instance n'est en service, Y-GPU répond 503 et chaque application utilise son moteur local de
repli (voir l'ADR 0001).

## Couverture du cahier des charges

| § README | Fonction | Implémentation |
|---|---|---|
| 3.1 | Administrateur unique « dash », aucune inscription | `services/admin_auth.py` : verrouillage après 5 échecs pendant 15 min, sessions invalidées au changement de mot de passe, jetons `ygadm_` à durée limitée |
| 3.2, 10 | Clés d'application, services, modèles, limites | `services/apps.py` : clés hachées (32 caractères min.), quotas par minute, jour, tokens et simultanéité, désactivation |
| 6 | Inférence conversation et validation, routage, files | `services/inference.py` : créneaux Redis, priorités (conversation, puis validation, puis entraînement), dédoublonnage par `request_id`, rappels signés, contrat YGPUClient |
| 6.2–6.3 | Validation multimodale (texte et images) | images récupérées sans SSRF (`services/imagefetch.py`), normalisation stricte, constats visuels écartés si aucune image n'a été analysée |
| 7.1 | Model Library (Hugging Face) | `services/hf.py`, `services/library.py` : recherche, fiche (licence, architecture, GGUF, MMProj, compatibilité), téléchargement reprenable avec empreinte, versions |
| 7.2 | Datasets | `services/datasets.py` : formats jsonl, json, csv, parquet, zip et import Hugging Face ; normalisation (messages, ShareGPT, Alpaca, Q/R, prompt, légende), nettoyage, dédoublonnage, découpage, tests fonctionnels `expect` |
| 7.3–7.4 | Training Studio | `services/training.py`, `trainer/hf.py` : Full / LoRA / QLoRA, perte calculée sur les seules réponses, checkpoints, reprise, annulation, fusion LoRA, estimation mémoire et admission |
| 7.5 | Évaluation contre le modèle de base | loss, perplexité et tests fonctionnels ; verdict « amélioré / dégradé / non concluant » (la loss seule ne suffit pas) |
| 7.6 | Export vers l'application | safetensors ou GGUF (`GGUF_CONVERT_CMD`), manifeste SHA-256, accusé de réception vérifié par l'application |
| 8 | Inference Manager | `services/instances.py`, `supervisor.py` : instances par modèle et par application, paramètres, admission VRAM, démarrage, arrêt, redémarrage, santé |
| 9 | Resource Manager | `services/resources.py` : nvidia-smi ou DCGM, CPU, RAM, disque, estimations (poids, cache KV, gradients, optimiseur), réservations |
| 11 | Tableau de bord | 8 sections du README, plus Workshop Cloud, Comptabilité, Sauvegardes, Paramètres et Compte ; rafraîchissement en direct sans script en ligne (CSP stricte) |
| 15.3 | Sauvegardes quotidiennes | `services/backups.py` (pg_dump, gzip, SHA-256, vérification, rétention, copie S3 facultative) et `accounting/backup.py` pour la base comptable isolée |
| 15.4 | Journalisation | événements, audit, accès API, requêtes IA, tâches |
| 19 | Supervision et alertes | `services/alerts.py` : seuils versionnés, regroupement, rappel des alertes critiques, e-mail de résolution ; `/api/v1/metrics` (Prometheus), règles `monitoring/alerts.yml`, Grafana |
| readme_cons 5.1 | Workshop Cloud | `services/workshop.py` : machines rattachées à une application (opt-in), temps mesuré par le serveur, crédit idempotent vers l'application (ADR 0002) |
| Cons | Comptabilité type Y-Shops | outbox, puis service comptable (partie double, chaîne SHA-256, clôtures HMAC) ; plan GPU (411/706/7097, 611/4012, 6061/613/62/6811, 2183/28183) ; facturation journalière à l'usage |

## API

- `docs/api/openapi.yaml` : 37 opérations, générées depuis les routes réelles par `docs/api/gen_openapi.py`.
- Contrat YGPUClient des applications (objet à plat) :
  - `POST /conversations` et `POST /conversations/<id>/messages` ;
  - `POST /validation/requests` et `GET /validation/requests/<id>`.
- Routes du README §10, avec l'enveloppe `{success, code, message, data, error, request_id}` :
  - `apps` ;
  - `inference/chat`, `inference/validate`, `inference/status`, `inference/instances` ;
  - `models` (versions et fichiers) ;
  - `training/jobs` (annulation, reprise) ;
  - `resources` et `resources/gpu` ;
  - `exports` (fichiers, accusé de réception) ;
  - `workshop` ;
  - `health` et `metrics`.

## Tests

| Test | Commande | Résultat |
|---|---|---|
| Bout en bout (SQLite) | `SMOKE_DIR=/tmp/s python tests/smoke.py` | 105 contrôles passés |
| Bout en bout (PostgreSQL) | idem avec `POSTGRES_DSN` et `ACCOUNTING_DATABASE_URL` | 105 contrôles passés |
| Entraînement réel sur CPU | `python tests/train_cpu.py` (image PyTorch + peft) | dataset, LoRA (la perte baisse), 5 checkpoints, fusion, évaluation (« improved » contre la base), export vérifié, reprise |
| Pile Docker isolée | `docker compose -p ygpu-verif …`, puis `down -v` | bootstrap, connexion `dash`, pages, métriques, `pg_dump` vérifié, sauvegarde comptable, Prometheus et Grafana |

Le test de bout en bout couvre :
- les 20 pages du tableau de bord ;
- le contrat client ;
- les routes §10 ;
- le jeton administrateur ;
- les rappels ;
- Workshop Cloud ;
- les datasets ;
- l'entraînement ;
- les paramètres ;
- la facturation et la comptabilité ;
- les alertes ;
- les sauvegardes ;
- la sécurité : CSP, CSRF, cloisonnement entre applications, authentification.

## Sécurité (revue du 2026-12-06)

- CSP stricte, sans script ni style en ligne. CSRF sur tout le tableau de bord. Cookies `HttpOnly` et
  `SameSite=Strict`. En-têtes de sécurité. `check_production()` refuse de démarrer avec une configuration faible.
- Secrets réutilisables (secret de rappel, jeton sortant) chiffrés (Fernet, `SECRETS_KEY`). Clés, jetons et
  mots de passe hachés. Comparaisons à temps constant.
- Images à valider : seuls les hôtes de l'application sont acceptés. Les adresses locales et de métadonnées sont
  refusées. La connexion se fait à l'IP vérifiée : correction du « DNS rebinding » lors de cette revue. Pas de
  redirection, taille bornée, type vérifié par signature binaire.
- Processus externes (RustingStrata, conversion GGUF, pg_dump) :
  - lancés sans shell, avec un gabarit découpé avant toute substitution ;
  - environnement minimal pour les instances ;
  - mot de passe PostgreSQL transmis par variable d'environnement, jamais en argument.
- Archives et chemins : traversée de répertoires refusée (ZIP, fichiers de version, exports, sauvegardes). Pas
  de `trust_remote_code`.
- Cloisonnement :
  - une application ne voit que ses conversations, validations, entraînements et exports ;
  - un dataset ne sert qu'à l'application qui le possède ;
  - une machine Workshop ne traite que les conversations de son application, et jamais de validation.
- Conteneurs : `read_only`, `cap_drop: ALL`, `no-new-privileges`. Bases sur des réseaux internes. Base comptable
  isolée (le worker applicatif n'y accède pas). Tableau de bord et Grafana liés à 127.0.0.1.

Corrections faites pendant les tests :
- `generate()` refusait `token_type_ids` lors de l'évaluation ;
- les paramètres de type liste n'acceptaient pas « 0.9,0.05,0.05 » ;
- la base comptable n'était pas sauvegardée.

## Limites connues

- Aucun GPU ni binaire RustingStrata sur cet hôte. L'inférence réelle se vérifie en déposant le binaire dans
  `RUSTINGSTRATA_DIR` et en démarrant le profil `inference` (avec `docker-compose.gpu.yml`). Le superviseur
  suppose une API compatible OpenAI (`/v1/chat/completions`, `/health`) ; le gabarit `YGPU_STRATA_ARGS` adapte
  la ligne de commande.
- La conversion GGUF demande un outil externe (`YGPU_GGUF_CONVERT_CMD`, par exemple llama.cpp).
- L'image Processing (PyTorch CUDA, plusieurs Go) se construit au premier `--profile training`.
- Les applications doivent rejoindre le réseau `opencore-ygpu` pour joindre Y-GPU, et réciproquement pour les
  rappels et les crédits.
