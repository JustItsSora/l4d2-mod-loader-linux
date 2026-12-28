#!/usr/bin/env bash
# Lanzador para Linux: Debian/Ubuntu/MX, Fedora, Arch, openSUSE y distros
# inmutables (Bazzite, Silverblue, Kinoite, Aurora).
# Crea un venv local en la primera ejecucion.
set -e
set -o pipefail
cd "$(dirname "$(readlink -f "$0")")"

# ─── Detección de sistema inmutable (Bazzite / Fedora Atomic) ────────
_is_immutable() {
  [ -e /run/ostree-booted ] || command -v rpm-ostree >/dev/null 2>&1
}

_inside_distrobox() {
  [ -n "${DISTROBOX_ENTER_PATH:-}" ] || [ -f /run/.containerenv ]
}

# Si estamos en un sistema inmutable y NO dentro de un contenedor,
# redirigir al instalador de Bazzite.
if _is_immutable && ! _inside_distrobox; then
  # Si ya existe el lanzador de Bazzite, usarlo directamente.
  if [ -x ./launch-bazzite.sh ]; then
    exec ./launch-bazzite.sh "$@"
  fi

  echo ""
  echo "╔══════════════════════════════════════════════════════════════╗"
  echo "║  Sistema inmutable detectado (Bazzite / Fedora Atomic)     ║"
  echo "╠══════════════════════════════════════════════════════════════╣"
  echo "║  Este sistema tiene el rootfs de solo lectura.             ║"
  echo "║  El mod loader necesita un contenedor Distrobox para       ║"
  echo "║  instalar las dependencias (Python, GTK3, mpv).            ║"
  echo "╚══════════════════════════════════════════════════════════════╝"
  echo ""

  if [ -x ./install-bazzite.sh ]; then
    echo "  Ejecuta el instalador automático:"
    echo "    ./install-bazzite.sh"
    echo ""
    if [ -t 0 ]; then
      printf "  ¿Ejecutar ahora? [S/n] "
      read -r ans
      if [[ ! "$ans" =~ ^[nN]$ ]]; then
        exec ./install-bazzite.sh
      fi
    elif command -v zenity >/dev/null 2>&1; then
      zenity --info --text="En Bazzite ejecuta primero ./install-bazzite.sh en una terminal." 2>/dev/null || true
    fi
  else
    echo "  Opciones:"
    echo "    1. Usa un contenedor Distrobox:"
    echo "       distrobox create -n l4d2 -i fedora:latest"
    echo "       distrobox enter l4d2 -- sudo dnf install -y python3 gtk3 mpv-libs wl-clipboard xdg-utils"
    echo "       distrobox enter l4d2 -- ./run-linux.sh"
    echo ""
    echo "    2. Instala en el sistema (requiere reinicio):"
    echo "       sudo rpm-ostree install mpv-libs wl-clipboard"
    echo "       systemctl reboot"
  fi
  exit 1
fi

# ─── Buscar Python ──────────────────────────────────────────────────
PYTHON="${PYTHON:-python3}"

if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "[!] No se encontro $PYTHON."
  echo "    Debian/Ubuntu: sudo apt install python3 python3-venv"
  echo "    Fedora:        sudo dnf install python3"
  if _is_immutable; then
    echo "    Bazzite:       usa un contenedor: distrobox create -n l4d2 -i fedora:latest"
  fi
  exit 1
fi

# ─── Crear entorno virtual ──────────────────────────────────────────
fetch_get_pip() {  # $1 = destino; curl y, si falta o falla, urllib
  local url=https://bootstrap.pypa.io/get-pip.py
  if command -v curl >/dev/null 2>&1; then
    if curl -fsSL -o "$1" "$url"; then
      return 0
    fi
  fi
  "$PYTHON" -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' "$url" "$1"
}

if [ ! -d .venv ]; then
  echo "[*] Creando entorno virtual (.venv)..."

  # En Fedora 39+ / distros con PEP 668, python3 -m venv puede fallar
  # si falta ensurepip. Intentar primero con --without-pip como fallback.
  if ! "$PYTHON" -m venv .venv 2>/dev/null; then
    echo "[*] Reintentando sin ensurepip (PEP 668)..."
    if ! "$PYTHON" -m venv --without-pip .venv 2>/dev/null; then
      rm -rf .venv
      echo "[!] No se pudo crear el entorno virtual."
      echo "    Debian/Ubuntu: sudo apt install python3-venv"
      echo "    Fedora/Bazzite: sudo dnf install python3"
      if _inside_distrobox; then
        echo "    (Dentro de Distrobox: sudo dnf install python3-pip python3-devel)"
      fi
      exit 1
    fi
    # Instalar pip manualmente en el venv sin ensurepip
    echo "[*] Instalando pip en el entorno virtual..."
    get_pip="$(mktemp)"
    pip_ok=0
    if fetch_get_pip "$get_pip"; then
      if .venv/bin/python "$get_pip"; then
        pip_ok=1
      fi
    fi
    rm -f "$get_pip"
    if [ "$pip_ok" -ne 1 ]; then
      rm -rf .venv
      echo "[!] No se pudo instalar pip. Instala python3-pip e intenta de nuevo."
      exit 1
    fi
  fi
fi

# ─── Dependencias de Python (requirements.txt) ──────────────────────
# Se comprueban en cada arranque: si una instalacion anterior se corto (sin red),
# el .venv ya existia y nunca se reparaba.
if ! .venv/bin/python -c 'import flet, PIL; from importlib.metadata import version; from pathlib import Path; import re; pins = re.findall(r"^([a-zA-Z0-9_-]+)(?:\[[^\]]+\])?==([^\s]+)", Path("requirements.txt").read_text(), re.M); assert all(version(name) == value for name, value in pins)' >/dev/null 2>&1; then
  echo "[*] Instalando dependencias (requirements.txt)..."
  if ! .venv/bin/python -m pip install -r requirements.txt; then
    echo "[!] No se pudieron instalar las dependencias (¿sin conexión?)."
    echo "    El entorno .venv se conserva; vuelve a ejecutar este script con red."
    exit 1
  fi
fi

# ─── Dependencias del cliente Flet (GTK3, mpv, portapapeles, xdg-open) ──
have_lib() {
  local ldconfig
  ldconfig="$(command -v ldconfig || echo /sbin/ldconfig)"
  "$ldconfig" -p 2>/dev/null | grep -F -- "$1" >/dev/null
}

missing=""
have_lib "libgtk-3.so.0" || missing="$missing gtk3"
have_lib "libmpv.so"     || missing="$missing mpv"
command -v xdg-open >/dev/null 2>&1 || missing="$missing xdg-utils"
command -v zenity >/dev/null 2>&1 || command -v kdialog >/dev/null 2>&1 || missing="$missing zenity"

# Portapapeles: detectar Wayland vs X11
if [ -n "${WAYLAND_DISPLAY:-}" ]; then
  command -v wl-copy >/dev/null 2>&1 || command -v xclip >/dev/null 2>&1 || missing="$missing clipboard"
else
  command -v xclip >/dev/null 2>&1 || command -v xsel >/dev/null 2>&1 || missing="$missing clipboard"
fi

if [ -n "$missing" ]; then
  echo "[!] Faltan componentes:$missing"
  . /etc/os-release 2>/dev/null || true
  family="${ID:-} ${ID_LIKE:-}"

  if _inside_distrobox; then
    # Dentro de un contenedor Distrobox: dnf funciona normal.
    echo "    Dentro de Distrobox: sudo dnf install -y gtk3 mpv-libs wl-clipboard xclip xdg-utils zenity"
    if [ -t 0 ]; then
      printf "    ¿Instalar ahora? [S/n] "
      read -r ans
      if [[ ! "$ans" =~ ^[nN]$ ]]; then
        sudo dnf install -y gtk3 wl-clipboard xclip xdg-utils zenity libappindicator-gtk3 2>&1 | tail -5
        sudo dnf install -y mpv-libs 2>&1 | tail -3 || true
      fi
    fi
  elif _is_immutable; then
    # Host inmutable, fuera de contenedor (no deberiamos llegar aqui,
    # pero por si alguien fuerza la ejecucion).
    echo "    Sistema inmutable detectado (${PRETTY_NAME:-Fedora Atomic})."
    if command -v ujust >/dev/null 2>&1; then
      echo "    Opcion 1 (recomendada en Bazzite): ujust game-support"
    fi
    echo "    Opcion 2: ejecutar dentro de un contenedor:"
    echo "      ./install-bazzite.sh"
    echo "    Opcion 3: sudo rpm-ostree install mpv-libs wl-clipboard  (y reiniciar)"
  elif echo "$family" | grep -qiE "fedora|rhel|centos"; then
    echo "    Instala con: sudo dnf install gtk3 mpv-libs wl-clipboard xclip xdg-utils"
    echo "    (mpv-libs viene de RPM Fusion Free si tu Fedora no lo trae)"
  elif echo "$family" | grep -qiE "arch|manjaro|endeavouros"; then
    echo "    Instala con: sudo pacman -S gtk3 mpv xclip wl-clipboard xdg-utils"
  elif echo "$family" | grep -qiE "suse|opensuse"; then
    echo "    Instala con: sudo zypper install gtk3 mpv xclip wl-clipboard xdg-utils"
  elif echo "$family" | grep -qiE "alpine"; then
    echo "    Instala con: sudo apk add gtk3 mpv xclip wl-clipboard xdg-utils"
  elif echo "$family" | grep -qiE "void"; then
    echo "    Instala con: sudo xbps-install gtk3 mpv xclip wl-clipboard xdg-utils"
  else
    echo "    Instala con: sudo apt install libgtk-3-0 libmpv2 xclip wl-clipboard xdg-utils"
  fi
fi

# ─── Workaround GTK/Wayland para Bazzite ────────────────────────────
# En Wayland dejamos que GTK pruebe wayland primero y caiga a x11 si hace falta.
if [ -n "${WAYLAND_DISPLAY:-}" ] && [ -z "${GDK_BACKEND:-}" ]; then
  export GDK_BACKEND="wayland,x11"
fi

exec .venv/bin/python main.py "$@"
