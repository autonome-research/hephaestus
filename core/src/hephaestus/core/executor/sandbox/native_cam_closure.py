"""Explicit installed CPython 3.13 CAD closure; no installer or broad site mount.

The split controller stays on distro Python (D-Bus); actors use this frozen
closure with -I -S. Distribution RECORD members are data/code, never .pth hooks.
Network libraries are import dependencies, not network permission. No renderer,
font/config directories, user home, project, manager sockets or cgroupfs mount.
"""

from __future__ import annotations

import importlib.metadata
import re
import stat
from pathlib import Path
from typing import Any

from .execution_mvp_protocol import canonical, decode, digest
from .native_cam_input import read_regular

# Installed, measured source-checkout lane. A different toolchain needs a new audit.
PACKAGES = {
    "anytree": "2.13.0",
    "asttokens": "3.0.2",
    "build123d": "0.11.1",
    "cadquery-ocp-novtk": "7.9.3.1.1",
    "cadquery-ocp-proxy": "7.9.3.1.1",
    "certifi": "2026.7.22",
    "charset-normalizer": "3.4.9",
    "decorator": "5.3.1",
    "executing": "2.2.1",
    "ezdxf": "1.4.4",
    "fonttools": "4.63.0",
    "idna": "3.18",
    "ipython": "9.15.0",
    "ipython-pygments-lexers": "1.1.1",
    "jedi": "0.20.0",
    "joblib": "1.5.3",
    "lib3mf": "2.5.0",
    "matplotlib-inline": "0.2.2",
    "mpmath": "1.3.0",
    "narwhals": "2.24.0",
    "numpy": "2.5.1",
    "ocp-gordon": "0.2.2",
    "ocpsvg": "0.6.0",
    "parso": "0.8.7",
    "pexpect": "4.9.0",
    "prompt-toolkit": "3.0.52",
    "psutil": "7.2.2",
    "ptyprocess": "0.7.0",
    "pure-eval": "0.2.3",
    "pygments": "2.20.0",
    "pyparsing": "3.3.2",
    "requests": "2.34.2",
    "scikit-learn": "1.9.0",
    "scipy": "1.18.0",
    "stack-data": "0.6.3",
    "svgelements": "1.9.6",
    "svgpathtools": "1.7.2",
    "svgwrite": "1.4.3",
    "sympy": "1.14.0",
    "threadpoolctl": "3.6.0",
    "traitlets": "5.15.1",
    "trianglesolver": "1.2",
    "typing-extensions": "4.16.0",
    "urllib3": "2.7.0",
    "wcwidth": "0.8.2",
    "webcolors": "24.8.0",
}
SYSTEM_LIBS = (
    "libc.so.6",
    "libm.so.6",
    "libgcc_s.so.1",
    "libstdc++.so.6",
    "libdl.so.2",
    "libpthread.so.0",
    "librt.so.1",
    "libutil.so.1",
    "libGL.so.1",
    "libGLdispatch.so.0",
    "libGLX.so.0",
    "libX11.so.6",
    "libxcb.so.1",
    "libXau.so.6",
    "libXdmcp.so.6",
    "libexpat.so.1",
    "libz.so.1",
    "libbz2.so.1.0",
    "liblzma.so.5",
    "libffi.so.8",
    "libcrypto.so.3",
    "libssl.so.3",
    "ld-linux-x86-64.so.2",
)
CLOSURE_BYTES_MAX = 768 * 1024**2
CLOSURE_FILES_MAX = 20000


def freeze(python_root: Path, site: Path, destination: Path) -> str:
    """Copy only explicit interpreter and audited distribution files, once.

    Destination is create-only. Returned hash must be pinned by the caller;
    verify() refuses mutations, additions, symlinks and incomplete copies.
    """
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    sources: dict[str, Path] = {}

    def norm(value: str) -> str:
        return re.sub("[-_.]+", "-", value).lower()

    distributions = {
        norm(d.metadata["Name"]): d for d in importlib.metadata.distributions(path=[str(site)])
    }
    for name, version in PACKAGES.items():
        distribution = distributions.get(name)
        if distribution is None or distribution.version != version:
            raise ValueError("native_dependency_unavailable:" + name + "==" + version)
        for file in distribution.files or ():
            if ".." in file.parts or file.suffix in (".pyc", ".pth"):
                continue
            sources["site/" + str(file)] = site / file
    sources["python/bin/python3.13"] = python_root / "bin/python3.13"
    stdlib = python_root / "lib/python3.13"
    for path in stdlib.rglob("*"):
        rel = path.relative_to(stdlib)
        if "site-packages" in rel.parts or "__pycache__" in rel.parts:
            continue
        if path.is_file():
            sources["python/lib/python3.13/" + str(rel)] = path
    for lib in SYSTEM_LIBS:
        sources["lib/" + lib] = (Path("/usr/lib") / lib).resolve(strict=True)
    if len(sources) > CLOSURE_FILES_MAX:
        raise ValueError("native closure file cap")
    total = 0
    manifest: dict[str, Any] = {}
    for name, path in sorted(sources.items()):
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("native closure requires regular files")
        total += info.st_size
        if total > CLOSURE_BYTES_MAX:
            raise ValueError("native closure byte cap")
        data = path.read_bytes()
        after = path.stat()
        if len(data) != info.st_size or (
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ) != (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns):
            raise ValueError("native closure changed during capture")
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        mode = 0o500 if name in ("python/bin/python3.13", "lib/ld-linux-x86-64.so.2") else 0o400
        target.chmod(mode)
        manifest[name] = {"sha256": digest(data), "bytes": len(data), "mode": mode}
    data = canonical({"packages": PACKAGES, "files": manifest})
    (destination / "manifest.json").write_bytes(data)
    (destination / "manifest.json").chmod(0o400)
    return digest(data)


def verify(root: Path, expected: str) -> None:
    if root.resolve() != root.absolute():
        raise ValueError("native closure path contains symlink")
    data = read_regular(root / "manifest.json", 4 * 1024**2)
    if digest(data) != expected:
        raise ValueError("native closure manifest mismatch")
    manifest = decode(data)
    if set(manifest) != {"packages", "files"} or manifest["packages"] != PACKAGES:
        raise ValueError("native closure toolchain mismatch")
    if (
        len(manifest["files"]) > CLOSURE_FILES_MAX
        or sum(record["bytes"] for record in manifest["files"].values()) > CLOSURE_BYTES_MAX
    ):
        raise ValueError("native closure cap")
    actual = set()
    for path in root.rglob("*"):
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        name = str(path.relative_to(root))
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("native closure symlink/nonregular member")
        if name == "manifest.json":
            continue
        actual.add(name)
        record = manifest["files"].get(name)
        if (
            record is None
            or stat.S_IMODE(info.st_mode) != record["mode"]
            or info.st_size != record["bytes"]
            or digest(path.read_bytes()) != record["sha256"]
        ):
            raise ValueError("native closure file mismatch")
    if actual != set(manifest["files"]):
        raise ValueError("native closure incomplete")


def sandbox(root: Path, source: Path, inputs: Path) -> list[str]:
    args = [
        "/usr/bin/bwrap",
        "--unshare-all",
        "--unshare-user",
        "--unshare-cgroup",
        "--disable-userns",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--clearenv",
    ]
    for name, value in {
        "PATH": "/native/bin",
        "HOME": "/tmp",
        "TMPDIR": "/tmp",
        "XDG_RUNTIME_DIR": "/tmp",
        "LANG": "C",
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
    }.items():
        args += ["--setenv", name, value]
    args += [
        "--size",
        "1048576",
        "--tmpfs",
        "/",
        "--dir",
        "/usr/lib",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib",
        "/lib64",
    ]
    for lib in SYSTEM_LIBS:
        args += ["--ro-bind", str(root / "lib" / lib), "/usr/lib/" + lib]
    args += [
        "--ro-bind",
        str(root / "python"),
        "/native",
        "--ro-bind",
        str(root / "site"),
        "/native-site",
        "--ro-bind",
        str(source),
        "/app",
        "--ro-bind",
        str(inputs),
        "/input",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--size",
        "67108864",
        "--tmpfs",
        "/tmp",
        "--remount-ro",
        "/",
        "--chdir",
        "/tmp",
        "--",
        "/native/bin/python3.13",
        "-I",
        "-S",
        "-B",
        "/app/native_cam_worker.py",
    ]
    return args
