import hashlib
import json
import os
import re
import shutil

from PIL import Image, ImageOps

from l4d2_game import GameStatusError, l4d2_running
from l4d2_locking import locked_installation
from l4d2_sprays import _prune, vtf_bytes
from l4d2_storage import _app_dir, _atomic_write_bytes, _atomic_write_text, load_json

SLOTS = ('01', '02', '03', '04', '05')
STATE_NAME = 'menu_state.json'
# Mismos parametros que los background*.vmt originales del juego.
VMT = ('"UnlitGeneric"\n{\n'
       '\t"$basetexture" "console/%s"\n'
       '\t"$vertexcolor" "1"\n'
       '\t"$vertexalpha" "1"\n'
       '\t"$no_fullbright" "1"\n'
       '\t"$ignorez" "1"\n'
       '\t"$nolod" "1"\n'
       '}\n')
CREATED = re.compile(r'background0[1-5](?:_widescreen)?\.(?:vtf|vmt)')
VIDEO = re.compile(r'l4d2_background0[1-5]\.bik')


def menu_dir(l4d2):
    # El motor solo monta left4dead2/ (SearchPaths de gameinfo.txt), no la raiz del juego.
    return os.path.join(l4d2, 'left4dead2', 'materials', 'console')


def _legacy_menu_dir(l4d2):
    # Hasta la 2.2 se escribia aqui, donde el motor no lo lee; solo se limpia.
    return os.path.join(l4d2, 'materials', 'console')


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
    with Image.open(source) as image:
        image = ImageOps.contain(image.convert('RGBA'), size, Image.LANCZOS)
        canvas = Image.new('RGBA', size, (0, 0, 0, 255))
        canvas.alpha_composite(image, ((size[0] - image.width) // 2,
                                       (size[1] - image.height) // 2))
        return canvas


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
    for folder in (menu_dir(l4d2), _legacy_menu_dir(l4d2)):
        for name in map(str, entry.get('created') or []):
            path = os.path.join(folder, name)
            try:
                if CREATED.fullmatch(name) and os.path.isfile(path):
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
                files[name + '.vmt'] = (VMT % name).encode('utf-8')
    except (OSError, ValueError, Image.DecompressionBombError) as ex:
        log('[!] No se pudo preparar el fondo del menú: %s' % ex)
        return False
    data = _load_state()
    key = _game_key(l4d2)
    old = data[key] if isinstance(data.get(key), dict) else {}
    media, backup = media_dir(l4d2), backup_dir(l4d2)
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
             'images': [os.path.basename(path) for path in images]}
    data[key] = entry
    if not _save_state(data):   # primero el registro: si se corta, Restaurar sigue funcionando
        log('[!] No se pudo guardar el registro; el juego no se modifica.')
        discard_backups()
        return False
    try:
        for name, blob in files.items():
            _atomic_write_bytes(os.path.join(menu_dir(l4d2), name), blob)
        for name in todo:
            os.remove(os.path.join(media, name))
    except OSError as ex:
        log('[!] No se pudo instalar el fondo del menú; se deshacen los cambios: %s' % ex)
        if _undo(l4d2, entry, log)[0]:
            data.pop(key, None)
            _save_state(data)
        return False
    log('[OK] Fondo del menú instalado (%d imágenes, %d vídeos guardados).'
        % (len(images), len(entry['moved'])))
    return True


def status(l4d2):
    entry = _load_state().get(_game_key(l4d2), {})
    return {
        'installed': bool(entry.get('created')),
        'images': list(entry.get('images') or []),
        'videos_hidden': len(entry.get('moved') or []),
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
