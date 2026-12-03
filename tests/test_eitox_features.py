import os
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
import l4d2_tools as tools
from l4d2_game import GameStatusError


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
        base = os.path.join(sprays.custom_dir(self.game), 'test')
        self.assertTrue(os.path.isfile(base + '.vtf'))
        self.assertTrue(os.path.isfile(base + '.vmt'))
        with open(base + '.vtf', 'rb') as file:
            header = file.read(80)
        self.assertEqual(header[:4], b'VTF\0')
        self.assertEqual(struct.unpack_from('<HH', header, 16), (256, 256))
        self.assertEqual(struct.unpack_from('<I', header, 12)[0], 80)
        self.assertTrue(os.path.getsize(base + '.vtf') < 512 * 1024)
        values = tools.read_values(self.game)
        self.assertEqual(values.get('cl_logofile'),
                         'materials\\vgui\\logos\\custom\\test.vtf')

    def test_uninstall_removes_game_files_and_logofile(self):
        sprays.create_spray(self.image(), 'test')
        sprays.install_spray(self.game, 'test', self.log)
        self.assertTrue(sprays.uninstall_spray(self.game, self.log))
        self.assertFalse(os.path.exists(os.path.join(
            sprays.custom_dir(self.game), 'test.vtf')))
        self.assertNotIn('cl_logofile', tools.read_values(self.game))


class SprayFormatTests(Fixture):
    def test_vtf_source_is_copied_and_installed_unchanged(self):
        original = os.path.join(self.game, 'rei.vtf')
        Image.new('RGBA', (256, 256), (30, 60, 90, 255)).save(
            os.path.join(self.game, 'base.png'))
        sprays.write_vtf(original, Image.open(os.path.join(self.game, 'base.png')))
        with open(original, 'rb') as file:
            data = file.read()
        saved = sprays.create_spray(original, 'rei')
        self.assertTrue(saved.endswith('rei.vtf'))
        self.assertTrue(sprays.install_spray(self.game, 'rei', self.log))
        with open(os.path.join(sprays.custom_dir(self.game), 'rei.vtf'), 'rb') as file:
            self.assertEqual(file.read(), data)
        self.assertEqual([item['name'] for item in sprays.list_sprays()], ['rei'])

    def test_invalid_vtf_is_rejected(self):
        bad = os.path.join(self.game, 'bad.vtf')
        with open(bad, 'wb') as file:
            file.write(b'no soy vtf' * 100)
        with self.assertRaises(ValueError):
            sprays.create_spray(bad, 'bad')

    def test_gif_creates_animated_vtf(self):
        path = os.path.join(self.game, 'anim.gif')
        frames = [Image.new('RGBA', (200, 100), color)
                  for color in ((255, 0, 0, 255), (0, 255, 0, 255))]
        frames[0].save(path, save_all=True, append_images=frames[1:],
                       duration=200, loop=0)
        saved = sprays.create_spray(path, 'anim')
        with open(saved, 'rb') as file:
            header = file.read(80)
        self.assertEqual(header[:4], b'VTF\0')
        self.assertEqual(struct.unpack_from('<H', header, 24)[0], 2)
        self.assertLess(os.path.getsize(saved), 512 * 1024)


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


class MenuTests(Fixture):
    def setUp(self):
        super().setUp()
        self.media = os.path.join(self.game, 'media')
        os.makedirs(self.media, exist_ok=True)
        self.console = os.path.join(self.game, 'materials', 'console')
        for slot in menu.SLOTS:
            with open(os.path.join(self.media,
                                   'l4d2_background%s.bik' % slot), 'wb') as file:
                file.write(b'fake bik')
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

    def test_install_uses_vtf_and_hides_videos(self):
        self.assertTrue(menu.install_backgrounds(
            self.game, self.images(), self.log))
        for slot in menu.SLOTS:
            for suffix in ('', '_widescreen'):
                base = 'background%s%s' % (slot, suffix)
                self.assertTrue(os.path.isfile(
                    os.path.join(self.console, base + '.vtf')))
                self.assertTrue(os.path.isfile(
                    os.path.join(self.console, base + '.vmt')))
            self.assertFalse(os.path.exists(os.path.join(
                self.media, 'l4d2_background%s.bik' % slot)))
        info = menu.status(self.game)
        self.assertTrue(info['installed'])
        self.assertEqual(info['videos_hidden'], 5)

    def test_restore_brings_videos_back(self):
        menu.install_backgrounds(self.game, self.images(), self.log)
        self.assertTrue(menu.restore(self.game, self.log))
        for slot in menu.SLOTS:
            self.assertTrue(os.path.isfile(os.path.join(
                self.media, 'l4d2_background%s.bik' % slot)))
            self.assertFalse(os.path.exists(os.path.join(
                self.console, 'background%s.vtf' % slot)))
        self.assertFalse(menu.status(self.game)['installed'])

    def test_game_status_error_does_not_modify(self):
        before = sorted(os.listdir(self.media))
        with mock.patch('l4d2_menu.l4d2_running', side_effect=GameStatusError('sin /proc')):
            self.assertFalse(menu.install_backgrounds(
                self.game, self.images(), self.log))
        self.assertEqual(sorted(os.listdir(self.media)), before)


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
