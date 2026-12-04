#!/usr/bin/env bash
# ╔══════════════════════════════════════════════════════════════════════╗
# ║  Instalador de L4D2 Mod Loader para Bazzite / Fedora Atomic        ║
# ║  (Silverblue, Kinoite, Aurora, SteamOS-like)                       ║
# ║                                                                    ║
# ║  Uso:  chmod +x install-bazzite.sh && ./install-bazzite.sh         ║
# ║                                                                    ║
# ║  Qué hace:                                                        ║
# ║   1. Crea un contenedor Distrobox (l4d2-loader) con Fedora         ║
# ║   2. Instala Python, GTK3, mpv y utilidades dentro del contenedor  ║
# ║   3. Crea el entorno virtual (.venv) e instala Flet                ║
# ║   4. Genera un .desktop que lanza la app desde el contenedor       ║
# ║   5. Todo sin tocar el sistema inmutable del host                  ║
# ╚══════════════════════════════════════════════════════════════════════╝
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
CONTAINER_NAME="l4d2-loader"
FEDORA_IMAGE="registry.fedoraproject.org/fedora-toolbox:latest"

# ─── Colores ─────────────────────────────────────────────────────────
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

info()  { printf "${CYAN}[*]${NC} %s\n" "$*"; }
ok()    { printf "${GREEN}[✓]${NC} %s\n" "$*"; }
warn()  { printf "${YELLOW}[!]${NC} %s\n" "$*"; }
fail()  { printf "${RED}[✗]${NC} %s\n" "$*"; exit 1; }

# ─── Verificar que estamos en un sistema inmutable ───────────────────
if [ ! -e /run/ostree-booted ] && ! command -v rpm-ostree &>/dev/null; then
  warn "Este script esta pensado para Bazzite / Fedora Atomic."
  warn "En distros normales usa:  ./run-linux.sh"
  printf "¿Continuar de todas formas? [s/N] "
  read -r ans
  [[ "$ans" =~ ^[sS]$ ]] || exit 0
fi

# ─── Verificar Distrobox ────────────────────────────────────────────
if ! command -v distrobox &>/dev/null; then
  fail "No se encontro 'distrobox'. En Bazzite deberia venir preinstalado.
    Instala con:  curl -s https://raw.githubusercontent.com/89luca89/distrobox/main/install | sudo sh"
fi

# ─── Crear o reusar contenedor ──────────────────────────────────────
if distrobox list 2>/dev/null | grep -qwF -- "$CONTAINER_NAME"; then
  info "Contenedor '$CONTAINER_NAME' ya existe, se reusará."
else
  info "Creando contenedor '$CONTAINER_NAME' con Fedora..."
  distrobox create \
    --name "$CONTAINER_NAME" \
    --image "$FEDORA_IMAGE" \
    --yes \
    --no-entry
  ok "Contenedor creado."
fi

# ─── Instalar dependencias dentro del contenedor ────────────────────
info "Instalando dependencias en el contenedor (puede tardar la primera vez)..."
distrobox enter "$CONTAINER_NAME" -- bash -c '
  set -eo pipefail
  echo "[*] Instalando paquetes del sistema..."
  if ! sudo dnf install -y \
    python3 \
    python3-pip \
    python3-devel \
    gtk3 \
    mpv-libs \
    wl-clipboard \
    xclip \
    xdg-utils \
    libappindicator-gtk3 \
    webkit2gtk4.1 \
    2>&1 | tail -5; then
    echo "[✗] dnf no pudo instalar los paquetes. Si el error menciona mpv-libs,"
    echo "    activa RPM Fusion Free dentro del contenedor y repite ./install-bazzite.sh"
    exit 1
  fi
  echo "[✓] Paquetes instalados."
'
ok "Dependencias del sistema instaladas."

# ─── Crear venv e instalar Flet ─────────────────────────────────────
info "Creando entorno virtual e instalando Flet..."
distrobox enter "$CONTAINER_NAME" -- bash -c "
  set -eo pipefail
  cd '$SCRIPT_DIR'
  if [ ! -d .venv ]; then
    python3 -m venv .venv
    echo '[✓] Entorno virtual creado.'
  fi
  .venv/bin/python -m pip install -r requirements.txt 2>&1 | tail -3
  echo '[✓] Dependencias instaladas (requirements.txt).'
"
ok "Entorno virtual listo."

# ─── Crear script lanzador ──────────────────────────────────────────
LAUNCHER="$SCRIPT_DIR/launch-bazzite.sh"
cat > "$LAUNCHER" << LAUNCH_EOF
#!/usr/bin/env bash
# Lanzador para Bazzite: ejecuta el loader dentro del contenedor Distrobox.
# Generado por install-bazzite.sh — no editar a mano.
SCRIPT_DIR="\$(cd "\$(dirname "\$(readlink -f "\$0")")" && pwd)"

# Workaround para errores GTK en Wayland puro
export GDK_BACKEND=\${GDK_BACKEND:-x11}

if ! command -v distrobox &>/dev/null; then
  echo "[!] No se encontro distrobox."
  exit 1
fi

if ! distrobox list 2>/dev/null | grep -qwF -- "$CONTAINER_NAME"; then
  echo "[!] El contenedor '$CONTAINER_NAME' no existe."
  echo "    Ejecuta primero:  ./install-bazzite.sh"
  exit 1
fi

exec distrobox enter "$CONTAINER_NAME" -- bash -c "
  cd '\$SCRIPT_DIR'
  export GDK_BACKEND=\${GDK_BACKEND:-x11}
  exec .venv/bin/python main.py \"\\\$@\"
" -- "\$@"
LAUNCH_EOF
chmod +x "$LAUNCHER"
ok "Lanzador creado: launch-bazzite.sh"

# ─── Crear .desktop para el menú de aplicaciones ────────────────────
DESKTOP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$DESKTOP_DIR"
DESKTOP_FILE="$DESKTOP_DIR/l4d2-mod-loader.desktop"

cat > "$DESKTOP_FILE" << DESKTOP_EOF
[Desktop Entry]
Type=Application
Name=L4D2 Mod Loader
Comment=Gestor de addons para Left 4 Dead 2 (Bazzite)
Exec="$LAUNCHER"
Icon=$SCRIPT_DIR/assets/icons/icono.png
Terminal=false
Categories=Game;Utility;
StartupWMClass=l4d2-mod-loader
DESKTOP_EOF

# Validar el .desktop si desktop-file-validate existe
if command -v desktop-file-validate &>/dev/null; then
  desktop-file-validate "$DESKTOP_FILE"
fi
# Actualizar la base de datos del menú
if command -v update-desktop-database &>/dev/null; then
  update-desktop-database "$DESKTOP_DIR" 2>/dev/null || true
fi

ok "Entrada de menú creada: $DESKTOP_FILE"

# ─── Verificación rápida ────────────────────────────────────────────
info "Verificando la instalación..."
if distrobox enter "$CONTAINER_NAME" -- bash -c "
  cd '$SCRIPT_DIR'
  .venv/bin/python -c 'import flet, PIL'
"; then
  ok "Flet y Pillow se importan correctamente."
else
  fail "El entorno no puede importar flet/Pillow; la app no arrancaría. Revisa los errores de arriba."
fi

echo ""
printf "${GREEN}╔══════════════════════════════════════════════════════════════╗${NC}\n"
printf "${GREEN}║  ¡Instalación completada!                                  ║${NC}\n"
printf "${GREEN}╠══════════════════════════════════════════════════════════════╣${NC}\n"
printf "${GREEN}║${NC}  Para lanzar el mod loader:                                ${GREEN}║${NC}\n"
printf "${GREEN}║${NC}    ${CYAN}./launch-bazzite.sh${NC}                                     ${GREEN}║${NC}\n"
printf "${GREEN}║${NC}                                                            ${GREEN}║${NC}\n"
printf "${GREEN}║${NC}  También aparecerá en tu menú de aplicaciones como         ${GREEN}║${NC}\n"
printf "${GREEN}║${NC}  ${CYAN}\"L4D2 Mod Loader\"${NC}                                        ${GREEN}║${NC}\n"
printf "${GREEN}║${NC}                                                            ${GREEN}║${NC}\n"
printf "${GREEN}║${NC}  Para desinstalar:                                         ${GREEN}║${NC}\n"
printf "${GREEN}║${NC}    ${YELLOW}distrobox rm l4d2-loader${NC}                                 ${GREEN}║${NC}\n"
printf "${GREEN}║${NC}    ${YELLOW}rm ~/.local/share/applications/l4d2-mod-loader.desktop${NC}   ${GREEN}║${NC}\n"
printf "${GREEN}╚══════════════════════════════════════════════════════════════╝${NC}\n"
