import hashlib
import io
import json
import os
import re
import shutil
import struct
import tempfile

from PIL import Image, ImageDraw, ImageFont, ImageOps

from l4d2_game import GameStatusError, l4d2_running
from l4d2_locking import installation_lock
from l4d2_storage import _app_dir, _atomic_write_bytes, _atomic_write_text, load_json

SPRAY_SIZE = 256
MAX_SPRAY_BYTES = 512 * 1024
MAX_GIF_FRAMES = 8
VTF_HEADER = '<4s2IIHHIHH4x3f4xfIBIBBH'
DXT1, DXT5 = 13, 15
CUSTOM_REL = os.path.join("materials", "vgui", "logos", "custom")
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


def validate_vtf(path):
    if os.path.getsize(path) > MAX_SPRAY_BYTES:
        raise ValueError('El VTF supera 512 KB y el juego no lo mostraria.')
    with open(path, 'rb') as file:
        header = file.read(80)
    if len(header) < 80 or header[:4] != b'VTF\0':
        raise ValueError('El archivo no es un VTF valido.')
    major, minor, size = struct.unpack_from('<III', header, 4)
    width, height = struct.unpack_from('<HH', header, 16)
    if major != 7 or size < 64 or not width or not height or \
            width & (width - 1) or height & (height - 1):
        raise ValueError('El VTF no es compatible con L4D2.')
    frames = struct.unpack_from('<H', header, 24)[0] or 1
    return {'width': width, 'height': height, 'frames': frames,
            'version': (major, minor)}


def _flip_blocks(data, width, block_bytes):
    row = (width // 4) * block_bytes
    if not row:
        return data
    return b''.join(data[i:i + row] for i in range(len(data) - row, -1, -row))


def write_animated_vtf(path, frames):
    if not frames or len(frames) > MAX_GIF_FRAMES:
        raise ValueError('El GIF debe tener entre 1 y %d fotogramas.'
                         % MAX_GIF_FRAMES)
    images = []
    for frame in frames[:MAX_GIF_FRAMES]:
        image = frame.convert('RGBA')
        if image.size != (SPRAY_SIZE, SPRAY_SIZE):
            image = ImageOps.contain(image, (SPRAY_SIZE, SPRAY_SIZE), Image.LANCZOS)
            canvas = Image.new('RGBA', (SPRAY_SIZE, SPRAY_SIZE), (0, 0, 0, 0))
            canvas.alpha_composite(image, ((SPRAY_SIZE - image.width) // 2,
                                           (SPRAY_SIZE - image.height) // 2))
            image = canvas
        images.append(image)
    has_alpha = any(image.getextrema()[3][0] < 255 for image in images)
    fmt = DXT5 if has_alpha else DXT1
    block_bytes = 16 if fmt == DXT5 else 8
    sample = images[0].convert('RGB').resize((16, 16), Image.BOX).tobytes()
    reflectivity = tuple(sum(sample[channel::3]) / (256.0 * 255.0)
                         for channel in range(3))
    header = struct.pack(
        VTF_HEADER, b'VTF\0', 7, 2, 80, SPRAY_SIZE, SPRAY_SIZE,
        0x2000 if has_alpha else 0, len(images), 0,
        *reflectivity, 1.0, fmt, 1, 0xFFFFFFFF, 0, 0, 1).ljust(80, b'\0')
    parts = [header]
    for image in images:
        buffer = io.BytesIO()
        image.save(buffer, 'DDS', pixel_format='DXT5' if has_alpha else 'DXT1')
        parts.append(_flip_blocks(buffer.getvalue()[128:], SPRAY_SIZE, block_bytes))
    data = b''.join(parts)
    if len(data) > MAX_SPRAY_BYTES:
        raise ValueError('El spray animado supera 512 KB; usa menos fotogramas.')
    _atomic_write_bytes(path, data)
    return {'path': path, 'frames': len(images), 'size': len(data)}


def create_spray(source, name, remove_background=False, text="", frame=False,
                 background=(0, 0, 0, 0)):
    if not os.path.isfile(source):
        raise ValueError('No se encontro la imagen de origen.')
    safe = _safe_name(name)
    if not SAFE_NAME.fullmatch(safe):
        raise ValueError('Nombre de spray invalido.')
    extension = os.path.splitext(source)[1].lower()
    if extension == '.vtf':
        validate_vtf(source)
        destination = os.path.join(sprays_dir(), safe + '.vtf')
        shutil.copyfile(source, destination)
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
        image = ImageOps.contain(original.convert('RGBA'), (SPRAY_SIZE, SPRAY_SIZE),
                                 Image.LANCZOS)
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


def write_vtf(path, image, max_bytes=None):
    width, height = image.size
    if width <= 0 or height <= 0 or width & (width - 1) or height & (height - 1):
        raise ValueError('El VTF requiere dimensiones potencia de dos.')
    mips = _mips(image)
    sample = image.convert('RGB').resize((16, 16), Image.BOX).tobytes()
    reflectivity = tuple(sum(sample[channel::3]) / (256.0 * 255.0)
                         for channel in range(3))
    header = struct.pack(
        VTF_HEADER, b'VTF\0', 7, 2, 80, width, height, 0x2000, 1, 0,
        *reflectivity, 1.0, 12, len(mips), 0xFFFFFFFF, 0, 0, 1)
    header = header.ljust(80, b'\0')
    chunks = [header]
    for mip in reversed(mips):
        chunks.append(mip.transpose(Image.FLIP_TOP_BOTTOM).tobytes('raw', 'BGRA'))
    data = b''.join(chunks)
    if max_bytes and len(data) > max_bytes:
        raise ValueError('El VTF supera el tamano permitido (%d bytes).' % max_bytes)
    _atomic_write_bytes(path, data)
    return len(data)


def _game_running_safe(log):
    try:
        return l4d2_running()
    except GameStatusError as ex:
        log('[!] No se pudo comprobar si L4D2 esta abierto; no se instala: %s' % ex)
        return True


def install_spray(l4d2, name, log=print):
    if not l4d2 or _game_running_safe(log):
        log('[!] Cierra Left 4 Dead 2 antes de equipar un spray.')
        return False
    safe = _safe_name(name)
    library_vtf = os.path.join(sprays_dir(), safe + '.vtf')
    library_png = os.path.join(sprays_dir(), safe + '.png')
    source = library_vtf if os.path.isfile(library_vtf) else library_png
    if not os.path.isfile(source):
        log('[!] No existe el spray guardado: ' + safe)
        return False
    vtf_path = os.path.join(custom_dir(l4d2), safe + '.vtf')
    vmt_path = os.path.join(custom_dir(l4d2), safe + '.vmt')
    os.makedirs(os.path.dirname(vtf_path), exist_ok=True)
    try:
        if os.path.isfile(library_vtf):
            validate_vtf(library_vtf)
            shutil.copyfile(library_vtf, vtf_path)
            size = os.path.getsize(vtf_path)
        else:
            with Image.open(source) as image:
                image.load()
                size = write_vtf(vtf_path, image, max_bytes=MAX_SPRAY_BYTES)
    except (OSError, ValueError) as ex:
        log('[!] No se pudo crear el VTF: %s' % ex)
        return False
    vmt = VMT_BODY % ('vgui/logos/custom/' + safe)
    try:
        _atomic_write_text(vmt_path, vmt)
    except OSError as ex:
        log('[!] No se pudo crear el VMT: %s' % ex)
        return False
    try:
        from l4d2_tools import set_values
        if not set_values(l4d2, {'cl_logofile': 'materials\\vgui\\logos\\custom\\%s.vtf' % safe}, log):
            return False
    except Exception as ex:
        log('[!] No se pudo registrar el spray en autoexec.cfg: %s' % ex)
        return False
    installed = _load_installed()
    installed[os.path.abspath(l4d2).lower()] = [safe + '.vtf', safe + '.vmt']
    if not _save_installed(installed):
        log('[!] El spray esta instalado pero no se pudo registrar para desinstalarlo.')
        return False
    log('[OK] Spray equipado: %s (%d bytes)' % (safe, size))
    return True


def uninstall_spray(l4d2, log=print):
    if not l4d2:
        return False
    installed = _load_installed()
    key = os.path.abspath(l4d2).lower()
    names = installed.pop(key, None)
    if not names and _game_running_safe(log):
        log('[!] Cierra Left 4 Dead 2 antes de quitar el spray.')
        return False
    target = custom_dir(l4d2)
    for filename in names or []:
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,48}\.(vtf|vmt)', str(filename)):
            continue
        path = os.path.join(target, filename)
        try:
            if os.path.isfile(path):
                os.remove(path)
        except OSError as ex:
            log('[!] No se pudo borrar %s: %s' % (filename, ex))
            return False
    try:
        from l4d2_tools import remove_keys
        if not remove_keys(l4d2, ['cl_logofile'], log):
            return False
    except Exception as ex:
        log('[!] No se pudo quitar cl_logofile: %s' % ex)
        return False
    if not _save_installed(installed):
        log('[!] No se pudo actualizar el registro de sprays.')
        return False
    log('[OK] Spray quitado del juego.')
    return True
