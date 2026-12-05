"""Architecture-aware checks and downloads for the Microsoft VC runtime."""

import hashlib
import re
import shutil
import struct
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from winebundle_config import ConfigError


RUNTIME_URLS = {
    arch: f"https://aka.ms/vs/17/release/vc_redist.{arch}.exe"
    for arch in ("x86", "x64")
}
RUNTIME_DLLS = ("msvcp140.dll", "vcruntime140.dll", "mfc140u.dll")
D3D_COMPILER = "d3dcompiler_43.dll"
MAX_DOWNLOAD = 100 * 1024 * 1024
MAX_SHADER_IMPORT_SCAN = 64 * 1024 * 1024


def pe_architecture(path):
    """Return x86 or x64 for a PE image, or None for unknown/invalid images."""
    try:
        with Path(path).open("rb") as stream:
            header = stream.read(64)
            if len(header) != 64 or header[:2] != b"MZ":
                return None
            offset = struct.unpack_from("<I", header, 60)[0]
            if offset < 64 or offset > 16 * 1024 * 1024:
                return None
            stream.seek(offset)
            pe = stream.read(6)
            if len(pe) != 6 or pe[:4] != b"PE\0\0":
                return None
            return {0x14c: "x86", 0x8664: "x64"}.get(struct.unpack_from("<H", pe, 4)[0])
    except OSError:
        return None


def inspect_files(prefix, prefix_arch, arch):
    if arch not in RUNTIME_URLS:
        raise ConfigError("choose x86 or x64")
    if prefix_arch == "win32" and arch == "x64":
        raise ConfigError("a 32-bit Wine prefix cannot install the x64 runtime")
    folder = "syswow64" if prefix_arch == "win64" and arch == "x86" else "system32"
    missing = []
    for name in RUNTIME_DLLS:
        path = Path(prefix) / "drive_c" / "windows" / folder / name
        if pe_architecture(path) != arch:
            missing.append(name)
            continue
        try:
            with path.open("rb") as stream:
                if b"Wine builtin DLL" in stream.read(4096):
                    missing.append(name)
        except OSError:
            missing.append(name)
    return missing


def inspect_d3dcompiler(prefix, prefix_arch, arch):
    """Return missing if the matching native D3D shader compiler is absent."""
    if arch not in RUNTIME_URLS:
        raise ConfigError("choose x86 or x64")
    if prefix_arch == "win32" and arch == "x64":
        raise ConfigError("a 32-bit Wine prefix cannot use the x64 shader compiler")
    folder = "syswow64" if prefix_arch == "win64" and arch == "x86" else "system32"
    path = Path(prefix) / "drive_c" / "windows" / folder / D3D_COMPILER
    if pe_architecture(path) != arch:
        return [D3D_COMPILER]
    try:
        with path.open("rb") as stream:
            if b"Wine builtin DLL" in stream.read(4096):
                return [D3D_COMPILER]
    except OSError:
        return [D3D_COMPILER]
    return []


def uses_d3dcompiler(path):
    """Return whether an executable or adjacent DLL exposes D3DX shader compilation."""
    entry = Path(path)
    candidates = [entry]
    try:
        candidates.extend(entry.parent.glob("*.dll"))
    except OSError:
        pass
    for candidate in candidates:
        try:
            if candidate.stat().st_size > MAX_SHADER_IMPORT_SCAN:
                continue
            data = candidate.read_bytes()
        except OSError:
            continue
        if any(symbol in data for symbol in (
                b"D3DXCompileShader", b"D3DXCompileShaderFromFileA",
                b"D3DXCompileShaderFromFileW")):
            return True
    return False


def winetricks():
    candidates = (shutil.which("winetricks"), "/usr/wine/winetricks")
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    raise ConfigError("the DirectX shader compiler fix requires winetricks; "
                      "install the system winetricks package")


def registration(output):
    installed = re.search(r"(?im)^\s*Installed\s+REG_DWORD\s+0x0*1\s*$", output)
    version = re.search(r"(?im)^\s*Version\s+REG_SZ\s+v?(\d+(?:\.\d+){1,3})\s*$", output)
    if not installed or not version or int(version.group(1).split(".")[0]) < 14:
        return ""
    return version.group(1)


def minidump_exception(path):
    """Read the exception and faulting module from a Windows minidump."""
    path = Path(path)
    with path.open("rb") as stream:
        file_size = path.stat().st_size
        header = stream.read(32)
        if len(header) != 32 or struct.unpack_from("<I", header)[0] != 0x504D444D:
            return None
        _, _, stream_count, directory_rva, _, _, _ = struct.unpack("<IIIIIIQ", header)
        if stream_count > 4096 or directory_rva > file_size or stream_count > (
                file_size - directory_rva) // 12:
            raise ValueError("invalid minidump stream directory")
        stream.seek(directory_rva)
        directory = stream.read(stream_count * 12)
        if len(directory) != stream_count * 12:
            raise ValueError("truncated minidump stream directory")
        streams = {}
        for offset in range(0, len(directory), 12):
            kind, size, rva = struct.unpack_from("<III", directory, offset)
            streams[kind] = (size, rva)

        exception = streams.get(6)
        if exception is None:
            return None
        size, rva = exception
        if size < 168 or rva > file_size or size > file_size - rva:
            raise ValueError("invalid minidump exception stream")
        stream.seek(rva)
        record = stream.read(168)
        if len(record) != 168:
            raise ValueError("truncated minidump exception stream")
        code = struct.unpack_from("<I", record, 8)[0]
        address = struct.unpack_from("<Q", record, 24)[0]
        parameter_count = struct.unpack_from("<I", record, 32)[0]
        if parameter_count > 15:
            raise ValueError("invalid minidump exception parameters")

        details = {"code": code, "address": address, "module": None,
                   "access": None, "target": None}
        if code == 0xC0000005 and parameter_count >= 2:
            access_type = struct.unpack_from("<Q", record, 40)[0]
            details["access"] = {0: "read", 1: "write", 8: "execute"}.get(access_type)
            details["target"] = struct.unpack_from("<Q", record, 48)[0]

        modules = streams.get(4)
        if modules is None:
            return details
        module_size, module_rva = modules
        if module_size < 4 or module_rva > file_size or module_size > file_size - module_rva:
            raise ValueError("invalid minidump module stream")
        stream.seek(module_rva)
        module_count_data = stream.read(4)
        if len(module_count_data) != 4:
            raise ValueError("truncated minidump module stream")
        module_count = struct.unpack("<I", module_count_data)[0]
        if module_count > (module_size - 4) // 108:
            raise ValueError("invalid minidump module count")
        for index in range(module_count):
            stream.seek(module_rva + 4 + index * 108)
            module = stream.read(108)
            if len(module) != 108:
                raise ValueError("truncated minidump module entry")
            base, image_size = struct.unpack_from("<QI", module)
            name_rva = struct.unpack_from("<I", module, 20)[0]
            if not base <= address < base + image_size:
                continue
            if name_rva > file_size or file_size - name_rva < 4:
                raise ValueError("invalid minidump module name")
            stream.seek(name_rva)
            name_length_data = stream.read(4)
            if len(name_length_data) != 4:
                raise ValueError("truncated minidump module name")
            name_length = struct.unpack("<I", name_length_data)[0]
            if name_length > 4096 or name_length % 2 or name_length > file_size - name_rva - 4:
                raise ValueError("invalid minidump module name length")
            name = stream.read(name_length)
            if len(name) != name_length:
                raise ValueError("truncated minidump module name")
            details["module"] = name.decode("utf-16le", errors="replace")
            break
        return details


class HTTPSRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlparse(newurl).scheme.lower() != "https":
            raise ConfigError("Microsoft download redirected to a non-HTTPS address")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(arch, destination):
    if arch not in RUNTIME_URLS:
        raise ConfigError("choose x86 or x64")
    opener = urllib.request.build_opener(HTTPSRedirect())
    digest = hashlib.sha256()
    size = 0
    with opener.open(RUNTIME_URLS[arch], timeout=30) as response, Path(destination).open("wb") as target:
        if urlparse(response.url).scheme.lower() != "https":
            raise ConfigError("Microsoft download did not use HTTPS")
        while True:
            block = response.read(1024 * 1024)
            if not block:
                break
            size += len(block)
            if size > MAX_DOWNLOAD:
                raise ConfigError("Microsoft runtime download exceeds the size limit")
            digest.update(block)
            target.write(block)
    if not pe_architecture(destination):
        raise ConfigError("Microsoft runtime download is not a supported Windows executable")
    return digest.hexdigest()
