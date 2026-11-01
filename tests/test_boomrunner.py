import io
import os
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import boomrunner
from boomrunner import Boomrunner, classify, scan
from winebundle_config import ConfigError


def wad(path, kind=b"IWAD", size=64):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(kind + struct.pack("<ii", 0, 12) + b"\0" * size)
    return path


def pak(path, names):
    path.parent.mkdir(parents=True, exist_ok=True)
    directory = b"".join(name.encode().ljust(56, b"\0") + struct.pack("<ii", 12, 0)
                         for name in names)
    path.write_bytes(b"PACK" + struct.pack("<ii", 12, len(directory)) + directory)
    return path


def pk3(path, names):
    path.parent.mkdir(parents=True, exist_ok=True)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names:
            archive.writestr(name, "x")
    path.write_bytes(buffer.getvalue())
    return path


def grp(path, size=1024):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"KenSilverman" + b"\0" * size)
    return path


QUAKE_PAK0 = ["progs.dat", "gfx/palette.lmp", "maps/start.bsp", "maps/e1m1.bsp"]
QUAKE_PAK1 = ["maps/e2m1.bsp", "progs/player.mdl"]
HIPNOTIC = ["progs.dat", "maps/hip1m1.bsp"]
ROGUE = ["progs.dat", "maps/r1m1.bsp"]
QUAKE2 = ["pics/colormap.pcx", "maps/base1.bsp", "textures/e1u1/floor.wal"]
XATRIX = ["pics/x.pcx", "maps/xcompnd1.bsp"]


class RecognitionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_recognises_each_game_by_contents_not_only_names(self):
        wad(self.folder / "app/doom2.wad")
        wad(self.folder / "app/DOOM.WAD")
        wad(self.folder / "app/master/wads/ATTACK.WAD", b"PWAD")
        pak(self.folder / "Quake/ID1/PAK0.PAK", QUAKE_PAK0)
        pak(self.folder / "Quake/id1/pak1.pak", QUAKE_PAK1)
        pak(self.folder / "Quake/Hipnotic/pak0.pak", HIPNOTIC)
        pak(self.folder / "Quake2/baseq2/pak0.pak", QUAKE2)
        pak(self.folder / "Quake2/rogue/pak0.pak", ["pics/a.pcx", "maps/rmine1.bsp"])
        pk3(self.folder / "q3/baseq3/pak0.pk3", ["maps/q3dm1.bsp"])
        grp(self.folder / "duke/Duke3D.grp")
        (self.folder / "duke/readme.txt").write_text("hi")
        found = scan(self.folder)
        self.assertEqual(sorted(found["doom"]), ["DOOM.WAD", "DOOM2.WAD"])
        self.assertEqual(sorted(found["quake"]), ["hipnotic/pak0.pak", "id1/pak0.pak", "id1/pak1.pak"])
        self.assertEqual(sorted(found["quake2"]), ["baseq2/pak0.pak", "rogue/pak0.pak"])
        self.assertEqual(sorted(found["quake3"]), ["baseq3/pak0.pk3"])
        self.assertEqual(sorted(found["duke3d"]), ["DUKE3D.GRP"])

    def test_loose_paks_are_placed_by_their_contents(self):
        self.assertEqual(classify(pak(self.folder / "pak0.pak", HIPNOTIC), "pak0.pak"),
                         ("quake", "hipnotic/pak0.pak"))
        self.assertEqual(classify(pak(self.folder / "x/pak0.pak", XATRIX), "x/pak0.pak"),
                         ("quake2", "xatrix/pak0.pak"))
        self.assertEqual(classify(pk3(self.folder / "pak0.pk3", ["maps/mpteam1.bsp"]), "pak0.pk3"),
                         ("quake3", "missionpack/pak0.pk3"))

    def test_fakes_and_mods_are_ignored(self):
        (self.folder / "DOOM2.WAD").write_text("not a wad")
        (self.folder / "pak0.pak").write_text("nope")
        pak(self.folder / "id1/pak2.pak", QUAKE_PAK0)
        wad(self.folder / "brutal.wad", b"PWAD")
        (self.folder / "DUKE3D.GRP").write_text("nope")
        self.assertEqual(scan(self.folder), {})

    def test_original_files_win_over_rerelease_copies_and_music_follows_its_game(self):
        original = pak(self.folder / "Id1/PAK0.PAK", QUAKE_PAK0)
        pak(self.folder / "rerelease/id1/pak0.pak", QUAKE_PAK0)
        (self.folder / "music").mkdir()
        (self.folder / "music/Track02.ogg").write_text("ogg")
        (self.folder / "rerelease/id1/music").mkdir(parents=True)
        (self.folder / "rerelease/id1/music/track03.ogg").write_text("ogg")
        found = scan(self.folder)["quake"]
        self.assertEqual(found["id1/pak0.pak"], str(original))
        self.assertIn("id1/music/track02.ogg", found)
        self.assertIn("id1/music/track03.ogg", found)

    def test_known_versions_are_labelled(self):
        path = wad(self.folder / "DOOM2.WAD")
        with patch.object(boomrunner, "md5", return_value="25e1459ca71d321525f84628f45ca8cd"):
            self.assertEqual(boomrunner.label(path), "Doom II v1.9")
        self.assertEqual(boomrunner.label(path), "")

    def test_inno_installers_need_innoextract_with_clear_advice(self):
        installer = self.folder / "setup_doom.exe"
        installer.write_bytes(b"MZ" + b"Inno Setup Setup Data" + b"\0" * 10)
        with patch.object(boomrunner, "tools", return_value={"innoextract": None, "7z": "/x/7z"}):
            with self.assertRaisesRegex(ConfigError, "apt install innoextract"):
                boomrunner.extract_command(installer, self.folder / "out")
        with patch.object(boomrunner, "tools", return_value={"innoextract": "/x/inno", "7z": None}):
            self.assertEqual(boomrunner.extract_command(installer, self.folder / "out")[0], "/x/inno")
            with self.assertRaisesRegex(ConfigError, "7-Zip"):
                boomrunner.extract_command(self.folder / "game.iso", self.folder / "out")


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.home = base / "home"
        self.home.mkdir()
        self.source = base / "source"
        self.engine = base / "bin/gzdoom"
        self.engine.parent.mkdir()
        self.engine.write_text("#!/bin/sh\necho \"$PWD $*\" > \"$0.ran\"\n")
        self.engine.chmod(0o755)
        self.patches = [patch.object(boomrunner, "_home", return_value=self.home),
                        patch.dict(os.environ, {"PATH": f"{self.engine.parent}:/usr/bin:/bin"}),
                        patch.object(boomrunner, "FLATPAK_SYSTEM", base / "flatpak")]
        for item in self.patches:
            item.start()
        self.library = Boomrunner(root=base / "library", work=base / "work",
                                  applications=base / "apps", desktop=base / "Desktop")

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.temp.cleanup()

    def test_adds_games_with_launchers_and_shortcuts_and_keeps_files_on_remove(self):
        wad(self.source / "DOOM2.WAD")
        wad(self.source / "NERVE.WAD", b"PWAD")
        result = self.library.scan(str(self.source))
        doom = result["families"][0]
        self.assertEqual(doom["folder"], str(self.home / "Games/Doom"))
        self.assertEqual([engine["id"] for engine in doom["engines"]], ["gzdoom"])
        self.assertEqual(sorted(title["id"] for title in result["titles"]), ["doom2", "doom2-nerve"])
        added = self.library.add(result["scan"], {
            "titles": ["doom2", "doom2-nerve"], "engines": {"doom": "gzdoom"},
            "menu": True, "desktop": True})
        self.assertEqual(added["games"], ["boom-doom2", "boom-doom2-nerve"])
        self.assertTrue((self.home / "Games/Doom/DOOM2.WAD").is_file())
        script = Path(self.library.get("boom-doom2-nerve")["launcher"]).read_text()
        self.assertIn("-iwad", script)
        self.assertIn(f"{self.home}/Games/Doom/NERVE.WAD", script)
        games = self.library.list()
        self.assertTrue(games[0]["shortcuts"]["menu"] and games[0]["shortcuts"]["desktop"])
        self.library.play("boom-doom2")
        ran = Path(f"{self.engine}.ran")
        for _ in range(50):
            if ran.exists():
                break
            time.sleep(0.05)
        self.assertIn(f"-iwad {self.home}/Games/Doom/DOOM2.WAD", ran.read_text())
        self.library.remove("boom-doom2")
        self.assertFalse((Path(self.temp.name) / "apps/boomrunner-boom-doom2.desktop").exists())
        self.assertTrue((self.home / "Games/Doom/DOOM2.WAD").is_file())
        self.assertEqual([game["id"] for game in self.library.list()], ["boom-doom2-nerve"])

    def test_files_can_be_copied_without_adding_to_the_library(self):
        wad(self.source / "DOOM2.WAD")
        result = self.library.scan(str(self.source))
        added = self.library.add(result["scan"], {"titles": ["doom2"], "engines": {},
                                                   "menu": True, "desktop": True})
        self.assertEqual(added["games"], [])
        self.assertEqual(added["folders"], {"doom": str(self.home / "Games/Doom")})
        self.assertTrue((self.home / "Games/Doom/DOOM2.WAD").is_file())
        self.assertEqual(self.library.list(), [])
        self.assertEqual(list((Path(self.temp.name) / "Desktop").glob("*")), [])

    def test_never_overwrites_different_files_unless_asked(self):
        target = wad(self.home / "Games/Doom/doom2.wad", size=10)
        wad(self.source / "DOOM2.WAD", size=20)
        result = self.library.scan(str(self.source))
        self.assertEqual(result["families"][0]["files"][0]["state"], "different")
        added = self.library.add(result["scan"], {"titles": ["doom2"], "engines": {"doom": "gzdoom"},
                                                   "menu": False})
        self.assertEqual(added["kept"], [str(target)])
        self.assertEqual(target.stat().st_size, 12 + 10)
        result = self.library.scan(str(self.source))
        self.library.add(result["scan"], {"titles": ["doom2"], "engines": {"doom": "gzdoom"},
                                          "menu": False, "replace": True})
        self.assertEqual(target.stat().st_size, 12 + 20)
        self.assertEqual(len(self.library.list()), 1)

    def test_mission_packs_need_the_base_game(self):
        pak(self.source / "hipnotic/pak0.pak", HIPNOTIC)
        result = self.library.scan(str(self.source))
        self.assertEqual(result["titles"][0]["missing"], ["id1/pak0.pak"])
        with self.assertRaisesRegex(ConfigError, "also needs id1/pak0.pak"):
            self.library.add(result["scan"], {"titles": ["quake-hipnotic"], "engines": {}})
        pak(self.home / "Games/Quake/id1/pak0.pak", QUAKE_PAK0)
        result = self.library.scan(str(self.source))
        self.assertEqual(result["titles"][0]["missing"], [])

    def test_existing_folder_is_reused_and_files_already_there_are_not_copied(self):
        quake = self.home / "Games/My Quake"
        pak(quake / "id1/pak0.pak", QUAKE_PAK0)
        pak(quake / "id1/pak1.pak", QUAKE_PAK1)
        result = self.library.scan(str(quake))
        self.assertEqual(result["families"][0]["folder"], str(quake))
        self.assertEqual({item["state"] for item in result["families"][0]["files"]}, {"same"})
        self.assertEqual(result["titles"][0]["name"], "Quake")
        self.assertEqual(result["titles"][0]["warning"], "")

    def test_loose_file_scans_its_siblings_and_shareware_is_flagged(self):
        pak(self.source / "id1/pak0.pak", QUAKE_PAK0)
        result = self.library.scan(str(self.source / "id1/pak0.pak"))
        self.assertEqual(result["titles"][0]["name"], "Quake (shareware)")
        self.assertIn("shareware", result["titles"][0]["warning"])

    def test_installers_are_unpacked_to_a_temporary_folder_that_is_removed(self):
        archive = self.source / "doom.zip"
        self.source.mkdir()
        wad(self.source / "inner/DOOM.WAD")
        with zipfile.ZipFile(archive, "w") as stream:
            stream.write(self.source / "inner/DOOM.WAD", "GAME/doom.wad")
        unzip = Path(self.temp.name) / "bin/7z"
        unzip.write_text("#!/usr/bin/env python3\nimport sys, zipfile\n"
                         "zipfile.ZipFile(sys.argv[-1]).extractall(sys.argv[-2][2:])\n")
        unzip.chmod(0o755)
        result = self.library.scan(str(archive))
        self.assertEqual(result["titles"][0]["id"], "doom")
        work = Path(self.library.scans[result["scan"]]["work"])
        self.assertTrue(work.is_dir())
        self.library.discard(result["scan"])
        self.assertFalse(work.exists())

    def test_nothing_found_is_a_clear_error(self):
        self.source.mkdir()
        (self.source / "readme.txt").write_text("x")
        with self.assertRaisesRegex(ConfigError, "No Doom, Quake"):
            self.library.scan(str(self.source))

    def test_flatpak_engines_get_folder_access_and_wrong_engines_are_refused(self):
        command = boomrunner.engine_command
        with patch.dict(boomrunner.ENGINE_BY_ID["uzdoom-flatpak"],
                        {"detect": lambda: ["flatpak", "run", "org.zdoom.UZDoom"]}):
            self.assertEqual(command("uzdoom-flatpak", "doom2", "/g"),
                             ["flatpak", "run", "--filesystem=/g", "org.zdoom.UZDoom",
                              "-iwad", "/g/DOOM2.WAD"])
        with self.assertRaisesRegex(ConfigError, "can't run"):
            command("gzdoom", "quake", "/g")

    def test_launchers_use_the_file_names_already_on_disk(self):
        root = Path(self.temp.name) / "iwads"
        root.mkdir()
        (root / "doom2.wad").write_bytes(b"IWAD")
        with patch.dict(boomrunner.ENGINE_BY_ID["gzdoom"], {"detect": lambda: ["gzdoom"]}):
            self.assertEqual(boomrunner.engine_command("gzdoom", "doom2-nerve", str(root)),
                             ["gzdoom", "-iwad", str(root / "doom2.wad"),
                              "-file", str(root / "NERVE.WAD")])


class SystemCheckTests(unittest.TestCase):
    def test_suggests_innoextract_and_lists_engines(self):
        import system_check
        engines = {family: [] for family in boomrunner.FAMILIES}
        engines["quake"] = [{"id": "ironwail", "name": "Ironwail", "command": ["x"]}]
        with patch.object(boomrunner, "engines", return_value=engines), \
                patch.object(boomrunner, "tools", return_value={"innoextract": None, "7z": None}):
            check = system_check.check_boomrunner("debian")
        self.assertEqual(check["status"], "optional")
        self.assertIn("Quake: Ironwail", check["detail"])
        self.assertEqual(check["fix"]["commands"], ["sudo apt install innoextract"])


if __name__ == "__main__":
    unittest.main()
