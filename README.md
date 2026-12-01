# gpuserv — démarrage local (reconstruction)

> ⚠️ **Configuration déduite de l'arborescence.** Les fichiers source étaient
> absents. Les noms de modules, collections ArangoDB, buckets SeaweedFS et
> topics Kafka restent à confirmer.

## Ce que le projet contient

- `bootstrap/` : bootstrap cœur (config, factory, init_bootstrap)
- `flask_app/` : application d'administration Flask + migrations
- `inference/` : serveur d'inférence (FastAPI)
- `model/`, `training/`, `validation/`, `strata/` : cycle de vie des modèles
- `storage/` : modèles, datasets, caches Hugging Face
- `legacy/` : ancienne arborescence conteneurs

## Bases de données

| Service | Rôle | Port hôte |
|---|---|---|
| PostgreSQL | transactions et données relationnelles | `5437` |
| ArangoDB | graphe métier (collections + arêtes) | `8534` |
| SeaweedFS (S3) | images, documents, médias | `8338` |
| Application | API / interface web | `8005` |

## Fichiers ajoutés

```
GPUServeur/
├── docker-compose.yml          # PostgreSQL + ArangoDB + SeaweedFS + application
├── dockerfiles/
│   ├── Dockerfile              # image Python 3.12, requirements/prod.txt
│   └── inference.Dockerfile    # image PyTorch CUDA (profil `gpu`)
├── requirements/
│   ├── base.txt                # socle commun (SQLAlchemy, Arango, boto3, Kafka, ...)
│   ├── prod.txt                # -r base.txt
│   └── inference.txt           # -r base.txt + transformers/accelerate
├── .env.example
├── .dockerignore
├── seaweedfs-s3.json           # identifiants S3 de développement
└── README.md
```

## Démarrage

```bash
cd GPUServeur
cp .env.example .env
docker compose up -d --build
```

Vérifications :

```bash
docker compose ps
curl http://localhost:8005/health
docker compose logs -f flask
```

Arrêt :

```bash
docker compose down          # conserve les volumes
docker compose down -v       # supprime les données locales
```

## Profil GPU (optionnel)

Le serveur d'inférence est derrière le profil Compose `gpu` :

```bash
docker compose --profile gpu up -d --build inference
curl http://localhost:8006/health
```

Il nécessite le runtime NVIDIA et une carte GPU visible par Docker. L'image
`pytorch/pytorch:...-cuda...` est volumineuse ; elle n'est pas construite par
`docker compose up` sans le profil.

## Bootstrap

Le module `bootstrap/` initialise, dans cet ordre :

1. attente de PostgreSQL, ArangoDB et SeaweedFS ;
2. migrations PostgreSQL (Alembic si `alembic.ini`, sinon scripts SQL) ;
3. base, collections et graphe ArangoDB ;
4. buckets SeaweedFS ;
5. topics Kafka ;
6. fabrique de sessions SQLAlchemy.

Le point d'entrée appelle `initialize()` au démarrage. En cas d'échec, le
démarrage reste tolérant sauf si `BOOTSTRAP_STRICT=true`.

## Hypothèses à confirmer

- Le service `inference` est optionnel : profil Compose `gpu`.
- L'image d'inférence est basée sur PyTorch CUDA (téléchargement volumineux).
- Les buckets `gpuserv-models` et `gpuserv-datasets` sont des hypothèses.

## Identifiants de développement

- PostgreSQL : `cons` / `cons` ; SeaweedFS : `cons` / `cons-secret`.
- Ces valeurs sont dupliquées dans `docker-compose.yml`, `.env.example` et
  `seaweedfs-s3.json` : les modifier ensemble.
- Si `POSTGRES_PASSWORD` change, mettre aussi `POSTGRES_DSN` à jour.

## État attendu aujourd'hui

- PostgreSQL, ArangoDB, SeaweedFS démarrent.
- L'application et le worker démarrent avec un point d'entrée **placeholder**
  (`/health` seulement).
- Les collections, buckets et topics réels ne seront créés qu'après
  confirmation des noms et raccordement du vrai code métier.
