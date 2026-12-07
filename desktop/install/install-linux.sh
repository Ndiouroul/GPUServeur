#!/usr/bin/env bash
# Installe Y-GPU Desktop pour l'utilisateur courant (aucun droit administrateur requis).
#   ./install/install-linux.sh            → application + raccourci dans le menu
#   ./install/install-linux.sh --service  → en plus, démarrage automatique en arrière-plan (systemd utilisateur)
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
DEST="${XDG_DATA_HOME:-$HOME/.local/share}/ygpu-desktop"
python3 -c 'import sys; assert sys.version_info >= (3, 9), "Python 3.9+ requis"'
python3 -c 'import tkinter' 2>/dev/null || echo "Attention : tkinter absent (paquet python3-tk) — seule la version --headless fonctionnera."
python3 -m venv "$DEST/venv"
"$DEST/venv/bin/pip" install --quiet --upgrade "$SRC"
mkdir -p "$HOME/.local/bin" "${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ln -sf "$DEST/venv/bin/ygpu-desktop" "$HOME/.local/bin/ygpu-desktop"
ln -sf "$DEST/venv/bin/ygpu-desktop-service" "$HOME/.local/bin/ygpu-desktop-service"
cat > "${XDG_DATA_HOME:-$HOME/.local/share}/applications/ygpu-desktop.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=Y-GPU Desktop
Comment=Ordinateur interne au service de Y-GPU
Exec=$DEST/venv/bin/ygpu-desktop
Terminal=false
Categories=Utility;
DESK
if [[ "${1:-}" == "--service" ]]; then
  mkdir -p "$HOME/.config/systemd/user"
  cat > "$HOME/.config/systemd/user/ygpu-desktop.service" <<UNIT
[Unit]
Description=Y-GPU Desktop (ordinateur interne)
After=network-online.target

[Service]
ExecStart=$DEST/venv/bin/ygpu-desktop-service
Restart=on-failure
RestartSec=30
NoNewPrivileges=true

[Install]
WantedBy=default.target
UNIT
  systemctl --user daemon-reload
  systemctl --user enable --now ygpu-desktop.service
  echo "Service démarré : journalctl --user -u ygpu-desktop -f"
fi
echo "Installé. Lancez « Y-GPU Desktop » depuis le menu (ou ygpu-desktop), collez le jeton fourni par Y-GPU."
