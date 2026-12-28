#!/usr/bin/env bash
# ╔══════════════════════════════════════════════════════════════════════╗
# ║  Instalador de L4D2 Mod Loader para Bazzite / Fedora Atomic        ║
# ║  (Silverblue, Kinoite, Aurora, SteamOS-like)                       ║
# ║                                                                    ║
# ║  Uso:  chmod +x install-bazzite.sh && ./install-bazzite.sh         ║
# ║                                                                    ║
# ║  Qué hace:                                                        ║
# ║   1. Crea un contenedor Distrobox (l4d2-loader) con Fedora         ║
# ║   2. Instala Python, GTK3, zenity, mpv y utilidades en el contenedor║
# ║   3. Crea el entorno virtual (.venv) e instala requirements.txt    ║
# ║   4. Genera launch-bazzite.sh y el .desktop para el menú           ║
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
if distrobox list 2>/dev/null | grep -wF -- "$CONTAINER_NAME" >/dev/null; then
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
  echo "[*] Instalando paquetes base del sistema..."
  sudo dnf install -y \
    python3 \
    python3.13 \
    python3-pip \
    python3-devel \
    gtk3 \
    wl-clipboard \
    xclip \
    xdg-utils \
    zenity \
    libappindicator-gtk3 \
    webkit2gtk4.1 \
    mesa-dri-drivers \
    mesa-libEGL \
    libepoxy \
    2>&1 | tail -5

  if ! ldconfig -p 2>/dev/null | grep -F "libmpv.so" >/dev/null; then
    echo "[*] Habilitando RPM Fusion Free para mpv-libs..."
    FEDORA_VER="$(rpm -E %fedora 2>/dev/null || true)"
    if [ -n "$FEDORA_VER" ]; then
      sudo dnf install -y \
        "https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-${FEDORA_VER}.noarch.rpm" \
        2>&1 | tail -3 || true
    fi
    sudo dnf install -y mpv-libs 2>&1 | tail -3 || \
      echo "[!] Aviso: no se pudo instalar mpv-libs; la app intentara arrancar igualmente."
  fi
  echo "[✓] Paquetes instalados."
'
ok "Dependencias del sistema instaladas."

# ─── Crear venv e instalar dependencias Python ──────────────────────
info "Creando entorno virtual e instalando dependencias (requirements.txt)..."
distrobox enter "$CONTAINER_NAME" -- bash -c '
  set -eo pipefail
  cd "$1"
  if [ ! -d .venv ]; then
    python3.13 -m venv .venv
    echo "[✓] Entorno virtual creado."
  fi
  .venv/bin/python -m pip install --upgrade pip 2>&1 | tail -1 || true
  .venv/bin/python -m pip install -r requirements.txt 2>&1 | tail -5
  echo "[✓] Dependencias instaladas (requirements.txt)."
' -- "$SCRIPT_DIR"
ok "Entorno virtual listo."

# ─── Crear script lanzador ──────────────────────────────────────────
LAUNCHER="$SCRIPT_DIR/launch-bazzite.sh"
cat > "$LAUNCHER" << LAUNCH_EOF
#!/usr/bin/env bash
# Lanzador para Bazzite: ejecuta el loader dentro del contenedor Distrobox.
# Generado por install-bazzite.sh — no editar a mano.
SCRIPT_DIR="\$(cd "\$(dirname "\$(readlink -f "\$0")")" && pwd)"
LOG_DIR="\${XDG_DATA_HOME:-\$HOME/.local/share}/L4D2ModLoader"
LOG_FILE="\$LOG_DIR/launch.log"
mkdir -p "\$LOG_DIR"

if ! command -v distrobox &>/dev/null; then
  echo "[!] No se encontro distrobox." | tee -a "\$LOG_FILE"
  exit 1
fi

if ! distrobox list 2>/dev/null | grep -wF -- "$CONTAINER_NAME" >/dev/null; then
  echo "[!] El contenedor '$CONTAINER_NAME' no existe. Ejecuta ./install-bazzite.sh" | tee -a "\$LOG_FILE"
  exit 1
fi

# En Wayland dejamos que GTK pruebe wayland primero y caiga a x11 si hace falta.
if [ -n "\${WAYLAND_DISPLAY:-}" ]; then
  export GDK_BACKEND="\${GDK_BACKEND:-wayland,x11}"
else
  export GDK_BACKEND="\${GDK_BACKEND:-x11}"
fi

if [ -t 1 ]; then
  exec distrobox enter "$CONTAINER_NAME" -- bash -c 'cd "\$1"; shift; export PYTHON=python3.13; exec bash ./run-linux.sh "\$@"' -- "\$SCRIPT_DIR" "\$@"
else
  distrobox enter "$CONTAINER_NAME" -- bash -c 'cd "\$1"; shift; export PYTHON=python3.13; exec bash ./run-linux.sh "\$@"' -- "\$SCRIPT_DIR" "\$@" >>"\$LOG_FILE" 2>&1
  rc=\$?
  if [ \$rc -ne 0 ]; then
    msg="No se pudo abrir L4D2 Mod Loader (código \$rc). Revisa: \$LOG_FILE"
    if command -v zenity &>/dev/null; then
      zenity --error --text="\$msg" 2>/dev/null || true
    elif command -v kdialog &>/dev/null; then
      kdialog --error "\$msg" 2>/dev/null || true
    elif command -v notify-send &>/dev/null; then
      notify-send "L4D2 Mod Loader" "\$msg" 2>/dev/null || true
    fi
  fi
  exit \$rc
fi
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