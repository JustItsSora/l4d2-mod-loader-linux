#!/usr/bin/env bash
# Crea el acceso directo .desktop en ~/.local/share/applications con las rutas correctas.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
DESKTOP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$DESKTOP_DIR"
DESKTOP_FILE="$DESKTOP_DIR/l4d2-mod-loader.desktop"

# Si existe launch-bazzite.sh, usarlo como ejecutable preferido
if [ -x "$SCRIPT_DIR/launch-bazzite.sh" ]; then
  EXEC_CMD="$SCRIPT_DIR/launch-bazzite.sh"
else
  EXEC_CMD="$SCRIPT_DIR/run-linux.sh"
fi

cat > "$DESKTOP_FILE" << EOF
[Desktop Entry]
Type=Application
Name=L4D2 Mod Loader
Comment=Gestor de addons para Left 4 Dead 2
Exec=$EXEC_CMD
Icon=$SCRIPT_DIR/assets/icons/icono.png
Terminal=false
Categories=Game;Utility;
StartupWMClass=l4d2-mod-loader
EOF

chmod +x "$DESKTOP_FILE"

if command -v desktop-file-validate &>/dev/null; then
  desktop-file-validate "$DESKTOP_FILE" 2>/dev/null || true
fi
if command -v update-desktop-database &>/dev/null; then
  update-desktop-database "$DESKTOP_DIR" 2>/dev/null || true
fi

echo "[✓] Acceso directo creado en: $DESKTOP_FILE"
echo "    Ya puedes buscar 'L4D2 Mod Loader' en tu menú de aplicaciones."
