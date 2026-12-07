#!/usr/bin/env bash
# Installation de Y-GPU Server sur une machine GPU (vast.ai « VM », serveur dédié, poste local) — README §6.4.
#
#   sudo ./deploy/vastai/setup.sh            # depuis la racine de GPUServeur
#
# Étapes (idempotentes : relancer le script reprend là où il s'est arrêté) :
#   1. détection des GPU NVIDIA (lspci) et du pilote (nvidia-smi) ; installation du pilote si nécessaire
#      (un redémarrage est alors demandé, puis relancer le script) ;
#   2. Docker et nvidia-container-toolkit (accès des conteneurs au GPU), contrôlés par un conteneur CUDA ;
#   3. binaire RustingStrata officiel, empreinte SHA-256 vérifiée ;
#   4. .env : secrets générés localement (jamais affichés), mot de passe administrateur écrit dans
#      .admin-password (mode 600) ;
#   5. démarrage de la pile (inférence et entraînement sur GPU) et application du plan des modèles Cons
#      (téléchargement de Qwen3.5-4B + MMProj pour la validation, d'un Qwen3.5-0.8B par application
#      conversationnelle, de la base d'entraînement).
# Sur une instance vast.ai de type « conteneur » (sans Docker ni accès au noyau), utilisez un modèle « VM » :
# la pile Y-GPU est une composition Docker.
set -euo pipefail

STRATA_VERSION="${STRATA_VERSION:-v1.5.2}"
STRATA_SHA256="${STRATA_SHA256:-83bd9e426636ed0e075839fb2121cbf1b7d5aecf70459f04527ba97ef7d0fa89}"
CUDA_TEST_IMAGE="nvidia/cuda:12.9.1-base-ubuntu24.04"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

log() { printf '\n== %s\n' "$*"; }
die() { printf '\nERREUR : %s\n' "$*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || die "lancer avec sudo (installation de paquets et configuration de Docker)."
. /etc/os-release
DISTRO="${ID:-unknown}"

# ------------------------------------------------------------------ 1. GPU et pilote
log "Détection des GPU"
command -v lspci >/dev/null || { apt-get update -qq && apt-get install -y -qq pciutils >/dev/null; }
lspci | grep -i 'nvidia' | grep -Ei 'vga|3d' || die "aucun GPU NVIDIA détecté sur cette machine."
if command -v nvidia-smi >/dev/null && nvidia-smi -L >/dev/null 2>&1; then
    nvidia-smi --query-gpu=index,name,memory.total,driver_version --format=csv,noheader
else
    log "Pilote NVIDIA absent : installation"
    case "$DISTRO" in
        ubuntu)
            apt-get update -qq
            apt-get install -y -qq ubuntu-drivers-common
            ubuntu-drivers install --gpgpu || ubuntu-drivers autoinstall ;;
        debian)
            # Pilote propriétaire : composants contrib / non-free / non-free-firmware requis.
            if ! grep -Rqs 'non-free' /etc/apt/sources.list /etc/apt/sources.list.d/; then
                die "activez les composants « contrib non-free non-free-firmware » des dépôts Debian, puis relancez."
            fi
            apt-get update -qq
            apt-get install -y -qq "linux-headers-$(uname -r)" nvidia-driver firmware-misc-nonfree ;;
        *) die "distribution $DISTRO non prise en charge : installez le pilote NVIDIA, puis relancez." ;;
    esac
    if command -v mokutil >/dev/null && mokutil --sb-state 2>/dev/null | grep -qi enabled; then
        echo "Secure Boot actif : le module NVIDIA doit être signé (clé MOK enrôlée au redémarrage)."
    fi
    echo "Pilote installé : redémarrez la machine (sudo reboot), puis relancez ce script."
    exit 0
fi

# ------------------------------------------------------------------ 2. Docker + accès GPU des conteneurs
log "Docker"
if ! command -v docker >/dev/null; then
    apt-get update -qq
    apt-get install -y -qq docker.io docker-compose-v2 2>/dev/null || apt-get install -y -qq docker.io docker-compose
    systemctl enable --now docker
fi
docker compose version >/dev/null || die "plugin docker compose introuvable."

log "nvidia-container-toolkit"
if ! command -v nvidia-ctk >/dev/null; then
    apt-get install -y -qq curl gnupg ca-certificates >/dev/null
    curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
        | gpg --dearmor --yes -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
    curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
        | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
        > /etc/apt/sources.list.d/nvidia-container-toolkit.list
    apt-get update -qq
    apt-get install -y -qq nvidia-container-toolkit
fi
if ! docker info 2>/dev/null | grep -q 'nvidia'; then
    nvidia-ctk runtime configure --runtime=docker
    systemctl restart docker
fi
docker run --rm --gpus all "$CUDA_TEST_IMAGE" nvidia-smi -L || die "les conteneurs ne voient pas le GPU."

# ------------------------------------------------------------------ 3. RustingStrata
log "RustingStrata $STRATA_VERSION"
BIN_DIR="$ROOT/inference/bin"
mkdir -p "$BIN_DIR"
if ! echo "$STRATA_SHA256  $BIN_DIR/rustingstrata" | sha256sum -c - >/dev/null 2>&1; then
    curl -fsSL -o "$BIN_DIR/rustingstrata.new" \
        "https://github.com/RustingStudio/RustingStrata/releases/download/$STRATA_VERSION/rustingstrata-linux-x86_64"
    echo "$STRATA_SHA256  $BIN_DIR/rustingstrata.new" | sha256sum -c - || die "empreinte RustingStrata incorrecte."
    mv "$BIN_DIR/rustingstrata.new" "$BIN_DIR/rustingstrata"
    chmod 755 "$BIN_DIR/rustingstrata"
fi

# ------------------------------------------------------------------ 4. .env
log "Configuration (.env)"
rand() { python3 -c "import secrets; print(secrets.token_urlsafe($1))"; }
umask 077
if [ ! -f .env ]; then
    cp .env.example .env
    for key in YGPU_SECRET_KEY YGPU_SECRETS_KEY YGPU_POSTGRES_PASSWORD YGPU_ACC_POSTGRES_PASSWORD \
               YGPU_ACCOUNTING_API_TOKEN YGPU_ACCOUNTING_SIGNING_KEY YGPU_OUTBOX_READER_PASSWORD YGPU_SERVICE_TOKEN \
               YGPU_GRAFANA_PASSWORD YGPU_SEAWEED_SECRET_KEY; do
        sed -i "s#^$key=.*#$key=$(rand 36)#" .env
    done
    # Clé d'accès SeaweedFS : alphanumérique (format S3).
    sed -i "s#^YGPU_SEAWEED_ACCESS_KEY=.*#YGPU_SEAWEED_ACCESS_KEY=$(python3 -c 'import secrets,string; print("".join(secrets.choice(string.ascii_uppercase+string.digits) for _ in range(20)))')#" .env
    sed -i "s#^APP_ENV=.*#APP_ENV=production#; s#^RUSTINGSTRATA_DIR=.*#RUSTINGSTRATA_DIR=./inference/bin#" .env
    echo "Fichier .env créé (secrets générés, non affichés)."
fi
chmod 600 .env
# Configuration S3 de SeaweedFS (fichiers : modèles, jeux de données, sauvegardes), générée depuis .env.
python3 - <<'PY'
import json, os, re
env = open(".env").read()
val = lambda k: re.search(rf"^{k}=(\S+)", env, re.M).group(1)
fd = os.open("seaweedfs-s3.local.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as fh:
    json.dump({"identities": [{"name": "gpuserveur", "credentials": [{"accessKey": val("YGPU_SEAWEED_ACCESS_KEY"),
               "secretKey": val("YGPU_SEAWEED_SECRET_KEY")}], "actions": ["Admin", "Read", "Write", "List", "Tagging"]}]},
              fh, indent=2)
PY
if ! grep -q '^YGPU_ADMIN_PASSWORD_HASH=.\+' .env; then
    docker compose build ygpu-web >/dev/null
    PASS="$(rand 18)"
    HASH="$(docker compose run --rm --no-deps -e P="$PASS" --entrypoint python ygpu-web \
        -c 'import os; from werkzeug.security import generate_password_hash as h; print(h(os.environ["P"]))')"
    # Guillemets simples : le hachage contient des « $ » que Compose interpréterait.
    sed -i "s#^YGPU_ADMIN_PASSWORD_HASH=.*#YGPU_ADMIN_PASSWORD_HASH='$HASH'#" .env
    grep -q '^YGPU_ADMIN_USERNAME=.\+' .env || sed -i "s#^YGPU_ADMIN_USERNAME=.*#YGPU_ADMIN_USERNAME=admin#" .env
    printf '%s\n' "$PASS" > .admin-password
    chmod 600 .admin-password
    echo "Mot de passe administrateur écrit dans $ROOT/.admin-password (à conserver puis supprimer)."
fi

# ------------------------------------------------------------------ 5. Démarrage et plan des modèles
log "Démarrage de la pile (inférence et entraînement sur GPU)"
docker compose --profile inference --profile training up -d --build
for _ in $(seq 1 60); do
    docker compose exec -T ygpu-web python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3)" \
        >/dev/null 2>&1 && break
    sleep 5
done
docker compose exec -T ygpu-web flask --app wsgi:app ygpu cons-plan
cat <<MSG

Y-GPU est démarré. Tableau de bord : http://127.0.0.1:${YGPU_APP_PORT:-5000} sur la machine.
  - Depuis votre poste : ssh -L 5000:127.0.0.1:5000 <utilisateur>@<machine> puis http://127.0.0.1:5000
  - Accès des projets par Internet : profil « public » (HTTPS, YGPU_DOMAIN dans .env), voir deploy/README.md.
Les modèles se téléchargent en arrière-plan (Inference Manager → « Plan des modèles Cons ») ; les instances
démarrent dès que leurs fichiers sont prêts.
MSG
