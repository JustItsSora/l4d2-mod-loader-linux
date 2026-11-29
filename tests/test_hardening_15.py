import os
import struct
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import l4d2_addonlist as addonlist
import l4d2_core as core
import l4d2_glows as glows
import l4d2_migrations as migrations
import l4d2_updater as updater
import l4d2_workshop as workshop
from l4d2_game import GameStatusError

GAMEINFO = 'GameInfo\n{\n FileSystem\n {\n  SearchPaths\n  {\n   Game left4dead2\n  }\n }\n}\n'


def make_vpk(entries):
    tree = b''
    for extension, directory, name, data in entries:
        tree += extension.encode() + b'\0' + directory.encode() + b'\0'
        tree += name.encode() + b'\0'
        tree += struct.pack('<IHHIIH', 0, 0, 0x7fff, 0, len(data), 0xffff)
        tree += b'\0\0'
    body = b''.join(data for _, _, _, data in entries)
    return struct.pack('<III', 0x55AA1234, 1, len(tree)) + tree + body


class GameFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.game = self.tmp.name
        self.l4d2 = os.path.join(self.game, "left4dead2")
        os.makedirs(os.path.join(self.l4d2, "addons", "workshop"))
        with open(os.path.join(self.l4d2, "gameinfo.txt"), "w") as file:
            file.write(GAMEINFO)
        with open(os.path.join(self.l4d2, "addonlist.txt"), "w") as file:
            file.write('"AddonList"\n{\n\t"workshop\\111.vpk"\t\t"1"\n}\n')
        old = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = os.path.join(self.game, "appdata")

        def restore_env():
            if old is None:
                os.environ.pop("LOCALAPPDATA", None)
            else:
                os.environ["LOCALAPPDATA"] = old

        self.addCleanup(restore_env)
        patcher = mock.patch.object(core, "l4d2_running", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.log = lambda message: None

    def addon(self, aid):
        path = os.path.join(self.l4d2, "addons", "workshop", aid + ".vpk")
        with open(path, "wb") as file:
            file.write(make_vpk([("txt", " ", "addoninfo", aid.encode())]))
        return {"id": aid, "path": path, "size": os.path.getsize(path)}


class AddonlistRestoreTests(GameFixture):
    def test_restore_reverts_addonlist_after_apply_pack(self):
        self.addon("111")
        pack = {"id": "local_pack", "path": self.addon("999")["path"], "title": "Pack"}
        self.assertTrue(core.apply_pack(self.game, pack, ["111"], self.log))
        self.assertEqual(addonlist.pending_changes(self.game),
                         {"workshop\\111.vpk": "1"})
        self.assertTrue(core.restore(self.game, log=self.log))
        with open(addonlist.addonlist_path(self.game)) as file:
            self.assertIn('"workshop\\111.vpk"\t\t"1"', file.read())
        self.assertEqual(addonlist.pending_changes(self.game), {})

    def test_restore_entries_keeps_state_when_write_fails(self):
        addonlist.disable_workshop(self.game, ["111"], self.log)
        with mock.patch.object(addonlist, "set_entry_values", return_value={}):
            self.assertFalse(addonlist.restore_entries(self.game, self.log))
        self.assertEqual(addonlist.pending_changes(self.game),
                         {"workshop\\111.vpk": "1"})

    def test_disable_workshop_does_not_touch_file_if_state_cannot_be_saved(self):
        before = open(addonlist.addonlist_path(self.game)).read()
        with mock.patch.object(addonlist, "_save_state", return_value=False):
            with self.assertRaises(OSError):
                addonlist.disable_workshop(self.game, ["111"], self.log)
        self.assertEqual(open(addonlist.addonlist_path(self.game)).read(), before)


class HardeningTests(unittest.TestCase):
    def test_marker_with_invalid_utf8_is_treated_as_unverified(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["LOCALAPPDATA"] = os.path.join(tmp, "appdata")
            d = os.path.join(tmp, "mods", "123")
            os.makedirs(d)
            with open(os.path.join(d, core.MANAGED_MARKER), "wb") as file:
                file.write(b"\xff\xfe{invalid}")
            self.assertIsNone(core._marker_record(tmp, "123"))

    def test_corrupt_aliases_do_not_break_addon_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "bad.json"), "w") as file:
                file.write("{not json")
            addon = {"id": "123"}
            with mock.patch.object(migrations, "_path",
                                   return_value=os.path.join(tmp, "bad.json")):
                self.assertEqual(migrations.apply_aliases(tmp, [addon]),
                                 [{"id": "123", "_canonical_id": "123"}])

    def test_glows_detected_with_only_cfg_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = os.path.join(tmp, "left4dead2", "cfg")
            os.makedirs(cfg_dir)
            with open(os.path.join(cfg_dir, glows.CFG_NAME), "w") as file:
                file.write("alias x\n")
            os.environ["LOCALAPPDATA"] = os.path.join(tmp, "appdata")
            self.assertTrue(glows.is_applied(tmp))

    def test_gameinfo_strip_is_case_insensitive(self):
        data = b'Game\t\t\tmods\\ABC // L4D2ModLoader\nGame left4dead2\n'
        result = core._strip_managed_gameinfo(
            data, {"abc": {"tagged_entry": True}})
        self.assertEqual(result, b'Game left4dead2\n')

    def test_workshop_cache_path_rejects_traversal(self):
        self.assertIsNone(
            workshop.cached_image_path("../etc/passwd", "https://x/a.jpg"))
        self.assertIsNone(workshop.cached_image_path("123", ""))

    def test_game_status_error_is_converted_to_safe_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            l4d2 = os.path.join(tmp, "left4dead2")
            os.makedirs(l4d2)
            with open(os.path.join(l4d2, "gameinfo.txt"), "w") as file:
                file.write(GAMEINFO)
            with mock.patch.object(core, "l4d2_running",
                                   side_effect=GameStatusError("sin /proc")):
                self.assertFalse(core.enable(tmp, [
                    {"id": "123", "path": os.path.join(tmp, "x.vpk")}],
                    log=lambda message: None))


class UpdaterHardeningTests(unittest.TestCase):
    def make_zip(self, path, entries):
        with zipfile.ZipFile(path, "w") as archive:
            for name, content in entries:
                archive.writestr(name, content)

    def test_update_aborts_without_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = os.path.join(tmp, "app")
            os.makedirs(app)
            with open(os.path.join(app, "main.py"), "w") as file:
                file.write("viejo")
            archive = os.path.join(tmp, "u.zip")
            self.make_zip(archive, [("src/main.py", "nuevo")])
            with mock.patch.object(updater, "backup_current", return_value=None):
                with self.assertRaises(updater.UpdateError):
                    updater.apply_update(archive, app)
            self.assertEqual(open(os.path.join(app, "main.py")).read(), "viejo")

    def test_partial_copy_is_rolled_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = os.path.join(tmp, "app")
            os.makedirs(app)
            with open(os.path.join(app, "main.py"), "w") as file:
                file.write("viejo")
            archive = os.path.join(tmp, "u.zip")
            self.make_zip(archive, [("src/main.py", "nuevo"),
                                    ("src/new.py", "nuevo")])
            original_copy = updater._copy_tree
            calls = []

            def flaky(source, target, skip_names=()):
                calls.append(1)
                if len(calls) == 1:
                    with open(os.path.join(target, "main.py"), "w") as file:
                        file.write("nuevo")
                    with open(os.path.join(target, "new.py"), "w") as file:
                        file.write("nuevo")
                    raise OSError("disco lleno")
                return original_copy(source, target, skip_names)

            with mock.patch.object(updater, "_copy_tree", side_effect=flaky):
                with self.assertRaises(updater.UpdateError):
                    updater.apply_update(archive, app)
            self.assertEqual(open(os.path.join(app, "main.py")).read(), "viejo")
            self.assertFalse(os.path.exists(os.path.join(app, "new.py")))


if __name__ == "__main__":
    unittest.main()
