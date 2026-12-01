import hashlib
import json
import os
import re
import shutil

from PIL import Image, ImageOps

from l4d2_game import GameStatusError, l4d2_running
from l4d2_locking import locked_installation
from l4d2_sprays import write_vtf
from l4d2_storage import _app_dir, _atomic_write_text, load_json

SLOTS = ('01', '02', '03', '04', '05')
STATE_NAME = 'menu_state.json'
VMT = '"UnlitGeneric"\n{\n\t"$basetexture" "console/%s"\n}\n'


def menu_dir(l4d2):
    return os.path.join(l4d2, 'materials', 'console')


def media_dir(l4d2):
    return os.path.join(l4d2, 'media')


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


@locked_installation
def install_backgrounds(l4d2, images, log=print):
    if not _writable(l4d2, log):
        return False
    images = [str(path) for path in images if path and os.path.isfile(str(path))]
    if not images:
        log('[!] No se seleccionaron imágenes válidas.')
        return False
    target = menu_dir(l4d2)
    media = media_dir(l4d2)
    os.makedirs(target, exist_ok=True)
    backup = backup_dir(l4d2)
    os.makedirs(backup, exist_ok=True)
    created = []
    moved = []
    try:
        for index, slot in enumerate(SLOTS):
            source = images[index % len(images)]
            for suffix, size in (('', (1024, 1024)),
                                 ('_widescreen', (1024, 512))):
                name = 'background%s%s' % (slot, suffix)
                image = _fit(source, size)
                write_vtf(os.path.join(target, name + '.vtf'), image)
                with open(os.path.join(target, name + '.vmt'), 'w',
                          encoding='utf-8') as file:
                    file.write(VMT % name)
                created.extend([name + '.vtf', name + '.vmt'])
            bik = os.path.join(media, 'l4d2_background%s.bik' % slot)
            if os.path.isfile(bik):
                shutil.move(bik, os.path.join(backup, os.path.basename(bik)))
                moved.append(os.path.basename(bik))
    except (OSError, ValueError) as ex:
        log('[!] No se pudo instalar el fondo del menú: %s' % ex)
        return False
    data = _load_state()
    data[_game_key(l4d2)] = {'created': created, 'moved': moved,
                             'images': [os.path.basename(path) for path in images]}
    if not _save_state(data):
        log('[!] El fondo se instaló pero no se pudo registrar; no se podrá restaurar.')
        return False
    log('[OK] Fondo del menú instalado (%d imágenes).' % len(images))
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
    target = menu_dir(l4d2)
    for name in entry.get('created') or []:
        if not re.fullmatch(r'background0[1-5](?:_widescreen)?\.(vtf|vmt)', str(name)):
            continue
        path = os.path.join(target, str(name))
        try:
            if os.path.isfile(path):
                os.remove(path)
        except OSError as ex:
            log('[!] No se pudo borrar %s: %s' % (name, ex))
            return False
    backup = backup_dir(l4d2)
    media = media_dir(l4d2)
    os.makedirs(media, exist_ok=True)
    for name in entry.get('moved') or []:
        if not re.fullmatch(r'l4d2_background0[1-5]\.bik', str(name)):
            continue
        source = os.path.join(backup, str(name))
        destination = os.path.join(media, str(name))
        if not os.path.isfile(source):
            continue
        try:
            if os.path.isfile(destination):
                os.remove(destination)
            shutil.move(source, destination)
        except OSError as ex:
            log('[!] No se pudo recuperar %s: %s' % (name, ex))
            return False
    data.pop(key, None)
    if not _save_state(data):
        log('[!] Fondo restaurado pero no se pudo limpiar el registro.')
        return False
    log('[OK] Fondo del menú restaurado.')
    return True
