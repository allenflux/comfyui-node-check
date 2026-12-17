"""Read a node tree or ZIP as data, never importing or unpacking its code."""

import hashlib
import os
from pathlib import Path
import re
import stat
import tomllib
import unicodedata
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

MIB = 1 << 20
MAX_ARCHIVE = 512 * MIB
MAX_EXPANDED = 2048 * MIB
MAX_ENTRIES = 20_000
LIMITS = {"comfy-nodes.json": 2 * MIB, "pyproject.toml": MIB // 4}
JUNK = {".git", ".venv", "__pycache__", ".DS_Store", ".tracking", ".pytest_cache",
        ".mypy_cache", ".ruff_cache", "__MACOSX"}
ROOT_FILES = ("__init__.py", "pyproject.toml", "LICENSE", "PACKAGING.md", "comfy-nodes.json")
SOURCE = (".py", ".js", ".ts", ".mjs", ".cjs", ".html", ".css", ".jsx", ".tsx", ".vue")
NATIVE_HEADER_BYTES = 64
_ELF_MACHINES = {0x03: "x86", 0x28: "arm", 0x3E: "x86_64", 0xB7: "aarch64"}
_MACHO_MAGIC = (b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe",
                b"\xfe\xed\xfa\xce", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca")


def is_native(path):
    lower = path.lower()
    return lower.endswith((".so", ".dll", ".dylib", ".pyd")) or ".so." in Path(lower).name


def is_license_file(path):
    return "/" not in path and path.lower().startswith(("license", "copying"))


def _is_private_file(path):
    base = Path(path).name
    lower = base.lower()
    if lower in {".env", "id_rsa", "id_ed25519", ".pypirc", ".netrc", ".npmrc"}:
        return True
    if lower.startswith(".env.") and not lower.endswith((".example", ".sample", ".template")):
        return True
    return False


def read_file(path, limit):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f"Expected a regular file: {path.name!r}")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{path.name!r} exceeds {limit} bytes")
    return data


def check_name(path):
    parts = path.split("/")
    if (any(p in {"", ".", ".."} or p.endswith((" ", ".")) for p in parts)
            or any(c in "\\:" or ord(c) < 32 or ord(c) == 127 for c in path)):
        raise ValueError(f"Non-portable or unsafe path: {path!r}")


def is_junk(path):
    return any(p in JUNK or p.endswith((".pyc", ".pyo")) for p in path.split("/"))


def tree_entries(root):
    def fail(exc):
        raise exc
    for base, dirs, names in os.walk(root, onerror=fail):
        dirs[:] = sorted(d for d in dirs if d not in JUNK)
        for entry in dirs + sorted(names):
            path = Path(base, entry)
            rel = path.relative_to(root).as_posix()
            if is_junk(rel):
                continue
            check_name(rel)
            item = path.lstat()
            if stat.S_ISDIR(item.st_mode):
                continue
            if not stat.S_ISREG(item.st_mode):
                raise ValueError(f"Link or special file: {rel!r}")
            yield rel, item.st_size, path


def zip_entries(archive):
    if len(archive.filelist) > MAX_ENTRIES:
        raise ValueError("Too many ZIP entries")
    seen, parents, files = set(), set(), set()
    for item in archive.infolist():
        name = item.orig_filename.removesuffix("/")
        check_name(name)
        key = unicodedata.normalize("NFC", name).casefold()
        pieces = key.split("/")
        if len(pieces) > 128:
            raise ValueError("ZIP path too deep")
        ancestors = {"/".join(pieces[:i]) for i in range(1, len(pieces))}
        if key in seen or files & ancestors or (not item.is_dir() and key in parents):
            raise ValueError(f"Duplicate or conflicting ZIP entry: {name!r}")
        seen.add(key)
        parents.update(ancestors)
        kind = stat.S_IFMT(item.external_attr >> 16)
        if (item.flag_bits & 1 or item.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
                or kind not in {0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG}):
            raise ValueError(f"Encrypted, unsupported or special ZIP entry: {name!r}")
        if item.is_dir():
            if item.file_size:
                raise ValueError(f"Directory entry contains data: {name!r}")
            continue
        files.add(key)
        yield name, item.file_size, item


def collect(entries, archive=None):
    result = {}
    expanded = retained = 0
    for name, size, item in entries:
        expanded += size
        if len(result) >= MAX_ENTRIES or expanded > MAX_EXPANDED:
            raise ValueError("Exceeded 20,000 files or 2 GiB expanded size")
        keep = (name in ROOT_FILES or name.endswith(SOURCE)
                or (name.endswith(".json") and "locales" in name.split("/"))
                or name == "requirements.txt" or is_license_file(name))
        native = not keep and is_native(name)
        if keep:
            retained += size
            if size > LIMITS.get(name, 16 * MIB) or retained > 128 * MIB:
                raise ValueError(f"File or combined scan limit exceeded at {name!r}")
        if archive is None:
            if keep:
                result[name] = read_file(item, size)
            elif native:
                with item.open("rb") as stream:
                    result[name] = stream.read(NATIVE_HEADER_BYTES)
            else:
                result[name] = b""
        else:
            # Stream every member to EOF so the ZIP reader verifies its CRC.
            with archive.open(item) as stream:
                if keep:
                    result[name] = stream.read(size + 1)
                    if len(result[name]) != size:
                        raise ValueError(f"Unexpected member length: {name!r}")
                elif native:
                    head = stream.read(NATIVE_HEADER_BYTES)
                    result[name] = head
                    while stream.read(MIB):
                        pass
                else:
                    result[name] = b""
                    while stream.read(MIB):
                        pass
    return result


def load(path):
    if path.is_symlink():
        raise ValueError("Supply a real node directory or a regular file")
    if path.is_dir():
        return collect(tree_entries(path)), None
    if path.suffix.lower() == ".json":
        return {"comfy-nodes.json": read_file(path, 32 * MIB)}, None
    if path.suffix.lower() == ".py":
        return {path.name: read_file(path, 16 * MIB)}, None
    if not path.is_file() or path.suffix.lower() != ".zip":
        raise ValueError("Expected a node folder, .py, .zip or v1 manifest JSON")
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        if before.st_size > MAX_ARCHIVE:
            raise ValueError("ZIP exceeds 512 MiB")
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        stream.seek(0)
        with ZipFile(stream) as archive:
            result = collect(zip_entries(archive), archive)
        after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("ZIP changed while reading")
        return result, digest


def checksum(path, digest, expected, required, emit):
    sidecar = path.with_suffix(path.suffix + ".sha256")
    pins = [expected] if expected is not None else []
    if sidecar.exists() or sidecar.is_symlink():
        line = read_file(sidecar, 4096).decode("utf-8").strip()
        match = re.fullmatch(r"([A-Fa-f0-9]{64})(?:[ \t]+\*?([^\r\n]+))?", line)
        if not match or match[2] not in (None, path.name):
            emit("error", "SIDECAR", sidecar.name, "Use a single SHA-256 for this exact file")
        else:
            pins.append(match[1])
    if not pins:
        emit("error" if required else "warning", "UNPINNED", path.name,
             "Provide --sha256 or a sibling .zip.sha256 to verify this archive")
    for pin in pins:
        if digest != pin.lower():
            emit("error", "SHA256", path.name, "ZIP differs from the expected SHA-256")


def _check_native(files, emit):
    for name, head in files.items():
        if not is_native(name):
            continue
        lower = name.lower()
        if lower.endswith((".dll", ".pyd", ".dylib")):
            emit("error", "NATIVE_NON_LINUX", name,
                 "Remove macOS/Windows native binaries; offline Linux packs must ship Linux ELF .so only.")
            continue
        if head.startswith(_MACHO_MAGIC) or head.startswith(b"MZ"):
            emit("error", "NATIVE_NON_LINUX", name,
                 "Shared library is macOS Mach-O or Windows PE, not Linux ELF.")
        elif not head.startswith(b"\x7fELF"):
            emit("error", "NATIVE_FORMAT", name,
                 "Expected a valid Linux ELF shared library (.so).")
        elif len(head) >= 20:
            bits = "ELF64" if head[4] == 2 else "ELF32" if head[4] == 1 else "ELF"
            endian = "little" if head[5] == 1 else "big"
            machine = int.from_bytes(head[18:20], endian)
            arch = _ELF_MACHINES.get(machine, f"machine-0x{machine:x}")
            emit("info", "NATIVE_ELF", name, f"Linux {bits} ({arch}) shared library detected.")


def metadata(files, emit, *, archived):
    for name in ("__init__.py", "pyproject.toml", "PACKAGING.md"):
        if name not in files or not files[name].strip():
            emit("error", "PACK_ROOT", name, "Required at the root of an offline pack")
    for name in files:
        if name == "install.py" or (archived and is_junk(name)):
            emit("error", "PACK_CLEAN", name, "Remove install hooks and local build state")
        if _is_private_file(name):
            emit("error", "PRIVATE_FILE", name, "Exclude local credentials from distribution")
    _check_native(files, emit)
    if "requirements.txt" in files and any(line.strip() and not line.lstrip().startswith(b"#")
                                           for line in files["requirements.txt"].splitlines()):
        emit("warning", "DEPENDENCIES", "requirements.txt", "Confirm all dependencies work without installation")
    name = "pyproject.toml"
    config = tomllib.loads(files.get(name, b"").decode("utf-8"))

    def field(*keys):
        value = config
        for key in keys:
            value = value.get(key) if isinstance(value, dict) else None
        return value if isinstance(value, str) else ""

    package, version = field("project", "name"), field("project", "version")
    publisher = field("tool", "comfy", "PublisherId")
    url = urlsplit(field("project", "urls", "Repository"))
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9._-]{0,98}[a-z0-9])?", package):
        emit("error", "PACKAGE_ID", name, "Expected a lowercase Registry ID, maximum 100 characters")
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version):
        emit("error", "VERSION", name, "Set project.version to X.Y.Z without leading zeroes")
    if not publisher.strip():
        emit("error", "PUBLISHER", name, "Missing [tool.comfy] PublisherId")
    if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None:
        emit("error", "REPOSITORY", name, "Set project.urls.Repository to a credential-free web URL")
    license_path = field("project", "license", "file")
    has_root_license = any(is_license_file(p) and files[p].strip() for p in files)
    has_declared_file = bool(license_path and license_path in files and files[license_path].strip())
    if license_path:
        if not has_declared_file:
            emit("error", "PACK_ROOT", license_path, "Declared license file is missing or empty")
    elif not has_root_license:
        emit("error", "PACK_ROOT", "LICENSE", "Required at the root of an offline pack")
    if not (field("project", "license").strip() or field("project", "license", "text").strip()
            or has_declared_file):
        emit("error", "LICENSE", name, "Declare project.license and include its referenced file")
    project = config.get("project")
    if isinstance(project, dict) and project.get("dependencies"):
        emit("warning", "DEPENDENCIES", name, "Verify offline availability of declared dependencies")
    return {"node_id": package, "version": version, "publisher": publisher}
