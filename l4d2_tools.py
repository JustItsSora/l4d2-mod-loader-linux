import hashlib
import json
import os
import re

from l4d2_game import GameStatusError, l4d2_running
from l4d2_locking import locked_installation
from l4d2_storage import _app_dir, _atomic_write_bytes, _atomic_write_text, load_json

BEGIN = '// L4D2 Mod Loader tools BEGIN'
END = '// L4D2 Mod Loader tools END'
STATE_NAME = 'tools_state.json'
GLOW_KEYS = ('cl_glow_infected', 'cl_glow_ghost_infected', 'cl_glow_item',
             'cl_glow_item_far', 'cl_glow_survivor', 'cl_glow_ability',
             'cl_glow_infected_vomit', 'cl_glow_survivor_hurt',
             'cl_glow_thirdstrike_item', 'cl_glow_survivor_health_bleed_pulse')
KEY_RE = re.compile(r'^[a-zA-Z_][a-zA-Z0-9_]*$')
BIND_RE = re.compile(r'^bind\s+"[^"\r\n]+"\s+"[^"\r\n]*"\s*$')


def autoexec_path(l4d2):
    return os.path.join(l4d2, 'left4dead2', 'cfg', 'autoexec.cfg')


def state_path():
    return os.path.join(_app_dir(), STATE_NAME)


def _game_key(l4d2):
    return hashlib.sha1(os.path.abspath(l4d2).lower().encode('utf-8')).hexdigest()


def _backup_path(l4d2):
    return os.path.join(_app_dir(), 'backups', _game_key(l4d2), 'autoexec.cfg')


def _load_state():
    data = load_json(state_path(), {})
    return dict(data) if isinstance(data, dict) else {}


def _save_state(data):
    try:
        _atomic_write_text(state_path(), json.dumps(data, indent=2))
        return True
    except OSError:
        return False


def _entry(l4d2):
    entry = _load_state().get(_game_key(l4d2), {})
    if not isinstance(entry, dict):
        entry = {}
    values = entry.get('values') if isinstance(entry.get('values'), dict) else {}
    binds = entry.get('binds') if isinstance(entry.get('binds'), list) else []
    return {'sha256': entry.get('sha256'), 'values': dict(values),
            'binds': [str(line) for line in binds if BIND_RE.fullmatch(str(line))]}


def _save_entry(l4d2, entry):
    data = _load_state()
    if entry['values'] or entry['binds'] or entry['sha256']:
        data[_game_key(l4d2)] = entry
    else:
        data.pop(_game_key(l4d2), None)
    return _save_state(data)


def _read(path):
    try:
        with open(path, encoding='utf-8', errors='surrogateescape', newline='') as file:
            return file.read()
    except FileNotFoundError:
        return ''


def _strip_block(text):
    lines = text.splitlines(keepends=True)
    kept = []
    inside = False
    for line in lines:
        marker = line.strip()
        if marker == BEGIN:
            inside = True
            continue
        if marker == END:
            inside = False
            continue
        if not inside:
            kept.append(line)
    return ''.join(kept)


def read_values(l4d2):
    values = {}
    entry = _entry(l4d2)
    values.update(entry['values'])
    for line in _read(autoexec_path(l4d2)).splitlines():
        match = re.match(r'\s*([a-zA-Z_][a-zA-Z0-9_]*)\s+"?([^"\r\n]+?)"?\s*$', line)
        if match:
            values.setdefault(match.group(1), match.group(2).strip())
    return values


def _game_running_safe(log):
    try:
        return l4d2_running()
    except GameStatusError as ex:
        log('[!] No se pudo comprobar si L4D2 esta abierto; no se modifica: %s' % ex)
        return True


def _ensure_backup(l4d2, text, log, entry):
    dest = _backup_path(l4d2)
    expected = entry.get('sha256')
    if expected:
        try:
            with open(dest, 'rb') as file:
                digest = hashlib.sha256(file.read()).hexdigest()
            return digest == expected
        except OSError as ex:
            log('[!] No se pudo validar el backup de autoexec.cfg: %s' % ex)
            return False
    try:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        _atomic_write_bytes(dest, text.encode('utf-8', 'surrogateescape'))
    except OSError as ex:
        log('[!] No se pudo guardar el original de autoexec.cfg: %s' % ex)
        return False
    entry['sha256'] = hashlib.sha256(
        text.encode('utf-8', 'surrogateescape')).hexdigest()
    return True


def _write(l4d2, entry, log):
    path = autoexec_path(l4d2)
    current = _read(path)
    if not _ensure_backup(l4d2, current, log, entry):
        return False
    base = _strip_block(current)
    if base and not base.endswith(('\n', '\r')):
        base += '\n'
    lines = [BEGIN]
    lines.extend('%s "%s"' % (key, entry['values'][key])
                 for key in sorted(entry['values']))
    lines.extend(entry['binds'])
    if entry['values'] or entry['binds']:
        lines.append(END)
        base += '\n'.join(lines) + '\n'
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _atomic_write_bytes(path, base.encode('utf-8', 'surrogateescape'))
    except OSError as ex:
        log('[!] No se pudo escribir autoexec.cfg: %s' % ex)
        return False
    return _save_entry(l4d2, entry)


def _allowed(l4d2, log):
    if not l4d2 or _game_running_safe(log):
        log('[!] Cierra Left 4 Dead 2 antes de cambiar autoexec.cfg.')
        return None
    return _entry(l4d2)


@locked_installation
def set_values(l4d2, values, log=print):
    entry = _allowed(l4d2, log)
    if entry is None:
        return False
    for key, value in values.items():
        if not KEY_RE.fullmatch(str(key)):
            log('[!] Clave invalida: ' + str(key))
            return False
        if '"' in str(value) or '\n' in str(value):
            log('[!] Valor invalido para ' + str(key))
            return False
        entry['values'][str(key)] = str(value)
    return _write(l4d2, entry, log)


@locked_installation
def set_binds(l4d2, lines, log=print):
    entry = _allowed(l4d2, log)
    if entry is None:
        return False
    binds = []
    for line in lines:
        cleaned = str(line).strip()
        if not cleaned:
            continue
        if not BIND_RE.fullmatch(cleaned):
            log('[!] Bind invalido (usa: bind "t" "impulse 201"): ' + cleaned)
            return False
        binds.append(cleaned)
    entry['binds'] = binds
    return _write(l4d2, entry, log)


@locked_installation
def remove_keys(l4d2, keys, log=print):
    entry = _allowed(l4d2, log)
    if entry is None:
        return False
    for key in keys:
        entry['values'].pop(key, None)
    return _write(l4d2, entry, log)


@locked_installation
def apply(l4d2, settings, log=print):
    if not isinstance(settings, dict):
        log('[!] Configuracion de herramientas invalida.')
        return False
    values = {str(key): str(value) for key, value in settings.items()
              if KEY_RE.fullmatch(str(key)) and '"' not in str(value)}
    return set_values(l4d2, values, log)


@locked_installation
def restore(l4d2, log=print):
    if not l4d2 or _game_running_safe(log):
        log('[!] Cierra Left 4 Dead 2 antes de restaurar autoexec.cfg.')
        return False
    entry = _entry(l4d2)
    if not entry['sha256']:
        log('[*] No hay cambios del loader en autoexec.cfg.')
        return True
    path = autoexec_path(l4d2)
    dest = _backup_path(l4d2)
    try:
        with open(dest, 'rb') as file:
            original = file.read()
        if hashlib.sha256(original).hexdigest() != entry['sha256']:
            log('[!] El backup de autoexec.cfg no coincide; no se restaura.')
            return False
        current = _read(path)
        original_text = original.decode('utf-8', 'surrogateescape')
        if _strip_block(current).strip() != _strip_block(original_text).strip():
            log('[!] autoexec.cfg tiene cambios externos; se conservan y solo '
                'se quita el bloque del loader.')
            _atomic_write_bytes(path, _strip_block(current).encode(
                'utf-8', 'surrogateescape'))
        else:
            _atomic_write_bytes(path, original)
    except OSError as ex:
        log('[!] No se pudo restaurar autoexec.cfg: %s' % ex)
        return False
    data = _load_state()
    data.pop(_game_key(l4d2), None)
    if not _save_state(data):
        log('[!] autoexec.cfg restaurado pero no se pudo limpiar el registro.')
        return False
    log('[OK] autoexec.cfg restaurado.')
    return True


def crosshair_settings(color=(255, 255, 255), alpha=255, thickness=1, dynamic=0):
    return {
        'cl_crosshair_red': str(int(color[0])),
        'cl_crosshair_green': str(int(color[1])),
        'cl_crosshair_blue': str(int(color[2])),
        'cl_crosshair_alpha': str(int(alpha)),
        'cl_crosshair_thickness': str(int(thickness)),
        'cl_crosshair_dynamic': str(int(dynamic)),
    }


def glow_settings(enabled=True, preset='default'):
    presets = {
        'default': ('1', '1', '1'),
        'green': ('0.2', '1', '0.2'),
        'red': ('1', '0.2', '0.2'),
    }
    rgb = presets.get(preset, presets['default'])
    values = {key: ('1' if enabled else '0') for key in GLOW_KEYS}
    values.update({
        'cl_glow_survivor_health_high_colorblind_r': rgb[0],
        'cl_glow_survivor_health_high_colorblind_g': rgb[1],
        'cl_glow_survivor_health_high_colorblind_b': rgb[2],
    })
    return values


AUTOEXEC_PRESETS = {
    'none': {},
    'versus_comp': {
        'cl_interp': '0',
        'cl_interp_ratio': '0',
        'cl_cmdrate': '100',
        'cl_updaterate': '100',
        'rate': '100000',
        'mat_monitorgamma': '1.6',
        'cl_ragdoll_limit': '0',
        'dsp_enhance_stereo': '1',
        'snd_mixahead': '0.05',
    },
    'clarity': {
        'dsp_enhance_stereo': '1',
        'snd_mixahead': '0.05',
        'mat_monitorgamma': '1.6',
        'cl_viewmodelfovsurvivor': '70',
        'net_graph': '1',
    },
    'rates': {
        'cl_interp': '0',
        'cl_interp_ratio': '0',
        'cl_cmdrate': '100',
        'cl_updaterate': '100',
        'rate': '100000',
    },
}

USEFUL_BINDS = (
    'bind "t" "impulse 201"',
    'bind "k" "kill"',
    'bind "n" "toggle net_graph 0 1"',
    'bind "f10" "disconnect"',
)


def autoexec_preset(name='none'):
    """Devuelve un diccionario de cvars seguras para autoexec.cfg segun el preset."""
    return dict(AUTOEXEC_PRESETS.get(name, {}))
