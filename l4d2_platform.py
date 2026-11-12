"""Helpers multiplataforma (Windows / Linux) para el loader."""

import os
import shutil
import subprocess
import sys
import tempfile

IS_WINDOWS = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")


def _is_immutable_os():
    """Detecta sistemas inmutables (Bazzite, Silverblue, Kinoite, SteamOS)."""
    return (os.path.exists("/run/ostree-booted")
            or shutil.which("rpm-ostree") is not None)


def _is_inside_container():
    """Detecta si estamos dentro de Distrobox, Toolbox u otro contenedor."""
    return (bool(os.getenv("DISTROBOX_ENTER_PATH"))
            or os.path.isfile("/run/.containerenv")
            or os.path.isfile("/.dockerenv"))


def _is_flatpak():
    """Detecta si estamos dentro de un Flatpak."""
    return os.path.isfile("/.flatpak-info")


def data_base(fallback=None):
    """Carpeta base de datos de usuario (LOCALAPPDATA o XDG_DATA_HOME)."""
    local = os.getenv("LOCALAPPDATA")
    if local:
        return local
    if IS_WINDOWS:
        return fallback or tempfile.gettempdir()
    xdg = os.getenv("XDG_DATA_HOME")
    if xdg:
        return xdg
    home = os.path.expanduser("~")
    if home and home != "~":
        return os.path.join(home, ".local", "share")
    return fallback or tempfile.gettempdir()


def addon_separator():
    """Separador usado al escribir 'Game mods<sep>id' en gameinfo.txt."""
    return "\\" if IS_WINDOWS else "/"


def _spawn(cmd):
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def open_target(target):
    """Abre una carpeta, URL o URI (steam://) con la app por defecto."""
    if IS_WINDOWS:
        os.startfile(target)  # noqa: S606
        return

    # Si estamos dentro de Distrobox, usar distrobox-host-exec para lanzar en el host
    host_exec = shutil.which("distrobox-host-exec") if _is_inside_container() else None

    if target.startswith("steam://"):
        if host_exec:
            # Probar steam o flatpak a traves del host
            _spawn([host_exec, "sh", "-c",
                    'command -v steam >/dev/null 2>&1 && exec steam "$1" || '
                    'exec flatpak run com.valvesoftware.Steam "$1"', "_", target])
            return
        steam = shutil.which("steam")
        if steam:
            _spawn([steam, target])
            return
        flatpak = shutil.which("flatpak")
        if flatpak:
            _spawn([flatpak, "run", "com.valvesoftware.Steam", target])
            return
        # Bazzite: Steam suele ser un binario real pero a veces el PATH
        # del contenedor no lo incluye. Probar rutas conocidas.
        for steam_path in ("/usr/bin/steam", "/usr/local/bin/steam"):
            if os.path.isfile(steam_path) and os.access(steam_path, os.X_OK):
                _spawn([steam_path, target])
                return

    if host_exec:
        _spawn([host_exec, "xdg-open", target])
        return

    opener = shutil.which("xdg-open") or shutil.which("gio")
    if not opener:
        raise OSError("No se encontro xdg-open")
    cmd = [opener, target] if opener.endswith("xdg-open") else [opener, "open", target]
    _spawn(cmd)
