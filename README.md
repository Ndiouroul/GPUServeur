# Y-GPU SERVER
## README — Architecture générale, cahier des charges et spécifications fonctionnelles

**Projet :** OpenCore  
**Composant :** Y-GPU Server  
**Version de conception :** 1.0  
**Statut :** Architecture initiale — prête pour l'initialisation du développement

---

# 1. Présentation générale

Y-GPU Server est le centre de calcul et de gestion de l'intelligence artificielle de l'écosystème OpenCore.

Sa mission est de centraliser les ressources GPU et de fournir aux différentes applications OpenCore des capacités d'intelligence artificielle à travers des services d'inférence et de validation.

Il possède également une plateforme permettant de télécharger des modèles, de préparer des données, de réaliser des entraînements, d'évaluer les résultats et de produire des modèles spécialisés pour les différentes applications.

Y-GPU Server possède donc deux grandes responsabilités :

1. **Inference Manager :** gestion et exécution des instances de modèles conversationnels et multimodaux à l'aide de RustingStrata.
2. **Training Manager :** acquisition, préparation, entraînement, évaluation et exportation des modèles d'intelligence artificielle.

Le serveur ne doit pas prendre en charge la logique métier des applications clientes. Il fournit uniquement les capacités d'intelligence artificielle dont elles ont besoin.

Les applications restent responsables de leurs propres utilisateurs, données, bases de données et décisions métier.

# 2. Applications clientes

Y-GPU Server sera initialement configuré pour communiquer avec cinq applications de l'écosystème OpenCore :

- eTune
- eFood
- eTransit
- eShops
- Daraji

Toutes ces applications pourront solliciter les services d'inférence et de validation.

## 2.1. Enregistrement préalable des applications

Aucune application ne pourra utiliser les services de Y-GPU Server sans avoir été préalablement déclarée.

Un registre central des applications devra être créé dans PostgreSQL.

Chaque application enregistrée possédera :

- Un identifiant unique.
- Un nom.
- Une description.
- Une adresse réseau interne.
- Une clé d'authentification propre.
- Une liste de services autorisés.
- Une liste de modèles accessibles.
- Des limites de consommation.
- Un statut actif ou désactivé.
- Une date d'enregistrement.

Les applications seront authentifiées indépendamment du compte administrateur humain.

L'enregistrement d'une application ne signifie pas qu'elle dispose automatiquement d'une instance dédiée. Le gestionnaire d'inférence pourra lui attribuer une instance partagée ou spécifique selon les besoins.

## 2.2. Communication réseau

Les échanges entre les applications et Y-GPU Server devront passer par le réseau privé OpenCore.

Les applications ne devront pas accéder directement aux processus RustingStrata.

Elles communiqueront avec l'API Flask de Y-GPU Server.

Les communications devront être authentifiées et limitées aux applications autorisées.

# 3. Administration et authentification

Y-GPU Server est destiné à être administré par une seule personne.

Il ne nécessite donc pas de système multi-administrateurs.

## 3.1. Compte administrateur initial

Le compte administrateur initial sera :

- Identifiant : `dash`
- Mot de passe : défini lors de l'installation.
- Accès : toutes les fonctionnalités administratives.

Ce compte sera créé automatiquement lors de l'initialisation de la base de données.

Aucun autre compte humain ne pourra être créé depuis l'interface.

Le mot de passe devra être stocké sous forme de hash sécurisé.

La création d'un second administrateur sera désactivée.

## 3.2. Distinction entre accès humain et accès machine

Deux catégories d'accès seront présentes :

**Accès humain :**
- Réservé à l'administrateur `dash`.
- Accès au Dashboard.
- Gestion des modèles.
- Gestion des entraînements.
- Gestion des applications.
- Supervision des ressources.

**Accès machine :**
- Réservé aux applications OpenCore enregistrées.
- Authentification par clé technique propre à chaque application.
- Accès limité aux endpoints autorisés.
- Aucun accès au Dashboard administratif.

Les applications ne devront jamais utiliser le compte `dash` pour leurs communications.

# 4. Architecture générale des conteneurs

Y-GPU Server reposera sur Docker et Docker Compose.

Les composants seront séparés afin de faciliter leur maintenance, leur évolution et leur supervision.

Les conteneurs principaux seront :

| Conteneur | Responsabilité |
|---|---|
| `ygpu-flask` | Dashboard et API centrale |
| `ygpu-processing` | Entraînement et traitement des données |
| `ygpu-inference` | Exécution RustingStrata |
| `ygpu-postgres` | Base de données centrale |
| `ygpu-seaweedfs` | Stockage des fichiers et modèles |
| `ygpu-redis` | Communication et gestion des tâches |

Les conteneurs pourront communiquer à travers un réseau Docker interne.

Le GPU devra être accessible aux conteneurs qui en ont besoin, avec une allocation et une surveillance centralisées.

# 5. Technologies et infrastructures

## 5.1. Flask

Flask constituera le point d'entrée principal de Y-GPU Server.

Il aura deux fonctions principales :

**A. Interface graphique**

Il permettra à l'administrateur de :

- Consulter l'état général du serveur.
- Enregistrer et configurer les applications.
- Télécharger et organiser les modèles.
- Importer les datasets.
- Configurer les entraînements.
- Démarrer et suivre les entraînements.
- Gérer les instances d'inférence.
- Consulter les historiques.
- Surveiller les ressources GPU.
- Consulter les journaux et les erreurs.

**B. API centrale**

Flask exposera les endpoints permettant aux applications clientes de solliciter les services d'intelligence artificielle.

Il sera également chargé de l'authentification, de la validation des requêtes, de leur orientation et de la récupération des résultats.

Flask ne devra pas effectuer directement les calculs lourds d'entraînement.

## 5.2. PostgreSQL

PostgreSQL sera l'unique base de données relationnelle de Y-GPU Server.

ArangoDB ne sera pas utilisé dans cette première version.

PostgreSQL assurera la traçabilité et la conservation des informations structurées.

Les principales données seront :

- Applications enregistrées.
- Identifiants et autorisations.
- Modèles disponibles.
- Versions des modèles.
- Instances d'inférence.
- Configurations des instances.
- Historique des requêtes.
- Historique des entraînements.
- Paramètres des entraînements.
- Métriques d'évaluation.
- État des tâches.
- Journaux structurés.
- Historique des exports.
- Informations sur les ressources consommées.

Les fichiers volumineux ne seront pas stockés directement dans PostgreSQL.

La base conservera leurs références et leurs métadonnées.

## 5.3. SeaweedFS

SeaweedFS sera le système de stockage des fichiers.

Il conservera notamment :

- Modèles de base téléchargés.
- Modèles entraînés.
- Fichiers GGUF.
- Fichiers MMProj.
- Tokenizers.
- Configurations de modèles.
- Datasets textuels.
- Datasets multimodaux.
- Images utilisées pour les entraînements.
- Checkpoints.
- Résultats d'évaluation.
- Fichiers d'exportation.
- Archives et sauvegardes.

SeaweedFS devra disposer de volumes persistants.

Les modèles et datasets devront rester disponibles après une reconstruction ou un redémarrage des conteneurs.

## 5.4. Redis

Redis sera utilisé pour la communication interne et la coordination des tâches.

Il sera particulièrement utile puisque plusieurs applications pourront envoyer simultanément des demandes.

Ses responsabilités seront :

- Distribution des tâches.
- Gestion des files d'attente.
- Communication entre Flask et Processing.
- Gestion des demandes de validation.
- Coordination des workers.
- Gestion des états temporaires.
- Mise en attente des opérations.
- Distribution des résultats.

Redis pourra être utilisé avec Celery ou une solution équivalente pour les tâches asynchrones.

PostgreSQL restera la source de vérité pour l'historique et les statuts définitifs.

Les demandes conversationnelles simples pourront être transmises directement à une instance disponible sans passer systématiquement par une file d'attente.

# 6. Inference Manager

Le gestionnaire d'inférence sera responsable du cycle de vie des instances de modèles.

Il utilisera RustingStrata comme moteur d'exécution.

RustingStrata sera chargé de faire fonctionner les modèles compatibles, notamment au format GGUF.

Le gestionnaire devra pouvoir :

- Télécharger ou récupérer un modèle disponible.
- Créer une instance.
- Charger le modèle en mémoire GPU.
- Configurer ses paramètres.
- Définir ses ressources.
- Associer une instance à une application.
- Démarrer et arrêter une instance.
- Surveiller son fonctionnement.
- Redémarrer une instance défaillante.
- Libérer les ressources GPU.
- Consulter les statistiques d'utilisation.

Deux catégories d'instances seront disponibles.

## 6.1. Instances conversationnelles

Le modèle conversationnel initial sera Qwen 3.5 0.8B.

Il constituera le modèle de base pour les cinq applications.

Chaque application pourra disposer de sa propre version spécialisée après entraînement.

Les modèles conversationnels seront destinés à comprendre les demandes des utilisateurs et à fournir des réponses adaptées au domaine de chaque application.

Les modèles spécialisés seront :

- eTune Conversation Model.
- eFood Conversation Model.
- eTransit Conversation Model.
- eShops Conversation Model.
- Daraji Conversation Model.

Chaque modèle devra conserver son identité, sa version et sa configuration.

Le gestionnaire devra pouvoir associer un modèle à une application sans que celle-ci ait besoin de connaître les détails du moteur d'inférence.

## 6.2. Instances de validation multimodale

Le modèle de validation initial sera Qwen 3 4B avec ses composants multimodaux, notamment MMProj lorsque le pipeline choisi l'exige.

Il sera destiné à analyser simultanément les images et les informations textuelles.

Ses responsabilités seront :

- Analyse des images.
- Compréhension des descriptions.
- Vérification de la cohérence image/texte.
- Détection des éléments hors catégorie.
- Détection des incohérences.
- Analyse des créations.
- Analyse des modifications.
- Production de résultats structurés.

Ce modèle pourra être partagé entre les applications.

Une seule instance pourra traiter les demandes des différentes applications, sous réserve des ressources disponibles.

Il faudra vérifier la compatibilité exacte du modèle Qwen 3 4B choisi, de son format GGUF, de son MMProj et de la version de RustingStrata avant de retenir définitivement les fichiers à télécharger.

## 6.3. Validation des créations et modifications

Les applications pourront demander une validation dans deux situations :

**CREATE :** un nouvel élément est soumis.

**UPDATE :** un élément existant est modifié.

Les données transmises pourront comprendre :

- Identifiant de l'élément.
- Type d'élément.
- Description.
- Caractéristiques.
- Images.
- Informations complémentaires.
- Type d'opération.

Le modèle devra analyser les informations et retourner un résultat structuré.

Exemple de résultat :

```json
{
  "status": "review_required",
  "category_match": true,
  "image_description_match": false,
  "detected_issues": [
    "Description potentiellement incohérente avec l'image"
  ],
  "confidence": 0.82
}
```

Les statuts pourront notamment être :

- `accepted`
- `rejected`
- `review_required`

Les résultats devront distinguer les caractéristiques visuellement observables des informations simplement déclarées.

Un modèle ne devra pas prétendre vérifier visuellement une donnée qui ne peut pas être déduite d'une image.

La décision finale d'enregistrement appartiendra toujours à l'application cliente.

## 6.4. Moteur d'inférence RustingStrata

Le serveur GPU doit utiliser **RustingStrata comme moteur d'inférence principal** pour exécuter les modèles d'IA, notamment les modèles VLM chargés de la validation des images et des documents.

- Installer et configurer RustingStrata dans l'environnement du serveur GPU.
- Exploiter son API compatible OpenAI (`/v1/chat/completions` et `/v1/models`) pour communiquer avec les modèles.
- Ne pas intégrer directement les moteurs d'inférence dans les projets Y-* : tous les appels aux modèles doivent passer par les API du serveur GPU.
- Prévoir un gestionnaire capable de charger, décharger et sélectionner les modèles selon les tâches, les ressources VRAM disponibles et les priorités.
- Séparer les instances conversationnelles des instances de validation VLM afin de maîtriser leur consommation de VRAM.
- Centraliser les paramètres de lancement, les modèles, les journaux, les métriques et la gestion des erreurs.

L'architecture doit rester modulaire afin de permettre le remplacement ou l'ajout d'un moteur d'inférence ultérieurement, sans modifier les API utilisées par les projets.

**Mise en œuvre :**

- **Inférence exclusivement sur GPU :** aucune inférence ne s'exécute jamais sur le CPU.
  - Les instances sont lancées en `rustingstrata serve --gpu --backend cuda`.
  - Le démarrage est refusé sans GPU NVIDIA visible.
  - Il est aussi refusé quand le modèle (poids, cache KV, tampons et marge) ne tient pas entièrement en VRAM. Sinon, RustingStrata placerait des experts sur le CPU.
  - Les options CPU sont interdites dans `YGPU_STRATA_ARGS`.
  - Le moteur `local` n'exécute aucun modèle : ce sont des règles de repli qui renvoient au mieux vers une revue humaine.
- **Binaire :** c'est la version Linux officielle (dépôt RustingStudio/RustingStrata), téléchargée dans `RUSTINGSTRATA_DIR` (`inference/bin`) avec vérification de son empreinte SHA-256. Il est monté en lecture seule dans le conteneur `inference`, construit sur l'image `nvidia/cuda` avec NVRTC (`dockerfiles/Dockerfile.inference`, `gpus: all`). Sur l'hôte, il faut le pilote NVIDIA et `nvidia-container-toolkit`.
- **Clé d'instance :** chaque instance exige une clé (`STRATA_API_KEY`). Elle est dérivée du secret du serveur, jamais stockée, et passe par l'environnement plutôt que par la ligne de commande. Seul Y-GPU peut donc appeler une instance sur le réseau interne.
- **Superviseur (`supervisor.py`) :** il démarre et arrête les instances, c'est-à-dire le chargement et le déchargement des modèles. Il contrôle leur santé par `/health` ou, à défaut, `/v1/models`. Il relève l'identifiant exact du modèle servi (`/v1/models`) et l'utilise dans les requêtes `/v1/chat/completions`. Il redémarre une instance défaillante, dans une limite donnée.
- **Admission VRAM :** chaque démarrage est refusé si l'estimation (poids, cache KV, tampons et marge) dépasse la VRAM disponible.
- **Sélection :** le choix de l'instance tient compte de la tâche (conversation ou validation), de l'application et de la priorité.
- **Séparation des instances :** chaque instance a un type, `conversation` ou `validation`, avec ses propres paramètres et sa propre réservation de VRAM.
- **Modularité :** les moteurs se trouvent dans `app/gpuserv/engines/`. Un autre moteur s'ajoute par un module de même interface (`chat`, `health`, `models`), sans changement des API exposées aux projets.

# 7. Training Manager

Le deuxième grand pôle de Y-GPU Server sera consacré à la fabrication et à l'entraînement des modèles.

Il sera accessible depuis le Dashboard Flask.

L'objectif est de pouvoir effectuer les opérations nécessaires sans devoir intervenir manuellement dans le terminal pour chaque entraînement.

## 7.1. Acquisition des modèles

Le système devra pouvoir communiquer avec Hugging Face.

Il devra permettre :

- De rechercher des modèles.
- De télécharger les modèles de base.
- De récupérer leurs configurations.
- De récupérer les tokenizers.
- De récupérer les composants multimodaux nécessaires.
- De vérifier les architectures.
- De vérifier les formats.
- D'organiser les modèles téléchargés.

Le système devra distinguer :

- Base Models.
- Fine-tuned Models.
- Checkpoints.
- Adapters.
- Models prêts pour l'inférence.

## 7.2. Gestion des datasets

L'administrateur pourra importer des données depuis son ordinateur ou récupérer des datasets depuis Hugging Face.

Les données pourront être organisées selon leur nature :

- Conversations textuelles.
- Questions/réponses.
- Instructions.
- Dialogues structurés.
- Images avec descriptions.
- Images avec annotations.
- Données multimodales.
- Données spécialisées par application.

Le gestionnaire de datasets devra permettre :

- L'importation.
- La catégorisation.
- La vérification des formats.
- Le nettoyage.
- La normalisation.
- La détection des données incorrectes.
- La tokenisation.
- La séparation Training, Validation et Test.
- La version des datasets.

Chaque entraînement devra conserver une référence précise vers les données utilisées.

## 7.3. Entraînement des modèles

La méthode initialement retenue pour les modèles conversationnels spécialisés sera le Full Fine-Tuning.

Le modèle de départ sera Qwen 3.5 0.8B.

Le système devra permettre de configurer :

- Learning rate.
- Batch size.
- Number of epochs.
- Gradient accumulation.
- Context length.
- Precision.
- Optimizer.
- Checkpoint frequency.
- Evaluation frequency.

Les outils envisagés seront :

- PyTorch.
- Hugging Face Transformers.
- PEFT.
- Outils de tokenisation compatibles.
- Bibliothèques d'entraînement adaptées aux architectures choisies.

Le système devra vérifier les ressources disponibles avant de lancer un entraînement.

Les méthodes LoRA et QLoRA pourront également être ajoutées comme possibilités complémentaires.

## 7.4. Entraînement spécialisé par application

Chaque application possédera son propre dataset et son propre entraînement.

Le principe sera :

1. Charger le modèle de base Qwen 3.5 0.8B.
2. Sélectionner l'application destinataire.
3. Charger les données propres à cette application.
4. Préparer les données.
5. Configurer le Full Fine-Tuning.
6. Lancer l'entraînement.
7. Évaluer le modèle.
8. Comparer les résultats avec le modèle de base.
9. Produire le modèle final.
10. Exporter le modèle vers l'application destinataire.

Les entraînements devront être indépendants afin de ne pas mélanger les connaissances spécifiques des différentes applications.

## 7.5. Évaluation des modèles

Avant de publier un modèle, le système devra effectuer des évaluations.

Il devra conserver :

- Les métriques d'entraînement.
- Les métriques de validation.
- Les résultats sur les jeux de test.
- Les configurations utilisées.
- Les performances du modèle de base.
- Les performances du modèle entraîné.

Il faudra éviter de considérer la diminution de la loss comme une preuve suffisante d'amélioration.

Des tests fonctionnels représentatifs de chaque domaine devront également être prévus.

## 7.6. Exportation et sauvegarde des modèles

Après validation, le modèle devra être exporté dans un format compatible avec RustingStrata.

La conversion vers GGUF pourra être réalisée lorsque nécessaire.

Le modèle final devra être conservé dans deux emplacements :

**Dans Y-GPU Server :**

- Copie de référence du modèle final.
- Historique de son entraînement.
- Dataset et version utilisés.
- Configuration.
- Résultats d'évaluation.
- Version du modèle.

**Dans le projet destinataire :**

- Modèle final spécialisé.
- Tokenizer.
- Configuration nécessaire.
- Fichiers multimodaux éventuels.
- Métadonnées de version.

L'objectif est que chaque application possède son propre modèle spécialisé tout en permettant à Y-GPU Server de conserver une copie de référence.

L'exportation devra être vérifiée avant de considérer le transfert comme terminé.

# 8. Processing Container

Le conteneur Processing sera responsable de l'exécution des opérations lourdes.

Il fonctionnera indépendamment du serveur Flask.

Ses responsabilités seront :

- Téléchargement des modèles.
- Préparation des datasets.
- Tokenisation.
- Entraînement.
- Évaluation.
- Conversion des modèles.
- Exportation.
- Gestion des checkpoints.

Il utilisera le GPU lorsqu'une tâche nécessite un calcul accéléré.

Il communiquera avec Flask à travers Redis et PostgreSQL.

Un entraînement devra pouvoir continuer même si l'administrateur ferme son navigateur.

Le système devra permettre de suivre sa progression à tout moment.

Les tâches interrompues devront conserver suffisamment d'informations pour permettre une reprise lorsque le framework et le type d'entraînement le permettent.

# 9. Gestion centralisée des ressources GPU

Le serveur devra posséder un Resource Manager.

Il devra surveiller :

- GPU disponibles.
- VRAM utilisée.
- VRAM disponible.
- RAM utilisée.
- CPU.
- Température GPU.
- Consommation électrique lorsque disponible.
- Utilisation de chaque instance.
- Utilisation des workers d'entraînement.

Il devra également gérer les priorités.

Priorités initiales :

1. Inférence conversationnelle.
2. Validation multimodale.
3. Entraînement.

Les demandes de validation pourront être mises en attente lorsque le GPU est occupé.

Les entraînements devront pouvoir être différés si les ressources ne sont pas suffisantes.

Le gestionnaire devra éviter de lancer des instances ou des entraînements qui dépassent les ressources réellement disponibles.

Il devra également prendre en compte la mémoire nécessaire aux activations, gradients et états des optimiseurs lors des entraînements.

La VRAM ne devra pas être considérée comme une simple somme des tailles des fichiers de modèles.

# 10. API centrale

Flask exposera une API versionnée.

Les endpoints initiaux envisagés seront :

## Applications

- `POST /api/v1/apps/register`
- `GET /api/v1/apps`
- `GET /api/v1/apps/{app_id}`
- `PATCH /api/v1/apps/{app_id}`
- `POST /api/v1/apps/{app_id}/disable`

L'enregistrement et les opérations administratives resteront réservés à l'administrateur.

## Inférence

- `POST /api/v1/inference/chat`
- `POST /api/v1/inference/validate`
- `GET /api/v1/inference/status`
- `GET /api/v1/inference/instances`

## Modèles

- `GET /api/v1/models`
- `GET /api/v1/models/{model_id}`
- `GET /api/v1/models/{model_id}/versions`

## Entraînements

- `POST /api/v1/training/jobs`
- `GET /api/v1/training/jobs`
- `GET /api/v1/training/jobs/{job_id}`
- `POST /api/v1/training/jobs/{job_id}/cancel`
- `POST /api/v1/training/jobs/{job_id}/resume`

## Ressources

- `GET /api/v1/resources`
- `GET /api/v1/resources/gpu`
- `GET /api/v1/health`

Les routes exactes et les contrats JSON seront définis pendant le développement.

Les API devront disposer de mécanismes de validation des entrées, d'authentification, de limitation des requêtes et de gestion des erreurs.

# 11. Dashboard Flask

Le Dashboard sera l'interface graphique réservée à l'administrateur `dash`.

Il comprendra les sections suivantes :

## Dashboard

Vue générale du serveur.

Informations :

- État des conteneurs.
- État des instances.
- Utilisation GPU.
- VRAM.
- RAM.
- Tâches en cours.
- Entraînements actifs.
- Demandes en attente.

## Applications

Gestion des cinq applications OpenCore.

- eTune.
- eFood.
- eTransit.
- eShops.
- Daraji.

## Model Library

Gestion des modèles de base et des modèles entraînés.

## Datasets

Importation, organisation et préparation des données.

## Training Studio

Configuration, lancement et supervision des entraînements.

## Inference Manager

Gestion des instances conversationnelles et multimodales.

## GPU Monitor

Surveillance des ressources matérielles.

## Logs & History

Consultation des événements et de l'historique.

# 12. Configuration environnementale

Les informations nécessaires au fonctionnement de Y-GPU Server seront centralisées dans sa configuration environnementale.

Le fichier `.env` contiendra notamment :

- Identifiants PostgreSQL.
- Configuration Redis.
- Configuration SeaweedFS.
- Clés secrètes Flask.
- Informations du compte administrateur.
- Adresses des applications OpenCore.
- Clés API des applications.
- Paramètres du réseau interne.
- Configuration Hugging Face.
- Paramètres des moteurs.
- Chemins des volumes persistants.

Structure indicative :

```env
# ADMIN
ADMIN_USERNAME=dash
ADMIN_PASSWORD_HASH=

# FLASK
FLASK_SECRET_KEY=

# POSTGRESQL
POSTGRES_DB=
POSTGRES_USER=
POSTGRES_PASSWORD=

# REDIS
REDIS_URL=

# SEAWEEDFS
SEAWEEDFS_URL=

# OPENCORE APPLICATIONS
ETUNE_URL=
ETUNE_API_KEY=

EFOOD_URL=
EFOOD_API_KEY=

ETRANSIT_URL=
ETRANSIT_API_KEY=

ESHOPS_URL=
ESHOPS_API_KEY=

DARAJI_URL=
DARAJI_API_KEY=

# HUGGING FACE
HF_TOKEN=

# INFERENCE
INFERENCE_ENGINE=rustingstrata

# RESOURCE MANAGEMENT
GPU_MEMORY_LIMIT=
```

Les valeurs réelles seront définies pendant le déploiement.

Les secrets devront être protégés, exclus du dépôt Git et accessibles uniquement aux conteneurs qui en ont besoin.

Pour les environnements de production, les secrets Docker ou un mécanisme équivalent pourront remplacer les secrets directement présents dans les variables d'environnement.

Les clés des applications seront indépendantes du mot de passe du compte administrateur.

# 13. Stockage et organisation des fichiers

L'organisation logique du stockage sera la suivante :

```text
storage/
│
├── base_models/
│   ├── qwen35-0.8b/
│   └── qwen3-4b-vision/
│
├── trained_models/
│   ├── etune/
│   ├── efood/
│   ├── etransit/
│   ├── eshops/
│   └── daraji/
│
├── adapters/
│
├── datasets/
│   ├── etune/
│   ├── efood/
│   ├── etransit/
│   ├── eshops/
│   └── daraji/
│
├── checkpoints/
│
├── evaluations/
│
├── exports/
│
├── logs/
│
└── backups/
```

Cette structure représente l'organisation logique des fichiers. Les fichiers volumineux seront physiquement stockés dans SeaweedFS.

PostgreSQL conservera les références vers les objets stockés.

# 14. Organisation du projet logiciel

Organisation indicative du dépôt :

```text
Y-GPU-Server/
│
├── dashboard/
│   ├── app.py
│   ├── routes/
│   ├── templates/
│   ├── static/
│   └── authentication/
│
├── core/
│   ├── application_registry/
│   ├── inference_manager/
│   ├── training_manager/
│   ├── resource_manager/
│   ├── model_registry/
│   ├── dataset_manager/
│   ├── storage_manager/
│   └── task_manager/
│
├── engines/
│   ├── rustingstrata/
│   └── training/
│
├── workers/
│   ├── training_worker/
│   ├── evaluation_worker/
│   └── export_worker/
│
├── api/
│   ├── inference/
│   ├── applications/
│   ├── models/
│   ├── training/
│   └── resources/
│
├── database/
│   ├── models/
│   ├── migrations/
│   └── initialization/
│
├── docker/
│   ├── flask/
│   ├── processing/
│   └── inference/
│
├── configs/
│
├── scripts/
│
├── tests/
│
├── storage/
│
├── docker-compose.yml
├── .env.example
├── .gitignore
└── README.md
```

L'organisation définit les responsabilités logicielles. Elle pourra être affinée pendant l'implémentation sans modifier les principes architecturaux.

# 15. Fiabilité, sécurité et supervision

Plusieurs mécanismes devront être intégrés dès la première version.

## 15.1. Gestion des erreurs

Chaque opération devra produire un état identifiable.

Exemples :

- `pending`
- `queued`
- `running`
- `completed`
- `failed`
- `cancelled`

Les erreurs devront être enregistrées dans PostgreSQL et accompagnées de journaux suffisamment détaillés pour faciliter le diagnostic.

## 15.2. Gestion des requêtes

Les requêtes devront disposer d'identifiants uniques.

Cela permettra de suivre leur parcours entre Flask, Redis et RustingStrata.

Les mécanismes de déduplication devront éviter de traiter plusieurs fois une même opération lorsque le client réessaie une requête.

## 15.3. Sauvegardes

Les éléments importants devront être sauvegardés :

- PostgreSQL.
- SeaweedFS.
- Modèles de référence.
- Datasets.
- Configurations.
- Clés et secrets selon une procédure sécurisée.

Les sauvegardes devront être vérifiées périodiquement.

## 15.4. Sécurité réseau

- Dashboard réservé à l'administrateur.
- API réservée aux applications authentifiées.
- Communication interne via réseau privé.
- Pas d'exposition publique directe de RustingStrata.
- Pas d'exposition publique inutile de PostgreSQL, Redis ou SeaweedFS.
- Protection des secrets.
- Journalisation des accès administratifs et techniques.

## 15.5. Supervision

Le système devra pouvoir détecter :

- Une instance RustingStrata indisponible.
- Un conteneur arrêté.
- Un GPU saturé.
- Une VRAM insuffisante.
- Une file d'attente trop importante.
- Un entraînement bloqué.
- Un problème de stockage.
- Une perte de communication avec une application.

# 16. Principes de fonctionnement fondamentaux

Les principes suivants devront être respectés pendant tout le développement.

1. Y-GPU Server est un fournisseur centralisé de capacités IA.
2. Les applications doivent être enregistrées avant de solliciter les services.
3. Un seul administrateur humain est autorisé : `dash`.
4. Les applications disposent de leurs propres identifiants techniques.
5. Flask est le point d'entrée administratif et API.
6. RustingStrata est exclusivement utilisé comme moteur d'inférence.
7. Processing exécute les opérations d'entraînement et de traitement lourd.
8. PostgreSQL assure la traçabilité.
9. SeaweedFS conserve les fichiers.
10. Redis assure la coordination et les files de tâches.
11. Les modèles conversationnels sont spécialisés par application.
12. Le modèle multimodal de validation est initialement partagé.
13. Les modèles entraînés sont exportés vers les applications destinataires.
14. Y-GPU conserve une copie de référence des modèles.
15. Les applications conservent leur propre logique métier et leurs propres bases de données.
16. Les ressources GPU sont surveillées et attribuées par un gestionnaire centralisé.

# 17. Ordre de développement recommandé

Le développement devra être progressif.

## Phase 1 — Infrastructure fondamentale

- Création du dépôt.
- Mise en place de Docker Compose.
- Création du conteneur Flask.
- Création du conteneur PostgreSQL.
- Création du conteneur SeaweedFS.
- Création du conteneur Redis.
- Mise en place des réseaux et volumes persistants.
- Initialisation du compte `dash`.

## Phase 2 — Registre des applications

- Création du registre PostgreSQL.
- Enregistrement des cinq applications.
- Génération des clés techniques.
- Authentification des applications.
- Gestion des autorisations.
- Tests de communication interne.

## Phase 3 — Infrastructure d'inférence

- Installation et configuration de RustingStrata.
- Téléchargement du modèle conversationnel initial.
- Téléchargement du modèle multimodal de validation.
- Vérification de la compatibilité GGUF et MMProj.
- Création du gestionnaire d'instances.
- Exposition des API conversationnelles et de validation.
- Tests simultanés avec plusieurs applications.

## Phase 4 — Infrastructure Training

- Mise en place du conteneur Processing.
- Installation des bibliothèques d'entraînement.
- Intégration Hugging Face.
- Gestion des datasets.
- Préparation des données.
- Configuration du Full Fine-Tuning.
- Suivi des entraînements.
- Évaluation des modèles.

## Phase 5 — Exportation des modèles

- Conversion des modèles.
- Vérification de la compatibilité RustingStrata.
- Enregistrement des versions.
- Sauvegarde centrale.
- Transfert vers les applications.
- Vérification des fichiers exportés.

## Phase 6 — Supervision et optimisation

- Gestionnaire GPU.
- Gestion des priorités.
- Gestion des files d'attente.
- Supervision des instances.
- Gestion des erreurs.
- Sauvegardes.
- Tests de charge.
- Optimisation de la consommation mémoire.

# 18. Objectif final

Y-GPU Server devra devenir une plateforme autonome capable de gérer l'ensemble du cycle de vie des modèles d'intelligence artificielle de l'écosystème OpenCore.

Il devra être capable de :

- Fournir des instances conversationnelles aux applications.
- Fournir des instances multimodales pour la validation.
- Gérer les demandes simultanées.
- Télécharger des modèles depuis Hugging Face.
- Importer et préparer des datasets.
- Entraîner des modèles spécialisés.
- Évaluer leurs performances.
- Convertir et exporter les modèles.
- Sauvegarder les modèles et les données.
- Surveiller les ressources GPU.
- Administrer l'ensemble depuis une interface Flask.

La plateforme devra rester modulaire afin de permettre l'ajout ultérieur de nouveaux modèles, de nouvelles applications, de nouveaux types d'entraînement et de nouvelles capacités d'inférence.


# 19. Monitoring GPU, alertes et notifications par e-mail

Y-GPU Server devra intégrer un système de surveillance des ressources matérielles afin de suivre en permanence l'utilisation du GPU et d'anticiper les situations de saturation.

L'objectif est de pouvoir surveiller les ressources en temps réel, identifier les pics de consommation et recevoir automatiquement des alertes par e-mail lorsque certains seuils sont atteints.

## 19.1. Prometheus — Collecte des métriques

Prometheus sera intégré à l'infrastructure Docker.

Il assurera la collecte et la conservation des métriques de fonctionnement du serveur.

Pour le GPU NVIDIA, le système utilisera NVIDIA DCGM Exporter lorsque le matériel et les pilotes le permettent.

Les métriques surveillées comprendront notamment :

- Utilisation GPU (%).
- Utilisation de la VRAM.
- Mémoire GPU disponible.
- Température GPU.
- Consommation électrique.
- Utilisation des ressources CPU.
- Utilisation de la RAM.
- Activité des instances RustingStrata.
- Ressources consommées par les entraînements.
- Évolution des files d'attente.

Prometheus devra permettre de consulter les historiques et d'identifier les pics de consommation, même lorsqu'ils sont de courte durée.

## 19.2. Alertmanager — Gestion des alertes

Alertmanager sera utilisé en complément de Prometheus.

Il recevra les alertes déclenchées par les règles de surveillance et assurera leur regroupement, leur traitement et leur transmission.

Des seuils configurables seront définis pour les ressources GPU.

Exemple de politique initiale :

| Ressource | Seuil | Niveau |
|---|---:|---|
| Utilisation GPU | 85 % | Attention |
| Utilisation GPU | 95 % | Critique |
| Utilisation VRAM | 85 % | Attention |
| Utilisation VRAM | 95 % | Critique |
| Température GPU | 80 °C | Attention |
| Température GPU | 87 °C | Critique |

Ces valeurs seront configurables selon le matériel utilisé.

Il faudra également surveiller les pics de consommation et les situations où la VRAM disponible devient insuffisante pour accueillir de nouvelles instances.

Les alertes devront éviter les notifications répétitives inutiles : une même situation persistante ne devra pas générer un e-mail à chaque collecte de métriques.

## 19.3. Notifications par e-mail

Lorsqu'un seuil critique est atteint, Alertmanager devra déclencher une notification par e-mail à destination de l'administrateur.

Les notifications pourront notamment signaler :

- Saturation du GPU.
- VRAM presque entièrement utilisée.
- Température excessive.
- GPU indisponible.
- Instance d'inférence arrêtée.
- Entraînement interrompu.
- Augmentation anormale des files d'attente.
- Conteneur essentiel indisponible.

Les messages devront inclure :

- Le type d'alerte.
- La ressource concernée.
- La valeur mesurée.
- Le seuil dépassé.
- La date et l'heure.
- La gravité.
- Le nom du service concerné.

Une notification de résolution pourra également être envoyée lorsque la situation redevient normale.

## 19.4. Configuration SMTP

Les paramètres d'envoi des e-mails seront définis dans le fichier `.env` de Y-GPU Server.

Configuration indicative :

```env
# SMTP CONFIGURATION

SMTP_HOST=
SMTP_PORT=587
SMTP_USERNAME=
SMTP_PASSWORD=
SMTP_USE_TLS=true

# NOTIFICATION RECIPIENT

ALERT_EMAIL_FROM=
ALERT_EMAIL_TO=
```

Les identifiants SMTP devront être protégés et ne jamais être enregistrés en clair dans le dépôt Git.

Si les applications OpenCore disposent déjà de configurations SMTP, leurs paramètres pourront être réutilisés selon les besoins. Il est toutefois préférable que Y-GPU Server possède sa propre configuration d'envoi, indépendante des applications.

## 19.5. Dashboard de monitoring

Le Dashboard Flask devra intégrer une section GPU Monitor permettant de consulter :

- Utilisation GPU en temps réel.
- Utilisation VRAM.
- VRAM restante.
- Température.
- Consommation électrique.
- Graphiques historiques.
- Pics de consommation.
- Historique des alertes.
- État des instances.
- Consommation par activité d'inférence ou d'entraînement lorsque les métriques disponibles permettent cette attribution.

Une intégration avec Grafana pourra être ajoutée pour bénéficier de tableaux de bord et de graphiques de surveillance plus avancés.

## 19.6. Conteneurs supplémentaires

L'infrastructure Docker devra intégrer les composants suivants :

| Conteneur | Responsabilité |
|---|---|
| `ygpu-prometheus` | Collecte et stockage des métriques |
| `ygpu-alertmanager` | Gestion et distribution des alertes |
| `ygpu-dcgm-exporter` | Exposition des métriques GPU NVIDIA |
| `ygpu-grafana` | Visualisation avancée des métriques (optionnel au premier déploiement) |

## 19.7. Objectif

Le monitoring devra permettre à l'administrateur de connaître à tout moment l'état des ressources matérielles et d'être averti avant qu'une saturation GPU ne compromette les services d'inférence.

La surveillance et les alertes constituent une fonction essentielle de Y-GPU Server, compte tenu du partage des ressources GPU entre les demandes conversationnelles, les validations multimodales et les entraînements.

Le serveur GPU doit utiliser **RustingStrata comme moteur d'inférence principal** pour exécuter les modèles d'IA, notamment les modèles VLM chargés de la validation des images et des documents.

Voici le dépôt GitHub de **RustingStrata** :

[https://github.com/RustingStudio/RustingStrata](https://github.com/RustingStudio/RustingStrata?utm_source=chatgpt.com)

- Installer et configurer RustingStrata dans l'environnement du serveur GPU.
- Exploiter son API compatible OpenAI (`/v1/chat/completions` et `/v1/models`) pour communiquer avec les modèles.
- Ne pas intégrer directement les moteurs d'inférence dans les projets Y-* : tous les appels aux modèles doivent passer par les API du serveur GPU.
- Prévoir un gestionnaire capable de charger, décharger et sélectionner les modèles selon les tâches, les ressources VRAM disponibles et les priorités.
- Séparer les instances conversationnelles des instances de validation VLM afin de maîtriser leur consommation de VRAM.
- Centraliser les paramètres de lancement, les modèles, les journaux, les métriques et la gestion des erreurs.

L'architecture doit rester modulaire afin de permettre le remplacement ou l'ajout d'un moteur d'inférence ultérieurement, sans modifier les API utilisées par les projets.

**L'administrateur doit pouvoir détecter les problèmes de ressources avant qu'ils ne deviennent des interruptions de service.**

**Y-GPU Server n'est donc pas simplement un serveur GPU hébergeant des modèles. C'est la plateforme centrale de fabrication, de gestion et de distribution des capacités d'intelligence artificielle d'OpenCore.**

# Annexe — Pile de données et préparation de la version 2

*Ajoutée le 2026-12-06. Règles communes : `readme_cons.md` §35.*

- **PostgreSQL** : la source de vérité (applications clientes, modèles, versions, instances, tâches, journaux), avec une base comptable séparée.
- **SeaweedFS**, bucket `ygpu-files` : tous les fichiers (modèles GGUF et MMProj, poids d'entraînement, jeux de données, paquets exportés, sauvegardes). Toujours actif : `YGPU_STORAGE_BACKEND=s3` par défaut.
  - Pour servir un modèle, RustingStrata a besoin d'un fichier local. Le superviseur copie donc le GGUF dans le cache du conteneur (`MODEL_CACHE_PATH`) et vérifie son empreinte SHA-256 avant le lancement.
  - L'entraînement télécharge ses données dans `work/` puis renvoie les nouvelles versions dans le bucket.
  - À l'initialisation, les anciens fichiers locaux (`storage/objects`) sont repris dans le bucket.
- **ArangoDB** : pas en version 1, comme le prévoit ce README.

Les identifiants `YGPU_SEAWEED_ACCESS_KEY` et `YGPU_SEAWEED_SECRET_KEY` se trouvent dans `.env`. Ils sont générés par `socle/integrate_datastack.py` en local, et par `deploy/vastai/setup.sh` sur vast.ai, qui écrit aussi `seaweedfs-s3.local.json` (non versionné). Aucune base n'est partagée avec les projets : ceux-ci n'accèdent qu'à l'API `/api/v1`, avec leur clé.

**Version 2, architecture hexagonale.** Les moteurs d'inférence sont déjà des adaptateurs (`engines/`). La version 2 généralise ce modèle selon `readme_cons.md` §35.4 :
- ports `FileStore` (SeaweedFS) ;
- `InferenceEngine` (RustingStrata) ;
- `Trainer` (Transformers) ;
- `ModelHub` (Hugging Face) ;
- dépôts PostgreSQL.

Les cas d'usage se trouvent dans `application/` : plan Cons, admission des instances, validation, conversation, entraînement.
