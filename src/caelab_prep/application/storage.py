"""Atomic streaming containers and resource-aware read preflight.

There is no product size or member-count ceiling. The document codecs still
own in-memory bytes/arrays; their minimum allocation is checked against the
current machine rather than an arbitrary archive limit.
"""

import json
import os
from pathlib import Path
import shutil
import tempfile
import zipfile
from ..cae_core.errors import PrepError

CHUNK_BYTES = 1024 * 1024


class ResourceCapacityError(PrepError, ValueError):
    """A preflight failure retains exact resource needs across the UI boundary."""


def available_memory():
    """Current OS/cgroup/address-space headroom, or None if unavailable."""
    candidates = []
    try:
        values = {
            line.split(":", 1)[0]: line.split(":", 1)[1].split()
            for line in Path("/proc/meminfo").read_text().splitlines()
        }
        candidates.append(int(values["MemAvailable"][0]) * 1024)
    except (OSError, KeyError, ValueError):
        try:
            candidates.append(
                os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
            )
        except (AttributeError, OSError, ValueError):
            pass
    for maximum, current in [
        ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
        (
            "/sys/fs/cgroup/memory/memory.limit_in_bytes",
            "/sys/fs/cgroup/memory/memory.usage_in_bytes",
        ),
    ]:
        try:
            limit = int(Path(maximum).read_text().strip())
            used = int(Path(current).read_text().strip())
            if limit < 2**60:
                candidates.append(max(0, limit - used))
        except (OSError, ValueError):
            pass
    if os.name != "nt":
        try:
            import resource

            limit, _ = resource.getrlimit(resource.RLIMIT_AS)
            if limit != resource.RLIM_INFINITY:
                # Linux exposes virtual size separately from physical RSS;
                # RLIMIT_AS limits virtual mappings, including shared libs.
                pages = int(Path("/proc/self/statm").read_text().split()[0])
                candidates.append(max(0, limit - pages * os.sysconf("SC_PAGE_SIZE")))
        except (ImportError, AttributeError, OSError, ValueError, IndexError):
            pass
    if os.name == "nt":
        try:
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                    (name, ctypes.c_ulonglong)
                    for name in (
                        "total_phys",
                        "avail_phys",
                        "total_page",
                        "avail_page",
                        "total_virtual",
                        "avail_virtual",
                        "extended",
                    )
                ]

            status = MemoryStatus()
            status.length = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                candidates.extend([status.avail_phys, status.avail_virtual])
        except (AttributeError, OSError):
            pass
    return min(candidates) if candidates else None


def require_memory(required_bytes, *, label="Working document", available_bytes=None):
    available = available_memory() if available_bytes is None else available_bytes
    if required_bytes < 0:
        raise ValueError("Invalid declared allocation size")
    if available is not None and required_bytes > available:
        raise ResourceCapacityError(
            "insufficient_memory",
            f"{label} needs at least {required_bytes:,} bytes of additional memory; {available:,} bytes are currently available. Allocation depends on currently available memory. Close other models or use a machine with sufficient memory.",
            {
                "required_bytes": required_bytes,
                "available_bytes": available,
                "resource": "memory",
            },
        )
    return {"minimum_memory_bytes": required_bytes, "available_memory_bytes": available}


def preflight_archive(archive, *, label="Project archive", memory_members=None):
    entries = archive.infolist()
    selected = None if memory_members is None else set(memory_members)
    required = sum(
        item.file_size
        for item in entries
        if not item.is_dir() and (selected is None or item.filename in selected)
    )
    report = require_memory(required, label=label)
    return {
        **report,
        "members": len(entries),
        "expanded_bytes": sum(item.file_size for item in entries),
    }


def require_disk(path, required_bytes, *, label="Temporary project file"):
    parent = Path(path).expanduser().resolve()
    while not parent.exists():
        parent = parent.parent
    available = shutil.disk_usage(parent).free
    if required_bytes > available:
        raise ResourceCapacityError(
            "insufficient_disk",
            f"{label} needs {required_bytes:,} bytes of free disk space; {available:,} bytes are available at {parent}.",
            {
                "required_bytes": required_bytes,
                "available_bytes": available,
                "resource": "disk",
                "path": str(parent),
            },
        )
    return available


def write_member(archive, name, payload):
    """Bound compressor input buffers without limiting the member size."""
    view = memoryview(payload)
    with archive.open(name, "w", force_zip64=True) as stream:
        for start in range(0, len(view), CHUNK_BYTES):
            stream.write(view[start : start + CHUNK_BYTES])


def write_json_member(archive, name, value):
    encoder = json.JSONEncoder(ensure_ascii=False, indent=2, allow_nan=False)
    with archive.open(name, "w", force_zip64=True) as stream:
        pending = []
        size = 0
        for text in encoder.iterencode(value):
            pending.append(text)
            size += len(text)
            if size >= CHUNK_BYTES:
                stream.write("".join(pending).encode("utf8"))
                pending = []
                size = 0
        if pending:
            stream.write("".join(pending).encode("utf8"))


def write_container(target: Path, manifest: dict, members: dict[str, bytes]) -> None:
    # Payload compression ratio is unknown before writing. Only the required
    # ZIP metadata is preflighted; streaming ENOSPC leaves the target intact.
    require_disk(
        target.parent,
        256 + sum(128 + 2 * len(name.encode("utf8")) for name in members),
        label="Project ZIP metadata",
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".caeprep-", dir=target.parent)
    os.close(descriptor)
    try:
        with zipfile.ZipFile(
            temporary, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True
        ) as archive:
            write_json_member(archive, "manifest.json", manifest)
            for name, payload in members.items():
                write_member(archive, name, payload)
        with open(temporary, "r+b") as stream:
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_container(source: Path) -> tuple[dict, dict[str, bytes]]:
    with zipfile.ZipFile(source) as archive:
        preflight_archive(archive)
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise ValueError("duplicate ZIP member")
        manifest = json.loads(archive.read("manifest.json"))
        if not isinstance(manifest, dict):
            raise ValueError("manifest must be an object")
        return manifest, {
            name: archive.read(name) for name in names if name != "manifest.json"
        }
