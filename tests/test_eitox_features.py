import io
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import eitox_cli
import l4d2_menu as menu
import l4d2_sprays as sprays
import l4d2_storage as storage
import l4d2_tools as tools
from l4d2_game import GameStatusError

BLOCK_BYTES = {13: 8, 14: 16, 15: 16}   # DXT1, DXT3, DXT5
PIXEL_BYTES = {0: 4, 12: 4}             # RGBA8888, BGRA8888


def level_bytes(fmt, width, height):
    if fmt in BLOCK_BYTES:
        return max(1, (width + 3) // 4) * max(1, (height + 3) // 4) * BLOCK_BYTES[fmt]
    return width * height * PIXEL_BYTES[fmt]


def make_vtf(path, width, height, fmt, frames=1, mips=1, minor=2, flags=0):
    """VTF escrito byte a byte segun la especificacion, sin usar el codigo del loader."""
    size = 80 if minor >= 2 else 64
    header = struct.pack('<4s3IHHIHH4x3f4xfIBiBBH', b'VTF\0', 7, minor, size, width,
                         height, flags, frames, 0, .5, .5, .5, 1.0, fmt, mips, -1, 0, 0,
                         1)[:size].ljust(size, b'\0')
    body = b''
    for level in range(mips - 1, -1, -1):      # de la mip mas pequena a la mayor
        chunk = level_bytes(fmt, max(1, width >> level), max(1, height >> level))
        for frame in range(frames):
            body += bytes([frame + 1]) * chunk  # un valor distinto por fotograma
    with open(path, 'wb') as file:
        file.write(header + body)
    return header + body


def decode_vtf(path, frame=0):
    """Mip mayor de un fotograma tal como la lee el motor: fila superior primero."""
    with open(path, 'rb') as file:
        data = file.read()
    width, height = struct.unpack_from('<HH', data, 16)
    frames = struct.unpack_from('<H', data, 24)[0]
    fmt = struct.unpack_from('<i', data, 52)[0]
    chunk = level_bytes(fmt, width, height)
    payload = data[-chunk * frames:][frame * chunk:(frame + 1) * chunk]
    if fmt in PIXEL_BYTES:
        return Image.frombuffer('RGBA', (width, height), payload, 'raw',
                                'BGRA' if fmt == 12 else 'RGBA', 0, 1)
    dds = (b'DDS ' + struct.pack('<7I44s', 124, 0x81007, height, width, len(payload),
                                 0, 0, bytes(44))
           + struct.pack('<2I4s5I', 32, 4, b'DXT1' if fmt == 13 else b'DXT5', 0, 0, 0, 0, 0)
           + struct.pack('<5I', 0x1000, 0, 0, 0, 0))
    return Image.open(io.BytesIO(dds + payload)).convert('RGBA')


def snapshot(root):
    """Archivos (con su contenido) y carpetas del juego; ignora los datos del loader."""
    found = {}
    for folder, dirs, files in os.walk(root):
        if folder == root:
            dirs[:] = [name for name in dirs if name != 'appdata']
        for name in dirs:
            found[os.path.relpath(os.path.join(folder, name), root) + '/'] = None
        for name in files:
            path = os.path.join(folder, name)
            with open(path, 'rb') as file:
                found[os.path.relpath(path, root)] = file.read()
    return found


def registry(path):
    try:
        with open(path, encoding='utf-8') as file:
            return json.load(file)
    except FileNotFoundError:
        return {}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.game = self.tmp.name
        self.cfg = os.path.join(self.game, 'left4dead2', 'cfg')
        os.makedirs(self.cfg)
        old = os.environ.get('LOCALAPPDATA')
        os.environ['LOCALAPPDATA'] = os.path.join(self.game, 'appdata')

        def restore():
            if old is None:
                os.environ.pop('LOCALAPPDATA', None)
            else:
                os.environ['LOCALAPPDATA'] = old

        self.addCleanup(restore)
        patcher = mock.patch('l4d2_sprays.l4d2_running', return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch('l4d2_tools.l4d2_running', return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.log = lambda message: None


class SprayTests(Fixture):
    def image(self):
        path = os.path.join(self.game, 'origen.png')
        Image.new('RGB', (512, 256), (40, 90, 160)).save(path)
        return path

    def test_spray_is_square_256_and_listed(self):
        path = sprays.create_spray(self.image(), 'Mi Spray', text='Hola', frame=True)
        with Image.open(path) as image:
            self.assertEqual(image.size, (256, 256))
            self.assertEqual(image.mode, 'RGBA')
        self.assertEqual([item['name'] for item in sprays.list_sprays()], ['Mi_Spray'])

    def test_install_writes_vtf_vmt_and_logofile(self):
        sprays.create_spray(self.image(), 'test')
        self.assertTrue(sprays.install_spray(self.game, 'test', self.log))
        # el motor solo monta left4dead2/: ahi tiene que quedar, no en la raiz del juego
        self.assertEqual(sprays.custom_dir(self.game), os.path.join(
            self.game, 'left4dead2', 'materials', 'vgui', 'logos', 'custom'))
        base = os.path.join(sprays.custom_dir(self.game), 'test')
        self.assertTrue(os.path.isfile(base + '.vtf'))
        self.assertTrue(os.path.isfile(base + '.vmt'))
        with open(base + '.vtf', 'rb') as file:
            header = file.read(80)
        self.assertEqual(header[:4], b'VTF\0')
        self.assertEqual(struct.unpack_from('<HH', header, 16), (128, 128))
        self.assertEqual(struct.unpack_from('<I', header, 12)[0], 80)
        self.assertTrue(os.path.getsize(base + '.vtf') < 512 * 1024)
        values = tools.read_values(self.game)
        self.assertEqual(values.get('cl_logofile'),
                         'materials\\vgui\\logos\\custom\\test.vtf')
        self.assertFalse(os.path.exists(os.path.join(self.game, 'materials')))

    def test_uninstall_removes_game_files_and_logofile(self):
        sprays.create_spray(self.image(), 'test')
        sprays.install_spray(self.game, 'test', self.log)
        self.assertTrue(sprays.uninstall_spray(self.game, self.log))
        self.assertFalse(os.path.exists(os.path.join(
            sprays.custom_dir(self.game), 'test.vtf')))
        self.assertNotIn('cl_logofile', tools.read_values(self.game))

    def test_jpg_is_accepted_and_installs_as_bgra_vtf(self):
        path = os.path.join(self.game, 'foto.jpg')
        Image.new('RGB', (300, 200), (200, 120, 40)).save(path, 'JPEG')
        sprays.create_spray(path, 'foto')
        self.assertTrue(sprays.install_spray(self.game, 'foto', self.log))
        installed = os.path.join(sprays.custom_dir(self.game), 'foto.vtf')
        with open(installed, 'rb') as file:
            self.assertEqual(struct.unpack_from('<i', file.read(64), 52)[0], 12)
        self.assertEqual(decode_vtf(installed).size, (128, 128))

    def test_every_installed_spray_stays_registered_and_removal_is_exact(self):
        autoexec = os.path.join(self.cfg, 'autoexec.cfg')
        with open(autoexec, 'w') as file:
            file.write('echo "mio"\n')
        for name in ('uno', 'dos'):
            sprays.create_spray(self.image(), name)
        before = snapshot(self.game)
        self.assertTrue(sprays.install_spray(self.game, 'uno', self.log))
        self.assertTrue(sprays.install_spray(self.game, 'dos', self.log))
        self.assertTrue(sprays.uninstall_spray(self.game, self.log))
        self.assertEqual(snapshot(self.game), before)
        self.assertEqual(registry(sprays.installed_path()), {})

    def test_uninstall_without_installed_spray_touches_nothing(self):
        before = snapshot(self.game)
        self.assertTrue(sprays.uninstall_spray(self.game, self.log))
        self.assertEqual(snapshot(self.game), before)
        self.assertFalse(os.path.exists(tools.state_path()))

    def test_failed_logofile_registration_rolls_the_files_back(self):
        sprays.create_spray(self.image(), 'test')
        before = snapshot(self.game)
        with mock.patch('l4d2_tools.set_values', return_value=False):
            self.assertFalse(sprays.install_spray(self.game, 'test', self.log))
        self.assertEqual(snapshot(self.game), before)
        self.assertEqual(registry(sprays.installed_path()), {})

    def test_install_does_not_overwrite_a_file_that_is_not_ours(self):
        sprays.create_spray(self.image(), 'test')
        foreign = os.path.join(sprays.custom_dir(self.game), 'test.vtf')
        os.makedirs(os.path.dirname(foreign))
        with open(foreign, 'wb') as file:
            file.write(b'de otro')
        before = snapshot(self.game)
        self.assertFalse(sprays.install_spray(self.game, 'test', self.log))
        self.assertEqual(snapshot(self.game), before)

    def test_uninstall_cleans_files_left_in_the_game_root_by_older_versions(self):
        legacy = os.path.join(self.game, 'materials', 'vgui', 'logos', 'custom')
        os.makedirs(legacy)
        for extension in ('vtf', 'vmt'):
            with open(os.path.join(legacy, 'rei.' + extension), 'wb') as file:
                file.write(b'x')
        with open(sprays.installed_path(), 'w', encoding='utf-8') as file:
            json.dump({os.path.abspath(self.game).lower(): ['rei.vtf', 'rei.vmt']}, file)
        self.assertTrue(sprays.uninstall_spray(self.game, self.log))
        self.assertFalse(os.path.exists(os.path.join(self.game, 'materials')))
        self.assertEqual(registry(sprays.installed_path()), {})


class SprayFormatTests(Fixture):
    def test_vtf_source_is_preserved_and_installed_at_valve_resolution(self):
        original = os.path.join(self.game, 'rei.vtf')
        Image.new('RGBA', (256, 256), (30, 60, 90, 255)).save(
            os.path.join(self.game, 'base.png'))
        sprays.write_vtf(original, Image.open(os.path.join(self.game, 'base.png')))
        with open(original, 'rb') as file:
            data = file.read()
        saved = sprays.create_spray(original, 'rei')
        self.assertTrue(saved.endswith('rei.vtf'))
        self.assertTrue(sprays.install_spray(self.game, 'rei', self.log))
        with open(saved, 'rb') as file:
            self.assertEqual(file.read(), data)
        installed = os.path.join(sprays.custom_dir(self.game), 'rei.vtf')
        self.assertEqual(decode_vtf(installed).size, (128, 128))
        self.assertEqual(decode_vtf(installed).getpixel((64, 64)), (30, 60, 90, 255))
        self.assertEqual([item['name'] for item in sprays.list_sprays()], ['rei'])

    def test_supported_vtf_variants_equip_at_valve_resolution(self):
        variants = [  # (version menor, formato, ancho, alto, fotogramas, mips)
            (0, 12, 64, 64, 1, 7),     # BGRA8888, VTF 7.0
            (1, 0, 128, 128, 1, 8),    # RGBA8888, VTF 7.1
            (2, 13, 256, 256, 3, 9),   # DXT1 de varios fotogramas, como rei.vtf
            (2, 15, 128, 128, 2, 8),   # DXT5 animado
            (2, 12, 256, 256, 1, 9),   # BGRA8888, VTF 7.2 con todas las mips
        ]
        for minor, fmt, width, height, frames, mips in variants:
            with self.subTest(minor=minor, fmt=fmt, frames=frames):
                source = os.path.join(self.game, 'fuente.vtf')
                data = make_vtf(source, width, height, fmt, frames, mips, minor)
                sprays.create_spray(source, 'ok')
                self.assertTrue(sprays.install_spray(self.game, 'ok', self.log))
                installed = os.path.join(sprays.custom_dir(self.game), 'ok.vtf')
                info = sprays.validate_vtf(installed)
                self.assertEqual((info['width'], info['height']), (128, 128))
                self.assertEqual(info['frames'], frames)
                if width == height == 128:
                    with open(installed, 'rb') as file:
                        self.assertEqual(file.read(), data)
                self.assertTrue(sprays.uninstall_spray(self.game, self.log))

    def test_unsupported_or_corrupt_vtf_is_rejected_with_a_clear_reason(self):
        def truncated(path):
            data = make_vtf(path, 256, 256, 13, 3, 9)
            with open(path, 'wb') as file:
                file.write(data[:-200])

        cases = [
            ('incompleto', truncated),
            ('DXT3', lambda path: make_vtf(path, 256, 256, 14)),
            ('7[.]5', lambda path: make_vtf(path, 256, 256, 13, minor=5)),
            ('cubemap', lambda path: make_vtf(path, 64, 64, 12, flags=0x4000)),
        ]
        for pattern, build in cases:
            with self.subTest(pattern=pattern):
                path = os.path.join(self.game, 'mal.vtf')
                build(path)
                with self.assertRaisesRegex(ValueError, '(?i)' + pattern):
                    sprays.create_spray(path, 'mal')
                self.assertEqual(sprays.list_sprays(), [])

    def test_low_res_decal_override_gets_a_native_scale_patch(self):
        from l4d2_core import currently_enabled
        content = os.path.join(self.game, 'left4dead2')
        workshop = os.path.join(content, 'addons', 'workshop')
        os.makedirs(workshop)
        stock = sprays.vtf_bytes(Image.new('RGBA', (128, 128), (100, 100, 100, 255)))
        reduced = sprays.vtf_bytes(Image.new('RGBA', (16, 16), (100, 100, 100, 255)))
        with open(os.path.join(content, 'pak01_dir.vpk'), 'wb') as file:
            file.write(menu._pack_bytes({'decals/bloodstain_hand.vtf': stock}))
        mod = menu._pack_bytes({'decals/bloodstain_hand.vtf': reduced})
        addon = os.path.join(workshop, '123.vpk')
        with open(addon, 'wb') as file:
            file.write(mod)
        with open(os.path.join(content, 'addonlist.txt'), 'w') as file:
            file.write('"AddonList"\n{\n"workshop\\123.vpk" "1"\n}\n')
        with open(os.path.join(content, 'gameinfo.txt'), 'w') as file:
            file.write('GameInfo\n{\nFileSystem\n{\nSearchPaths\n{\nGame left4dead2\n}\n}\n}\n')
        with mock.patch('l4d2_core.l4d2_running', return_value=False):
            self.assertTrue(sprays._fix_spray_scale(self.game, self.log))
        patch = os.path.join(self.game, 'mods', sprays.SPRAY_SCALE_FIX_ID, 'pak01_dir.vpk')
        self.assertEqual(sprays._decal_texture(patch, complete=True), stock)
        self.assertIn(sprays.SPRAY_SCALE_FIX_ID, currently_enabled(self.game))
        with open(addon, 'rb') as file:
            self.assertEqual(file.read(), mod)

    def test_spray_fills_the_default_square_without_transparent_margins(self):
        image = Image.new('RGBA', (300, 200), (0, 0, 0, 0))
        image.paste((255, 100, 10, 255), (30, 40, 270, 160))
        path = os.path.join(self.game, 'margin.png')
        image.save(path)
        saved = sprays.create_spray(path, 'full')
        with Image.open(saved) as result:
            self.assertEqual(result.getchannel('A').getextrema(), (255, 255))
        self.assertTrue(sprays.install_spray(self.game, 'full', self.log))
        installed = os.path.join(sprays.custom_dir(self.game), 'full.vtf')
        self.assertEqual(decode_vtf(installed).getchannel('A').getextrema(), (255, 255))

    def test_vtf_of_arbitrary_dimensions_is_adapted_for_game(self):
        for width, height, fmt, frames in [(1020, 1024, 13, 1),
                                          (512, 512, 12, 2),
                                          (73, 117, 0, 1), (1024, 1, 0, 1)]:
            with self.subTest(width=width, height=height, frames=frames):
                source = os.path.join(self.game, 'large.vtf')
                original = make_vtf(source, width, height, fmt, frames)
                saved = sprays.create_spray(source, 'large')
                info = sprays.validate_vtf(saved)
                self.assertEqual((info['width'], info['height']), (256, 256))
                self.assertEqual(info['frames'], frames)
                self.assertLessEqual(os.path.getsize(saved), sprays.MAX_SPRAY_BYTES)
                self.assertTrue(sprays.install_spray(self.game, 'large', self.log))
                with open(source, 'rb') as file:
                    self.assertEqual(file.read(), original)
                self.assertTrue(sprays.uninstall_spray(self.game, self.log))

    def test_single_mip_vtf_regenerated_with_full_chain(self):
        source = os.path.join(self.game, 'one_mip.vtf')
        make_vtf(source, 256, 256, 15)
        saved = sprays.create_spray(source, 'repaired')
        info = sprays.validate_vtf(saved)
        self.assertEqual(info['format'], 'BGRA8888')
        self.assertEqual(info['mips'], 9)
        self.assertLessEqual(os.path.getsize(saved), sprays.MAX_SPRAY_BYTES)
        self.assertTrue(sprays.install_spray(self.game, 'repaired', self.log))

    def test_existing_large_library_vtf_is_adapted_on_install(self):
        source = os.path.join(sprays.sprays_dir(), 'legacy.vtf')
        make_vtf(source, 1024, 512, 15, 9)
        self.assertTrue(sprays.install_spray(self.game, 'legacy', self.log))
        installed = os.path.join(sprays.custom_dir(self.game), 'legacy.vtf')
        info = sprays.validate_vtf(installed)
        self.assertEqual(info['frames'], 9)
        self.assertLessEqual(os.path.getsize(installed), sprays.MAX_SPRAY_BYTES)

    def test_invalid_vtf_is_rejected(self):
        bad = os.path.join(self.game, 'bad.vtf')
        with open(bad, 'wb') as file:
            file.write(b'no soy vtf' * 100)
        with self.assertRaises(ValueError):
            sprays.create_spray(bad, 'bad')

    def test_corrupt_library_vtf_is_not_installed_and_the_game_is_untouched(self):
        library = os.path.join(sprays.sprays_dir(), 'roto.vtf')
        data = make_vtf(library, 256, 256, 13, 3, 9)
        with open(library, 'wb') as file:
            file.write(data[:-200])
        before = snapshot(self.game)
        self.assertFalse(sprays.install_spray(self.game, 'roto', self.log))
        self.assertEqual(snapshot(self.game), before)
        self.assertEqual(registry(sprays.installed_path()), {})

    def test_gif_creates_animated_vtf(self):
        path = os.path.join(self.game, 'anim.gif')
        frames = [Image.new('RGBA', (200, 100), color)
                  for color in ((255, 0, 0, 255), (0, 255, 0, 255))]
        frames[0].save(path, save_all=True, append_images=frames[1:],
                       duration=200, loop=0)
        saved = sprays.create_spray(path, 'anim')
        with open(saved, 'rb') as file:
            data = file.read()
        self.assertEqual(data[:4], b'VTF\0')
        self.assertEqual(struct.unpack_from('<H', data, 24)[0], 2)
        self.assertLess(len(data), 512 * 1024)
        fmt = struct.unpack_from('<i', data, 52)[0]
        self.assertEqual(len(data), 80 + 2 * sum(level_bytes(fmt, 256 >> i, 256 >> i) for i in range(9)))

    def test_write_vtf_stores_the_top_row_first(self):
        image = Image.new('RGBA', (64, 64), (0, 0, 255, 255))
        image.paste((255, 0, 0, 255), (0, 0, 64, 32))        # mitad superior roja
        path = os.path.join(self.game, 'orientacion.vtf')
        sprays.write_vtf(path, image)
        decoded = decode_vtf(path)
        self.assertEqual(decoded.getpixel((10, 5)), (255, 0, 0, 255))
        self.assertEqual(decoded.getpixel((10, 60)), (0, 0, 255, 255))

    def test_animated_vtf_is_dxt5_with_alpha_and_stores_the_top_row_first(self):
        def frame(color):
            image = Image.new('RGBA', (256, 256), (0, 0, 0, 0))
            image.paste(color, (0, 0, 256, 128))             # arriba opaco, abajo transparente
            return image

        path = os.path.join(self.game, 'animado.vtf')
        sprays.write_animated_vtf(path, [frame((255, 0, 0, 255)), frame((0, 255, 0, 255))])
        with open(path, 'rb') as file:
            data = file.read()
        self.assertEqual(struct.unpack_from('<i', data, 52)[0], 15)
        self.assertEqual(len(data), 80 + 2 * sum(level_bytes(15, 256 >> i, 256 >> i) for i in range(9)))
        self.assertEqual(decode_vtf(path, 0).getpixel((20, 10)), (255, 0, 0, 255))
        self.assertEqual(decode_vtf(path, 1).getpixel((20, 10)), (0, 255, 0, 255))
        self.assertEqual(decode_vtf(path, 0).getpixel((20, 250))[3], 0)


class ToolsTests(Fixture):
    def setUp(self):
        super().setUp()
        self.autoexec = os.path.join(self.cfg, 'autoexec.cfg')
        with open(self.autoexec, 'w') as file:
            file.write('echo "comando externo"\ncl_crosshair_red 200\n')

    def test_apply_preserves_external_lines_and_restore_is_exact(self):
        before = open(self.autoexec, 'rb').read()
        settings = dict(tools.crosshair_settings((0, 200, 50), alpha=200, thickness=2))
        self.assertTrue(tools.set_values(self.game, settings, self.log))
        self.assertTrue(tools.set_binds(self.game, ['bind "t" "impulse 201"'], self.log))
        text = open(self.autoexec).read()
        self.assertIn('echo "comando externo"', text)
        self.assertIn('bind "t" "impulse 201"', text)
        self.assertEqual(tools.read_values(self.game).get('cl_crosshair_red'), '0')
        self.assertTrue(tools.restore(self.game, self.log))
        self.assertEqual(open(self.autoexec, 'rb').read(), before)

    def test_game_status_error_does_not_modify(self):
        before = open(self.autoexec, 'rb').read()
        with mock.patch('l4d2_tools.l4d2_running', side_effect=GameStatusError('sin /proc')):
            self.assertFalse(tools.set_binds(self.game, ['bind "t" "impulse 201"'], self.log))
        self.assertEqual(open(self.autoexec, 'rb').read(), before)

    def test_autoexec_presets_apply_and_restore(self):
        before = open(self.autoexec, 'rb').read()
        preset = tools.autoexec_preset('versus_comp')
        self.assertEqual(preset.get('cl_cmdrate'), '100')
        self.assertTrue(tools.set_values(self.game, preset, self.log))
        self.assertEqual(tools.read_values(self.game).get('cl_interp'), '0')
        self.assertTrue(tools.restore(self.game, self.log))
        self.assertEqual(open(self.autoexec, 'rb').read(), before)

    def test_delete_spray_removes_saved_files(self):
        path = os.path.join(self.game, 'origen.png')
        Image.new('RGB', (64, 64), (10, 20, 30)).save(path)
        sprays.create_spray(path, 'borrarme')
        self.assertEqual([item['name'] for item in sprays.list_sprays()], ['borrarme'])
        self.assertTrue(sprays.delete_spray('borrarme'))
        self.assertEqual(sprays.list_sprays(), [])


class GameFixture(Fixture):
    """Instalacion falsa con la disposicion real: todo cuelga de left4dead2/."""

    def setUp(self):
        super().setUp()
        self.content = os.path.join(self.game, 'left4dead2')
        self.media = os.path.join(self.content, 'media')
        self.console = os.path.join(self.content, 'materials', 'console')
        os.makedirs(self.media)
        with open(os.path.join(self.content, "gameinfo.txt"), "w") as file:
            file.write("GameInfo\n{\n FileSystem\n {\n SearchPaths\n {\n Game left4dead2\n }\n }\n}\n")
        for slot in menu.SLOTS:
            with open(os.path.join(self.media, 'l4d2_background%s.bik' % slot), 'wb') as file:
                file.write(('bik-%s|' % slot).encode() * 300)
        patcher = mock.patch('l4d2_menu.l4d2_running', return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def images(self):
        paths = []
        for index in range(2):
            path = os.path.join(self.game, 'menu%d.png' % index)
            Image.new('RGB', (800, 450), (20 + index * 80, 40, 120)).save(path)
            paths.append(path)
        return paths


class MenuTests(GameFixture):
    def test_install_uses_vtf_and_hides_videos(self):
        self.assertTrue(menu.install_backgrounds(self.game, self.images(), self.log))
        for slot in menu.SLOTS:
            for suffix, size in (('', (1024, 1024)), ('_widescreen', (1024, 512))):
                base = 'background%s%s' % (slot, suffix)
                vtf = os.path.join(self.console, base + '.vtf')
                self.assertEqual(decode_vtf(vtf).size, size)
                with open(os.path.join(self.console, base + '.vmt'), encoding='utf-8') as file:
                    vmt = file.read()
                self.assertIn('"$basetexture" "console/%s"' % base, vmt)
                for parameter in ('$vertexcolor', '$vertexalpha', '$no_fullbright',
                                  '$ignorez', '$nolod'):
                    self.assertIn(parameter, vmt)
            self.assertFalse(os.path.exists(os.path.join(
                self.media, 'l4d2_background%s.bik' % slot)))
        info = menu.status(self.game)
        self.assertTrue(info['installed'])
        self.assertTrue(menu._mounted(self.game))
        self.assertTrue(os.path.isfile(menu._pack_path(self.game)))
        self.assertEqual(info['videos_hidden'], 5)
        # el motor solo monta left4dead2/: nada debe quedar en la raiz del juego
        self.assertFalse(os.path.exists(os.path.join(self.game, 'materials')))
        self.assertFalse(os.path.exists(os.path.join(self.game, 'media')))

    def test_fit_fills_every_pixel_without_black_padding(self):
        source = os.path.join(self.game, 'portrait.png')
        Image.new('RGB', (200, 600), (255, 0, 0)).save(source)
        for size in ((1024, 512), (1024, 1024)):
            image = menu._fit(source, size)
            self.assertEqual(image.size, size)
            self.assertEqual(image.getpixel((0, 0)), (255, 0, 0, 255))
            self.assertEqual(image.getpixel((size[0] - 1, size[1] - 1)), (255, 0, 0, 255))

    def test_menu_fallback_and_repair_after_steam_restores_videos(self):
        self.assertTrue(menu.install_backgrounds(self.game, self.images(), self.log))
        materials = os.path.join(self.content, 'materials')
        exit_texture = os.path.join(materials, 'vgui', 'maps', 'background01_exit_widescreen.vtf')
        self.assertTrue(os.path.isfile(exit_texture))
        self.assertTrue(os.path.isfile(os.path.join(self.console, 'background_menu_widescreen.vtf')))
        video = 'l4d2_background01.bik'
        shutil.copyfile(os.path.join(menu.backup_dir(self.game), video), os.path.join(self.media, video))
        os.remove(exit_texture)
        self.assertTrue(menu.status(self.game)['needs_repair'])
        self.assertTrue(menu.repair_backgrounds(self.game, self.log))
        self.assertTrue(os.path.isfile(exit_texture))
        self.assertFalse(os.path.exists(os.path.join(self.media, video)))
        self.assertFalse(menu.status(self.game)['needs_repair'])
        self.assertTrue(menu.restore(self.game, self.log))
        self.assertTrue(os.path.isfile(os.path.join(self.media, video)))
        self.assertFalse(os.path.exists(exit_texture))

    def test_restore_returns_the_game_to_its_exact_original_state(self):
        images = self.images()
        before = snapshot(self.game)
        self.assertTrue(menu.install_backgrounds(self.game, images, self.log))
        self.assertEqual(menu.status(self.game)['videos_hidden'], 5)
        self.assertTrue(menu.restore(self.game, self.log))
        self.assertEqual(snapshot(self.game), before)
        self.assertFalse(menu.status(self.game)['installed'])
        self.assertEqual(registry(menu.state_path()), {})
        self.assertFalse(os.path.exists(menu.backup_dir(self.game)))

    def test_game_status_error_does_not_modify(self):
        images = self.images()
        before = snapshot(self.game)
        with mock.patch('l4d2_menu.l4d2_running', side_effect=GameStatusError('sin /proc')):
            self.assertFalse(menu.install_backgrounds(self.game, images, self.log))
        self.assertEqual(snapshot(self.game), before)

    def test_install_without_videos_leaves_a_consistent_state(self):
        shutil.rmtree(self.media)
        images = self.images()
        before = snapshot(self.game)
        self.assertTrue(menu.install_backgrounds(self.game, images, self.log))
        self.assertTrue(os.path.isfile(os.path.join(self.console, 'background01.vtf')))
        self.assertEqual(menu.status(self.game)['videos_hidden'], 0)
        self.assertTrue(menu.restore(self.game, self.log))
        self.assertEqual(snapshot(self.game), before)
        self.assertEqual(registry(menu.state_path()), {})

    def test_install_outside_a_game_folder_touches_nothing(self):
        images = self.images()
        shutil.rmtree(self.content)
        before = snapshot(self.game)
        self.assertFalse(menu.install_backgrounds(self.game, images, self.log))
        self.assertEqual(snapshot(self.game), before)
        self.assertEqual(registry(menu.state_path()), {})

    def test_unreadable_image_touches_nothing(self):
        good = self.images()[0]
        bad = os.path.join(self.game, 'roto.png')
        with open(bad, 'wb') as file:
            file.write(b'esto no es una imagen')
        before = snapshot(self.game)
        self.assertFalse(menu.install_backgrounds(self.game, [good, bad], self.log))
        self.assertEqual(snapshot(self.game), before)
        self.assertEqual(registry(menu.state_path()), {})

    def test_write_failure_midway_rolls_everything_back(self):
        images = self.images()
        before = snapshot(self.game)
        real = storage.atomic_write_bytes
        calls = []

        def flaky(path, data):
            calls.append(path)
            if len(calls) == 4:
                raise OSError(28, 'No space left on device')
            return real(path, data)

        with mock.patch('l4d2_storage.atomic_write_bytes', side_effect=flaky):
            self.assertFalse(menu.install_backgrounds(self.game, images, self.log))
        self.assertEqual(snapshot(self.game), before)
        self.assertEqual(registry(menu.state_path()), {})

    def test_failure_while_setting_videos_aside_puts_them_back(self):
        images = self.images()
        before = snapshot(self.game)
        real = os.remove
        failed = []

        def flaky(path, *args, **kwargs):
            if os.path.basename(path) == 'l4d2_background03.bik' and not failed:
                failed.append(path)
                raise PermissionError(13, 'Permission denied')
            return real(path, *args, **kwargs)

        with mock.patch('os.remove', side_effect=flaky):
            self.assertFalse(menu.install_backgrounds(self.game, images, self.log))
        self.assertEqual(snapshot(self.game), before)
        self.assertEqual(registry(menu.state_path()), {})

    def test_reinstalling_keeps_the_original_videos_recoverable(self):
        first, second = self.images()
        before = snapshot(self.game)
        self.assertTrue(menu.install_backgrounds(self.game, [first], self.log))
        self.assertTrue(menu.install_backgrounds(self.game, [second], self.log))
        self.assertEqual(menu.status(self.game)['videos_hidden'], 5)
        self.assertTrue(menu.restore(self.game, self.log))
        self.assertEqual(snapshot(self.game), before)

    def test_restore_cleans_files_left_in_the_game_root_by_older_versions(self):
        images = self.images()
        before = snapshot(self.game)
        legacy = os.path.join(self.game, 'materials', 'console')
        os.makedirs(legacy)
        created = []
        for slot in menu.SLOTS:
            for suffix in ('', '_widescreen'):
                for extension in ('vtf', 'vmt'):
                    name = 'background%s%s.%s' % (slot, suffix, extension)
                    with open(os.path.join(legacy, name), 'wb') as file:
                        file.write(b'x')
                    created.append(name)
        with open(menu.state_path(), 'w', encoding='utf-8') as file:
            json.dump({menu._game_key(self.game): {
                'created': created, 'moved': [], 'images': [os.path.basename(images[0])]}}, file)
        self.assertTrue(menu.restore(self.game, self.log))
        self.assertEqual(snapshot(self.game), before)
        self.assertEqual(registry(menu.state_path()), {})

    def test_restore_reports_a_missing_backup_and_still_cleans_up(self):
        menu.install_backgrounds(self.game, self.images(), self.log)
        shutil.rmtree(menu.backup_dir(self.game))
        messages = []
        self.assertFalse(menu.restore(self.game, messages.append))
        self.assertTrue(any('l4d2_background01.bik' in message for message in messages))
        self.assertFalse(os.path.exists(os.path.join(self.console, 'background01.vtf')))
        self.assertEqual(registry(menu.state_path()), {})

    def test_restore_does_not_put_back_a_corrupt_backup(self):
        menu.install_backgrounds(self.game, self.images(), self.log)
        with open(os.path.join(menu.backup_dir(self.game), 'l4d2_background02.bik'), 'wb') as file:
            file.write(b'corrupto')
        self.assertFalse(menu.restore(self.game, self.log))
        self.assertFalse(os.path.exists(os.path.join(self.media, 'l4d2_background02.bik')))
        self.assertTrue(os.path.isfile(os.path.join(self.media, 'l4d2_background01.bik')))


class RestoreAllTests(GameFixture):
    def setUp(self):
        super().setUp()
        patcher = mock.patch('l4d2_core.l4d2_running', return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        with open(os.path.join(self.cfg, 'autoexec.cfg'), 'w') as file:
            file.write('echo "mio"\n')
        self.images_ = self.images()
        sprays.create_spray(self.images_[0], 'test')
        self.before = snapshot(self.game)
        self.assertTrue(menu.install_backgrounds(self.game, self.images_, self.log))
        self.assertTrue(sprays.install_spray(self.game, 'test', self.log))
        self.assertTrue(tools.set_values(self.game, {'cl_crosshair_red': '0'}, self.log))

    def test_restore_all_undoes_menu_spray_and_autoexec(self):
        import main as app
        self.assertTrue(app.restore_all_changes(self.game, self.log))
        self.assertEqual(snapshot(self.game), self.before)

    def test_restore_all_keeps_going_when_one_step_fails(self):
        import main as app
        with mock.patch.object(app.core, 'restore', side_effect=RuntimeError('boom')):
            self.assertFalse(app.restore_all_changes(self.game, self.log))
        self.assertEqual(snapshot(self.game), self.before)


class CliTests(unittest.TestCase):
    def test_detect_reports_path(self):
        with mock.patch.object(eitox_cli.core, 'find_l4d2', return_value='/tmp/juego'), \
                mock.patch.object(eitox_cli.core, 'resolve_l4d2_path',
                                  side_effect=lambda path: path):
            self.assertEqual(eitox_cli.cmd_detect(None), 0)

    def test_library_lists_addons(self):
        addon = {'id': '123', 'title': 'Clear HUD', 'size': 1024,
                 'is_vscript': False}
        with mock.patch.object(eitox_cli.core, 'find_l4d2', return_value='/tmp/juego'), \
                mock.patch.object(eitox_cli.core, 'resolve_l4d2_path',
                                  side_effect=lambda path: path), \
                mock.patch.object(eitox_cli.core, 'list_addons',
                                  return_value=[addon]):
            self.assertEqual(eitox_cli.cmd_library(None), 0)


if __name__ == '__main__':
    unittest.main()
