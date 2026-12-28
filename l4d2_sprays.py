import hashlib
import io
import json
import os
import re
import struct
import tempfile

from PIL import Image, ImageDraw, ImageFont, ImageOps

from l4d2_game import GameStatusError, l4d2_running
from l4d2_locking import locked_installation
from l4d2_storage import _app_dir, _atomic_write_bytes, _atomic_write_text, load_json

SPRAY_SIZE = 256
VALVE_SPRAY_SIZE = 128  # Resolucion de los sprays originales de L4D2.
MAX_SPRAY_BYTES = 512 * 1024
MAX_GIF_FRAMES = 8
VTF_HEADER = '<4s2IIHHIHH4x3f4xfIBIBBH'
DXT1, DXT5 = 13, 15
# Formatos que el loader sabe escribir y comprobar: (nombre, bytes por pixel o por bloque 4x4).
VTF_FORMATS = {0: ('RGBA8888', 4), 12: ('BGRA8888', 4), DXT1: ('DXT1', 8), DXT5: ('DXT5', 16)}
OTHER_FORMATS = {2: 'RGB888', 3: 'BGR888', 14: 'DXT3'}
# El motor solo monta left4dead2/ (SearchPaths de gameinfo.txt), no la raiz del juego.
CUSTOM_REL = os.path.join("left4dead2", "materials", "vgui", "logos", "custom")
VMT_BODY = ('"UnlitGeneric"\n'
            '{\n'
            '\t"$basetexture" "%s"\n'
            '\t"$translucent" "1"\n'
            '\t"$nolod" "1"\n'
            '\t"$vertexcolor" "1"\n'
            '\t"$vertexalpha" "1"\n'
            '}\n')
SAFE_NAME = re.compile(r'^[A-Za-z0-9_-]{1,48}$')


def sprays_dir():
    path = os.path.join(_app_dir(), "sprays")
    os.makedirs(path, exist_ok=True)
    return path


def installed_path():
    return os.path.join(_app_dir(), "sprays_installed.json")


def custom_dir(l4d2):
    return os.path.join(l4d2, CUSTOM_REL)


def _legacy_custom_dir(l4d2):
    # Hasta la 2.2 se escribia aqui, donde el motor no lo lee; solo se limpia.
    return os.path.join(l4d2, "materials", "vgui", "logos", "custom")


def _key(l4d2):
    return os.path.abspath(l4d2).lower()


def _prune(folder, stop):
    """Quita carpetas vacias de hijo a padre, sin llegar nunca a `stop`."""
    folder, stop = os.path.abspath(folder), os.path.abspath(stop)
    while folder.startswith(stop + os.sep):
        try:
            os.rmdir(folder)
        except OSError:
            return
        folder = os.path.dirname(folder)


def _safe_name(name):
    candidate = re.sub(r'[^A-Za-z0-9_-]+', '_', str(name or '').strip()).strip('_')
    return candidate[:48] or 'spray'


def _load_installed():
    data = load_json(installed_path(), {})
    return dict(data) if isinstance(data, dict) else {}


def _save_installed(data):
    try:
        _atomic_write_text(installed_path(), json.dumps(data, indent=2))
        return True
    except OSError:
        return False


def list_sprays():
    path = sprays_dir()
    found = {}
    for name in sorted(os.listdir(path)):
        extension = os.path.splitext(name)[1].lower()
        if extension not in ('.png', '.vtf'):
            continue
        spray = os.path.splitext(name)[0]
        if extension == '.vtf':
            found.pop(spray, None)
        elif spray in found:
            continue
        found[spray] = {
            "name": spray,
            "path": os.path.join(path, name),
            "size": os.path.getsize(os.path.join(path, name)),
        }
    return [found[name] for name in sorted(found)]


def delete_spray(name):
    """Elimina un spray guardado de la biblioteca local del loader."""
    safe = _safe_name(name)
    removed = False
    for extension in ('.vtf', '.png'):
        target = os.path.join(sprays_dir(), safe + extension)
        if os.path.isfile(target):
            os.remove(target)
            removed = True
    return removed


def _remove_background(image, tolerance=36):
    rgb = image.convert('RGB')
    rgba = rgb.convert('RGBA')
    corners = [rgb.getpixel((x, y)) for x, y in (
        (0, 0), (rgb.width - 1, 0), (0, rgb.height - 1),
        (rgb.width - 1, rgb.height - 1))]
    background = max(corners, key=lambda color: sum(
        1 for other in corners if max(abs(a - b) for a, b in zip(color, other)) <= tolerance))
    threshold = 12
    for y in range(rgb.height):
        for x in range(rgb.width):
            pixel = rgb.getpixel((x, y))
            if all(abs(a - b) <= threshold for a, b in zip(pixel, background)):
                rgba.putpixel((x, y), (pixel[0], pixel[1], pixel[2], 0))
    return rgba


def _font(size):
    for candidate in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                      "C:/Windows/Fonts/arialbd.ttf"):
        if os.path.isfile(candidate):
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                pass
    return ImageFont.load_default()


def _level_bytes(fmt, width, height):
    unit = VTF_FORMATS[fmt][1]
    if fmt in (DXT1, DXT5):
        return max(1, (width + 3) // 4) * max(1, (height + 3) // 4) * unit
    return width * height * unit


def validate_vtf(path):
    """Comprueba que el VTF es de un tipo que el loader puede verificar entero
    (v7.0-7.2; BGRA8888, RGBA8888, DXT1 o DXT5; 1..N fotogramas) y no esta truncado."""
    total = os.path.getsize(path)
    with open(path, 'rb') as file:
        header = file.read(80)
    if len(header) < 64 or header[:4] != b'VTF\0':
        raise ValueError('El archivo no es un VTF valido.')
    major, minor, size = struct.unpack_from('<III', header, 4)
    width, height, flags, frames = struct.unpack_from('<HHIH', header, 16)
    fmt, mips = struct.unpack_from('<iB', header, 52)
    low_fmt, low_width, low_height = struct.unpack_from('<iBB', header, 57)
    depth = struct.unpack_from('<H', header, 63)[0] if minor >= 2 and len(header) >= 65 else 1
    if major != 7 or minor > 2:
        raise ValueError('VTF v%d.%d no soportado: guardalo como 7.0, 7.1 o 7.2 (VTFEdit).'
                         % (major, minor))
    if size < 64 or frames < 1 or not 1 <= mips <= max(width, height).bit_length():
        raise ValueError('El VTF esta danado (cabecera invalida).')
    if not width or not height:
        raise ValueError('El VTF tiene dimensiones invalidas.')
    if flags & 0x4000 or depth > 1:
        raise ValueError('No se admiten cubemaps ni texturas 3D.')
    if fmt not in VTF_FORMATS:
        raise ValueError('Formato de pixel %s no soportado (usa BGRA8888, RGBA8888, DXT1 o DXT5).'
                         % OTHER_FORMATS.get(fmt, fmt))
    offset = size + sum(_level_bytes(fmt, max(1, width >> level), max(1, height >> level))
                        for level in range(1, mips)) * frames
    if low_fmt in VTF_FORMATS and low_width and low_height:
        offset += _level_bytes(low_fmt, low_width, low_height)
    needed = offset + _level_bytes(fmt, width, height) * frames
    if total < needed:
        raise ValueError('El VTF esta incompleto o danado: faltan %d bytes.' % (needed - total))
    return {'width': width, 'height': height, 'frames': frames,
            'version': (major, minor), 'format': VTF_FORMATS[fmt][0],
            'format_id': fmt, 'offset': offset, 'mips': mips}


def _rgb565(r, g, b):
    return ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)


def _unpack565(c):
    r = ((c >> 11) & 31) * 255 // 31
    g = ((c >> 5) & 63) * 255 // 63
    b = (c & 31) * 255 // 31
    return r, g, b


def _encode_dxt(image, has_alpha):
    """Comprime RGBA a bloques DXT1 o DXT5 cuando Pillow no soporta escribir DXT."""
    width, height = image.size
    pixels = image.convert('RGBA').load()
    out = bytearray()
    for by in range(0, height, 4):
        for bx in range(0, width, 4):
            block = [pixels[min(bx + x, width - 1), min(by + y, height - 1)]
                     for y in range(4) for x in range(4)]
            if has_alpha:
                alphas = [p[3] for p in block]
                a0, a1 = max(alphas), min(alphas)
                if a0 == a1:
                    out.extend((a0, a1, 0, 0, 0, 0, 0, 0))
                else:
                    palette_a = [a0, a1] + [((6 - k) * a0 + k * a1) // 7 for k in range(1, 7)]
                    bits = 0
                    for idx, a in enumerate(alphas):
                        best = min(range(8), key=lambda k: abs(palette_a[k] - a))
                        bits |= best << (idx * 3)
                    out.extend((a0, a1))
                    out.extend(bits.to_bytes(6, 'little'))
            rgbs = [(p[0], p[1], p[2]) for p in block]
            c_max = max(rgbs, key=lambda c: c[0] * 30 + c[1] * 59 + c[2] * 11)
            c_min = min(rgbs, key=lambda c: c[0] * 30 + c[1] * 59 + c[2] * 11)
            c0 = _rgb565(*c_max)
            c1 = _rgb565(*c_min)
            if c0 < c1:
                c0, c1 = c1, c0
            p0 = _unpack565(c0)
            p1 = _unpack565(c1)
            if c0 == c1:
                out.extend(struct.pack('<HHI', c0, c1, 0))
            else:
                palette = [
                    p0,
                    p1,
                    tuple((2 * p0[i] + p1[i]) // 3 for i in range(3)),
                    tuple((p0[i] + 2 * p1[i]) // 3 for i in range(3)),
                ]
                bits = 0
                for idx, rgb in enumerate(rgbs):
                    best = min(range(4), key=lambda k: sum((rgb[i] - palette[k][i]) ** 2 for i in range(3)))
                    bits |= best << (idx * 2)
                out.extend(struct.pack('<HHI', c0, c1, bits))
    return bytes(out)


def _compressed_frame(image, has_alpha):
    fmt = DXT5 if has_alpha else DXT1
    expected_len = _level_bytes(fmt, *image.size)
    try:
        buffer = io.BytesIO()
        image.save(buffer, 'DDS', pixel_format='DXT5' if has_alpha else 'DXT1')
        payload = buffer.getvalue()[128:]
    except (OSError, ValueError):
        payload = b''
    if len(payload) != expected_len:
        return _encode_dxt(image, has_alpha)
    return payload


def _shared_crop(frames):
    width, height = frames[0].size
    boxes = [frame.convert('RGBA').getchannel('A').getbbox() for frame in frames]
    boxes = [box for box in boxes if box]
    if not boxes:
        return (0, 0, width, height)
    # Quitar solo margenes transparentes de ambos lados, con el mismo recorte
    # en todos los fotogramas para que la animacion no cambie de posicion.
    x = min(min(box[0] for box in boxes), width - max(box[2] for box in boxes))
    y = min(min(box[1] for box in boxes), height - max(box[3] for box in boxes))
    return (x, y, width - x, height - y)


def _fit_frame(frame, size, crop=None):
    image = frame.convert('RGBA')
    image = image.crop(crop if crop is not None else _shared_crop([image]))
    return ImageOps.fit(image, (size, size), Image.LANCZOS)


def _mip_chain_bytes(fmt, size):
    return sum(_level_bytes(fmt, max(1, size >> level), max(1, size >> level))
               for level in range(size.bit_length()))


def _compressed_vtf(frames, size):
    images = [frame.convert('RGBA').resize((size, size), Image.LANCZOS)
              for frame in frames]
    has_alpha = any(image.getextrema()[3][0] < 255 for image in images)
    fmt = DXT5 if has_alpha else DXT1
    sample = images[0].convert('RGB').resize((16, 16), Image.BOX).tobytes()
    reflectivity = tuple(sum(sample[channel::3]) / (256.0 * 255.0)
                         for channel in range(3))
    mips = [_mips(image) for image in images]
    header = struct.pack(
        VTF_HEADER, b'VTF\0', 7, 2, 80, size, size,
        0x200 if not has_alpha else 0x2200, len(images), 0,
        *reflectivity, 1.0, fmt, len(mips[0]), 0xFFFFFFFF, 0, 0, 1).ljust(80, b'\0')
    # VTF almacena cada nivel del menor al mayor, con todos sus fotogramas juntos.
    data = header + b''.join(_compressed_frame(mips[frame][level], has_alpha)
                             for level in range(len(mips[0]) - 1, -1, -1)
                             for frame in range(len(images)))
    if len(data) > MAX_SPRAY_BYTES:
        raise ValueError('El spray animado supera 512 KB; usa menos fotogramas.')
    return data


def write_animated_vtf(path, frames):
    if not frames or len(frames) > MAX_GIF_FRAMES:
        raise ValueError('El GIF debe tener entre 1 y %d fotogramas.' % MAX_GIF_FRAMES)
    size = SPRAY_SIZE
    crop = _shared_crop(frames)
    fitted = [_fit_frame(frame, size, crop) for frame in frames]
    has_alpha = any(image.getextrema()[3][0] < 255 for image in fitted)
    fmt = DXT5 if has_alpha else DXT1
    while 80 + _mip_chain_bytes(fmt, size) * len(frames) > MAX_SPRAY_BYTES:
        size //= 2
    data = _compressed_vtf(fitted, size)
    _atomic_write_bytes(path, data)
    return {'path': path, 'frames': len(frames), 'size': len(data)}


def _spray_vtf_bytes(path, target_size=None):
    info = validate_vtf(path)
    width, height = info['width'], info['height']
    frames, fmt = info['frames'], info['format_id']
    size = target_size or SPRAY_SIZE
    while size > 4 and 80 + _mip_chain_bytes(DXT5, size) * frames > MAX_SPRAY_BYTES:
        size //= 2
    if 80 + _mip_chain_bytes(DXT5, size) * frames > MAX_SPRAY_BYTES:
        raise ValueError('El VTF tiene demasiados fotogramas para el limite de 512 KB.')
    # Decodificar solo el mip mayor de cada fotograma, luego reducirlo sin deformar.
    length = _level_bytes(fmt, width, height)
    images = []
    with open(path, 'rb') as file:
        file.seek(info['offset'])
        for _ in range(frames):
            payload = file.read(length)
            if fmt in (DXT1, DXT5):
                image = Image.frombytes('RGBA', (width, height), payload, 'bcn',
                                        1 if fmt == DXT1 else 3)
            else:
                image = Image.frombytes('RGBA', (width, height), payload, 'raw',
                                        'BGRA' if fmt == 12 else 'RGBA')
            images.append(image)
    crop = _shared_crop(images)
    compatible_size = width == size if target_size else width <= SPRAY_SIZE
    if (width == height and compatible_size and not width & (width - 1)
            and crop == (0, 0, width, height)
            and info['mips'] == width.bit_length()
            and os.path.getsize(path) <= MAX_SPRAY_BYTES):
        with open(path, 'rb') as file:
            return file.read()
    images = [_fit_frame(image, size, crop) for image in images]
    if frames == 1:
        # BGRA8888 conserva el detalle y evita artefactos de compresion de decals.
        return vtf_bytes(images[0], MAX_SPRAY_BYTES, flags=0x2200)
    return _compressed_vtf(images, size)


def create_spray(source, name, remove_background=False, text="", frame=False,
                 background=(0, 0, 0, 0)):
    if not os.path.isfile(source):
        raise ValueError('No se encontro la imagen de origen.')
    safe = _safe_name(name)
    if not SAFE_NAME.fullmatch(safe):
        raise ValueError('Nombre de spray invalido.')
    extension = os.path.splitext(source)[1].lower()
    if extension == '.vtf':
        data = _spray_vtf_bytes(source)
        destination = os.path.join(sprays_dir(), safe + '.vtf')
        _atomic_write_bytes(destination, data)
        return destination
    if extension == '.gif':
        with Image.open(source) as gif:
            frames = []
            for index in range(min(getattr(gif, 'n_frames', 1), MAX_GIF_FRAMES)):
                gif.seek(index)
                frames.append(gif.convert('RGBA'))
        info = write_animated_vtf(os.path.join(sprays_dir(), safe + '.vtf'), frames)
        return info['path']
    with Image.open(source) as original:
        image = _fit_frame(ImageOps.exif_transpose(original), SPRAY_SIZE)
        canvas = Image.new('RGBA', (SPRAY_SIZE, SPRAY_SIZE), tuple(background))
        canvas.alpha_composite(image, ((SPRAY_SIZE - image.width) // 2,
                                       (SPRAY_SIZE - image.height) // 2))
    if remove_background:
        canvas = _remove_background(canvas)
    if frame:
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([2, 2, SPRAY_SIZE - 3, SPRAY_SIZE - 3],
                       outline=(255, 255, 255, 255), width=4)
    if text:
        draw = ImageDraw.Draw(canvas)
        font = _font(24)
        box = draw.textbbox((0, 0), text, font=font)
        width = box[2] - box[0]
        x = (SPRAY_SIZE - width) // 2
        draw.text((x, SPRAY_SIZE - 38), text, font=font,
                  fill=(255, 255, 255, 255), stroke_width=2,
                  stroke_fill=(0, 0, 0, 255))
    destination = os.path.join(sprays_dir(), safe + '.png')
    canvas.save(destination, 'PNG')
    if os.path.getsize(destination) > MAX_SPRAY_BYTES:
        os.remove(destination)
        raise ValueError('El spray supera 512 KB y el juego no lo mostraria.')
    return destination


def _mips(image):
    current = image.convert('RGBA')
    mips = [current]
    while current.width > 1 or current.height > 1:
        current = current.resize((max(1, current.width // 2),
                                  max(1, current.height // 2)), Image.BOX)
        mips.append(current)
    return mips


def vtf_bytes(image, max_bytes=None, flags=0x2000):
    width, height = image.size
    if width <= 0 or height <= 0 or width & (width - 1) or height & (height - 1):
        raise ValueError('El VTF requiere dimensiones potencia de dos.')
    mips = _mips(image)
    sample = image.convert('RGB').resize((16, 16), Image.BOX).tobytes()
    reflectivity = tuple(sum(sample[channel::3]) / (256.0 * 255.0)
                         for channel in range(3))
    header = struct.pack(
        VTF_HEADER, b'VTF\0', 7, 2, 80, width, height, flags, 1, 0,
        *reflectivity, 1.0, 12, len(mips), 0xFFFFFFFF, 0, 0, 1)
    header = header.ljust(80, b'\0')
    chunks = [header]
    for mip in reversed(mips):
        chunks.append(mip.tobytes('raw', 'BGRA'))   # el VTF guarda la fila superior primero
    data = b''.join(chunks)
    if max_bytes and len(data) > max_bytes:
        raise ValueError('El VTF supera el tamano permitido (%d bytes).' % max_bytes)
    return data


def write_vtf(path, image, max_bytes=None):
    data = vtf_bytes(image, max_bytes)
    _atomic_write_bytes(path, data)
    return len(data)


def _game_running_safe(log):
    try:
        return l4d2_running()
    except GameStatusError as ex:
        log('[!] No se pudo comprobar si L4D2 esta abierto; no se instala: %s' % ex)
        return True


SPRAY_SCALE_FIX_ID = 'local_spray_scale_fix'


def _decal_texture(path, complete=False):
    from l4d2_vpk import _read_vpk_tree, _entries
    tree, data_start = _read_vpk_tree(path)
    if tree is None:
        return None
    for ext, directory, name, preload, archive, offset, length in _entries(tree):
        if (ext, directory, name) != (b'vtf', b'materials/decals', b'bloodstain_hand'):
            continue
        source = path if archive == 0x7fff else path.replace('_dir.vpk', '_%03d.vpk' % archive)
        try:
            with open(source, 'rb') as file:
                file.seek(offset + (data_start if archive == 0x7fff else 0))
                data = preload + file.read(length if complete else min(length, 80))
            return data if data[:4] == b'VTF\0' and len(data) >= 20 else None
        except OSError:
            return None
    return None


def _fix_spray_scale(l4d2, log=print):
    from l4d2_addonlist import read_entries
    from l4d2_core import currently_enabled, enable, _valid_addon_id
    addons = os.path.join(l4d2, 'left4dead2', 'addons')
    candidates = []
    for name, active in read_entries(l4d2).items():
        relative = name.replace('\\', '/')
        if (active == '1' and relative.lower().endswith('.vpk')
                and '..' not in relative.split('/') and not relative.startswith('/')
                and not re.match(r'^[A-Za-z]:', relative)):
            path = os.path.join(addons, *relative.split('/'))
            candidates.append(path)
    candidates.extend(os.path.join(l4d2, 'mods', aid, 'pak01_dir.vpk')
                      for aid in currently_enabled(l4d2)
                      if aid != SPRAY_SCALE_FIX_ID and _valid_addon_id(aid))
    for path in candidates:
        header = _decal_texture(path)
        if header and min(struct.unpack_from('<HH', header, 16)) < VALVE_SPRAY_SIZE:
            break
    else:
        return True
    stock = _decal_texture(os.path.join(l4d2, 'left4dead2', 'pak01_dir.vpk'), complete=True)
    if not stock or struct.unpack_from('<HH', stock, 16) != (VALVE_SPRAY_SIZE, VALVE_SPRAY_SIZE):
        log('[!] No se encontro la textura original de escala de los sprays.')
        return False
    from l4d2_menu import _pack_bytes
    source = os.path.join(_app_dir(), SPRAY_SCALE_FIX_ID + '.vpk')
    _atomic_write_bytes(source, _pack_bytes({'decals/bloodstain_hand.vtf': stock}))
    log('[*] Reparando la escala de sprays reducida por un addon.')
    return enable(l4d2, [{'id': SPRAY_SCALE_FIX_ID, 'path': source}], log)


@locked_installation
def install_spray(l4d2, name, log=print):
    if not l4d2 or _game_running_safe(log):
        log('[!] Cierra Left 4 Dead 2 antes de equipar un spray.')
        return False
    safe = _safe_name(name)
    library_vtf = os.path.join(sprays_dir(), safe + '.vtf')
    library_png = os.path.join(sprays_dir(), safe + '.png')
    if not os.path.isfile(library_vtf) and not os.path.isfile(library_png):
        log('[!] No existe el spray guardado: ' + safe)
        return False
    try:    # el VTF se prepara y valida entero antes de tocar el juego
        if os.path.isfile(library_vtf):
            vtf = _spray_vtf_bytes(library_vtf, VALVE_SPRAY_SIZE)
        else:
            with Image.open(library_png) as image:
                image.load()
                vtf = vtf_bytes(_fit_frame(image, VALVE_SPRAY_SIZE),
                                max_bytes=MAX_SPRAY_BYTES, flags=0x2200)
    except (OSError, ValueError) as ex:
        log('[!] No se pudo crear el VTF: %s' % ex)
        return False
    folder = custom_dir(l4d2)
    installed = _load_installed()
    mine = list(installed.get(_key(l4d2)) or [])
    new = [name for name in (safe + '.vtf', safe + '.vmt') if name not in mine]
    if any(os.path.exists(os.path.join(folder, name)) for name in new):
        log('[!] Ya existe %s.vtf en el juego y no es del loader; usa otro nombre.' % safe)
        return False
    registered = dict(installed)
    registered[_key(l4d2)] = mine + new
    if not _save_installed(registered):    # primero el registro: lo instalado siempre se puede quitar
        log('[!] No se pudo guardar el registro de sprays; el juego no se modifica.')
        return False

    def rollback():
        for filename in new:
            try:
                os.remove(os.path.join(folder, filename))
            except OSError:
                pass
        _prune(folder, os.path.join(l4d2, 'left4dead2'))
        _save_installed(installed)

    try:
        _atomic_write_bytes(os.path.join(folder, safe + '.vtf'), vtf)
        _atomic_write_text(os.path.join(folder, safe + '.vmt'),
                           VMT_BODY % ('vgui/logos/custom/' + safe))
    except OSError as ex:
        log('[!] No se pudo escribir el spray en el juego: %s' % ex)
        rollback()
        return False
    try:
        from l4d2_tools import set_values
        registered_cvar = set_values(
            l4d2, {'cl_logofile': 'materials\\vgui\\logos\\custom\\%s.vtf' % safe,
                   'cl_playerspraydisable': '0'}, log)
    except Exception as ex:
        log('[!] No se pudo registrar el spray en autoexec.cfg: %s' % ex)
        registered_cvar = False
    if not registered_cvar:
        rollback()
        return False
    try:
        if not _fix_spray_scale(l4d2, log):
            return False
    except (OSError, ValueError) as ex:
        log('[!] No se pudo reparar la escala del spray: %s' % ex)
        return False
    log('[OK] Spray equipado: %s (%d bytes)' % (safe, len(vtf)))
    return True


@locked_installation
def uninstall_spray(l4d2, log=print):
    if not l4d2:
        return False
    installed = _load_installed()
    names = installed.get(_key(l4d2))
    if not names:
        log('[*] No hay spray instalado por el loader.')
        return True
    if _game_running_safe(log):
        log('[!] Cierra Left 4 Dead 2 antes de quitar el spray.')
        return False
    for folder in (custom_dir(l4d2), _legacy_custom_dir(l4d2)):
        for filename in names:
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,48}\.(vtf|vmt)', str(filename)):
                continue
            path = os.path.join(folder, filename)
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError as ex:
                log('[!] No se pudo borrar %s: %s' % (filename, ex))
                return False
    _prune(custom_dir(l4d2), os.path.join(l4d2, 'left4dead2'))
    _prune(_legacy_custom_dir(l4d2), l4d2)
    try:
        from l4d2_tools import remove_keys
        if not remove_keys(l4d2, ['cl_logofile', 'cl_playerspraydisable'], log):
            return False
    except Exception as ex:
        log('[!] No se pudo quitar cl_logofile: %s' % ex)
        return False
    from l4d2_core import currently_enabled, disable
    if SPRAY_SCALE_FIX_ID in currently_enabled(l4d2) and not disable(l4d2, [SPRAY_SCALE_FIX_ID], log):
        return False
    installed.pop(_key(l4d2), None)
    if not _save_installed(installed):
        log('[!] No se pudo actualizar el registro de sprays.')
        return False
    log('[OK] Spray quitado del juego.')
    return True
