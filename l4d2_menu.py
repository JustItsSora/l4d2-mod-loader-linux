import hashlib
import json
import os
import re
import shutil
import struct
import zlib

from PIL import Image, ImageOps

from l4d2_game import GameStatusError, l4d2_running
from l4d2_locking import locked_installation
from l4d2_sprays import _prune, vtf_bytes
from l4d2_storage import _app_dir, _atomic_write_bytes, _atomic_write_text, load_json

SLOTS = ('01', '02', '03', '04', '05')
STATE_NAME = 'menu_state.json'
PACK_DIR = 'l4d2_menu_loader'
PACK_NAME = 'pak01_dir.vpk'
MOUNT = re.compile(r'\s*Game\s+l4d2_menu_loader\s*// L4D2ModLoaderMenu\s*', re.I)
# Mismos parametros que los background*.vmt originales del juego.
VMT = ('"UnlitGeneric"\n{\n'
       '\t"$basetexture" "%s"\n'
       '\t"$vertexcolor" "1"\n'
       '\t"$vertexalpha" "1"\n'
       '\t"$no_fullbright" "1"\n'
       '\t"$ignorez" "1"\n'
       '\t"$nolod" "1"\n'
       '}\n')
CREATED = re.compile(r'background(?:0[1-5]|_menu)(?:_widescreen)?\.(?:vtf|vmt)')
EXIT_CREATED = re.compile(r'vgui/maps/background0[1-5]_exit(?:_widescreen)?\.(?:vtf|vmt)')
VIDEO = re.compile(r'l4d2_background0[1-5]\.bik')


def menu_dir(l4d2):
    # El motor solo monta left4dead2/ (SearchPaths de gameinfo.txt), no la raiz del juego.
    return os.path.join(l4d2, 'left4dead2', 'materials', 'console')


def _legacy_menu_dir(l4d2):
    # Hasta la 2.2 se escribia aqui, donde el motor no lo lee; solo se limpia.
    return os.path.join(l4d2, 'materials', 'console')


def _created_path(l4d2, name):
    if CREATED.fullmatch(name):
        return os.path.join(menu_dir(l4d2), name)
    if EXIT_CREATED.fullmatch(name):
        return os.path.join(l4d2, 'left4dead2', 'materials', *name.split('/'))
    return None


def media_dir(l4d2):
    return os.path.join(l4d2, 'left4dead2', 'media')


def state_path():
    return os.path.join(_app_dir(), STATE_NAME)


def _game_key(l4d2):
    return hashlib.sha1(os.path.abspath(l4d2).lower().encode('utf-8')).hexdigest()


def backup_dir(l4d2):
    return os.path.join(_app_dir(), 'menu_backup', _game_key(l4d2))


def _load_state():
    data = load_json(state_path(), {})
    return dict(data) if isinstance(data, dict) else {}


def _save_state(data):
    try:
        _atomic_write_text(state_path(), json.dumps(data, indent=2))
        return True
    except OSError:
        return False


def _game_running_safe(log):
    try:
        return l4d2_running()
    except GameStatusError as ex:
        log('[!] No se pudo comprobar si L4D2 esta abierto; no se modifica: %s' % ex)
        return True


def _fit(source, size):
    # La textura potencia de dos se estira al formato real de la pantalla.
    aspect = (16, 9) if size[0] > size[1] else (4, 3)
    target = (size[0], round(size[0] * aspect[1] / aspect[0]))
    with Image.open(source) as original:
        rgba = ImageOps.exif_transpose(original).convert('RGBA')
        image = ImageOps.fit(rgba, target, Image.LANCZOS)
        canvas = Image.new('RGBA', target, (0, 0, 0, 255))
        canvas.alpha_composite(image)
        return canvas.resize(size, Image.LANCZOS)


def _gameinfo(l4d2):
    return os.path.join(l4d2, 'left4dead2', 'gameinfo.txt')


def _pack_path(l4d2):
    return os.path.join(l4d2, PACK_DIR, PACK_NAME)


def _mounted(l4d2):
    try:
        with open(_gameinfo(l4d2), encoding='utf-8', errors='surrogateescape') as file:
            return any(MOUNT.fullmatch(line.rstrip()) for line in file)
    except OSError:
        return False


def _set_mount(l4d2, enabled):
    from l4d2_core import _find_searchpaths_anchor
    path = _gameinfo(l4d2)
    if not os.path.isfile(path) and not enabled:
        return
    with open(path, 'rb') as file:
        original = file.read()
    lines = original.decode('utf-8', 'surrogateescape').splitlines(keepends=True)
    lines = [line for line in lines if not MOUNT.fullmatch(line.rstrip())]
    if enabled:
        anchor = _find_searchpaths_anchor(lines)
        if anchor is None:
            raise ValueError('No se encontro SearchPaths en gameinfo.txt.')
        newline = '\r\n' if b'\r\n' in original else '\n'
        lines.insert(anchor, '\t\t\tGame\t\t\t' + PACK_DIR + ' // L4D2ModLoaderMenu' + newline)
    updated = ''.join(lines).encode('utf-8', 'surrogateescape')
    if updated != original:
        _atomic_write_bytes(path, updated)


def _pack_bytes(files):
    # Los VPK tienen prioridad sobre texturas sueltas del juego.
    groups = {}
    for name, blob in sorted(files.items()):
        relative = 'materials/' + (name if '/' in name else 'console/' + name)
        folder, filename = relative.rsplit('/', 1)
        stem, extension = filename.rsplit('.', 1)
        groups.setdefault(extension, {}).setdefault(folder, []).append((stem, blob))
    tree, payload = bytearray(), bytearray()
    for extension, folders in groups.items():
        tree.extend(extension.encode() + b'\0')
        for folder, entries in folders.items():
            tree.extend(folder.encode() + b'\0')
            for stem, blob in entries:
                tree.extend(stem.encode() + b'\0')
                tree.extend(struct.pack('<IHHIIH', zlib.crc32(blob), 0, 0x7fff,
                                        len(payload), len(blob), 0xffff))
                payload.extend(blob)
            tree.extend(b'\0')
        tree.extend(b'\0')
    tree.extend(b'\0')
    return struct.pack('<III', 0x55AA1234, 1, len(tree)) + tree + payload


def _writable(l4d2, log):
    if not l4d2 or _game_running_safe(log):
        log('[!] Cierra Left 4 Dead 2 antes de cambiar el fondo del menú.')
        return False
    return True


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as file:
        for chunk in iter(lambda: file.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_verified(source, destination, expected=None):
    """Copia atomica; si la copia no es identica a `expected` (o a la fuente) -> ValueError."""
    digest = expected or _sha256(source)
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    part = destination + '.part'
    try:
        shutil.copyfile(source, part)
        if _sha256(part) != digest:
            raise ValueError('la copia de %s no coincide con el original'
                             % os.path.basename(source))
        os.replace(part, destination)
    finally:
        if os.path.exists(part):
            os.remove(part)
    return digest


def _undo(l4d2, entry, log):
    """Deshace una instalacion. Devuelve (completo, perdidos): si no esta completo hay
    que reintentar; los perdidos son .bik sin copia valida que solo Steam puede reponer."""
    complete, lost = True, []
    if entry.get('priority_pack') or _mounted(l4d2):
        try:
            _set_mount(l4d2, False)
            if os.path.isfile(_pack_path(l4d2)):
                os.remove(_pack_path(l4d2))
            _prune(os.path.dirname(_pack_path(l4d2)), l4d2)
        except (OSError, ValueError) as ex:
            log('[!] No se pudo quitar el VPK del fondo: %s' % ex)
            return False, lost
    for name in map(str, entry.get('created') or []):
        path = _created_path(l4d2, name)
        if not path:
            continue
        paths = [path]
        if CREATED.fullmatch(name):
            paths.append(os.path.join(_legacy_menu_dir(l4d2), name))
        for path in paths:
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError as ex:
                log('[!] No se pudo borrar %s: %s' % (name, ex))
                complete = False
    backup, media = backup_dir(l4d2), media_dir(l4d2)
    hashes = entry.get('sha256') or {}
    for name in map(str, entry.get('moved') or []):
        source, destination = os.path.join(backup, name), os.path.join(media, name)
        if not VIDEO.fullmatch(name):
            continue
        try:
            if os.path.isfile(destination):
                pass    # nunca llego a apartarse, o el juego ya lo repuso
            elif os.path.isfile(source):
                _copy_verified(source, destination, hashes.get(name))
            else:
                log('[!] Falta la copia de seguridad de %s.' % name)
                lost.append(name)
                continue
            if os.path.isfile(source):
                os.remove(source)
        except ValueError as ex:
            log('[!] No se devuelve %s al juego: %s' % (name, ex))
            lost.append(name)
        except OSError as ex:
            log('[!] No se pudo recuperar %s: %s' % (name, ex))
            complete = False
    _prune(os.path.join(l4d2, 'left4dead2', 'materials', 'vgui', 'maps'),
           os.path.join(l4d2, 'left4dead2'))
    _prune(menu_dir(l4d2), os.path.join(l4d2, 'left4dead2'))
    _prune(_legacy_menu_dir(l4d2), l4d2)
    _prune(backup, _app_dir())
    return complete, lost


@locked_installation
def install_backgrounds(l4d2, images, log=print):
    if not _writable(l4d2, log):
        return False
    images = [str(path) for path in images if path and os.path.isfile(str(path))]
    if not images:
        log('[!] No se seleccionaron imágenes válidas.')
        return False
    if not os.path.isdir(os.path.join(l4d2, 'left4dead2')):
        log('[!] No existe la carpeta left4dead2 en %s; ¿es la carpeta de '
            'Left 4 Dead 2?' % l4d2)
        return False
    try:    # todo se prepara en memoria: si algo falla aqui el juego no se ha tocado
        files = {}
        for index, slot in enumerate(SLOTS):
            for suffix, size in (('', (1024, 1024)), ('_widescreen', (1024, 512))):
                name = 'background%s%s' % (slot, suffix)
                files[name + '.vtf'] = vtf_bytes(_fit(images[index % len(images)], size))
                files[name + '.vmt'] = (VMT % ('console/' + name)).encode('utf-8')
        _add_menu_fallbacks(files)
    except (OSError, ValueError, Image.DecompressionBombError) as ex:
        log('[!] No se pudo preparar el fondo del menú: %s' % ex)
        return False
    return _install_files(l4d2, files, [os.path.basename(path) for path in images], log)


def _add_menu_fallbacks(files):
    for slot in SLOTS:
        for suffix in ('', '_widescreen'):
            name = 'background%s%s' % (slot, suffix)
            exit_name = 'vgui/maps/background%s_exit%s' % (slot, suffix)
            files[exit_name + '.vtf'] = files[name + '.vtf']
            files[exit_name + '.vmt'] = (VMT % exit_name).encode('utf-8')
            if slot == SLOTS[0]:
                fallback = 'background_menu' + suffix
                files[fallback + '.vtf'] = files[name + '.vtf']
                files[fallback + '.vmt'] = (VMT % ('console/' + fallback)).encode('utf-8')


def _install_files(l4d2, files, image_names, log):
    data = _load_state()
    key = _game_key(l4d2)
    old = data[key] if isinstance(data.get(key), dict) else {}
    media, backup = media_dir(l4d2), backup_dir(l4d2)
    if os.path.lexists(os.path.join(l4d2, PACK_DIR)) and not (old.get('priority_pack') or _mounted(l4d2)):
        log('[!] La carpeta del fondo ya existe y no pertenece al loader.')
        return False
    hashes = dict(old.get('sha256') or {})
    todo = [name for name in ('l4d2_background%s.bik' % slot for slot in SLOTS)
            if os.path.isfile(os.path.join(media, name))]

    def discard_backups():
        for name in todo:
            if name not in (old.get('moved') or []):
                try:
                    os.remove(os.path.join(backup, name))
                except OSError:
                    pass
        _prune(backup, _app_dir())

    try:    # los .bik se copian y verifican antes de modificar nada
        for name in todo:
            hashes[name] = _copy_verified(os.path.join(media, name),
                                          os.path.join(backup, name))
    except (OSError, ValueError) as ex:
        log('[!] No se pudo guardar una copia verificada de los vídeos; el juego '
            'no se modifica: %s' % ex)
        discard_backups()
        return False
    entry = {'created': sorted(set(old.get('created') or []) | set(files)),
             'moved': sorted(set(old.get('moved') or []) | set(todo)),
             'sha256': hashes,
             'images': image_names, 'priority_pack': True}
    data[key] = entry
    if not _save_state(data):   # primero el registro: si se corta, Restaurar sigue funcionando
        log('[!] No se pudo guardar el registro; el juego no se modifica.')
        discard_backups()
        return False
    try:
        for name, blob in files.items():
            _atomic_write_bytes(_created_path(l4d2, name), blob)
        _atomic_write_bytes(_pack_path(l4d2), _pack_bytes(files))
        _set_mount(l4d2, True)
        for name in todo:
            os.remove(os.path.join(media, name))
    except (OSError, ValueError) as ex:
        log('[!] No se pudo instalar el fondo del menú; se deshacen los cambios: %s' % ex)
        if _undo(l4d2, entry, log)[0]:
            data.pop(key, None)
            _save_state(data)
        return False
    log('[OK] Fondo del menú instalado (%d imágenes, %d vídeos guardados).'
        % (len(image_names), len(entry['moved'])))
    return True


@locked_installation
def repair_backgrounds(l4d2, log=print):
    if not _writable(l4d2, log):
        return False
    entry = _load_state().get(_game_key(l4d2), {})
    if not entry.get('created'):
        log('[!] No hay un fondo anterior para reparar.')
        return False
    files = {}
    try:
        for slot in SLOTS:
            for suffix in ('', '_widescreen'):
                name = 'background%s%s' % (slot, suffix)
                with open(os.path.join(menu_dir(l4d2), name + '.vtf'), 'rb') as file:
                    files[name + '.vtf'] = file.read()
                files[name + '.vmt'] = (VMT % ('console/' + name)).encode('utf-8')
        _add_menu_fallbacks(files)
    except OSError as ex:
        log('[!] Falta el fondo anterior; vuelve a seleccionar la imagen: %s' % ex)
        return False
    return _install_files(l4d2, files, list(entry.get('images') or []), log)


def status(l4d2):
    entry = _load_state().get(_game_key(l4d2), {})
    created = entry.get('created') or []
    videos = ['l4d2_background%s.bik' % slot for slot in SLOTS]
    present = [name for name in videos if os.path.isfile(os.path.join(media_dir(l4d2), name))]
    installed = bool(created)
    fallback = 'vgui/maps/background01_exit_widescreen.vtf'
    needs_repair = installed and (bool(present) or fallback not in created
                                  or not _mounted(l4d2) or not os.path.isfile(_pack_path(l4d2)) or any(
        not _created_path(l4d2, name) or not os.path.isfile(_created_path(l4d2, name))
        for name in created))
    return {
        'installed': installed,
        'images': list(entry.get('images') or []),
        'videos_hidden': len(set(entry.get('moved') or []) - set(present)),
        'needs_repair': needs_repair,
    }


@locked_installation
def restore(l4d2, log=print):
    if not _writable(l4d2, log):
        return False
    data = _load_state()
    key = _game_key(l4d2)
    entry = data.get(key)
    if not isinstance(entry, dict) or not entry.get('created'):
        log('[*] No hay fondo del menú instalado por el loader.')
        return True
    complete, lost = _undo(l4d2, entry, log)
    if not complete:
        log('[!] Restauración incompleta; el registro se conserva para reintentar.')
        return False
    data.pop(key, None)
    if not _save_state(data):
        log('[!] Fondo restaurado pero no se pudo limpiar el registro.')
        return False
    if lost:
        log('[!] No se pudo recuperar: %s. Repónlos con Steam (Propiedades > Archivos '
            'instalados > Verificar integridad).' % ', '.join(lost))
        return False
    log('[OK] Fondo del menú restaurado.')
    return True
