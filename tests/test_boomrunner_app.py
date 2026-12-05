import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gui"))
import winebundle_app as app
from boomrunner import Boomrunner
from tests.test_boomrunner import wad


class StandaloneRuntimeTests(unittest.TestCase):
    def test_identity_menu_and_pid_are_separate(self):
        names = ("APP_ID", "NAME", "COMMAND", "DESCRIPTION", "STANDALONE", "ICON", "LAUNCHER")
        with mock.patch.multiple(app, **{name: getattr(app, name) for name in names}):
            app.configure_boomrunner()
            self.assertEqual(app.APP_ID, "io.github.jacobm36.Boomrunner")
            self.assertEqual(app.pid_file({"XDG_RUNTIME_DIR": "/run/user/1000"}),
                             Path("/run/user/1000/boomrunner/app.pid"))
            self.assertIn(f'Exec="{ROOT}/bin/boomrunner"', app.desktop_entry())
            self.assertEqual(app.ICON.name, f"{app.APP_ID}.svg")
            with tempfile.TemporaryDirectory() as temporary:
                entry, _ = app.install_menu_entry(temporary)
                self.assertIn(f'Exec="{ROOT}/bin/boomrunner"', entry.read_text())
        self.assertEqual(app.APP_ID, "io.github.jacobm36.Winebundle")


class StandaloneServerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.environment = mock.patch.dict(os.environ, {
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.server = app.winebundle_gui.WinebundleServer(
            ("127.0.0.1", 0), app.QuietHandler, "test-token", standalone=True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, authorized=True):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        headers = {"X-Winebundle-Token": self.server.token} if authorized else {}
        connection.request(method, path, json.dumps(body) if body is not None else None, headers)
        response = connection.getresponse()
        content = response.read()
        connection.close()
        return response.status, content

    def test_isolated_library_and_settings(self):
        self.assertEqual(self.server.boom.root, self.root / "data/boomrunner/games")
        self.assertEqual(self.server.boom.work, self.root / "cache/boomrunner/scans")
        self.assertEqual(self.server.local.root, self.root / "data/boomrunner/settings")
        self.assertFalse(self.server.builder)
        self.assertEqual(self.request("GET", "/api/boom", authorized=False)[0], 403)
        status, content = self.request("GET", "/api/boom")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(content), {"games": [], "available": True})
        self.assertEqual(self.request("POST", "/api/preferences", {"systemChecked": True})[0], 200)
        self.assertTrue((self.server.local.root / "preferences.json").is_file())

    def test_no_wine_detection_or_operations(self):
        with mock.patch.object(app.winebundle_gui, "default_runner",
                               side_effect=AssertionError("Wine detection")), \
                mock.patch.object(app.winebundle_gui.system_check, "check_wine",
                                  side_effect=AssertionError("Wine check")):
            status, content = self.request("GET", "/api/session")
            self.assertEqual(status, 200)
            session = json.loads(content)
            self.assertEqual(session["product"], "boomrunner")
            self.assertEqual(session["local"]["runner"], "")
            status, content = self.request("GET", "/api/system")
            self.assertEqual(status, 200)
            checks = json.loads(content)
            self.assertTrue(checks["ready"])
            self.assertNotIn("wine", [check["id"] for check in checks["checks"]])
        for path in ("/api/local", "/api/local/game", "/api/runner", "/api/installer-check",
                     "/builder", "/api/jobs/game"):
            self.assertEqual(self.request("GET", path)[0], 404, path)
        for path in ("/api/local", "/api/local/game/play", "/api/jobs", "/api/config/validate"):
            self.assertEqual(self.request("POST", path, {})[0], 404, path)

    def test_branded_page_and_red_theme(self):
        status, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"<h1>Boomrunner</h1>", body)
        self.assertIn(b"local-setup boomrunner", body)
        self.assertIn(b"/boomrunner.css", body)
        status, css = self.request("GET", "/boomrunner.css")
        self.assertEqual(status, 200)
        self.assertIn(b"--accent: #ff7770", css)

    def test_import_existing_files_and_separate_shortcuts(self):
        source = self.root / "Doom"
        wad(source / "DOOM2.WAD")
        applications = self.root / "applications"
        legacy = Boomrunner(root=self.root / "legacy", work=self.root / "legacy-work",
                            applications=applications)
        self.server.boom.applications = applications
        self.server.boom.desktop = ""
        engines = [{"id": "gzdoom", "name": "GZDoom"}]
        with mock.patch("boomrunner.engines", return_value={"doom": engines}), \
                mock.patch("boomrunner.engine_command", return_value=["gzdoom"]):
            choices = {"titles": ["doom2"], "folders": {"doom": str(source)},
                       "engines": {"doom": "gzdoom"}, "menu": True, "desktop": False}
            scan = legacy.scan(str(source))
            old = legacy.add(scan["scan"], choices)
            old_shortcut = next(applications.iterdir())
            old_contents = old_shortcut.read_text()
            status, content = self.request("POST", "/api/boom/scan", {"source": str(source)})
            self.assertEqual(status, 200)
            choices["scan"] = json.loads(content)["scan"]
            status, content = self.request("POST", "/api/boom/add", choices)
            self.assertEqual(status, 200, content)
            result = json.loads(content)
            self.assertEqual(result["copied"], [])
            self.assertEqual(len(result["games"]), 1)
            self.assertEqual(old_shortcut.read_text(), old_contents)
            self.assertEqual(len(list(applications.iterdir())), 2)
            game_id = self.server.boom.list()[0]["id"]
            self.assertEqual(self.request("POST", f"/api/boom/{game_id}/remove", {})[0], 200)
            self.assertTrue((source / "DOOM2.WAD").is_file())
            self.assertEqual(old_shortcut.read_text(), old_contents)
            self.assertEqual(len(legacy.list()), len(old["games"]))

    def test_import_busy_tracking_resets_after_error(self):
        with mock.patch.object(self.server.boom, "scan", side_effect=OSError("test failure")):
            status, content = self.request("POST", "/api/boom/scan", {"source": "/missing"})
            self.assertEqual(status, 400)
            self.assertIn(b"test failure", content)
        self.assertIsNone(self.server.busy())
        self.server.boom_operations = 1
        self.assertEqual(self.server.busy(), {"action": "import"})
        self.assertIn("interrupts", app.close_warning(self.server.busy())[1])


@unittest.skipUnless(shutil.which("dpkg-deb"), "dpkg-deb is not installed")
class StandalonePackageTests(unittest.TestCase):
    def test_package_launch_and_menu_entry(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            subprocess.run([str(ROOT / "packaging/build-deb.sh"), "--boomrunner", temporary],
                           check=True, capture_output=True, text=True)
            deb = next(root.glob("boomrunner_*.deb"))
            control = subprocess.check_output(["dpkg-deb", "-f", str(deb)], text=True)
            self.assertIn("Package: boomrunner\n", control)
            self.assertNotIn("Recommends: wine", control)
            self.assertNotIn("winetricks", control)
            tree = root / "tree"
            subprocess.run(["dpkg-deb", "-x", str(deb), str(tree)], check=True)
            launcher = tree / "usr/bin/boomrunner"
            self.assertTrue(os.access(launcher, os.X_OK))
            self.assertFalse((tree / "usr/bin/winebundle").exists())
            self.assertFalse((tree / "usr/share/boomrunner/worker").exists())
            help_text = subprocess.check_output([str(launcher), "--help"], text=True)
            self.assertIn("usage: boomrunner", help_text)
            environment = {**os.environ, "XDG_DATA_HOME": str(root / "user-data")}
            subprocess.run([str(launcher), "--install-menu-entry"], env=environment,
                           check=True, capture_output=True)
            entry = tree / "usr/share/applications/io.github.jacobm36.Boomrunner.desktop"
            self.assertIn('Exec="/usr/bin/boomrunner"', entry.read_text())
            self.assertIn("Name=Boomrunner", entry.read_text())
            icon = root / "user-data/icons/hicolor/scalable/apps/io.github.jacobm36.Boomrunner.svg"
            self.assertTrue(icon.is_file())
            self.assertFalse((icon.parent / "io.github.jacobm36.Winebundle.svg").exists())


if __name__ == "__main__":
    unittest.main()
