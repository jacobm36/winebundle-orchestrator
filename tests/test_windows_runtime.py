import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import windows_runtime
from local_setup import LocalSetup
from test_local_setup import FAKE_WINE
from winebundle_config import ConfigError


def pe(arch):
    header = bytearray(128)
    header[:2] = b"MZ"
    struct.pack_into("<I", header, 60, 128)
    return bytes(header) + b"PE\0\0" + struct.pack("<H", {"x86": 0x14c, "x64": 0x8664}[arch])


RUNTIME_WINE = r"""#!/usr/bin/env python3
import os, pathlib, struct, sys
p = pathlib.Path(os.environ["WINEPREFIX"])
args = sys.argv[1:]
with (p / "runtime-invocations").open("a") as out:
    out.write(repr((args, os.environ.get("WINESERVER"), str(p))) + "\n")
if args[:2] == ["reg", "query"]:
    arch = args[-1].split("\\")[-1]
    if not (p / ("registered-" + arch)).exists():
        print("registry key not found")
        sys.exit(1)
    print("    Installed    REG_DWORD    0x1")
    print("    Version    REG_SZ    v14.42.34438.0")
elif args and args[0].endswith(".exe"):
    log_name = args[args.index("/log") + 1].split("\\")[-1]
    (p / "drive_c" / log_name).write_text("Microsoft installer test log")
    if (p / "fail-install").exists():
        sys.exit(7)
    if (p / "skip-install").exists():
        sys.exit(0)
    arch = pathlib.Path(args[0]).name.split(".")[1]
    folder = p / "drive_c/windows" / ("system32" if arch == "x64" else "syswow64")
    folder.mkdir(parents=True, exist_ok=True)
    header = bytearray(128)
    header[:2] = b"MZ"
    struct.pack_into("<I", header, 60, 128)
    data = bytes(header) + b"PE\0\0" + struct.pack("<H", 0x8664 if arch == "x64" else 0x14c)
    for name in ("msvcp140.dll", "vcruntime140.dll", "mfc140u.dll"):
        (folder / name).write_bytes(data)
    (p / ("registered-" + arch)).touch()
"""


class RuntimeChecks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def test_pe_and_architecture_aware_doom_check(self):
        prefix = self.base / "doom.wine"
        for folder in ("system32", "syswow64"):
            (prefix / "drive_c/windows" / folder).mkdir(parents=True)
        x64 = prefix / "drive_c/windows/system32"
        x86 = prefix / "drive_c/windows/syswow64"
        for name in windows_runtime.RUNTIME_DLLS:
            (x86 / name).write_bytes(pe("x86"))
        for name in ("msvcp140.dll", "vcruntime140.dll"):
            (x64 / name).write_bytes(pe("x64"))
        self.assertEqual(windows_runtime.pe_architecture(x86 / "mfc140u.dll"), "x86")
        self.assertEqual(windows_runtime.inspect_files(prefix, "win64", "x64"), ["mfc140u.dll"])
        self.assertEqual(windows_runtime.inspect_files(prefix, "win64", "x86"), [])
        (x64 / "mfc140u.dll").write_bytes(pe("x86"))
        self.assertEqual(windows_runtime.inspect_files(prefix, "win64", "x64"), ["mfc140u.dll"])
        (x64 / "mfc140u.dll").write_bytes(pe("x64") + b"Wine builtin DLL")
        self.assertEqual(windows_runtime.inspect_files(prefix, "win64", "x64"), ["mfc140u.dll"])
        with self.assertRaises(ConfigError):
            windows_runtime.inspect_files(prefix, "win32", "x64")
        bad = self.base / "bad.exe"
        bad.write_bytes(b"MZ")
        self.assertIsNone(windows_runtime.pe_architecture(bad))

    def test_registration_requires_installed_and_version(self):
        self.assertEqual(windows_runtime.registration(
            "    Installed    REG_DWORD    0x1\n    Version    REG_SZ    v14.42.34438.0\n"),
            "14.42.34438.0")
        for value in ("", "Installed REG_DWORD 0x1", "Installed REG_DWORD 0x0\nVersion REG_SZ 14.0",
                      "Installed REG_DWORD 0x1\nVersion REG_SZ 12.0"):
            self.assertEqual(windows_runtime.registration(value), "")

    def test_detects_d3d_shader_compiler_requirement_and_architecture(self):
        game = self.base / "game.exe"
        game.write_bytes(pe("x86") + b"D3DXCompileShader")
        prefix = self.base / "prefix"
        compiler = prefix / "drive_c/windows/syswow64" / windows_runtime.D3D_COMPILER
        compiler.parent.mkdir(parents=True)
        self.assertTrue(windows_runtime.uses_d3dcompiler(game))
        self.assertEqual(windows_runtime.inspect_d3dcompiler(prefix, "win64", "x86"),
                         [windows_runtime.D3D_COMPILER])
        compiler.write_bytes(pe("x86") + b"Wine builtin DLL")
        self.assertEqual(windows_runtime.inspect_d3dcompiler(prefix, "win64", "x86"),
                         [windows_runtime.D3D_COMPILER])
        compiler.write_bytes(pe("x86"))
        self.assertEqual(windows_runtime.inspect_d3dcompiler(prefix, "win64", "x86"), [])
        compiler.write_bytes(pe("x64"))
        self.assertEqual(windows_runtime.inspect_d3dcompiler(prefix, "win64", "x86"),
                         [windows_runtime.D3D_COMPILER])

    def test_minidump_exception_identifies_faulting_module(self):
        path = self.base / "crash.dmp"
        name = "C:\\games\\game.exe".encode("utf-16le")
        exception_rva, module_rva, name_rva = 56, 224, 336
        data = bytearray(name_rva + 4 + len(name))
        struct.pack_into("<IIIIIIQ", data, 0, 0x504D444D, 0, 2, 32, 0, 0, 0)
        struct.pack_into("<III", data, 32, 6, 168, exception_rva)
        struct.pack_into("<III", data, 44, 4, 112, module_rva)
        struct.pack_into("<I", data, exception_rva + 8, 0xC0000005)
        struct.pack_into("<Q", data, exception_rva + 24, 0x401234)
        struct.pack_into("<I", data, exception_rva + 32, 2)
        struct.pack_into("<QQ", data, exception_rva + 40, 0, 0xDEADBEEF)
        struct.pack_into("<I", data, module_rva, 1)
        struct.pack_into("<QI", data, module_rva + 4, 0x400000, 0x10000)
        struct.pack_into("<I", data, module_rva + 24, name_rva)
        struct.pack_into("<I", data, name_rva, len(name))
        data[name_rva + 4:] = name
        path.write_bytes(data)
        self.assertEqual(windows_runtime.minidump_exception(path), {
            "code": 0xC0000005, "address": 0x401234,
            "module": "C:\\games\\game.exe", "access": "read",
            "target": 0xDEADBEEF})

    def test_runtime_auto_architecture_matches_x86_game(self):
        runner = self.base / "wine"
        runner.write_text(FAKE_WINE)
        runner.chmod(0o755)
        server = self.base / "wineserver"
        server.write_text("#!/bin/sh\nexit 0\n")
        server.chmod(0o755)
        game = self.base / "game.exe"
        game.write_bytes(pe("x86"))
        store = LocalSetup(self.base / "setups", batocera_mode=True)
        store.roms = self.base / "roms"
        game_id = store.create({"name": "Doom", "runner": str(runner), "mode": "existing",
                                "source": str(game)})
        store.start(game_id, "prepare", {})
        self.assertEqual(self.finish(store, game_id)["status"], "finished")
        runner.write_text(RUNTIME_WINE)
        store.start(game_id, "runtime-check", {"entrypoint": str(game), "architecture": "auto"})
        result = self.finish(store, game_id)
        self.assertEqual(result["status"], "finished", result["error"])
        self.assertEqual(result["config"]["runtimeReports"]["x86"]["executableArchitecture"], "x86")

    def test_runtime_install_supplies_required_native_shader_compiler(self):
        runner = self.base / "wine"
        runner.write_text(FAKE_WINE)
        runner.chmod(0o755)
        server = self.base / "wineserver"
        server.write_text("#!/bin/sh\nexit 0\n")
        server.chmod(0o755)
        game = self.base / "game.exe"
        game.write_bytes(pe("x86") + b"D3DXCompileShader")
        store = LocalSetup(self.base / "setups", batocera_mode=True)
        store.roms = self.base / "roms"
        game_id = store.create({"name": "Doom", "runner": str(runner), "mode": "existing",
                                "source": str(game)})
        store.start(game_id, "prepare", {})
        self.assertEqual(self.finish(store, game_id)["status"], "finished")
        prefix = store.roms / "Doom.wine"
        runner.write_text(RUNTIME_WINE)
        tricks = self.base / "winetricks"
        tricks.write_text(
            "#!/usr/bin/env python3\n"
            "import os, pathlib, struct\n"
            "p = pathlib.Path(os.environ['WINEPREFIX']) / 'drive_c/windows/syswow64'\n"
            "p.mkdir(parents=True, exist_ok=True)\n"
            "header = bytearray(128); header[:2] = b'MZ'; "
            "struct.pack_into('<I', header, 60, 128)\n"
            "(p / 'd3dcompiler_43.dll').write_bytes(header + bytes((80, 69, 0, 0)) + "
            "struct.pack('<H', 0x14c))\n")
        tricks.chmod(0o755)
        request = {"entrypoint": str(game), "architecture": "x86"}
        with patch("windows_runtime.download",
                   side_effect=lambda arch, path: (path.write_bytes(pe(arch)) and "hash")), \
             patch("windows_runtime.winetricks", return_value=str(tricks)):
            store.start(game_id, "runtime-install", request)
            result = self.finish(store, game_id)
        self.assertEqual(result["status"], "finished", result["error"])
        self.assertTrue(result["config"]["runtimeReports"]["x86"]["ready"])
        self.assertTrue(result["config"]["runtimeReports"]["x86"]["d3dcompiler43"]["ready"])
        self.assertIn("native d3dcompiler_43.dll architecture verified", result["log"])
        self.assertTrue((prefix / "drive_c/windows/syswow64/d3dcompiler_43.dll").is_file())

    def test_missing_native_shader_compiler_blocks_game_test(self):
        runner = self.base / "wine"
        runner.write_text(FAKE_WINE)
        runner.chmod(0o755)
        server = self.base / "wineserver"
        server.write_text("#!/bin/sh\nexit 0\n")
        server.chmod(0o755)
        game = self.base / "game.exe"
        game.write_bytes(pe("x86") + b"D3DXCompileShader")
        store = LocalSetup(self.base / "setups", batocera_mode=True)
        store.roms = self.base / "roms"
        game_id = store.create({"name": "Doom", "runner": str(runner), "mode": "existing",
                                "source": str(game)})
        store.start(game_id, "prepare", {})
        self.assertEqual(self.finish(store, game_id)["status"], "finished")
        store.start(game_id, "test", {"entrypoint": str(game), "args": []})
        result = self.finish(store, game_id)
        self.assertEqual(result["status"], "failed")
        self.assertIn("native Microsoft d3dcompiler_43.dll is missing", result["error"])
        self.assertFalse((store._directory(game_id) / "invocation.json").exists())

    def test_download_rejects_non_https_redirect_and_invalid_installer(self):
        with self.assertRaises(ConfigError):
            windows_runtime.HTTPSRedirect().redirect_request(None, None, 302, "", {}, "http://example.test/a")

        class Response:
            url = "https://example.test/runtime"

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self, size):
                if hasattr(self, "done"):
                    return b""
                self.done = True
                return b"not a Windows installer"

        with patch("windows_runtime.urllib.request.build_opener") as opener:
            opener.return_value.open.return_value = Response()
            with self.assertRaisesRegex(ConfigError, "not a supported Windows executable"):
                windows_runtime.download("x64", self.base / "installer.exe")

    def test_batocera_repair_is_isolated_and_rechecks_installation(self):
        runner = self.base / "wine"
        runner.write_text(FAKE_WINE)
        runner.chmod(0o755)
        server = self.base / "wineserver"
        server.write_text("#!/bin/sh\nexit 0\n")
        server.chmod(0o755)
        game = self.base / "game.exe"
        game.write_bytes(pe("x64"))
        store = LocalSetup(self.base / "setups", batocera_mode=True)
        store.roms = self.base / "roms"
        game_id = store.create({"name": "Doom", "runner": str(runner), "mode": "existing",
                                "source": str(game)})
        store.start(game_id, "prepare", {})
        self.assertEqual(self.finish(store, game_id)["status"], "finished")
        runner.write_text(RUNTIME_WINE)
        prefix = store.roms / "Doom.wine"
        other = store.roms / "Other.wine"
        other.mkdir()
        (other / "untouched").write_text("save")
        request = {"entrypoint": str(game), "architecture": "x64"}
        store.start(game_id, "runtime-check", request)
        result = self.finish(store, game_id)
        self.assertFalse(result["config"]["runtimeReports"]["x64"]["ready"])
        self.assertEqual(result["config"]["runtimeReports"]["x64"]["executableArchitecture"], "x64")
        with patch("windows_runtime.download", side_effect=lambda arch, path: (path.write_bytes(pe(arch)) and "hash")):
            store.start(game_id, "runtime-install", request)
            result = self.finish(store, game_id)
        self.assertEqual(result["status"], "finished", result["error"])
        self.assertTrue(result["config"]["runtimeReports"]["x64"]["ready"])
        invocations = (prefix / "runtime-invocations").read_text()
        self.assertIn("'/install', '/quiet', '/norestart'", invocations)
        self.assertIn(str(server), invocations)
        self.assertEqual((other / "untouched").read_text(), "save")
        self.assertFalse(result["config"]["accepted"])
        self.assertIn("File versions were not independently verified", result["log"])
        self.assertIn("Microsoft installer test log", result["log"])
        self.assertFalse(list((prefix / "drive_c").glob("winebundle-vcredist-*.log")))
        with patch("windows_runtime.download") as download:
            store.start(game_id, "runtime-install", request)
            self.assertEqual(self.finish(store, game_id)["status"], "finished")
            download.assert_not_called()
        with patch("windows_runtime.download", side_effect=lambda arch, path: (path.write_bytes(pe(arch)) and "hash")):
            store.start(game_id, "runtime-install", {**request, "architecture": "x86"})
            result = self.finish(store, game_id)
        self.assertTrue(result["config"]["runtimeReports"]["x86"]["ready"])
        self.assertTrue(result["config"]["runtimeReports"]["x64"]["ready"])
        (prefix / "registered-x64").unlink()
        (prefix / "skip-install").touch()
        with patch("windows_runtime.download", side_effect=lambda arch, path: (path.write_bytes(pe(arch)) and "hash")):
            store.start(game_id, "runtime-install", request)
            result = self.finish(store, game_id)
        self.assertEqual(result["status"], "failed")
        self.assertIn("installation could not be verified", result["error"])
        self.assertNotIn("x64", result["config"]["runtimeReports"])
        (prefix / "skip-install").unlink()
        (prefix / "fail-install").touch()
        with patch("windows_runtime.download", side_effect=lambda arch, path: (path.write_bytes(pe(arch)) and "hash")):
            store.start(game_id, "runtime-install", request)
            result = self.finish(store, game_id)
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("x64", result["config"]["runtimeReports"])
        self.assertIn("exit status 7", result["error"])

    def finish(self, store, game_id):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            state = store.get(game_id)
            if state["status"] != "running":
                return state
            time.sleep(0.02)
        self.fail("operation did not finish")


if __name__ == "__main__":
    unittest.main()
