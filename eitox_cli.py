import argparse
import os
import sys

import l4d2_core as core
import l4d2_diagnostics as diagnostics
import l4d2_updater as updater
from l4d2_app_config import APP_VERSION
from l4d2_state import create_initial_state


def _cfg_path(name):
    return os.path.join(updater.app_root(), name)


def _resolve():
    state = create_initial_state(_cfg_path)
    l4d2 = state.get('manual_l4d2_path') or core.find_l4d2()
    if l4d2:
        l4d2 = core.resolve_l4d2_path(l4d2)
    return l4d2, state


def _log(message):
    print(message)


def cmd_detect(args):
    l4d2, _ = _resolve()
    if not l4d2:
        print('No se encontro Left 4 Dead 2. Usa la opcion de buscar ruta en la app.')
        return 1
    print('Left 4 Dead 2: %s' % l4d2)
    print('gameinfo.txt: %s' % os.path.join(l4d2, 'left4dead2', 'gameinfo.txt'))
    return 0


def cmd_diagnose(args):
    l4d2, state = _resolve()
    state['l4d2'] = l4d2
    if l4d2:
        state['addons'] = core.list_addons(l4d2)
    snapshot = diagnostics.collect_health_snapshot(
        state, _cfg_path, refresh_running=True, log=_log)
    for key in ('game_found', 'game_running', 'workshop_exists',
                'gameinfo_exists', 'gameinfo_writable', 'active_count',
                'addon_count', 'pending_cleanup_count', 'vision_state'):
        print('%-24s %s' % (key + ':', snapshot.get(key)))
    return 0 if snapshot.get('game_found') else 1


def cmd_library(args):
    l4d2, _ = _resolve()
    if not l4d2:
        print('No se encontro Left 4 Dead 2.')
        return 1
    addons = core.list_addons(l4d2)
    for addon in addons:
        print('%s\t%s\t%s\t%s' % (
            addon.get('id'), addon.get('title') or addon.get('id'),
            'VScript' if addon.get('is_vscript') else 'MOD',
            updater.format_size(addon.get('size'))))
    print('Total: %d addons' % len(addons))
    return 0


def cmd_versus(args):
    l4d2, _ = _resolve()
    if not l4d2:
        print('No se encontro Left 4 Dead 2.')
        return 1
    managed = set(core._managed_records(l4d2))
    active = [aid for aid in core.currently_enabled(l4d2)
              if aid.casefold() in {m.casefold() for m in managed}]
    if args.deactivate:
        ok = core.disable(l4d2, active, _log) if active else True
        print('Ruta de carga Versus quitada.' if ok else 'No se pudo quitar la ruta Versus.')
        return 0 if ok else 1
    if args.activate_enabled or args.activate_compatible:
        addons = core.list_addons(l4d2)
        by_id = {addon['id']: addon for addon in addons}
        if args.activate_compatible:
            selected = [addon for addon in addons if not addon.get('is_vscript')]
        else:
            selected = [by_id[aid] for aid in active if aid in by_id]
        if not selected:
            print('No hay mods para cargar.')
            return 1
        ok = core.apply_modpack(l4d2, selected, _log)
        print('Mods cargados en Versus: %d' % len(selected) if ok
              else 'No se pudo cargar la seleccion en Versus.')
        return 0 if ok else 1
    print('Cargados en Versus: %d' % len(active))
    for aid in active:
        print(' - %s' % aid)
    addons = core.list_addons(l4d2)
    vscripts = [addon for addon in addons if addon.get('is_vscript')]
    if vscripts:
        print('VScript detectados (no compatibles con Versus): %d' % len(vscripts))
        for addon in vscripts[:10]:
            print(' ! %s' % addon.get('id'))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog='eitox-cli',
        description='Utilidades de L4D2 (compatibilidad con EITOX CLI).')
    parser.add_argument('--version', action='version', version='%(prog)s ' + APP_VERSION)
    commands = parser.add_subparsers(dest='command')
    commands.add_parser('detect', help='Detecta Steam y Left 4 Dead 2 (solo lectura)')
    commands.add_parser('diagnose', help='Diagnostica la instalacion del juego')
    commands.add_parser('library', help='Lista la biblioteca de mods (solo lectura)')
    versus = commands.add_parser('versus', help='Muestra o cambia la carga Versus')
    versus.add_argument('--activate-enabled', action='store_true')
    versus.add_argument('--activate-compatible', action='store_true')
    versus.add_argument('--deactivate', action='store_true')
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    handlers = {
        'detect': cmd_detect,
        'diagnose': cmd_diagnose,
        'library': cmd_library,
        'versus': cmd_versus,
    }
    if not args.command:
        build_parser().print_help()
        return 0
    return handlers[args.command](args)


if __name__ == '__main__':
    sys.exit(main())
