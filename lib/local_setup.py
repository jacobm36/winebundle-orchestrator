"""Local, interactive Wine setup. Never modifies an existing Wine prefix."""

import getpass
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import unicodedata
from pathlib import Path

import batocera
import graphics
import wine_mono
import windows_runtime
from winebundle_config import ConfigError


# New setups use readable names; older setups use 32-character hex IDs, which also match.
GAME_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
PICKER_KINDS = ("installer", "exe", "runner", "folder", "boom")
MAX_BROWSE_ENTRIES = 5000
BROWSE_KINDS = {
    "installer": (".exe", ".msi"),
    "exe": (".exe",),
    "runner": None,
    "folder": (),
    # Boomrunner sources: installers, disc images, archives and game data files.
    "boom": (".exe", ".iso", ".zip", ".7z", ".rar", ".cab", ".wad", ".pak", ".pk3", ".grp"),
}


# Store apps and web installers that download a game (or a whole store) instead of
# containing it. Matched by file name, or by the product name in the EXE's version
# information, which survives renaming.
STORE_INSTALLERS = (
    ("GOG Galaxy", re.compile(r"^gog_?galaxy", re.I), ("GOG Galaxy - Game Installer",
                                                        "GOG GALAXY Installer")),
    ("Steam", re.compile(r"^steamsetup", re.I), ()),
    ("Epic Games Launcher", re.compile(r"^epic(games)?(launcher)?installer", re.I), ()),
    ("EA app", re.compile(r"^ea_?app_?installer|^origin_?thin_?setup", re.I), ()),
    ("Ubisoft Connect", re.compile(r"^ubisoft_?connect_?installer|^uplayinstaller", re.I), ()),
    ("Battle.net", re.compile(r"^battle\.net[-_ ]?setup", re.I), ()),
)
STORE_SCAN_BYTES = 8 * 1024 * 1024


def web_installer(path):
    """Describe a store app or web installer chosen as a game installer, or return None."""
    path = Path(path)
    store = next((name for name, pattern, _ in STORE_INSTALLERS
                  if pattern.search(path.name)), None)
    if store is None:
        markers = [(name, marker.encode("utf-16-le"))
                   for name, _, labels in STORE_INSTALLERS for marker in labels]
        try:
            with path.open("rb") as stream:
                data = stream.read(STORE_SCAN_BYTES)
        except OSError:
            return None
        store = next((name for name, marker in markers if marker in data), None)
    if store is None:
        return None
    if store == "GOG Galaxy":
        return {"store": store, "message": (
            "This is a GOG Galaxy web installer, not the game's installer. It installs the "
            "GOG Galaxy app, which needs Microsoft .NET and then downloads the game, so it "
            "usually fails in Wine."), "advice": (
            "On GOG.com, open the game in your library and download the offline backup "
            "installer instead. Its file name starts with setup_.")}
    return {"store": store, "message": (
        f"This is the {store} installer, a store app rather than a game. Store apps "
        "download games themselves and often need Windows components that Wine lacks."),
        "advice": ("Download an offline installer for the game if the store offers one. "
                   "For Steam games, Steam for Linux runs Windows games with Proton.")}


INSTALLER_MARKERS = tuple(marker for text in ("Inno Setup", "Nullsoft", "InstallShield")
                          for marker in (text.encode(), text.encode("utf-16-le")))
NAME_AFFIX = re.compile(r"^(?i:setup|install(?:er)?)(?:[-_ ]+|(?=[A-Z]))|"
                        r"(?:[-_ ]+(?i:setup|install(?:er)?)|(?<=[a-z])(?:Setup|Installer?))$")
# Platform and build words that end a game name, such as Game-Win64-Shipping or _x64.
NAME_TAIL = re.compile(r"[-_ .](?:win(?:32|64)|x(?:64|86)|(?:32|64)[-_ ]?bit|shipping|"
                       r"dx(?:9|10|11|12)|vulkan|gog|multi\d*)(?![a-z]).*$", re.I)
NAME_VERSION = re.compile(r"^(?:v?\d+(?:\.\d+)+[a-z]?|v\d+|build\d+|r\d+|\d{5,})$", re.I)
SMALL_WORDS = {"a", "an", "and", "at", "by", "for", "in", "of", "on", "or", "the", "to"}
ROMAN = re.compile(r"^(?=[ivx])(?:x{0,3})(?:ix|iv|v?i{0,3})$")
GENERIC_NAMES = {"", "setup", "install", "installer", "game", "launcher", "start", "play",
                 "main", "run", "app", "client", "bin", "bin32", "bin64", "binaries", "win32",
                 "win64", "x64", "x86", "release", "retail", "shipping", "exe", "disc",
                 "cdrom", "dvd"}
NAME_STOPS = {"downloads", "desktop", "documents", "games", "gog games", "program files",
              "program files (x86)", "drive_c", "steamapps", "common", "home", "tmp", "media",
              "mnt", "opt", "usr", "run"}


def looks_like_installer(path):
    """Whether a Windows file is probably a setup program rather than a game."""
    path = Path(path)
    if path.suffix.lower() == ".msi" or re.search(r"setup|install", path.stem, re.I):
        return True
    try:
        with path.open("rb") as stream:
            data = stream.read(STORE_SCAN_BYTES)
    except OSError:
        return False
    return any(marker in data for marker in INSTALLER_MARKERS)


def _clean_name(text, installer):
    if installer:
        text = NAME_AFFIX.sub("", text)
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", text)
    text = NAME_TAIL.sub("", text)
    words = []
    for word in re.split(r"[_\s]+", text):
        if NAME_VERSION.match(word):
            break
        if word:
            words.append(word)
    if len(words) == 1 and not re.search(r"[-.]", words[0]):
        words = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", words[0]).split()
    name = " ".join(words).strip(" -.")
    if name and name == name.lower():
        name = " ".join(word.upper() if ROMAN.match(word) else
                        word if index and word in SMALL_WORDS else word[:1].upper() + word[1:]
                        for index, word in enumerate(name.split()))
    return name


def suggest_name(path, mode="installer"):
    """Guess a readable game name from an installer or game file path, or return ""."""
    if not isinstance(path, str) or "\0" in path:
        return ""
    path = Path(path)
    stem = _clean_name(path.stem, installer=mode != "existing")
    folder = ""
    home = Path.home()
    for parent in list(path.parents)[:4]:
        if parent in (home, Path(parent.anchor)) or parent.name.lower() in NAME_STOPS:
            break
        folder = _clean_name(parent.name, installer=False)
        if folder.lower() not in GENERIC_NAMES:
            break
    stem = stem if stem.lower() not in GENERIC_NAMES and len(stem) > 1 else ""
    folder = folder if folder.lower() not in GENERIC_NAMES and len(folder) > 3 else ""
    # Installed games usually live in a readably named folder; installers carry the name.
    return (folder or stem) if mode == "existing" else (stem or folder)


def check_source(value, mode="installer"):
    """Describe a chosen game or installer file: a suggested name, its kind, and warnings."""
    if not isinstance(value, str) or not value.startswith("/") or "\0" in value:
        return {"warning": None, "name": "", "kind": None}
    path = Path(value)
    if not path.is_file():
        return {"warning": None, "name": "", "kind": None}
    return {"warning": web_installer(path), "name": suggest_name(value, mode),
            "kind": "installer" if looks_like_installer(path) else "exe"}


def game_slug(name):
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")
    return slug[:40].rstrip("-") or "game"


def check_runner(value):
    """Check a Wine executable and its wineserver without running either."""
    if not isinstance(value, str) or not value or "\0" in value or not Path(value).is_absolute():
        return {"error": "Enter the absolute path to a Wine executable, such as /usr/bin/wine."}
    path = Path(value)
    if path.is_dir():
        return {"error": "This is a folder. Choose the wine executable inside its bin folder."}
    if not path.is_file() or not os.access(path, os.X_OK):
        return {"error": f"No executable Wine program found at {path}."}
    if path.name.lower() == "proton":
        return {"error": "Proton's wrapper isn't supported. Choose Wine or Wine-GE's bin/wine."}
    server = path.parent / "wineserver"
    if not server.is_file() or not os.access(server, os.X_OK):
        return {"error": f"No matching wineserver found beside it in {path.parent}."}
    return {"error": ""}


def default_runner():
    if batocera.active():
        found = batocera.runners()
        return found[0]["path"] if found else ""
    for candidate in ("/usr/bin/wine", shutil.which("wine")):
        if candidate and not check_runner(candidate)["error"]:
            return candidate
    return ""


def desktop_exec(path):
    """Quote a program path for a .desktop Exec line, which has its own quoting rules."""
    return path.replace("\\", "\\\\").replace('"', '\\"').replace(
        "`", "\\`").replace("$", "\\$").replace("%", "%%")


def applications_folder():
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "applications"


def desktop_folder():
    """Return the user's desktop folder, or None when there isn't one."""
    home = Path.home()
    path = home / "Desktop"
    settings = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs"
    try:
        for line in settings.read_text().splitlines():
            match = re.fullmatch(r'\s*XDG_DESKTOP_DIR\s*=\s*"(.*)"\s*', line)
            if match:
                value = match.group(1)
                if value.startswith("$HOME"):
                    value = str(home) + value[len("$HOME"):]
                path = Path(value)
    except OSError:
        pass
    # user-dirs.dirs points a disabled folder at $HOME itself.
    if not path.is_absolute() or path.resolve() == home.resolve() or not path.is_dir():
        return None
    return path


def places():
    home = Path.home()
    found = [("Home", home)] + [(name, home / name) for name in (
        "Desktop", "Downloads", "Documents", "Games")]
    user = getpass.getuser()
    for media in (Path("/media") / user, Path("/run/media") / user):
        try:
            found += [(drive.name, drive) for drive in sorted(media.iterdir())]
        except OSError:
            pass
    if batocera.active():
        found = [("Windows installers", batocera.ROMS.parent / "windows_installers"),
                 ("Windows games", batocera.ROMS), ("Userdata", Path("/userdata"))]
        # Batocera mounts USB drives straight under /media.
        try:
            found += [(drive.name, drive) for drive in sorted(Path("/media").iterdir())]
        except OSError:
            pass
    found.append(("Computer", Path("/")))
    return [{"label": label, "path": str(path)} for label, path in found if path.is_dir()]


def browse(path, kind="installer", hidden=False):
    if kind not in BROWSE_KINDS:
        raise ConfigError("unknown file picker type")
    if not isinstance(path, str) or "\0" in path:
        raise ConfigError("folder path must be text")
    requested = Path(path).expanduser() if path else Path.home()
    if not requested.is_absolute():
        raise ConfigError("folder path must be absolute")
    folder = Path(os.path.abspath(requested))
    if not folder.is_dir():
        raise ConfigError(f"folder not found: {folder}")
    extensions = BROWSE_KINDS[kind]
    entries = []
    try:
        with os.scandir(folder) as scan:
            for entry in scan:
                if not hidden and entry.name.startswith("."):
                    continue
                try:
                    is_dir = entry.is_dir()
                    is_file = not is_dir and entry.is_file()
                except OSError:
                    continue
                if is_file:
                    if extensions is None:
                        if not os.access(entry.path, os.X_OK):
                            continue
                    elif Path(entry.name).suffix.lower() not in extensions:
                        continue
                elif not is_dir:
                    continue
                entries.append({"name": entry.name, "path": str(folder / entry.name),
                                "type": "folder" if is_dir else "file"})
    except OSError as exc:
        raise ConfigError(f"cannot open folder {folder}: {exc.strerror or exc}") from exc
    entries.sort(key=lambda item: (item["type"] != "folder", item["name"].casefold(), item["name"]))
    return {"path": str(folder), "parent": str(folder.parent) if folder.parent != folder else "",
            "entries": entries[:MAX_BROWSE_ENTRIES],
            "truncated": len(entries) > MAX_BROWSE_ENTRIES}


class LocalSetup:
    def __init__(self, root=None, batocera_mode=None):
        self.root = Path(root or Path.home() / ".local/share/winebundle/local")
        self.lock = threading.Lock()
        self.active = None
        self.jobs = {}
        self.process = None
        # On Batocera, games live in its Windows folder and launch from its menu.
        self.batocera = batocera.active() if batocera_mode is None else batocera_mode
        self.roms = batocera.ROMS
        managed = self.batocera or graphics.system_managed()
        self.detect = (lambda: None) if managed else graphics.discrete_gpu
        # Leave inherited graphics settings alone where the system chooses the card.
        self.graphics_variables = () if managed else graphics.VARIABLES

    def _directory(self, game_id):
        if not isinstance(game_id, str) or len(game_id) > 64 or not GAME_ID.fullmatch(game_id):
            raise ConfigError("invalid local game ID")
        return self.root / game_id

    def _prefix(self, game_id, config):
        prefix = config.get("prefix")
        if prefix:
            if Path(prefix).suffix != ".wine" or not batocera.managed_path(prefix, self.roms):
                raise ConfigError("this game's Wine folder is outside Batocera's Windows folder")
            return Path(prefix)
        return self._directory(game_id) / "prefix"

    def _read(self, game_id):
        try:
            return json.loads((self._directory(game_id) / "setup.json").read_text())
        except (OSError, ValueError) as exc:
            raise ConfigError(f"cannot read local setup: {exc}") from exc

    def _write(self, game_id, config):
        path = self._directory(game_id) / "setup.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(config, indent=2) + "\n")
        temporary.replace(path)

    def preferences(self):
        try:
            stored = json.loads((self.root / "preferences.json").read_text())
        except (OSError, ValueError):
            stored = {}
        if not isinstance(stored, dict):
            stored = {}
        folders = stored.get("pickerFolders")
        if not isinstance(folders, dict):
            folders = {}
        return {"systemChecked": stored.get("systemChecked") is True,
                "discreteGpu": stored.get("discreteGpu") is not False,
                "pickerFolders": {kind: path for kind, path in folders.items()
                                  if kind in PICKER_KINDS and isinstance(path, str)}}

    def set_preferences(self, values):
        if not isinstance(values, dict) or set(values) - {"systemChecked", "discreteGpu",
                                                          "pickerFolders"}:
            raise ConfigError("unknown preference")
        with self.lock:
            current = self.preferences()
            for key in ("systemChecked", "discreteGpu"):
                if key in values:
                    if not isinstance(values[key], bool):
                        raise ConfigError(f"{key} must be true or false")
                    current[key] = values[key]
            folders = values.get("pickerFolders", {})
            if not isinstance(folders, dict):
                raise ConfigError("pickerFolders must be an object")
            for kind, path in folders.items():
                if (kind not in PICKER_KINDS or not isinstance(path, str) or len(path) > 4096
                        or "\0" in path or (path and not path.startswith("/"))):
                    raise ConfigError("invalid picker folder")
                current["pickerFolders"][kind] = path
            self.root.mkdir(parents=True, exist_ok=True)
            path = self.root / "preferences.json"
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(current, indent=2) + "\n")
            temporary.replace(path)
            if "discreteGpu" in values:
                self._refresh_launchers()
            return current

    def busy(self):
        """Describe the running operation, or return None when idle."""
        with self.lock:
            if not self.active:
                return None
            action = self.jobs.get(self.active, {}).get("action", "")
            try:
                name = self._read(self.active).get("name") or self.active
            except ConfigError:
                name = self.active
            return {"id": self.active, "action": action, "name": name}

    def list(self):
        if not self.root.exists():
            return []
        with self.lock:
            return [{**self._read(path.name),
                     **self.jobs.get(path.name, {"status": "idle", "error": ""})}
                    for path in sorted(self.root.iterdir())
                    if path.is_dir() and len(path.name) <= 64
                    and GAME_ID.fullmatch(path.name) and (path / "setup.json").is_file()]

    def get(self, game_id):
        with self.lock:
            config = self._read(game_id)
            job = dict(self.jobs.get(game_id, {"status": "idle", "error": ""}))
        directory = self._directory(game_id)
        log = directory / "activity.log"
        with log.open("rb") if log.exists() else open(os.devnull, "rb") as stream:
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell() - 65536))
            job["log"] = stream.read().decode("utf-8", errors="replace")
        candidates, recommended = [], ""
        drive = self._prefix(game_id, config) / "drive_c"
        if job["status"] != "running":
            candidates, recommended = self._executables(drive, config)
        return {"config": config, **job, "executables": candidates,
                "recommendedExecutable": recommended,
                "shortcuts": self._shortcut_status(config),
                "graphics": self._graphics_status(config),
                "batocera": self._batocera_status(game_id, config),
                "drive": str(drive),
                "directory": str(directory)}

    def _batocera_status(self, game_id, config):
        if not self.batocera and not config.get("prefix"):
            return None
        prefix = self._prefix(game_id, config) if config.get("prefix") else None
        compressed = config.get("compressed") or ""
        entry = config.get("entrypoint") or ""
        compressible = bool(
            config.get("accepted") and prefix and not compressed and prefix.is_dir()
            and entry and batocera.inside(entry, prefix) and shutil.which("mksquashfs"))
        return {"folder": str(prefix or ""), "compressed": compressed,
                "menuName": Path(compressed).stem if compressed else
                (prefix.stem if prefix else ""),
                "runner": batocera.runner_name(config.get("runner", "")),
                "compressible": compressible,
                "outside": bool(prefix and entry and not batocera.inside(entry, prefix))}

    @staticmethod
    def _executables(drive, config):
        def normalized(value):
            return re.sub(r"[^a-z0-9]", "", value.lower())

        title = normalized(config["name"])
        candidates = {}

        def add(path, relative):
            stem = normalized(path.stem)
            parts = [normalized(part) for part in relative.parts[:-1]]
            helper = bool(re.search(
                r"^(unins|uninstall|setup|install|vcredist|vc_redist|dxsetup|"
                r"unitycrashhandler|crashreport|crashpad|ue4prereq|ueprereq|"
                r"dotnet|easyanticheat|battleye)", path.stem.lower()))
            helper = helper or any(part in {
                "redist", "redistributables", "support", "installer", "commonredist"
            } for part in parts)
            score = 0
            if title and (stem == title or (
                    len(title) >= 4 and stem in {
                        title + suffix for suffix in (
                            "win64shipping", "win32shipping", "x64", "x86")
                    })):
                score += 100
            if title and title in parts:
                score += 30
            if stem in ("game", "startgame") or stem.endswith("shipping"):
                score += 20
            if "launcher" in stem:
                score -= 10
            if helper:
                score -= 1000
            candidates[str(path.absolute())] = score

        def scan_error(exc):
            raise ConfigError(f"cannot scan installed executables: {exc}") from exc

        if drive.is_dir():
            for root, folders, files in os.walk(drive, followlinks=False, onerror=scan_error):
                base = Path(root)
                folders[:] = [
                    folder for folder in folders
                    if not (base / folder).is_symlink()
                    and not (base == drive and folder.lower() == "windows")
                ]
                for filename in files:
                    path = base / filename
                    if path.suffix.lower() == ".exe" and path.is_file():
                        add(path, path.relative_to(drive))
        if config["mode"] == "existing":
            source = Path(config["source"])
            if source.is_file():
                add(source, Path(source.name))
                candidates[str(source.absolute())] = 2000
        ranked = sorted(candidates, key=lambda path: (-candidates[path], path.casefold(), path))
        recommended = ""
        if ranked and candidates[ranked[0]] >= 0:
            if len(ranked) == 1 or candidates[ranked[0]] - candidates[ranked[1]] >= 20:
                recommended = ranked[0]
        return ranked[:300], recommended

    @staticmethod
    def _file(value, label, executable=False):
        if (not isinstance(value, str) or not value or "\0" in value
                or not Path(value).is_absolute()):
            raise ConfigError(f"{label} must be an absolute file path")
        path = Path(value).expanduser()
        if not path.is_file() or (executable and not os.access(path, os.X_OK)):
            raise ConfigError(f"{label} is missing or not executable: {path}")
        return str(path.absolute())

    def create(self, values):
        name = values.get("name")
        if not isinstance(name, str) or not name.strip() or any(c in name for c in "\r\n\0"):
            raise ConfigError("game name is required and must be a single line")
        runner = self._file(values.get("runner"), "Wine runner", executable=True)
        server = self._file(str(Path(runner).parent / "wineserver"), "matching wineserver", True)
        mode = values.get("mode")
        if mode not in ("installer", "existing"):
            raise ConfigError("choose installer or existing game")
        source = self._file(values.get("source"), "installer or game EXE")
        if Path(source).suffix.lower() not in (".exe", ".msi") or (
                mode == "existing" and Path(source).suffix.lower() != ".exe"):
            raise ConfigError("choose an EXE game, or EXE/MSI installer")
        warning = web_installer(source)
        if warning and values.get("allowWebInstaller") is not True:
            raise ConfigError(f"{warning['message']} {warning['advice']}")
        arch = values.get("arch", "win64")
        if arch not in ("win32", "win64"):
            raise ConfigError("architecture must be win32 or win64")
        args = values.get("installArgs", [])
        if not isinstance(args, list) or any(not isinstance(x, str) or "\0" in x for x in args):
            raise ConfigError("installer arguments must be a list of strings")
        gpu = values.get("gpu", "")
        if not isinstance(gpu, str) or any(c in gpu for c in "\0\r\n"):
            raise ConfigError("GPU filter must be a single line")
        dxvk = values.get("dxvk", "")
        if not isinstance(dxvk, str):
            raise ConfigError("DXVK path must be a string")
        if dxvk:
            for platform in (("x64", "x32") if arch == "win64" else ("x32",)):
                for dll in ("d3d11.dll", "dxgi.dll"):
                    self._file(str(Path(dxvk) / platform / dll), "DXVK DLL")
        config = dict(name=name.strip(), runner=runner, wineserver=server, mode=mode,
                      source=source, arch=arch, installArgs=args, gpu=gpu, dxvk=dxvk,
                      entrypoint=source if mode == "existing" else "", args=[],
                      prepared=False, accepted=False)
        with self.lock:
            if self.active:
                raise ConfigError("another local operation is running")
            self.root.mkdir(parents=True, exist_ok=True)
            base = game_slug(config["name"])
            for number in range(1, 1000):
                game_id = base if number == 1 else f"{base}-{number}"
                try:
                    self._directory(game_id).mkdir(mode=0o700)
                    break
                except FileExistsError:
                    continue
            else:
                raise ConfigError("too many setups share this game name")
            config["id"] = game_id
            if self.batocera:
                try:
                    config["prefix"] = str(batocera.new_prefix(config["name"], self.roms))
                except OSError as exc:
                    self._directory(game_id).rmdir()
                    raise ConfigError(f"cannot create the game in {self.roms}: {exc}") from exc
            self._write(game_id, config)
        return game_id

    def remove(self, game_id):
        """Delete a setup: its Wine environment, launcher and shortcuts.

        An installed game's own folder (chosen with "existing") is outside the setup and
        is kept.
        """
        with self.lock:
            directory = self._directory(game_id)
            if self.active == game_id:
                raise ConfigError("stop this game's installer or game before removing it")
            if directory.is_symlink() or not directory.is_dir():
                raise ConfigError("this game is no longer in the library")
            try:
                config = self._read(game_id)
            except ConfigError:
                config = {}
            filename = f"winebundle-{game_id}.desktop"
            for key in ("desktop", "desktopShortcut"):
                shortcut = Path(config.get(key) or "")
                if shortcut.name == filename and (shortcut.is_file() or shortcut.is_symlink()):
                    shortcut.unlink()
            server = config.get("wineserver")
            try:
                prefix = self._prefix(game_id, config)
            except ConfigError:
                prefix = None
            if server and prefix and prefix.is_dir():
                # A game started from a shortcut may still be using this prefix.
                env = {key: value for key, value in os.environ.items()
                       if not key.startswith("WINE")}
                if self.batocera:
                    env.update(batocera.wine_environment(config.get("runner", server)))
                env["WINEPREFIX"] = str(prefix)
                try:
                    subprocess.run([server, "-k"], env=env, timeout=15, check=False,
                                   stdin=subprocess.DEVNULL, capture_output=True)
                except (OSError, subprocess.SubprocessError):
                    pass
            listed = False
            if prefix and config.get("prefix") and prefix.is_dir():
                _remove_tree(prefix)
                listed = True
            compressed = Path(config.get("compressed") or "")
            if (compressed.suffix == ".wsquashfs" and batocera.managed_path(compressed, self.roms)
                    and compressed.is_file()):
                compressed.unlink()
                listed = True
            _remove_tree(directory)
            self.jobs.pop(game_id, None)
            if listed:
                batocera.reload_games()
            return {"removed": game_id, "name": config.get("name") or game_id,
                    "kept": config.get("source", "") if config.get("mode") == "existing"
                    else ""}

    def _graphics_status(self, config):
        """Which card this game uses. A game's own choice overrides the app-wide default."""
        card = self.detect()
        choice = config.get("discreteGpu")
        default = self.preferences()["discreteGpu"]
        use = card is not None and (default if choice is None else choice)
        return {"available": card is not None, "name": card["name"] if card else "",
                "discrete": bool(use), "choice": choice, "default": default,
                "env": card["env"] if use else {}}

    def _environment(self, game_id, config):
        env = os.environ.copy()
        for key in ("WINEPREFIX", "WINEARCH", "WINEDLLOVERRIDES", "WINELOADER",
                    "WINESERVER", "DXVK_FILTER_DEVICE_NAME") + self.graphics_variables:
            env.pop(key, None)
        env.update(WINEPREFIX=str(self._prefix(game_id, config)),
                   WINEDEBUG="-all,+err", WINESERVER=config["wineserver"])
        if self.batocera:
            env.update(batocera.wine_environment(config["runner"]))
        if config["gpu"]:
            env["DXVK_FILTER_DEVICE_NAME"] = config["gpu"]
        env.update(self._graphics_status(config)["env"])
        return env

    def start(self, game_id, action, values):
        if action not in ("prepare", "test", "play", "compress", "runtime-check",
                           "runtime-install", "mono-check", "mono-install"):
            raise ConfigError("unknown local operation")
        with self.lock:
            if self.active:
                raise ConfigError("another local operation is running")
            config = self._read(game_id)
            if config.get("compressed"):
                raise ConfigError("this game is compressed for Batocera; play it from "
                                  "Batocera's Windows menu")
            if action == "compress":
                status = self._batocera_status(game_id, config)
                if not status or not status["compressible"]:
                    raise ConfigError("only saved Batocera games installed in their own "
                                      "Wine folder can be compressed")
                target = self._prefix(game_id, config).with_suffix(".wsquashfs")
                if target.exists():
                    raise ConfigError(f"{target.name} already exists in {target.parent}")
            if action == "prepare" and config["prepared"]:
                raise ConfigError("this setup is already prepared")
            if action == "mono-install":
                recovery = config.get("monoRecovery")
                if not isinstance(recovery, dict) or not recovery.get("detected"):
                    raise ConfigError("no confirmed Wine Mono blocker is available to repair")
                if not recovery.get("canInstall"):
                    raise ConfigError(recovery.get("mappingReason") or
                                      recovery.get("runtime", {}).get("reason") or
                                      "this prefix is not eligible for automatic Wine Mono installation")
                self._file(config["runner"], "Wine runner", executable=True)
                self._file(config["wineserver"], "matching wineserver", executable=True)
            if action == "mono-check":
                if not self._prefix(game_id, config).is_dir():
                    raise ConfigError("prepare the game's Wine prefix first")
                entry = values.get("entrypoint") or config.get("entrypoint") or config["source"]
                entry = self._file(entry, "application EXE")
                if Path(entry).suffix.lower() != ".exe":
                    raise ConfigError("application entrypoint must be an EXE")
                config = {**config, "_monoCheckEntry": entry}
            if action in ("runtime-check", "runtime-install"):
                if not config["prepared"] or not self._prefix(game_id, config).is_dir():
                    raise ConfigError("prepare the game's Wine prefix first")
                arch = values.get("architecture")
                if arch not in ("auto", "x86", "x64"):
                    raise ConfigError("choose automatic, x86, or x64 runtime detection")
                entry = self._file(values.get("entrypoint"), "game EXE")
                if Path(entry).suffix.lower() != ".exe":
                    raise ConfigError("game entrypoint must be an EXE")
                if arch == "auto":
                    arch = windows_runtime.pe_architecture(entry)
                    if arch not in ("x86", "x64"):
                        raise ConfigError("could not detect the game EXE architecture; "
                                          "choose x86 or x64 manually")
                if config["arch"] == "win32" and arch == "x64":
                    raise ConfigError("a 32-bit Wine prefix cannot install the x64 runtime")
                self._file(config["runner"], "Wine runner", executable=True)
                self._file(config["wineserver"], "matching wineserver", executable=True)
                config.get("runtimeReports", {}).pop(arch, None)
                self._write(game_id, config)
                config = {**config, "_runtimeArch": arch, "_runtimeEntry": entry}
            if action == "play":
                if not config["prepared"] or not config["accepted"]:
                    raise ConfigError("test gameplay and save the game before playing")
                self._file(config["entrypoint"], "game EXE")
                self._file(config["runner"], "Wine runner", executable=True)
                self._file(config["wineserver"], "matching wineserver", executable=True)
            if action == "test":
                if not config["prepared"]:
                    raise ConfigError("prepare the prefix first")
                config["entrypoint"] = self._file(values.get("entrypoint"), "game EXE")
                if Path(config["entrypoint"]).suffix.lower() != ".exe":
                    raise ConfigError("game entrypoint must be an EXE")
                args = values.get("args", [])
                if not isinstance(args, list) or any(not isinstance(x, str) or "\0" in x for x in args):
                    raise ConfigError("game arguments must be a list of strings")
                config.update(args=args, accepted=False)
                self._write(game_id, config)
            if action in ("prepare", "test", "play") and config.pop("monoRecovery", None):
                self._write(game_id, config)
            self.active = game_id
            self.jobs[game_id] = {"status": "running", "action": action, "error": ""}
            threading.Thread(target=self._run, args=(game_id, action, config), daemon=True).start()

    def stop(self, game_id):
        with self.lock:
            if self.active != game_id:
                raise ConfigError("this setup has no running operation")
            config = self._read(game_id)
            self.jobs[game_id]["cancelled"] = True
            if self.process and self.process.poll() is None:
                os.killpg(self.process.pid, signal.SIGTERM)
            subprocess.run([config["wineserver"], "-k"],
                           env=self._environment(game_id, config),
                           check=True, timeout=15, capture_output=True)

    def cancel_mono(self, game_id):
        with self.lock:
            if self.active == game_id:
                raise ConfigError("close the game or installer before cancelling recovery")
            config = self._read(game_id)
            if not config.pop("monoRecovery", None):
                raise ConfigError("there is no Wine Mono recovery to cancel")
            self._write(game_id, config)
            return {"cancelled": True}

    def _run(self, game_id, action, config):
        directory = self._directory(game_id)
        env = self._environment(game_id, config)
        compressed = (self._prefix(game_id, config).with_suffix(".wsquashfs")
                      if action == "compress" else None)
        error = ""
        try:
            with (directory / "activity.log").open("a", buffering=1) as log:
                def run(arguments, cwd, extra=None, timeout=None, capture=False, allowed=(0,)):
                    with self.lock:
                        if self.jobs[game_id].get("cancelled"):
                            raise ConfigError("operation stopped by user")
                        log.write(f"\n$ {shlex.join(arguments)}\n")
                        output = tempfile.TemporaryFile() if capture else None
                        try:
                            process = subprocess.Popen(
                                arguments, cwd=cwd, env={**env, **(extra or {})},
                                stdout=output or log, stderr=subprocess.STDOUT, start_new_session=True)
                        except OSError:
                            if output:
                                output.close()
                            raise
                        self.process = process
                    try:
                        code = process.wait(timeout=timeout)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                        raise
                    finally:
                        if output:
                            output.seek(0)
                            text = output.read().decode("utf-8", errors="replace")
                            output.close()
                            log.write(text)
                    log.write(f"Exit status: {code}\n")
                    if code not in allowed:
                        raise subprocess.CalledProcessError(
                            code, arguments, output=text if capture else None)
                    return text if capture else ""

                if action == "prepare":
                    version = subprocess.run(
                        [config["runner"], "--version"], env=env, check=True,
                        capture_output=True, text=True, timeout=15)
                    config["runnerVersion"] = version.stdout.strip()
                    log.write(f"Selected runner: {config['runnerVersion']}\n")
                    if not config["prepared"]:
                        # wineboot must finish before installer processes start.
                        run([config["runner"], "wineboot", "-i"], directory,
                            {"WINEARCH": config["arch"], "WINEDLLOVERRIDES": "mscoree,mshtml="},
                            timeout=180)
                        run([config["wineserver"], "-w"], directory, timeout=180)
                    if Path(config["source"]).suffix.lower() == ".exe" and wine_mono.clr_header(
                            config["source"]):
                        override = run([config["runner"], "reg", "query",
                                        r"HKCU\Software\Wine\DllOverrides", "/v", "mscoree"],
                                       directory, timeout=30, capture=True, allowed=(0, 1))
                        runtime = wine_mono.status(
                            self._prefix(game_id, config), config["runner"], override)
                        selected, reason = self._mono_package(config)
                        runtime["canInstall"] = (
                            runtime["state"] == "missing" and selected is not None)
                        config["monoCheck"] = {
                            "entrypoint": config["source"], "clrHeader": True,
                            "runtime": runtime, "package": selected,
                            "mappingReason": reason,
                        }
                        log.write("Managed runtime preflight: CLR header found; " +
                                  (runtime["provider"] or "Wine Mono was not found") +
                                  ". This hint alone does not block launch.\n")
                    if config["dxvk"]:
                        platforms = [("x32", "system32")] if config["arch"] == "win32" else [
                            ("x64", "system32"), ("x32", "syswow64")]
                        for platform, system in platforms:
                            for dll in ("d3d11", "dxgi"):
                                target = (self._prefix(game_id, config) / "drive_c/windows"
                                          / system / f"{dll}.dll")
                                target.unlink(missing_ok=True)
                                shutil.copyfile(Path(config["dxvk"]) / platform / f"{dll}.dll",
                                                target)
                        for dll in ("d3d11", "dxgi"):
                            run([config["runner"], "reg", "add",
                                 r"HKCU\Software\Wine\DllOverrides", "/v", dll,
                                 "/d", "native,builtin", "/f"], directory, timeout=30)
                    if config["mode"] == "installer":
                        command = [config["runner"]]
                        if Path(config["source"]).suffix.lower() == ".msi":
                            command += ["msiexec", "/i"]
                        run(command + [config["source"]] + config["installArgs"],
                            Path(config["source"]).parent, capture=True)
                        run([config["wineserver"], "-w"], directory)
                    with self.lock:
                        if self.jobs[game_id].get("cancelled"):
                            raise ConfigError("operation stopped by user")
                        config["prepared"] = True
                        self._write(game_id, config)
                elif action in ("runtime-check", "runtime-install"):
                    arch = config.pop("_runtimeArch")
                    entry = config.pop("_runtimeEntry")
                    prefix = self._prefix(game_id, config)
                    executable_arch = windows_runtime.pe_architecture(entry)
                    log.write(f"Game executable architecture: {executable_arch or 'unknown'}\n")

                    def inspect_runtime():
                        missing = windows_runtime.inspect_files(prefix, config["arch"], arch)
                        key = rf"HKLM\Software\Microsoft\VisualStudio\14.0\VC\Runtimes\{arch}"
                        output = run([config["runner"], "reg", "query", key], directory,
                                     timeout=30, capture=True, allowed=(0, 1))
                        return missing, windows_runtime.registration(output)

                    missing, version = inspect_runtime()
                    needs_d3dcompiler = windows_runtime.uses_d3dcompiler(entry)
                    d3d_missing = (windows_runtime.inspect_d3dcompiler(
                        prefix, config["arch"], executable_arch)
                        if needs_d3dcompiler and executable_arch in ("x86", "x64") else [])
                    if action == "runtime-install" and (missing or not version):
                        with tempfile.TemporaryDirectory(prefix="winebundle-vcredist-") as temp:
                            installer = Path(temp) / f"vc_redist.{arch}.exe"
                            log.write("Downloading the Microsoft runtime over HTTPS. "
                                      "Publisher signature is not independently verified.\n")
                            digest = windows_runtime.download(arch, installer)
                            log.write(f"Installer SHA-256: {digest}\n")
                            with tempfile.NamedTemporaryFile(
                                    prefix="winebundle-vcredist-", suffix=".log",
                                    dir=prefix / "drive_c", delete=False) as installer_log:
                                log_path = Path(installer_log.name)
                            try:
                                run([config["runner"], str(installer), "/install", "/quiet",
                                     "/norestart", "/log", f"C:\\{log_path.name}"],
                                    directory, timeout=600)
                                run([config["wineserver"], "-w"], directory, timeout=180)
                            finally:
                                try:
                                    with log_path.open("rb") as details:
                                        details.seek(0, 2)
                                        length = details.tell()
                                        details.seek(max(0, length - 262144))
                                        data = details.read()
                                        encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8"
                                        text = data.decode(encoding, errors="replace")
                                    if text:
                                        log.write("\nMicrosoft installer log" +
                                                  (" (last 256 KiB)" if length > 262144 else "") +
                                                  f":\n{text}\n")
                                finally:
                                    log_path.unlink(missing_ok=True)
                        missing, version = inspect_runtime()
                        if missing or not version:
                            raise ConfigError("runtime installation could not be verified; "
                                              f"missing or wrong-architecture DLLs: {', '.join(missing) or 'none'}; "
                                              f"registered version: {version or 'not found'}")
                    if action == "runtime-install" and needs_d3dcompiler and d3d_missing:
                        log.write("Installing Microsoft's native DirectX 43 shader compiler "
                                  "with winetricks. This can fix HLSL games that fail with "
                                  "Wine's built-in compiler.\n")
                        run([windows_runtime.winetricks(), "-q", "d3dcompiler_43"],
                            directory, timeout=600)
                        run([config["wineserver"], "-w"], directory, timeout=180)
                        d3d_missing = windows_runtime.inspect_d3dcompiler(
                            prefix, config["arch"], executable_arch)
                        if d3d_missing:
                            raise ConfigError("DirectX shader compiler installation could not "
                                              "be verified")
                    report = {"architecture": arch, "entrypoint": entry,
                              "executableArchitecture": executable_arch,
                              "missing": missing, "version": version,
                              "ready": not missing and bool(version),
                              "d3dcompiler43": {
                                  "required": needs_d3dcompiler,
                                  "missing": d3d_missing,
                                  "ready": not needs_d3dcompiler or not d3d_missing}}
                    log.write(f"VC runtime {arch}: " +
                              (f"registered {version}; required DLL architecture checks passed"
                               if report["ready"] else
                               f"not verified; missing or wrong-architecture DLLs: "
                               f"{', '.join(missing) or 'none'}; registered version: {version or 'not found'}")
                              + ". File versions were not independently verified.\n")
                    if needs_d3dcompiler:
                        log.write("DirectX shader compiler: " +
                                  ("native d3dcompiler_43.dll architecture verified.\n"
                                   if not d3d_missing else
                                   "missing or not native; Wine's built-in compiler may reject "
                                   "the game's shaders.\n"))
                    with self.lock:
                        if self.jobs[game_id].get("cancelled"):
                            raise ConfigError("operation stopped by user")
                        config.setdefault("runtimeReports", {})[arch] = report
                        self._write(game_id, config)
                elif action == "mono-check":
                    entry = config.pop("_monoCheckEntry")
                    override = run([config["runner"], "reg", "query",
                                    r"HKCU\Software\Wine\DllOverrides", "/v", "mscoree"],
                                   directory, timeout=30, capture=True, allowed=(0, 1))
                    runtime = wine_mono.status(
                        self._prefix(game_id, config), config["runner"], override)
                    selected, reason = self._mono_package(config)
                    runtime["canInstall"] = runtime["state"] == "missing" and selected is not None
                    config["monoCheck"] = {
                        "entrypoint": entry,
                        "clrHeader": wine_mono.clr_header(entry),
                        "runtime": runtime,
                        "package": selected,
                        "mappingReason": reason,
                    }
                    log.write("Managed runtime preflight: " +
                              (f"CLR header found; " if config["monoCheck"]["clrHeader"] else
                               "no CLR header found; ") +
                              f"{runtime['provider'] or 'Wine Mono not found'}.\n")
                    self._write(game_id, config)
                elif action == "mono-install":
                    selected, reason = self._mono_package(config)
                    if selected is None:
                        raise ConfigError(reason)
                    prefix = self._prefix(game_id, config)
                    recovery = config["monoRecovery"]
                    with tempfile.TemporaryDirectory(prefix="winebundle-mono-") as temp:
                        installer = Path(temp) / selected["filename"]
                        log.write(
                            f"Downloading Wine Mono {selected['version']} from verified "
                            "upstream metadata over HTTPS.\n")
                        digest = wine_mono.download(selected, installer)
                        log.write(f"Wine Mono installer SHA-256: {digest}\n")
                        run([config["runner"], "msiexec", "/i", str(installer), "/qn"],
                            directory, timeout=600, capture=True)
                        run([config["wineserver"], "-w"], directory, timeout=180)
                    override = run([config["runner"], "reg", "query",
                                    r"HKCU\Software\Wine\DllOverrides", "/v", "mscoree"],
                                   directory, timeout=30, capture=True, allowed=(0, 1))
                    runtime = wine_mono.status(prefix, config["runner"], override)
                    if runtime["state"] != "ready":
                        raise ConfigError("Wine Mono installation could not be verified")
                    recovery["runtime"] = runtime
                    recovery["installed"] = True
                    config["monoRecovery"] = recovery
                    config["monoCheck"] = {
                        "entrypoint": recovery.get("values", {}).get("entrypoint") or
                                      config.get("entrypoint") or config["source"],
                        "clrHeader": wine_mono.clr_header(
                            config.get("entrypoint") or config["source"]),
                        "runtime": runtime, "package": selected, "mappingReason": "",
                    }
                    log.write(f"Wine Mono {selected['version']} is available through "
                              f"{runtime['provider']}: {runtime['path'] or 'registry configuration'}.\n")
                    self._write(game_id, config)
                elif action == "compress":
                    prefix = self._prefix(game_id, config)
                    run(batocera.compress_command(prefix, compressed), directory)
                    with self.lock:
                        if self.jobs[game_id].get("cancelled"):
                            raise ConfigError("operation stopped by user")
                        config["compressed"] = str(compressed)
                        self._write(game_id, config)
                    # Batocera would list both, so the compressed file replaces the folder.
                    _remove_tree(prefix)
                    batocera.set_runner(compressed.name, batocera.runner_name(config["runner"]))
                    batocera.reload_games()
                    log.write(f"Compressed to {compressed}\n")
                else:
                    game_directory = Path(config["entrypoint"]).parent
                    game_arch = windows_runtime.pe_architecture(config["entrypoint"])
                    if game_arch in ("x86", "x64") and windows_runtime.uses_d3dcompiler(
                            config["entrypoint"]):
                        compiler_missing = windows_runtime.inspect_d3dcompiler(
                            self._prefix(game_id, config), config["arch"], game_arch)
                        if compiler_missing:
                            raise ConfigError(
                                "this game uses DirectX shader compilation, but the native "
                                "Microsoft d3dcompiler_43.dll is missing. Install the runtime "
                                "from the troubleshooting panel before testing it again")
                    dumps_before, snapshot_error = self._minidump_snapshot(game_directory)
                    if snapshot_error:
                        log.write(f"Could not snapshot existing crash dumps: {snapshot_error}\n")
                    try:
                        run([config["runner"], config["entrypoint"]] + config["args"],
                            game_directory, capture=True)
                    except subprocess.CalledProcessError:
                        self._log_new_minidumps(log, game_directory, dumps_before)
                        raise
                    run([config["wineserver"], "-w"], directory)
        except (ConfigError, OSError, subprocess.SubprocessError) as exc:
            error = str(exc)
            diagnostic = wine_mono.blocker(getattr(exc, "output", ""))
            if diagnostic:
                try:
                    override = subprocess.run(
                        [config["runner"], "reg", "query",
                         r"HKCU\Software\Wine\DllOverrides", "/v", "mscoree"],
                        env=env, capture_output=True, text=True, timeout=30)
                    runtime = wine_mono.status(
                        self._prefix(game_id, config), config["runner"], override.stdout)
                except (OSError, subprocess.SubprocessError) as runtime_error:
                    runtime = {
                        "state": "unknown", "provider": "", "path": "", "canInstall": False,
                        "reason": f"Wine could not inspect the runtime configuration: {runtime_error}",
                    }
                selected, reason = self._mono_package(config)
                retry_values = ({"entrypoint": config.get("entrypoint", ""),
                                 "args": config.get("args", [])}
                                if action == "test" else {})
                recovery = wine_mono.recovery(
                    action, retry_values, diagnostic, config["runner"],
                    self._prefix(game_id, config), selected, runtime)
                recovery["mappingReason"] = reason or recovery["mappingReason"]
                config["monoRecovery"] = recovery
                self._write(game_id, config)
                error = ("This app needs a .NET runtime. Wine reports that Wine Mono "
                         "is missing from this app's prefix." if runtime["state"] in ("missing", "unknown")
                         else "Wine reports that Wine Mono is missing, but this prefix "
                         f"is configured for {runtime['provider']}. Winebundle preserved "
                         "that configuration; check the runtime conflict.")
            if compressed and not config.get("compressed"):
                compressed.unlink(missing_ok=True)
            with (directory / "activity.log").open("a") as log:
                log.write(f"\nERROR: {error}\n")
                try:
                    subprocess.run([config["wineserver"], "-k"], env=env,
                                   stdout=log, stderr=subprocess.STDOUT,
                                   check=True, timeout=15)
                except (OSError, subprocess.SubprocessError) as cleanup_error:
                    error += f"; prefix shutdown failed: {cleanup_error}"
                    log.write(f"\nERROR: {cleanup_error}\n")
        finally:
            with self.lock:
                if self.jobs[game_id].get("cancelled"):
                    error = "operation stopped by user"
                self.jobs[game_id] = {"status": "failed" if error else "finished",
                                     "action": action, "error": error}
                self.active = None
                self.process = None

    @staticmethod
    def _mono_package(config):
        try:
            selected = wine_mono.package(config["runner"], config.get("runnerVersion", ""))
            return selected, ""
        except ConfigError as exc:
            return None, str(exc)

    @staticmethod
    def _minidump_snapshot(directory):
        try:
            snapshot = {}
            for path in directory.glob("*.dmp"):
                stat = path.stat()
                snapshot[path.name] = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
            return snapshot, ""
        except OSError as exc:
            return None, str(exc)

    @staticmethod
    def _log_new_minidumps(log, directory, before):
        if before is None:
            log.write("Crash dump inspection skipped because the existing dump snapshot failed.\n")
            return
        try:
            dumps = sorted(directory.glob("*.dmp"))
        except OSError as exc:
            log.write(f"Could not list crash dumps: {exc}\n")
            return
        for path in dumps:
            try:
                stat = path.stat()
            except OSError as exc:
                log.write(f"Could not inspect crash dump {path.name}: {exc}\n")
                continue
            if before.get(path.name) == (stat.st_mtime_ns, stat.st_size, stat.st_ino):
                continue
            try:
                details = windows_runtime.minidump_exception(path)
            except (OSError, ValueError) as exc:
                log.write(f"Could not read crash dump {path.name}: {exc}\n")
                continue
            if details is None:
                log.write(f"New dump {path.name} has no readable Windows exception record.\n")
                continue
            message = f"Windows crash dump {path.name}: exception 0x{details['code']:08X}"
            if details["code"] == 0xC0000005:
                message += " (access violation"
                if details["access"]:
                    message += f" attempting to {details['access']}"
                if details["target"] is not None:
                    message += f" address 0x{details['target']:X}"
                message += ")"
            if details["module"]:
                module_name = details["module"].replace("\\", "/").rsplit("/", 1)[-1]
                message += f" in {module_name}"
            message += f" at 0x{details['address']:X}\n"
            log.write(message)

    def save(self, game_id, accepted, menu=True, desktop=False):
        if not isinstance(menu, bool) or not isinstance(desktop, bool):
            raise ConfigError("shortcut choices must be true or false")
        with self.lock:
            if self.active:
                raise ConfigError("close the game/installer before saving")
            config = self._read(game_id)
            job = self.jobs.get(game_id, {})
            if (accepted is not True or job.get("action") != "test"
                    or job.get("status") != "finished"):
                raise ConfigError("complete a test and confirm gameplay works before saving")
            if config.get("prefix"):
                prefix = self._prefix(game_id, config)
                batocera.write_autorun(prefix, config["entrypoint"], config["args"])
                config.update(accepted=True, launcher="", desktop="", desktopShortcut="",
                              batoceraRunner=batocera.set_runner(
                                  prefix.name, batocera.runner_name(config["runner"])))
                self._write(game_id, config)
                batocera.reload_games()
                return {"launcher": "", "desktop": "", "desktopShortcut": "",
                        "batocera": prefix.stem}
            if desktop and not desktop_folder():
                raise ConfigError("no desktop folder was found for a desktop shortcut")
            script = self._write_launcher(game_id, config)
            config["accepted"] = True
            config["launcher"] = str(script)
            self._apply_shortcuts(game_id, config, menu, desktop)
            self._write(game_id, config)
            return {"launcher": str(script), "desktop": config["desktop"],
                    "desktopShortcut": config["desktopShortcut"]}

    def _write_launcher(self, game_id, config):
        env = self._environment(game_id, config)
        script = self._directory(game_id) / "play.sh"
        keys = ("WINEPREFIX", "WINESERVER", "WINEDEBUG", "DXVK_FILTER_DEVICE_NAME") + self.graphics_variables
        assignments = {key: env[key] for key in keys if key in env}
        text = "#!/usr/bin/env bash\nset -euo pipefail\n"
        text += "unset " + " ".join(("WINEARCH", "WINEDLLOVERRIDES", "WINELOADER",
                                     "DXVK_FILTER_DEVICE_NAME") + self.graphics_variables) + "\n"
        text += "".join(f"export {key}={shlex.quote(value)}\n" for key, value in assignments.items())
        text += f"cd -- {shlex.quote(str(Path(config['entrypoint']).parent))}\n"
        text += "exec " + shlex.join([config["runner"], config["entrypoint"]] + config["args"]) + ' "$@"\n'
        try:
            if script.read_text() == text:
                return script
        except OSError:
            pass
        # Replace rather than rewrite, so a launcher that is running isn't changed under it.
        temporary = script.with_suffix(".tmp")
        temporary.write_text(text)
        temporary.chmod(0o755)
        temporary.replace(script)
        return script

    def _refresh_launchers(self):
        for directory in sorted(self.root.iterdir()) if self.root.is_dir() else []:
            if not GAME_ID.fullmatch(directory.name) or len(directory.name) > 64:
                continue
            try:
                config = self._read(directory.name)
                if config.get("accepted") and Path(config.get("launcher") or "").is_file():
                    self._write_launcher(directory.name, config)
            except (ConfigError, OSError, KeyError, TypeError):
                continue

    def refresh_launchers(self):
        """Bring saved launchers up to date, such as after a graphics driver change."""
        with self.lock:
            self._refresh_launchers()

    def set_graphics(self, game_id, discrete):
        """Pick this game's card: True or False, or None to follow the app-wide default."""
        if discrete is not None and not isinstance(discrete, bool):
            raise ConfigError("graphics choice must be true, false or null")
        with self.lock:
            config = self._read(game_id)
            if discrete is None:
                config.pop("discreteGpu", None)
            else:
                config["discreteGpu"] = discrete
            if config.get("accepted") and Path(config.get("launcher") or "").is_file():
                self._write_launcher(game_id, config)
            self._write(game_id, config)
            return self._graphics_status(config)

    def shortcuts(self, game_id, menu, desktop):
        if not isinstance(menu, bool) or not isinstance(desktop, bool):
            raise ConfigError("shortcut choices must be true or false")
        with self.lock:
            config = self._read(game_id)
            if not config.get("accepted") or not Path(config.get("launcher") or "").is_file():
                raise ConfigError("save the game after a successful test before adding shortcuts")
            if desktop and not desktop_folder():
                raise ConfigError("no desktop folder was found for a desktop shortcut")
            self._apply_shortcuts(game_id, config, menu, desktop)
            self._write(game_id, config)
            return self._shortcut_status(config)

    @staticmethod
    def _shortcut_status(config):
        def present(key):
            value = config.get(key) or ""
            return bool(value) and Path(value).is_file()

        folder = desktop_folder()
        return {"menu": present("desktop"), "desktop": present("desktopShortcut"),
                "desktopFolder": str(folder) if folder else ""}

    def _apply_shortcuts(self, game_id, config, menu, desktop):
        quoted = desktop_exec(config["launcher"])
        name = config["name"].replace("\\", "\\\\")
        entry = (f'[Desktop Entry]\nType=Application\nName={name}\n'
                 f'Exec="{quoted}"\nTerminal=false\nCategories=Game;\n')
        filename = f"winebundle-{game_id}.desktop"
        for key, wanted, folder in (("desktop", menu, applications_folder),
                                    ("desktopShortcut", desktop, desktop_folder)):
            previous = Path(config.get(key) or "")
            if previous.name == filename and previous.is_file():
                previous.unlink()
            config[key] = ""
            if not wanted:
                continue
            target = folder()
            if key == "desktop":
                target.mkdir(parents=True, exist_ok=True)
            path = target / filename
            path.write_text(entry)
            # Desktop icons only launch when executable; GNOME also needs them trusted.
            path.chmod(0o755 if key == "desktopShortcut" else 0o644)
            if key == "desktopShortcut":
                self._trust(path)
            config[key] = str(path)

    @staticmethod
    def _trust(path):
        gio = shutil.which("gio")
        if not gio:
            return
        # Snap apps (such as VS Code) can point GIO at modules without metadata support.
        env = {key: value for key, value in os.environ.items() if key != "GIO_MODULE_DIR"}
        try:
            subprocess.run([gio, "set", "-t", "string", str(path), "metadata::trusted", "true"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, env=env, timeout=5, check=False)
        except (OSError, subprocess.SubprocessError):
            pass


def _remove_tree(path):
    def retry(function, failed, _exc):
        # Windows installers sometimes leave read-only files and folders behind.
        os.chmod(Path(failed).parent, 0o700)
        if not Path(failed).is_symlink():
            os.chmod(failed, 0o700)
        function(failed)

    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=retry)
        else:
            shutil.rmtree(path, onerror=lambda function, failed, info:
                          retry(function, failed, info[1]))
    except OSError as exc:
        raise ConfigError(f"couldn't remove all of this game's files: {exc}") from exc
