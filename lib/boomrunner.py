"""Boomrunner: keep only the game data from classic id/3D Realms game releases.

Recognises Doom, Quake, Quake II, Quake III Arena and Duke Nukem 3D data files in GOG
installers, disc images, Steam folders or loose files, copies them into the user's game
folders and, if the user wants, makes library entries that launch them with an engine the
user already has.
Nothing from the original release is run.
"""

import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import struct
import subprocess
import threading
import time
import uuid
import zipfile
from pathlib import Path

from winebundle_config import ConfigError


PRODUCT = "Boomrunner"
GAME_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_SCAN_FILES = 50000
MAX_HASH_SIZE = 64 * 1024 * 1024
EXTRACT_TIMEOUT = 30 * 60
ARCHIVES = (".iso", ".zip", ".7z", ".exe", ".rar", ".cab")
DATA_FILES = (".wad", ".pak", ".pk3", ".grp", ".rts", ".ogg")
BROWSE_EXTENSIONS = ARCHIVES + DATA_FILES[:-1]
SCAN_EXPIRY = 6 * 60 * 60

FAMILIES = {
    "doom": {"name": "Doom", "folder": "Doom", "marker": "*.wad",
             "help": "Doom IWADs are kept together in one folder."},
    "quake": {"name": "Quake", "folder": "Quake", "marker": "id1",
              "help": "Quake's folder holds id1 and any mission pack folders."},
    "quake2": {"name": "Quake II", "folder": "Quake 2", "marker": "baseq2",
               "help": "Quake II's folder holds baseq2 and any mission pack folders."},
    "quake3": {"name": "Quake III Arena", "folder": "Quake 3", "marker": "baseq3",
               "help": "Quake III's folder holds baseq3 and missionpack."},
    "duke3d": {"name": "Duke Nukem 3D", "folder": "Duke Nukem 3D", "marker": "*.grp",
               "help": "Duke Nukem 3D's folder holds DUKE3D.GRP."},
}

# Titles become library entries. "files" are copied when found; "needs" must exist in the
# source or already be in the destination for the title to be playable ("a|b" means either).
TITLES = (
    {"id": "doom", "family": "doom", "name": "Doom", "files": ["DOOM.WAD"],
     "needs": ["DOOM.WAD"], "args": ["-iwad", "{root}/DOOM.WAD"]},
    {"id": "doom-shareware", "family": "doom", "name": "Doom (shareware)", "files": ["DOOM1.WAD"],
     "needs": ["DOOM1.WAD"], "args": ["-iwad", "{root}/DOOM1.WAD"]},
    {"id": "doom2", "family": "doom", "name": "Doom II: Hell on Earth", "files": ["DOOM2.WAD"],
     "needs": ["DOOM2.WAD"], "args": ["-iwad", "{root}/DOOM2.WAD"]},
    {"id": "doom2-nerve", "family": "doom", "name": "Doom II: No Rest for the Living",
     "files": ["NERVE.WAD"], "needs": ["DOOM2.WAD", "NERVE.WAD"],
     "args": ["-iwad", "{root}/DOOM2.WAD", "-file", "{root}/NERVE.WAD"]},
    {"id": "tnt", "family": "doom", "name": "Final Doom: TNT: Evilution", "files": ["TNT.WAD"],
     "needs": ["TNT.WAD"], "args": ["-iwad", "{root}/TNT.WAD"]},
    {"id": "plutonia", "family": "doom", "name": "Final Doom: The Plutonia Experiment",
     "files": ["PLUTONIA.WAD"], "needs": ["PLUTONIA.WAD"], "args": ["-iwad", "{root}/PLUTONIA.WAD"]},
    {"id": "quake", "family": "quake", "name": "Quake", "files": ["id1/pak0.pak", "id1/pak1.pak"],
     "needs": ["id1/pak0.pak"], "args": []},
    {"id": "quake-hipnotic", "family": "quake", "name": "Quake Mission Pack 1: Scourge of Armagon",
     "files": ["hipnotic/pak0.pak", "hipnotic/pak1.pak"],
     "needs": ["id1/pak0.pak", "hipnotic/pak0.pak|hipnotic/pak1.pak"],
     "args": ["-hipnotic"]},
    {"id": "quake-rogue", "family": "quake", "name": "Quake Mission Pack 2: Dissolution of Eternity",
     "files": ["rogue/pak0.pak", "rogue/pak1.pak"],
     "needs": ["id1/pak0.pak", "rogue/pak0.pak|rogue/pak1.pak"],
     "args": ["-rogue"]},
    {"id": "quake2", "family": "quake2", "name": "Quake II",
     "files": ["baseq2/pak0.pak", "baseq2/pak1.pak", "baseq2/pak2.pak"],
     "needs": ["baseq2/pak0.pak"], "args": []},
    {"id": "quake2-xatrix", "family": "quake2", "name": "Quake II Mission Pack: The Reckoning",
     "files": ["xatrix/pak0.pak"], "needs": ["baseq2/pak0.pak", "xatrix/pak0.pak"],
     "args": ["+set", "game", "xatrix"]},
    {"id": "quake2-rogue", "family": "quake2", "name": "Quake II Mission Pack: Ground Zero",
     "files": ["rogue/pak0.pak"], "needs": ["baseq2/pak0.pak", "rogue/pak0.pak"],
     "args": ["+set", "game", "rogue"]},
    {"id": "quake3", "family": "quake3", "name": "Quake III Arena",
     "files": [f"baseq3/pak{n}.pk3" for n in range(9)], "needs": ["baseq3/pak0.pk3"], "args": []},
    {"id": "quake3-ta", "family": "quake3", "name": "Quake III: Team Arena",
     "files": [f"missionpack/pak{n}.pk3" for n in range(4)],
     "needs": ["baseq3/pak0.pk3", "missionpack/pak0.pk3"], "args": ["+set", "fs_game", "missionpack"]},
    {"id": "duke3d", "family": "duke3d", "name": "Duke Nukem 3D", "files": ["DUKE3D.GRP", "DUKE.RTS"],
     "needs": ["DUKE3D.GRP"], "args": []},
)
TITLE_BY_ID = {title["id"]: title for title in TITLES}
OFFICIAL = {(title["family"], name) for title in TITLES for name in title["files"]}

# MD5 checksums only label versions; unknown files are still used.
KNOWN = {
    "c4fe9fd920207691a9f493668e0a2083": "The Ultimate Doom",
    "1cd63c5ddff1bf8ce844237f580e9cf3": "Doom (registered)",
    "f0cefca49926d00903cf57551d901abe": "Doom (shareware)",
    "25e1459ca71d321525f84628f45ca8cd": "Doom II v1.9",
    "4e158d9953c79ccf97bd0663244cc6b6": "TNT: Evilution",
    "1d39e405bf6ee3df69a8d2646c8d5c49": "TNT: Evilution (id Anthology)",
    "75c8cf89566741fa9d22447604053bd7": "The Plutonia Experiment",
    "3493be7e1e2588bc9c8b31eab2587a04": "The Plutonia Experiment (id Anthology)",
    "5906e5998fc3d896ddaf5e6a62e03abb": "Quake 1.06",
    "4cb29cb699d34510da6c465bbe54fa81": "Quake",
    "d76b3e5678f0b64ac74ce5e340e6a685": "Quake 1.06",
}

QUAKE_DIRS = {"id1": "id1", "hipnotic": "hipnotic", "rogue": "rogue"}
QUAKE2_DIRS = {"baseq2": "baseq2", "xatrix": "xatrix", "rogue": "rogue"}
QUAKE3_DIRS = {"baseq3": "baseq3", "missionpack": "missionpack"}
DOOM_IWADS = {"doom.wad", "doom1.wad", "doom2.wad", "tnt.wad", "plutonia.wad"}
TRACK = re.compile(r"track(\d\d)\.ogg", re.I)


# ---------------------------------------------------------------------------
# Recognising files


def _header(path, size):
    try:
        with open(path, "rb") as stream:
            return stream.read(size)
    except OSError:
        return b""


def pak_names(path, limit=20000):
    """Return the file names inside a Quake .pak file, or None if it isn't one."""
    try:
        with open(path, "rb") as stream:
            header = stream.read(12)
            if len(header) < 12 or header[:4] != b"PACK":
                return None
            offset, length = struct.unpack("<ii", header[4:])
            if offset < 12 or length < 0 or length % 64:
                return None
            stream.seek(offset)
            data = stream.read(min(length, limit * 64))
    except OSError:
        return None
    names = []
    for start in range(0, len(data) - 63, 64):
        names.append(data[start:start + 56].split(b"\0", 1)[0].decode("latin-1").lower())
    return names


def pak_game(names):
    """Tell Quake and Quake II .pak files apart by their contents."""
    if any(name.endswith((".wal", ".md2", ".pcx", ".sp2")) for name in names):
        return "quake2"
    if any(name.endswith((".mdl", ".lmp", ".spr", ".dat")) for name in names):
        return "quake"
    return None


def _pak_folder(names, game):
    maps = {Path(name).stem for name in names if name.startswith("maps/")}
    if game == "quake":
        if any(name.startswith("hip") for name in maps):
            return "hipnotic"
        if any(re.match(r"r\dm\d", name) for name in maps):
            return "rogue"
        return "id1"
    if any(name.startswith("x") for name in maps):
        return "xatrix"
    if any(name.startswith(("rmine", "rlava", "rware", "rsewer", "rbase", "rhangar"))
           for name in maps):
        return "rogue"
    return "baseq2"


def _game_folder(relative, folders):
    for part in reversed(Path(relative).parts[:-1]):
        if part.lower() in folders:
            return folders[part.lower()]
    return None


def md5(path):
    digest = hashlib.md5()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def classify(path, relative):
    """Describe one file as (family, destination relative to the family folder), or None."""
    name = Path(relative).name
    lower = name.lower()
    suffix = Path(lower).suffix
    if suffix == ".wad":
        if _header(path, 4) not in (b"IWAD", b"PWAD"):
            return None
        if lower in DOOM_IWADS or lower == "nerve.wad":
            return "doom", name.upper()
        return None
    if suffix == ".pak" and re.fullmatch(r"pak\d\.pak", lower):
        names = pak_names(path)
        if names is None:
            return None
        game = pak_game(names)
        folder = None
        if game is None:
            folder = _game_folder(relative, {**QUAKE_DIRS, **QUAKE2_DIRS})
            game = "quake2" if folder in ("baseq2", "xatrix") else "quake" if folder else None
            if game is None:
                return None
        folders = QUAKE_DIRS if game == "quake" else QUAKE2_DIRS
        folder = _game_folder(relative, folders) or folder
        if folder is None or folder not in folders.values():
            folder = _pak_folder(names, game)
        return game, f"{folder}/{lower}"
    if suffix == ".pk3" and re.fullmatch(r"pak\d\.pk3", lower):
        if _header(path, 4) != b"PK\x03\x04":
            return None
        folder = _game_folder(relative, QUAKE3_DIRS)
        if folder is None:
            try:
                with zipfile.ZipFile(path) as archive:
                    names = [item.lower() for item in archive.namelist()]
            except (OSError, zipfile.BadZipFile):
                return None
            folder = "missionpack" if any(item.startswith("maps/mp") for item in names) else "baseq3"
        return "quake3", f"{folder}/{lower}"
    if lower == "duke3d.grp" and _header(path, 12) == b"KenSilverman":
        return "duke3d", "DUKE3D.GRP"
    if lower == "duke.rts":
        return "duke3d", "DUKE.RTS"
    return None


def _track(relative, families):
    """Place Quake/Quake II CD music (trackNN.ogg) in the matching game folder."""
    match = TRACK.fullmatch(Path(relative).name)
    if not match:
        return None
    track = f"music/track{match.group(1)}.ogg"
    for part in reversed([part.lower() for part in Path(relative).parts[:-1]]):
        if part in ("id1", "hipnotic"):
            return "quake", f"{part}/{track}"
        if part in ("baseq2", "xatrix"):
            return "quake2", f"{part}/{track}"
        if part == "rogue":
            return ("quake2" if "quake2" in families and "quake" not in families
                    else "quake"), f"rogue/{track}"
    quakes = [family for family in ("quake", "quake2") if family in families]
    if len(quakes) == 1:
        base = "id1" if quakes[0] == "quake" else "baseq2"
        return quakes[0], f"{base}/music/track{match.group(1)}.ogg"
    return None


def _walk(folder):
    count = 0
    for directory, folders, files in os.walk(folder):
        folders[:] = sorted(name for name in folders if not name.startswith("."))
        for name in sorted(files):
            count += 1
            if count > MAX_SCAN_FILES:
                raise ConfigError(f"{folder} has too many files to look through; "
                                  "choose the game's own folder")
            yield Path(directory) / name


def _preference(path):
    # Prefer the original files to the 2021 re-release copies Steam also ships.
    parts = [part.lower() for part in Path(path).parts]
    return ("rerelease" in parts, len(parts), str(path))


def scan(folder, files=None):
    """Find game data in a folder (or a list of files in it).

    Returns {family: {destination: source path}}.
    """
    folder = Path(folder)
    candidates = files if files is not None else _walk(folder)
    found, tracks = {}, []
    for path in candidates:
        path = Path(path)
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(folder)
        if TRACK.fullmatch(path.name):
            tracks.append((path, relative))
            continue
        result = classify(path, relative)
        if result in OFFICIAL:
            family, destination = result
            current = found.setdefault(family, {}).get(destination)
            if current is None or _preference(path) < _preference(current):
                found[family][destination] = str(path)
    for path, relative in tracks:
        result = _track(relative, found)
        if result:
            family, destination = result
            found[family].setdefault(destination, str(path))
    return found


def label(path):
    """Name a known version of a data file, or return ""."""
    try:
        if Path(path).stat().st_size > MAX_HASH_SIZE:
            return ""
        return KNOWN.get(md5(path), "")
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# Extracting installers and disc images


def is_inno(path):
    data = _header(path, 8 * 1024 * 1024)
    return b"Inno Setup" in data or "Inno Setup".encode("utf-16-le") in data


def tools():
    return {"innoextract": shutil.which("innoextract"),
            "7z": shutil.which("7z") or shutil.which("7za") or shutil.which("7zz")}


def extract_command(source, target):
    """The command that unpacks an installer or disc image without running it."""
    source = Path(source)
    found = tools()
    if source.suffix.lower() == ".exe" and is_inno(source):
        if not found["innoextract"]:
            raise ConfigError("This is a GOG-style installer. Boomrunner needs innoextract to "
                              "unpack it: run  sudo apt install innoextract  then try again.")
        return [found["innoextract"], "--silent", "--output-dir", str(target), str(source)]
    if not found["7z"]:
        raise ConfigError("Boomrunner needs 7-Zip to unpack this file: run  "
                          "sudo apt install 7zip  then try again.")
    return [found["7z"], "x", "-y", "-bd", f"-o{target}", str(source)]


# ---------------------------------------------------------------------------
# Destinations and engines


def _home():
    return Path.home()


def default_folders():
    """Suggest a folder per game, preferring one that already holds that game's files."""
    home = _home()
    games = home / "Games"
    result = {}
    children = []
    try:
        children = sorted(path for path in games.iterdir() if path.is_dir())
    except OSError:
        pass
    for family, info in FAMILIES.items():
        candidates = []
        if family == "doom":
            candidates += [games / "GZDoom/iwads", games / "UZDoom/iwads", games / "Doom/iwads",
                           games / "Doom"] + [child / "iwads" for child in children]
        candidates += children + [games / info["folder"]]
        chosen = None
        for candidate in candidates:
            marker = info["marker"]
            if "*" in marker:
                matches = [item for item in (candidate.glob("*") if candidate.is_dir() else [])
                           if item.suffix.lower() == marker[1:]
                           and (family != "duke3d" or item.name.lower() == "duke3d.grp")
                           and (family != "doom" or item.name.lower() in DOOM_IWADS)]
                if matches:
                    chosen = candidate
                    break
            elif (candidate / marker).is_dir():
                chosen = candidate
                break
        result[family] = str(chosen or games / info["folder"])
    return result


FLATPAK_SYSTEM = Path("/var/lib/flatpak/app")


def _flatpak(app):
    for root in (_home() / ".local/share/flatpak/app", FLATPAK_SYSTEM):
        if (root / app / "current").exists():
            return ["flatpak", "run", app]
    return None


def _program(*names, paths=()):
    for name in names:
        found = shutil.which(name)
        if found:
            return [found]
    for pattern in paths:
        for candidate in sorted(glob.glob(str(pattern).replace("~", str(_home()), 1)),
                                reverse=True):
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return [candidate]
    return None


def _appimage(*names):
    folder = _home() / "Applications"
    try:
        for item in sorted(folder.iterdir()):
            lower = item.name.lower()
            if lower.endswith(".appimage") and any(lower.startswith(name) for name in names) \
                    and os.access(item, os.X_OK):
                return [str(item)]
    except OSError:
        pass
    return None


# Each engine: id, name, families, detect() -> command prefix or None, and how it is pointed
# at the game folder ({root}).
ENGINES = (
    {"id": "uzdoom-flatpak", "name": "UZDoom", "families": ["doom"],
     "detect": lambda: _flatpak("org.zdoom.UZDoom"), "base": []},
    {"id": "uzdoom", "name": "UZDoom", "families": ["doom"],
     "detect": lambda: _program("uzdoom"), "base": []},
    {"id": "gzdoom-flatpak", "name": "GZDoom", "families": ["doom"],
     "detect": lambda: _flatpak("org.zdoom.GZDoom"), "base": []},
    {"id": "gzdoom", "name": "GZDoom", "families": ["doom"],
     "detect": lambda: _program("gzdoom", paths=("/snap/bin/gzdoom",)), "base": []},
    {"id": "dsda-doom", "name": "DSDA-Doom", "families": ["doom"],
     "detect": lambda: _program("dsda-doom"), "base": []},
    {"id": "woof", "name": "Woof!", "families": ["doom"],
     "detect": lambda: _program("woof"), "base": []},
    {"id": "crispy-doom", "name": "Crispy Doom", "families": ["doom"],
     "detect": lambda: _program("crispy-doom"), "base": []},
    {"id": "chocolate-doom", "name": "Chocolate Doom", "families": ["doom"],
     "detect": lambda: _program("chocolate-doom"), "base": []},
    {"id": "ironwail", "name": "Ironwail", "families": ["quake"],
     "detect": lambda: _program("ironwail", paths=(
         "~/.local/share/momentum-core/software/ironwail/*/ironwail",)) or _appimage("ironwail"),
     "base": ["-basedir", "{root}"]},
    {"id": "vkquake", "name": "vkQuake", "families": ["quake"],
     "detect": lambda: _program("vkquake") or _appimage("vkquake"), "base": ["-basedir", "{root}"]},
    {"id": "quakespasm", "name": "QuakeSpasm", "families": ["quake"],
     "detect": lambda: _program("quakespasm", "quakespasm-spiked"), "base": ["-basedir", "{root}"]},
    {"id": "yamagi", "name": "Yamagi Quake II", "families": ["quake2"],
     "detect": lambda: _program("yamagi-quake2", "quake2", paths=(
         "/usr/lib/yamagi-quake2/quake2", "/usr/games/yamagi-quake2")),
     "base": ["-datadir", "{root}"]},
    {"id": "yamagi-flatpak", "name": "Yamagi Quake II", "families": ["quake2"],
     "detect": lambda: _flatpak("org.yamagi.YamagiQ2"), "base": ["-datadir", "{root}"]},
    {"id": "ioquake3", "name": "ioquake3", "families": ["quake3"],
     "detect": lambda: _program("ioquake3", paths=(
         "/usr/lib/ioquake3/ioquake3", "/usr/games/ioquake3")),
     "base": ["+set", "fs_basepath", "{root}"]},
    {"id": "quake3e", "name": "Quake3e", "families": ["quake3"],
     "detect": lambda: _program("quake3e", "quake3e.x64"),
     "base": ["+set", "fs_basepath", "{root}"]},
    {"id": "eduke32", "name": "EDuke32", "families": ["duke3d"],
     "detect": lambda: _program("eduke32"), "base": ["-j", "{root}"]},
)
ENGINE_BY_ID = {engine["id"]: engine for engine in ENGINES}


def engines(roots=None):
    """Installed engines per game family: {family: [{id, name, command}]}."""
    result = {family: [] for family in FAMILIES}
    for engine in ENGINES:
        try:
            command = engine["detect"]()
        except OSError:
            command = None
        if command:
            for family in engine["families"]:
                result[family].append({"id": engine["id"], "name": engine["name"],
                                       "command": command})
    # A Duke Nukem 3D folder often carries its own EDuke32 build.
    root = (roots or {}).get("duke3d")
    if root:
        local = Path(root) / "eduke32"
        if local.is_file() and os.access(local, os.X_OK):
            result["duke3d"].insert(0, {"id": "eduke32-local",
                                        "name": "EDuke32 (in the game folder)",
                                        "command": [str(local)]})
    return result


def engine_command(engine_id, title_id, root):
    """The full command that starts a title with an engine."""
    title = TITLE_BY_ID[title_id]
    root = str(root)
    if engine_id == "eduke32-local":
        command, base = [str(Path(root) / "eduke32")], ["-usecwd"]
    else:
        engine = ENGINE_BY_ID.get(engine_id)
        if not engine or title["family"] not in engine["families"]:
            raise ConfigError("that engine can't run this game")
        command = engine["detect"]()
        if not command:
            raise ConfigError(f"{engine['name']} is no longer installed")
        base = engine["base"]
    if command[0] == "flatpak":
        # Flatpak engines only see folders they're given.
        command = command[:2] + [f"--filesystem={root}"] + command[2:]
    return command + [_argument(part, root) for part in base + title["args"]]


def _argument(part, root):
    """Fill in {root}; a file argument points at the file as it's cased on disk."""
    if part.startswith("{root}/"):
        found = _exists(root, part[len("{root}/"):])
        if found:
            return str(found)
    return part.replace("{root}", root)


def _exists(root, relative):
    """Find a file case-insensitively below root, returning its path or None."""
    current = Path(root)
    for part in Path(relative).parts:
        exact = current / part
        if exact.exists():
            current = exact
            continue
        try:
            match = next((item for item in current.iterdir()
                          if item.name.lower() == part.lower()), None)
        except OSError:
            return None
        if match is None:
            return None
        current = match
    return current


def _missing(title, files, root):
    """The needed files that are neither in the source nor already in the game folder."""
    return [need.split("|")[0] for need in title["needs"]
            if not any(option in (files or {}) or (root and _exists(root, option))
                       for option in need.split("|"))]


# ---------------------------------------------------------------------------
# Library


def _desktop_exec(path):
    return path.replace("\\", "\\\\").replace('"', '\\"').replace(
        "`", "\\`").replace("$", "\\$").replace("%", "%%")


class Boomrunner:
    def __init__(self, root=None, work=None, applications=None, desktop=None, trust=None,
                 shortcut_prefix="boomrunner"):
        self.root = Path(root or _home() / ".local/share/winebundle/boomrunner")
        self.work = Path(work or _home() / ".cache/winebundle/boomrunner")
        self.applications = applications
        self.desktop = desktop
        self.trust = trust or (lambda path: None)
        self.shortcut_prefix = shortcut_prefix
        self.lock = threading.Lock()
        self.scans = {}
        self.extracting = set()
        shutil.rmtree(self.work, ignore_errors=True)

    # -- folders for shortcuts are resolved lazily so tests can override them
    def _applications(self):
        if self.applications:
            return Path(self.applications)
        from local_setup import applications_folder
        return applications_folder()

    def _desktop(self):
        if self.desktop is not None:
            return Path(self.desktop) if self.desktop else None
        from local_setup import desktop_folder
        return desktop_folder()

    def _directory(self, game_id):
        if not isinstance(game_id, str) or len(game_id) > 64 or not GAME_ID.fullmatch(game_id):
            raise ConfigError("invalid game ID")
        return self.root / game_id

    def _read(self, game_id):
        try:
            return json.loads((self._directory(game_id) / "game.json").read_text())
        except (OSError, ValueError) as exc:
            raise ConfigError(f"cannot read game: {exc}") from exc

    def _write(self, game_id, config):
        path = self._directory(game_id) / "game.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(config, indent=2) + "\n")
        temporary.replace(path)

    def list(self):
        if not self.root.is_dir():
            return []
        games = []
        for path in sorted(self.root.iterdir()):
            if path.is_dir() and GAME_ID.fullmatch(path.name) and (path / "game.json").is_file():
                try:
                    games.append(self._summary(path.name, self._read(path.name)))
                except ConfigError:
                    continue
        return games

    def _summary(self, game_id, config):
        missing = _missing(TITLE_BY_ID[config["title"]], None, config["root"])
        engine = ENGINE_BY_ID.get(config["engine"])
        return {**config, "id": game_id, "missing": missing,
                "engineName": engine["name"] if engine else "EDuke32 (in the game folder)",
                "shortcuts": self._shortcut_status(config)}

    def get(self, game_id):
        config = self._read(game_id)
        options = engines({config["family"]: config["root"]})[config["family"]]
        return {**self._summary(game_id, config),
                "engines": [{"id": item["id"], "name": item["name"]} for item in options],
                "familyName": FAMILIES[config["family"]]["name"]}

    # -- scanning
    def scan(self, source):
        """Look for game data in a file or folder. Returns what was found."""
        if not isinstance(source, str) or not source.startswith("/") or "\0" in source:
            raise ConfigError("choose a file or folder")
        path = Path(source)
        if not path.exists():
            raise ConfigError(f"{path} doesn't exist")
        self._expire()
        scan_id = uuid.uuid4().hex
        work = None
        if path.is_dir():
            found = scan(path)
        elif path.suffix.lower() in DATA_FILES:
            # A loose data file usually sits next to the rest of the game.
            siblings = [item for item in path.parent.iterdir() if item.is_file()]
            found = scan(path.parent, siblings)
        elif path.suffix.lower() in ARCHIVES:
            work = self.work / scan_id
            command = extract_command(path, work)
            work.mkdir(parents=True)
            with self.lock:
                self.extracting.add(scan_id)
            try:
                result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                        text=True, timeout=EXTRACT_TIMEOUT)
            except (OSError, subprocess.SubprocessError) as exc:
                shutil.rmtree(work, ignore_errors=True)
                raise ConfigError(f"couldn't unpack {path.name}: {exc}") from exc
            finally:
                with self.lock:
                    self.extracting.discard(scan_id)
            found = scan(work) if work.is_dir() else {}
            if result.returncode and not found:
                shutil.rmtree(work, ignore_errors=True)
                detail = (result.stderr or result.stdout).strip().splitlines()[-1:] or [""]
                raise ConfigError(f"couldn't unpack {path.name}. {detail[0]}".strip())
        else:
            raise ConfigError("choose a game folder, an installer, a disc image or a game data file")
        if not found:
            if work:
                shutil.rmtree(work, ignore_errors=True)
            raise ConfigError("No Doom, Quake, Quake II, Quake III or Duke Nukem 3D game data "
                              "was found there.")
        with self.lock:
            self.scans[scan_id] = {"found": found, "work": str(work) if work else "",
                                   "source": str(path), "time": time.time()}
        return self._describe(scan_id)

    def _describe(self, scan_id, folders=None):
        record = self.scans[scan_id]
        found = record["found"]
        folders = {**default_folders(), **(folders or {})}
        installed = engines(folders)
        families, titles = [], []
        for family, files in found.items():
            root = folders[family]
            entries = []
            for destination, source in sorted(files.items()):
                existing = _exists(root, destination)
                state = "new"
                if existing:
                    same = existing.resolve() == Path(source).resolve()
                    try:
                        same = same or (existing.stat().st_size == Path(source).stat().st_size
                                        and md5(existing) == md5(source))
                    except OSError:
                        pass
                    state = "same" if same else "different"
                entries.append({"name": destination, "state": state,
                                "label": label(source) if destination.lower().endswith(
                                    (".wad", ".pak")) else ""})
            families.append({"id": family, "name": FAMILIES[family]["name"],
                             "help": FAMILIES[family]["help"], "folder": root,
                             "files": entries,
                             "engines": [{"id": e["id"], "name": e["name"]}
                                         for e in installed[family]]})
            for title in TITLES:
                if title["family"] != family or not any(name in files for name in title["files"]):
                    continue
                missing = _missing(title, files, root)
                titles.append({"id": title["id"], "family": family,
                               "name": self._title_name(title, files), "missing": missing,
                               "warning": self._warning(title, files, root)})
        return {"scan": scan_id, "source": record["source"], "families": families,
                "titles": titles, "product": PRODUCT, "desktopFolder": bool(self._desktop())}

    @staticmethod
    def _title_name(title, files):
        if title["id"] == "doom" and "DOOM.WAD" in files:
            if label(files["DOOM.WAD"]) == "The Ultimate Doom":
                return "The Ultimate Doom"
        if title["id"] == "quake" and "id1/pak1.pak" not in files:
            return "Quake (shareware)"
        return title["name"]

    @staticmethod
    def _warning(title, files, root):
        if title["id"] == "doom-shareware":
            return "This is the free shareware episode only."
        if title["id"] == "quake" and "id1/pak1.pak" not in files and not _exists(root, "id1/pak1.pak"):
            return "This is the free shareware episode only."
        if title["id"] == "duke3d" and "DUKE3D.GRP" in files:
            try:
                if Path(files["DUKE3D.GRP"]).stat().st_size < 20 * 1024 * 1024:
                    return "This looks like the free shareware episode."
            except OSError:
                pass
        return ""

    def describe(self, scan_id, folders):
        with self.lock:
            if scan_id not in self.scans:
                raise ConfigError("look for the game files again")
        return self._describe(scan_id, self._folders(folders))

    @staticmethod
    def _folders(folders):
        if not isinstance(folders, dict):
            raise ConfigError("folders must be an object")
        result = {}
        for family, folder in folders.items():
            if family not in FAMILIES:
                raise ConfigError("unknown game")
            if not isinstance(folder, str) or not folder.startswith("/") or "\0" in folder:
                raise ConfigError(f"choose a folder for {FAMILIES[family]['name']}")
            result[family] = os.path.abspath(folder)
        return result

    def discard(self, scan_id):
        with self.lock:
            record = self.scans.pop(scan_id, None)
        if record and record["work"]:
            shutil.rmtree(record["work"], ignore_errors=True)

    def _expire(self):
        now = time.time()
        with self.lock:
            stale = [key for key, value in self.scans.items() if now - value["time"] > SCAN_EXPIRY]
        for key in stale:
            self.discard(key)

    # -- adding games
    def add(self, scan_id, choices):
        """Copy the chosen games' files, and add those with an engine to the library.

        choices: {"folders": {family: path}, "engines": {family: engine id},
                  "titles": [title ids], "replace": bool, "menu": bool, "desktop": bool}
        A family without an engine only has its files copied.
        """
        if not isinstance(choices, dict):
            raise ConfigError("choices must be an object")
        with self.lock:
            record = self.scans.get(scan_id)
        if not record:
            raise ConfigError("look for the game files again")
        folders = {**default_folders(), **self._folders(choices.get("folders") or {})}
        wanted = choices.get("titles")
        chosen_engines = choices.get("engines") or {}
        replace, menu, desktop = (choices.get(key, default) for key, default in
                                  (("replace", False), ("menu", True), ("desktop", False)))
        if not isinstance(chosen_engines, dict):
            raise ConfigError("engines must be an object")
        if not isinstance(wanted, list) or not wanted or any(item not in TITLE_BY_ID for item in wanted):
            raise ConfigError("choose at least one game to add")
        if not all(isinstance(value, bool) for value in (replace, menu, desktop)):
            raise ConfigError("options must be true or false")
        if desktop and not self._desktop():
            raise ConfigError("no desktop folder was found for a desktop shortcut")
        found = record["found"]
        for title_id in wanted:
            title = TITLE_BY_ID[title_id]
            files = found.get(title["family"], {})
            if not any(name in files for name in title["files"]):
                raise ConfigError(f"{title['name']} wasn't found here")
            missing = _missing(title, files, folders[title["family"]])
            if missing:
                raise ConfigError(f"{title['name']} also needs {', '.join(missing)}")
            engine = chosen_engines.get(title["family"])
            if engine is None:
                continue
            if not isinstance(engine, str):
                raise ConfigError(f"choose an engine for {FAMILIES[title['family']]['name']}")
            engine_command(engine, title_id, folders[title["family"]])
        families = {TITLE_BY_ID[title_id]["family"] for title_id in wanted}
        copied, kept = [], []
        for family in sorted(families):
            root = Path(folders[family])
            for destination, source in sorted(found[family].items()):
                existing = _exists(root, destination)
                if existing and existing.resolve() == Path(source).resolve():
                    continue
                if existing:
                    if existing.stat().st_size == Path(source).stat().st_size and \
                            md5(existing) == md5(source):
                        continue
                    if not replace:
                        kept.append(str(existing))
                        continue
                target = existing or root / destination
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.with_name(target.name + ".boomrunner-tmp")
                shutil.copyfile(source, temporary)
                temporary.replace(target)
                copied.append(str(target))
        added = []
        with self.lock:
            for title_id in wanted:
                title = TITLE_BY_ID[title_id]
                if chosen_engines.get(title["family"]) is None:
                    continue
                root = folders[title["family"]]
                game_id = self._find(title_id, root) or self._new_id(title_id)
                directory = self._directory(game_id)
                directory.mkdir(parents=True, exist_ok=True)
                config = {"name": self._title_name(title, found[title["family"]]),
                          "title": title_id, "family": title["family"], "root": root,
                          "engine": chosen_engines[title["family"]], "product": PRODUCT,
                          "desktop": "", "desktopShortcut": ""}
                try:
                    previous = self._read(game_id)
                    config["desktop"] = previous.get("desktop", "")
                    config["desktopShortcut"] = previous.get("desktopShortcut", "")
                except ConfigError:
                    pass
                config["launcher"] = str(self._write_launcher(game_id, config))
                self._apply_shortcuts(game_id, config, menu, desktop)
                self._write(game_id, config)
                added.append(game_id)
        self.discard(scan_id)
        return {"games": added, "copied": copied, "kept": kept,
                "folders": {family: folders[family] for family in sorted(families)}}

    def _find(self, title_id, root):
        for game in self.list():
            if game["title"] == title_id and os.path.abspath(game["root"]) == os.path.abspath(root):
                return game["id"]
        return None

    def _new_id(self, title_id):
        base = f"boom-{title_id}"
        candidate, number = base, 2
        while (self.root / candidate).exists():
            candidate, number = f"{base}-{number}", number + 1
        return candidate

    def _write_launcher(self, game_id, config):
        command = engine_command(config["engine"], config["title"], config["root"])
        script = self._directory(game_id) / "play.sh"
        text = ("#!/usr/bin/env bash\nset -euo pipefail\n"
                f"cd -- {shlex.quote(config['root'])}\n"
                "exec " + shlex.join(command) + ' "$@"\n')
        temporary = script.with_suffix(".tmp")
        temporary.write_text(text)
        temporary.chmod(0o755)
        temporary.replace(script)
        return script

    @staticmethod
    def _present(config, key):
        value = config.get(key) or ""
        return bool(value) and Path(value).is_file()

    def _shortcut_status(self, config):
        folder = self._desktop()
        return {"menu": self._present(config, "desktop"),
                "desktop": self._present(config, "desktopShortcut"),
                "desktopFolder": str(folder) if folder else ""}

    def _apply_shortcuts(self, game_id, config, menu, desktop):
        name = config["name"].replace("\\", "\\\\")
        entry = (f"[Desktop Entry]\nType=Application\nName={name}\n"
                 f'Exec="{_desktop_exec(config["launcher"])}"\nTerminal=false\n'
                 f"Categories=Game;\nComment=Added by {PRODUCT}\n")
        filename = f"{self.shortcut_prefix}-{game_id}.desktop"
        for key, wanted, folder in (("desktop", menu, self._applications),
                                    ("desktopShortcut", desktop, self._desktop)):
            previous = Path(config.get(key) or "")
            if previous.name == filename and previous.is_file():
                previous.unlink()
            config[key] = ""
            target = folder() if wanted else None
            if not target:
                continue
            target.mkdir(parents=True, exist_ok=True)
            path = target / filename
            path.write_text(entry)
            path.chmod(0o755 if key == "desktopShortcut" else 0o644)
            if key == "desktopShortcut":
                self.trust(path)
            config[key] = str(path)

    def shortcuts(self, game_id, menu, desktop):
        if not isinstance(menu, bool) or not isinstance(desktop, bool):
            raise ConfigError("shortcut choices must be true or false")
        if desktop and not self._desktop():
            raise ConfigError("no desktop folder was found for a desktop shortcut")
        with self.lock:
            config = self._read(game_id)
            self._apply_shortcuts(game_id, config, menu, desktop)
            self._write(game_id, config)
            return self._shortcut_status(config)

    def set_engine(self, game_id, engine):
        if not isinstance(engine, str):
            raise ConfigError("choose an engine")
        with self.lock:
            config = self._read(game_id)
            engine_command(engine, config["title"], config["root"])
            config["engine"] = engine
            self._write_launcher(game_id, config)
            self._write(game_id, config)
            return self._summary(game_id, config)

    def play(self, game_id):
        config = self._read(game_id)
        missing = _missing(TITLE_BY_ID[config["title"]], None, config["root"])
        if missing:
            raise ConfigError(f"{config['name']} is missing {', '.join(missing)} in {config['root']}")
        script = self._write_launcher(game_id, config)
        log = (self._directory(game_id) / "activity.log").open("w")
        try:
            subprocess.Popen([str(script)], cwd=config["root"], stdin=subprocess.DEVNULL,
                             stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        finally:
            log.close()
        return {"started": True}

    def remove(self, game_id):
        """Remove a library entry and its shortcuts. Game files stay, as mods share them."""
        with self.lock:
            config = self._read(game_id)
            self._apply_shortcuts(game_id, config, False, False)
            shutil.rmtree(self._directory(game_id))
            return {"removed": game_id, "kept": config["root"]}
