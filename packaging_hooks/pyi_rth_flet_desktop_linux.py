"""Usa el cliente Flet incluido en el binario de Linux, sin descargas."""

import os
import sys
from pathlib import Path


if getattr(sys, 'frozen', False) and sys.platform.startswith('linux'):
    desktop = Path(sys._MEIPASS) / 'flet_desktop' / 'app' / 'flet'
    flet_bin = desktop / 'flet'
    if not flet_bin.is_file():
        raise RuntimeError('Falta el cliente Flet incluido en el binario.')
    try:
        flet_bin.chmod(0o755)
    except Exception:
        pass
    os.environ['FLET_VIEW_PATH'] = str(desktop)
