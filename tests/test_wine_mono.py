import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import wine_mono
from local_setup import LocalSetup
from winebundle_config import ConfigError


MONO_WINE = r"""#!/usr/bin/env python3
import os, pathlib, sys
prefix = pathlib.Path(os.environ["WINEPREFIX"])
args = sys.argv[1:]
if args == ["--version"]:
    print(os.environ.get("FAKE_WINE_VERSION", "wine-9.0"))
    sys.exit(0)
if args[:2] == ["wineboot", "-i"]:
    (prefix / "drive_c/windows/system32").mkdir(parents=True, exist_ok=True)
    (prefix / "drive_c/windows/syswow64").mkdir(parents=True, exist_ok=True)
    sys.exit(0)
if args[:2] == ["reg", "query"] and args[-1] == "mscoree":
    if (prefix / "native-mscoree").exists():
        print("    mscoree    REG_SZ    native")
        sys.exit(0)
    sys.exit(1)
if args[:2] == ["msiexec", "/i"]:
    if (prefix / "fail-mono-install").exists():
        print("msi install failed", file=sys.stderr)
        sys.exit(7)
    runtime = prefix / "drive_c/windows/mono/mono-2.0/lib"
    runtime.mkdir(parents=True, exist_ok=True)
    (runtime / "libmono-2.0-x86.dll").write_bytes(b"mono")
    sys.exit(0)
if (prefix / "fail-generic-255").exists():
    print("not a Mono problem", file=sys.stderr)
    sys.exit(255)
if not (prefix / "drive_c/windows/mono/mono-2.0/lib/libmono-2.0-x86.dll").exists():
    print("0124:err:mscoree:CLRRuntimeInfo_GetRuntimeHost Wine Mono is not installed",
          file=sys.stderr)
    sys.exit(255)
sys.exit(0)
"""


def pe(clr=False):
    header = bytearray(376)
    header[:2] = b"MZ"
    struct.pack_into("<I", header, 60, 128)
    header[128:132] = b"PE\0\0"
    struct.pack_into("<H", header, 132, 0x14C)
    struct.pack_into("<H", header, 148, 224)
    struct.pack_into("<H", header, 152, 0x10B)
    struct.pack_into("<I", header, 244, 16)
    if clr:
        struct.pack_into("<II", header, 152 + 96 + 14 * 8, 0x2000, 72)
    return bytes(header)


class WineMonoChecks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="winebundle mono ")
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.runner = self.base / "wine"
        self.runner.write_text(MONO_WINE)
        self.runner.chmod(0o755)
        self.server = self.base / "wineserver"
        self.server.write_text("#!/bin/sh\nexit 0\n")
        self.server.chmod(0o755)
        self.source = self.base / "NPS_Browser_0.94.exe"
        self.source.write_bytes(pe(clr=True))

    def store(self):
        store = LocalSetup(self.base / "setups", batocera_mode=True)
        store.roms = self.base / "roms"
        return store

    def create(self):
        store = self.store()
        game_id = store.create({
            "name": "NoPayStation", "runner": str(self.runner), "mode": "installer",
            "source": str(self.source),
        })
        return store, game_id

    @staticmethod
    def finish(store, game_id):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            state = store.get(game_id)
            if state["status"] != "running":
                return state
            time.sleep(0.02)
        raise AssertionError("operation did not finish")

    def test_only_exact_mscoree_message_is_a_blocker(self):
        exact = "0124:err:mscoree:CLRRuntimeInfo_GetRuntimeHost Wine Mono is not installed\n"
        self.assertEqual(wine_mono.blocker(exact), exact.strip())
        for output in ("exit 255", "err:rpc:i386 stub", "unhandled .NET exception",
                       "err:mscoree:CLRRuntimeInfo_GetRuntimeHost failed for another reason"):
            self.assertEqual(wine_mono.blocker(output), "")

    def test_pe_clr_header_and_runtime_package_mapping(self):
        self.assertFalse(wine_mono.clr_header(self.base / "missing.exe"))
        native = self.base / "native.exe"
        native.write_bytes(pe())
        self.assertFalse(wine_mono.clr_header(native))
        self.assertTrue(wine_mono.clr_header(self.source))
        selected = wine_mono.package("/usr/bin/wine", "wine-9.0 (Ubuntu)")
        self.assertEqual(selected["version"], "8.1.0")
        self.assertEqual(selected["sha256"],
                         "0ed3ec533aef79b2f312155931cf7b1080009ac0c5b4c2bcfeb678ac948e0810")
        self.assertIsNone(wine_mono.package("/custom/wine", "wine-custom"))

    def test_custom_runner_package_metadata_is_validated(self):
        custom = self.base / "custom"
        custom.mkdir()
        metadata = custom / "winebundle-runtimes.json"
        metadata.write_text(
            '{"wineMono":{"version":"9.0.0",'
            '"url":"https://example.test/wine-mono-9.0.0-x86.msi",'
            f'"sha256":"{"a" * 64}","filename":"wine-mono-9.0.0-x86.msi"}}}}')
        runner = custom / "bin/wine"
        runner.parent.mkdir()
        runner.write_text("")
        selected = wine_mono.package(str(runner), "wine-custom")
        self.assertEqual(selected["version"], "9.0.0")
        metadata.write_text('{"wineMono":{"version":"9.0.0",'
                            '"url":"http://example.test/mono.msi","sha256":"bad"}}')
        with self.assertRaisesRegex(ConfigError, "HTTPS URL and SHA-256"):
            wine_mono.package(str(runner), "wine-custom")

    def test_download_rejects_checksum_mismatch_and_non_msi_data(self):
        selected = {
            "version": "8.1.0", "url": "https://example.test/wine-mono.msi",
            "sha256": "0" * 64, "filename": "wine-mono.msi",
        }

        class Response:
            url = "https://example.test/wine-mono.msi"

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self, size):
                if hasattr(self, "done"):
                    return b""
                self.done = True
                return b"not a package"

        destination = self.base / "download.msi"
        with patch("wine_mono.urllib.request.build_opener") as opener:
            opener.return_value.open.return_value = Response()
            with self.assertRaisesRegex(ConfigError, "checksum mismatch"):
                wine_mono.download(selected, destination)
        self.assertFalse(destination.exists())

    def test_runtime_status_preserves_native_and_detects_shared_or_prefix_mono(self):
        prefix = self.base / "prefix"
        native = wine_mono.status(
            prefix, str(self.runner), "    *mscoree    REG_SZ    native,builtin\n")
        self.assertEqual(native["state"], "native")
        with patch("wine_mono.shared_runtime", return_value="/shared/mono"):
            self.assertEqual(wine_mono.status(prefix, str(self.runner))["state"], "ready")
        runtime = prefix / "drive_c/windows/mono/mono-2.0/lib"
        runtime.mkdir(parents=True)
        (runtime / "libmono-2.0-x86.dll").write_bytes(b"mono")
        with patch("wine_mono.shared_runtime", return_value=""):
            self.assertEqual(wine_mono.status(prefix, str(self.runner))["provider"],
                             "Wine Mono MSI")

    def test_shared_runtime_requires_a_real_mono_library(self):
        runner = self.base / "custom/bin/wine"
        runner.parent.mkdir(parents=True)
        runner.write_text("")
        shared = self.base / "custom/share/wine/mono"
        shared.mkdir(parents=True)
        (shared / "README").write_text("metadata only")
        self.assertEqual(wine_mono.shared_runtime(str(runner)), "")
        runtime = shared / "wine-mono/lib/mono"
        runtime.mkdir(parents=True)
        (runtime / "libmono-2.0-x86.dll").write_bytes(b"mono")
        self.assertEqual(wine_mono.shared_runtime(str(runner)), str(shared))

    def test_manual_commands_quote_selected_runner_and_actual_prefix(self):
        prefix = self.base / "prefix with spaces"
        runner = self.base / "wine runner"
        commands = wine_mono.manual_commands(
            runner, prefix, wine_mono.package("/usr/bin/wine", "wine-9.0"))
        self.assertIn("export WINEPREFIX=", commands)
        self.assertIn(f"{runner!s}", commands)
        self.assertIn(f"{prefix!s}", commands)
        self.assertIn("wine-mono-8.1.0-x86.msi", commands)

    def test_missing_mono_recovery_installs_and_retries_original_prepare(self):
        store, game_id = self.create()
        store.start(game_id, "prepare", {})
        failed = self.finish(store, game_id)
        self.assertEqual(failed["status"], "failed")
        recovery = failed["config"]["monoRecovery"]
        self.assertTrue(recovery["detected"])
        self.assertEqual(recovery["action"], "prepare")
        self.assertTrue(recovery["canInstall"])
        self.assertEqual(recovery["runtime"]["state"], "missing")
        self.assertIn("Wine Mono is missing", failed["log"])
        self.assertIn("WINEPREFIX=", recovery["manualCommands"])
        self.assertIn(str(store._prefix(game_id, failed["config"])),
                      recovery["manualCommands"])

        with patch("wine_mono.download", side_effect=lambda selected, path: (
                path.write_bytes(wine_mono.MSI_MAGIC) and "verified")):
            store.start(game_id, "mono-install", {})
            installed = self.finish(store, game_id)
        self.assertEqual(installed["status"], "finished", installed["error"])
        self.assertTrue(installed["config"]["monoRecovery"]["installed"])
        self.assertEqual(installed["config"]["monoRecovery"]["runtime"]["provider"],
                         "Wine Mono MSI")

        store.start(game_id, "prepare", {})
        retried = self.finish(store, game_id)
        self.assertEqual(retried["status"], "finished", retried["error"])
        self.assertTrue(retried["config"]["prepared"])
        self.assertNotIn("monoRecovery", retried["config"])

    def test_native_dotnet_configuration_is_preserved_without_install(self):
        store, game_id = self.create()
        prefix = store._prefix(game_id, store._read(game_id))
        prefix.mkdir(parents=True, exist_ok=True)
        (prefix / "native-mscoree").touch()
        store.start(game_id, "prepare", {})
        failed = self.finish(store, game_id)
        recovery = failed["config"]["monoRecovery"]
        self.assertEqual(recovery["runtime"]["state"], "native")
        self.assertFalse(recovery["canInstall"])
        self.assertTrue((prefix / "native-mscoree").exists())
        with self.assertRaisesRegex(ConfigError, "native mscoree"):
            store.start(game_id, "mono-install", {})
        self.assertTrue((prefix / "native-mscoree").exists())

    def test_unrelated_255_and_unknown_runner_keep_original_failure(self):
        store, game_id = self.create()
        prefix = store._prefix(game_id, store._read(game_id))
        prefix.mkdir(parents=True, exist_ok=True)
        (prefix / "fail-generic-255").touch()
        store.start(game_id, "prepare", {})
        failed = self.finish(store, game_id)
        self.assertEqual(failed["status"], "failed")
        self.assertNotIn("monoRecovery", failed["config"])
        self.assertIn("Command", failed["error"])
        self.assertIn("not a Mono problem", failed["log"])

        (prefix / "fail-generic-255").unlink()
        config = store._read(game_id)
        config["runnerVersion"] = "wine-custom"
        store._write(game_id, config)
        with patch.dict("os.environ", {"FAKE_WINE_VERSION": "wine-custom"}):
            store.start(game_id, "prepare", {})
            unknown = self.finish(store, game_id)
        recovery = unknown["config"]["monoRecovery"]
        self.assertFalse(recovery["canInstall"])
        self.assertIn("No verified Wine Mono package", recovery["mappingReason"])
        self.assertIn("downloaded-wine-mono-x86.msi", recovery["manualCommands"])

    def test_failed_msi_preserves_manual_recovery(self):
        store, game_id = self.create()
        store.start(game_id, "prepare", {})
        failed = self.finish(store, game_id)
        prefix = store._prefix(game_id, failed["config"])
        (prefix / "fail-mono-install").touch()
        with patch("wine_mono.download", side_effect=lambda selected, path: (
                path.write_bytes(wine_mono.MSI_MAGIC) and "verified")):
            store.start(game_id, "mono-install", {})
            result = self.finish(store, game_id)
        self.assertEqual(result["status"], "failed")
        self.assertIn("exit status 7", result["error"])
        self.assertTrue(result["config"]["monoRecovery"]["manualCommands"])
        self.assertIn("msi install failed", result["log"])


if __name__ == "__main__":
    unittest.main()
