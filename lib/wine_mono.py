"""Wine Mono package selection, diagnostics and prefix detection."""

import hashlib
import json
import re
import shlex
import struct
import urllib.request
from pathlib import Path

from winebundle_config import ConfigError
from windows_runtime import HTTPSRedirect


BLOCKER = re.compile(
    r"(?im)^\s*(?:[0-9a-f]+:)?err:mscoree:CLRRuntimeInfo_GetRuntimeHost\b.*"
    r"Wine Mono is not installed\b.*$")
MAX_DOWNLOAD = 160 * 1024 * 1024
MSI_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
PACKAGE_BY_WINE_VERSION = {
    "9.0": {
        "version": "8.1.0",
        "url": "https://dl.winehq.org/wine/wine-mono/8.1.0/wine-mono-8.1.0-x86.msi",
        "sha256": "0ed3ec533aef79b2f312155931cf7b1080009ac0c5b4c2bcfeb678ac948e0810",
        "filename": "wine-mono-8.1.0-x86.msi",
    },
}


def blocker(output):
    """Return the exact Wine diagnostic that confirms missing Wine Mono."""
    match = BLOCKER.search(output or "")
    return match.group(0).strip() if match else ""


def clr_header(path):
    """Return whether a PE file advertises a CLI/CLR data directory."""
    try:
        with Path(path).open("rb") as stream:
            header = stream.read(64)
            if len(header) != 64 or header[:2] != b"MZ":
                return False
            pe_offset = struct.unpack_from("<I", header, 60)[0]
            if pe_offset < 64 or pe_offset > 16 * 1024 * 1024:
                return False
            stream.seek(pe_offset)
            coff = stream.read(24)
            if len(coff) != 24 or coff[:4] != b"PE\0\0":
                return False
            optional_size = struct.unpack_from("<H", coff, 20)[0]
            if optional_size < 2:
                return False
            optional = stream.read(optional_size)
            if len(optional) != optional_size:
                return False
            magic = struct.unpack_from("<H", optional)[0]
            if magic not in (0x10B, 0x20B):
                return False
            directories = 96 if magic == 0x10B else 112
            cli_offset = directories + 14 * 8
            if cli_offset + 8 > optional_size:
                return False
            address, size = struct.unpack_from("<II", optional, cli_offset)
            return bool(address and size)
    except OSError:
        return False


def runner_version(value):
    match = re.search(r"(?im)^wine-(\d+\.\d+)", value or "")
    return match.group(1) if match else ""


def custom_package(runner):
    """Read optional WineBundle runtime metadata adjacent to a custom runner."""
    executable = Path(runner).absolute()
    candidates = (
        executable.parent / "winebundle-runtimes.json",
        executable.parent.parent / "winebundle-runtimes.json",
    )
    for path in candidates:
        if not path.is_file():
            continue
        try:
            values = json.loads(path.read_text())
            package = values["wineMono"]
            if not isinstance(package, dict):
                raise TypeError("wineMono must be an object")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ConfigError(f"cannot read Wine Mono metadata at {path}: {exc}") from exc
        return package
    return None


def package(runner, version):
    values = custom_package(runner)
    if values is None:
        values = PACKAGE_BY_WINE_VERSION.get(runner_version(version))
    if values is None:
        return None
    required = ("version", "url", "sha256")
    if any(not isinstance(values.get(key), str) or not values[key] for key in required):
        raise ConfigError("Wine Mono runner metadata needs version, url and sha256 strings")
    if not values["url"].startswith("https://") or not re.fullmatch(
            r"[0-9a-fA-F]{64}", values["sha256"]):
        raise ConfigError("Wine Mono runner metadata needs an HTTPS URL and SHA-256 checksum")
    result = dict(values)
    result["sha256"] = result["sha256"].lower()
    result.setdefault("filename", Path(result["url"].split("?", 1)[0]).name)
    if not result["filename"].endswith(".msi") or Path(result["filename"]).name != result["filename"]:
        raise ConfigError("Wine Mono runner metadata filename must be an MSI file name")
    return result


def download(selected, destination):
    if selected is None:
        raise ConfigError("no verified Wine Mono package is mapped for this Wine runner")
    opener = urllib.request.build_opener(HTTPSRedirect())
    digest = hashlib.sha256()
    size = 0
    target = Path(destination)
    with opener.open(selected["url"], timeout=30) as response, target.open("wb") as stream:
        if not response.url.startswith("https://"):
            raise ConfigError("Wine Mono download did not use HTTPS")
        while True:
            block = response.read(1024 * 1024)
            if not block:
                break
            size += len(block)
            if size > MAX_DOWNLOAD:
                raise ConfigError("Wine Mono download exceeds the size limit")
            digest.update(block)
            stream.write(block)
    actual = digest.hexdigest()
    if actual != selected["sha256"].lower():
        target.unlink(missing_ok=True)
        raise ConfigError(
            f"Wine Mono download checksum mismatch: expected {selected['sha256']}, got {actual}")
    with target.open("rb") as stream:
        if stream.read(len(MSI_MAGIC)) != MSI_MAGIC:
            target.unlink(missing_ok=True)
            raise ConfigError("Wine Mono download is not a Microsoft Installer package")
    return actual


def native_override(output):
    values = re.findall(
        r"(?im)^\s*(?:\*?mscoree)\s+REG_SZ\s+([^\s]+)\s*$", output or "")
    return bool(values and "native" in values[-1].split(","))


def shared_runtime(runner):
    executable = Path(runner).absolute()
    roots = (
        executable.parent.parent / "share/wine/mono",
        executable.parent / "share/wine/mono",
        Path("/usr/share/wine/mono"),
        Path("/usr/lib/wine/share/mono"),
    )
    for root in roots:
        try:
            if root.is_dir() and any(root.rglob("libmono-2.0-*.dll")):
                return str(root)
        except OSError:
            continue
    return ""


def prefix_runtime(prefix):
    root = Path(prefix) / "drive_c/windows/mono"
    try:
        return str(root) if root.is_dir() and any(root.rglob("libmono-2.0-*.dll")) else ""
    except OSError:
        return ""


def status(prefix, runner, override_output=""):
    if native_override(override_output):
        return {"state": "native", "provider": "native Microsoft .NET",
                "path": "", "canInstall": False,
                "reason": "The prefix is deliberately configured to use native mscoree."}
    installed = prefix_runtime(prefix)
    if installed:
        return {"state": "ready", "provider": "Wine Mono MSI", "path": installed,
                "canInstall": False, "reason": ""}
    shared = shared_runtime(runner)
    if shared:
        return {"state": "ready", "provider": "runner shared Wine Mono", "path": shared,
                "canInstall": False, "reason": ""}
    return {"state": "missing", "provider": "", "path": "", "canInstall": False, "reason": ""}


def manual_commands(runner, prefix, selected):
    filename = selected["filename"] if selected else "downloaded-wine-mono-x86.msi"
    source = str(Path.home() / "Downloads" / filename)
    return "\n".join((
        f"export WINEPREFIX={shlex.quote(str(prefix))}",
        f"{shlex.quote(str(runner))} msiexec /i {shlex.quote(source)}",
    ))


def recovery(action, values, diagnostic, runner, prefix, selected, runtime):
    missing = runtime["state"] == "missing"
    mapped = selected is not None
    return {
        "detected": True,
        "diagnostic": diagnostic,
        "action": action,
        "values": values,
        "runtime": runtime,
        "package": selected,
        "canInstall": missing and mapped,
        "mappingReason": ("" if mapped else
                          "No verified Wine Mono package is mapped for this runner version. "
                          "Choose a compatible upstream MSI and replace the placeholder in "
                          "the manual command."),
        "manualCommands": manual_commands(runner, prefix, selected),
    }
