# Y-GPU Desktop

Application à installer sur les **ordinateurs internes de l'entreprise** équipés d'un GPU. Elle prend le relais du
serveur GPU (vast.ai) quand sa file d'attente est trop longue. Le calcul est fait par **RustingStrata** sur le GPU
de l'ordinateur.

## Circuit (ex. Yessal-Gui / Y-Thioune)

1. Un élément est créé ou modifié dans l'application web, qui envoie la demande de validation à Y-GPU.
2. Y-GPU (serveur vast.ai) traite la demande. Si sa file dépasse le seuil réglé (Paramètres → « Ordinateurs
   internes » : `overflow_queue`, `overflow_wait_seconds`), il la confie aux ordinateurs internes en ligne. Les
   conversations le sont quand le serveur n'a plus de place libre.
3. Cette application réserve la tâche, la calcule avec le GPU de l'ordinateur et renvoie la réponse à Y-GPU.
4. Y-GPU contrôle et normalise la réponse comme celle du serveur, puis la renvoie à l'application web (rappel signé),
   qui valide ou non l'élément. Sans réponse valable dans le délai (`max_task_seconds`), la validation revient
   dans la file du serveur : rien n'est perdu.

L'ordinateur ne reçoit que le contenu nécessaire au calcul (consignes, texte, images déjà contrôlées par Y-GPU). Il
n'accède jamais aux applications ni à leurs fichiers. Il n'y a aucune rémunération : ce sont des ordinateurs de
l'entreprise.

## Mise en service

1. **Moteur d'inférence : RustingStrata**, le même que sur le serveur vast.ai. L'application le lance elle-même
   sur le GPU de l'ordinateur, avec les mêmes options que Y-GPU : `rustingstrata serve --model … --gpu --backend
   cuda`, écoute sur 127.0.0.1 seulement, clé tirée au hasard à chaque lancement. Il suffit d'indiquer le binaire
   `rustingstrata` (ou de le placer dans le PATH) et le modèle `.gguf`. Pour les validations avec images, ajoutez
   le projecteur `mmproj` (par exemple `Qwen3.5-4B-Q8_0.gguf` et `mmproj-F16.gguf`). Une instance RustingStrata
   déjà démarrée peut aussi être utilisée : décochez « Lancer RustingStrata » et indiquez son URL. L'application
   lui transmet les tâches par sa route `/v1/chat/completions`, celle que Y-GPU utilise sur le serveur.
2. **Jeton** : dans Y-GPU, menu **Ordinateurs internes**, choisissez **Ajouter un ordinateur**, cochez les
   capacités, puis copiez le jeton `ygnode_…` (il n'est affiché qu'une fois).
3. **Installation** :
   - Linux : `./install/install-linux.sh`. Ajoutez `--service` pour un démarrage automatique en arrière-plan.
   - Windows : `powershell -ExecutionPolicy Bypass -File install\install-windows.ps1`. Ajoutez `-Service` pour
     un démarrage à l'ouverture de session. Pour un exécutable sans Python : `install\build-exe.ps1`.
4. Ouvrez **Y-GPU Desktop**, saisissez l'adresse de Y-GPU, le jeton, ainsi que le binaire et le modèle de RustingStrata. Choisissez
   **Tester RustingStrata**, puis **Démarrer**.

La configuration est enregistrée dans `~/.config/ygpu-desktop/config.json` (Windows :
`%APPDATA%\ygpu-desktop`). Le fichier n'est lisible que par l'utilisateur, car il contient le jeton.

## Sécurité

- HTTPS est obligatoire vers Y-GPU hors réseau local. Le jeton ne circule jamais en clair sur Internet.
- Le jeton est propre à chaque ordinateur et révocable depuis Y-GPU. Un jeton révoqué arrête l'application.
  Un ordinateur suspendu attend sans prendre de tâche.
- Le temps de calcul est mesuré par Y-GPU, pas déclaré par l'ordinateur. Une réponse mal formée est refusée.
- Aucune dépendance Python hors bibliothèque standard.

## Tests

`python3 -m unittest discover -s tests`
