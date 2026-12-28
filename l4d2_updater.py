"""Auto-actualizador del L4D2 Mod Loader.

Descarga la release mas reciente de GitHub y aplica los archivos sobre la
carpeta de la app (instalacion por codigo fuente). No toca el entorno
virtual, ni la configuracion del usuario, ni el juego.
"""

import hashlib
import http.client
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile


REPO_SLUG = "JustItsSora/l4d2-mod-loader-linux"
API_LATEST = "https://api.github.com/repos/%s/releases/latest" % REPO_SLUG
WEB_LATEST = "https://github.com/%s/releases/latest" % REPO_SLUG
USER_AGENT = "l4d2-mod-loader"
TIMEOUT = 20
ASSET_PREFIX = "l4d2-loader-linux"
KEEP_NAMES = (".venv", ".git", "__pycache__", "build", "dist",
              ".pytest_cache", ".backup-previous")
BACKUP_DIR = ".backup-previous"


class UpdateError(Exception):
    """Error legible para mostrar en la interfaz."""


def parse_version(text):
    numbers = re.findall(r"\d+", str(text or ""))
    return tuple(int(number) for number in numbers[:4]) or (0,)


def is_newer(current, latest):
    return (parse_version(latest) + (0,) * 4)[:4] > (parse_version(current) + (0,) * 4)[:4]


def app_root():
    return os.path.dirname(os.path.abspath(__file__))


def is_frozen():
    return bool(getattr(sys, "frozen", False))


def ensure_scripts_executable(app_dir):
    """Devuelve el permiso de ejecucion a los .sh que el actualizador 2.2 dejaba sin el.

    shortcut: trata todo .sh de la carpeta como lanzador; vale mientras lo sean todos.
    """
    fixed = 0
    try:
        for name in os.listdir(app_dir):
            path = os.path.join(app_dir, name)
            if name.endswith(".sh") and os.path.isfile(path):
                mode = os.stat(path).st_mode
                if not mode & 0o100:
                    os.chmod(path, mode | ((mode & 0o444) >> 2))
                    fixed += 1
    except OSError:
        pass
    return fixed


def format_size(size):
    size = int(size or 0)
    if size <= 0:
        return "?"
    if size < 1024 * 1024:
        return "%d KB" % (size // 1024)
    return "%.1f MB" % (size / (1024.0 * 1024.0))


def _request(url, accept=None, timeout=TIMEOUT):
    headers = {"User-Agent": USER_AGENT}
    if accept:
        headers["Accept"] = accept
    request = urllib.request.Request(url, headers=headers)
    return urllib.request.urlopen(request, timeout=timeout)


def fetch_latest_release():
    """Release mas reciente publicada en GitHub (dict) o None."""
    try:
        with _request(API_LATEST, "application/vnd.github+json") as response:
            data = json.loads(response.read().decode("utf-8"))
        if isinstance(data, dict) and data.get("tag_name"):
            return data
    except (urllib.error.URLError, OSError, ValueError):
        pass
    try:
        with _request(WEB_LATEST) as response:
            final_url = response.geturl()
    except (urllib.error.URLError, OSError):
        return None
    match = re.search(r"/releases/tag/([^/?#]+)", final_url)
    if not match:
        return None
    tag = match.group(1)
    name = "%s-%s.zip" % (ASSET_PREFIX, tag.lstrip("v"))
    # La API anonima se agota en IPs compartidas; esta URL no pasa por ella.
    # shortcut: el nombre del zip se deduce del tag; si la release no lo trae, la descarga falla con un error legible.
    asset = {"name": name, "size": 0, "browser_download_url":
             "https://github.com/%s/releases/download/%s/%s" % (REPO_SLUG, tag, name)}
    asset["checksum_url"] = asset["browser_download_url"] + ".sha256"
    return {"tag_name": tag, "assets": [asset], "body": "",
            "html_url": final_url}


def find_asset(release):
    """Asset zip de la release (preferimos el del port para Linux)."""
    assets = [asset for asset in (release or {}).get("assets") or []
              if str(asset.get("name", "")).lower().endswith(".zip")
              and str(asset.get("name", "")).startswith(ASSET_PREFIX)]
    if not assets:
        return None
    assets.sort(key=lambda asset: (
        0 if str(asset.get("name", "")).startswith(ASSET_PREFIX) else 1,
        str(asset.get("name", ""))))
    selected = dict(assets[0])
    checksum = next((item for item in release.get("assets", [])
                     if item.get("name") == selected.get("name", "") + ".sha256"), None)
    if checksum:
        selected["checksum_url"] = checksum.get("browser_download_url")
    return selected


def download_asset(asset, destination, progress=None):
    """Descarga de forma atomica y comprueba el tamaño y hash publicados."""
    url = (asset or {}).get("browser_download_url")
    if not url:
        raise UpdateError("La release no tiene un archivo descargable.")
    expected_size = int(asset.get("size") or 0)
    expected_digest = str(asset.get("digest") or "")
    if not expected_digest and asset.get("checksum_url"):
        try:
            with _request(asset["checksum_url"]) as response:
                checksum = response.read(512).decode("ascii").split()[0]
            if re.fullmatch(r"[0-9a-fA-F]{64}", checksum):
                expected_digest = "sha256:" + checksum.lower()
        except (urllib.error.URLError, OSError, ValueError, IndexError):
            pass  # Las releases antiguas no publicaban un archivo de checksum.
    part = destination + ".part"
    last_error = None
    for _ in range(2):
        done = 0
        digest = hashlib.sha256()
        try:
            with _request(url, timeout=120) as response, open(part, "wb") as file:
                total = expected_size or int(getattr(response, "headers", {}).get("Content-Length") or 0)
                while True:
                    chunk = response.read(262144)
                    if not chunk:
                        break
                    file.write(chunk)
                    digest.update(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
                if total and done != total:
                    raise UpdateError("La descarga quedo incompleta.")
                if expected_digest.startswith("sha256:") and digest.hexdigest() != expected_digest[7:]:
                    raise UpdateError("El archivo descargado no coincide con el SHA-256 publicado.")
            os.replace(part, destination)
            return destination
        except (urllib.error.URLError, OSError, http.client.HTTPException, UpdateError) as error:
            last_error = error
        finally:
            if os.path.exists(part):
                os.remove(part)
    raise UpdateError("No se pudo descargar la actualizacion: %s" % last_error)


def _archive_root(archive):
    with zipfile.ZipFile(archive) as zip_file:
        names = [name for name in zip_file.namelist()
                 if name.strip() and not name.endswith("/")]
    roots = set()
    for name in names:
        parts = name.replace("\\", "/").split("/")
        if len(parts) > 1:
            roots.add(parts[0])
    return sorted(roots)


def _copy_tree(source, target, skip_names=()):
    copied = 0
    for root, dirs, files in os.walk(source):
        dirs[:] = [name for name in dirs if name not in skip_names]
        relative = os.path.relpath(root, source)
        target_root = target if relative == "." else os.path.join(target,
                                                                  relative)
        os.makedirs(target_root, exist_ok=True)
        for name in files:
            if name.endswith(".pyc") or name in skip_names:
                continue
            shutil.copy2(os.path.join(root, name),
                         os.path.join(target_root, name))
            copied += 1
    return copied


def backup_current(app_dir, source_dir):
    """Guarda exclusivamente los archivos que va a reemplazar esta actualizacion."""
    backup_dir = os.path.join(app_dir, BACKUP_DIR)
    try:
        with tempfile.TemporaryDirectory(prefix=".update-backup-", dir=app_dir) as staging:
            fresh = os.path.join(staging, "fresh")
            os.makedirs(fresh)
            for root, dirs, files in os.walk(source_dir):
                dirs[:] = [name for name in dirs if name not in KEEP_NAMES]
                relative = os.path.relpath(root, source_dir)
                target_root = os.path.join(fresh, relative)
                for name in files:
                    if name.endswith(".pyc") or name in KEEP_NAMES:
                        continue
                    origin = os.path.join(app_dir, relative, name)
                    if not os.path.isfile(origin):
                        continue
                    os.makedirs(target_root, exist_ok=True)
                    shutil.copy2(origin, os.path.join(target_root, name))
            previous = os.path.join(staging, "previous")
            if os.path.lexists(backup_dir):
                os.replace(backup_dir, previous)
            try:
                os.replace(fresh, backup_dir)
            except OSError:
                if os.path.lexists(previous):
                    os.replace(previous, backup_dir)
                raise
    except OSError:
        return None
    return backup_dir


def _restore_backup(app_dir, backup, source):
    """Revierte una copia parcial usando la copia de seguridad previa."""
    _copy_tree(backup, app_dir, skip_names=KEEP_NAMES)
    for root, dirs, files in os.walk(source):
        dirs[:] = [name for name in dirs if name not in KEEP_NAMES]
        relative = os.path.relpath(root, source)
        target_root = app_dir if relative == "." else os.path.join(app_dir, relative)
        backup_root = backup if relative == "." else os.path.join(backup, relative)
        for name in files:
            if name.endswith(".pyc") or name in KEEP_NAMES:
                continue
            if os.path.isfile(os.path.join(backup_root, name)):
                continue
            target = os.path.join(target_root, name)
            if os.path.isfile(target):
                os.remove(target)


def apply_update(archive_path, app_dir):
    """Aplica el zip descargado sobre app_dir. Devuelve un resumen."""
    if not os.path.isfile(archive_path):
        raise UpdateError("No se encontro el archivo descargado.")
    if not os.path.isdir(app_dir):
        raise UpdateError("No se encontro la carpeta de la app.")
    try:
        with zipfile.ZipFile(archive_path) as zip_file:
            bad = zip_file.testzip()
        if bad:
            raise UpdateError("El archivo descargado esta danado.")
    except zipfile.BadZipFile:
        raise UpdateError("El archivo descargado no es un zip valido.")
    with tempfile.TemporaryDirectory() as work:
        try:
            with zipfile.ZipFile(archive_path) as zip_file:
                for info in zip_file.infolist():
                    parts = info.filename.replace("\\", "/").split("/")
                    if (info.filename.startswith(("/", "\\")) or ".." in parts
                            or re.match(r"^[A-Za-z]:", info.filename)
                            or stat.S_ISLNK(info.external_attr >> 16)):
                        raise UpdateError("El zip contiene una ruta no valida.")
                    path = zip_file.extract(info, work)
                    executable = (info.external_attr >> 16) & 0o111
                    if executable and not info.is_dir():  # extract ignora los permisos del zip
                        os.chmod(path, os.stat(path).st_mode | executable)
        except (OSError, zipfile.BadZipFile) as error:
            raise UpdateError("No se pudo descomprimir la actualizacion: %s"
                              % error)
        roots = [name for name in os.listdir(work)
                 if os.path.isdir(os.path.join(work, name))]
        source = work if os.path.isfile(os.path.join(work, "main.py")) else (
            os.path.join(work, roots[0]) if len(roots) == 1 else work)
        if not os.path.isfile(os.path.join(source, "main.py")):
            raise UpdateError("El zip no contiene una instalacion del loader.")
        backup = backup_current(app_dir, source)
        if backup is None:
            raise UpdateError("No se pudo guardar la copia de seguridad; "
                              "no se actualiza nada.")
        try:
            files = _copy_tree(source, app_dir, skip_names=KEEP_NAMES)
        except OSError as error:
            try:
                _restore_backup(app_dir, backup, source)
                detail = "Se restauro la version anterior."
            except OSError as rollback_error:
                detail = ("No se pudo restaurar la version anterior "
                          "(%s)." % rollback_error)
            raise UpdateError("No se pudieron copiar los archivos: %s %s"
                              % (error, detail))
    ensure_scripts_executable(app_dir)
    return {"files": files, "backup": backup}


def restart(app_dir):
    """Relanza la app (para una build compilada usa el propio ejecutable)."""
    try:
        if is_frozen():
            command = [sys.executable]
        elif sys.platform.startswith("linux") and os.path.isfile(os.path.join(app_dir, "run-linux.sh")):
            command = ["bash", os.path.join(app_dir, "run-linux.sh")]
        else:
            command = [sys.executable or "python3", os.path.join(app_dir, "main.py")]
        subprocess.Popen(command, cwd=app_dir, start_new_session=True,
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False


def release_notes(release, limit=1200):
    text = str((release or {}).get("body") or "").strip()
    if not text:
        return "La release no trae notas de cambios."
    if len(text) > limit:
        text = text[:limit].rstrip() + "..."
    return text
