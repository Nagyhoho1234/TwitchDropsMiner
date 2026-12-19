"""Install packaged releases after the miner has saved state and exited.

This module uses only the standard library: the helper runs before GUI imports.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

APP_NAME = "Twitch Drops Miner (by DevilXD)"
STATE_FILES = ("settings.json", "cookies.jar", "cache", "logs", "log.txt", "dump.dat")


def installation() -> tuple[Path, str, str] | None:
    """Return the installed target, package kind and matching release asset."""
    appimage = os.environ.get("APPIMAGE")
    arch = {"AMD64": "x86_64", "arm64": "aarch64"}.get(
        platform.machine(), platform.machine()
    )
    if sys.platform == "linux" and appimage and Path(appimage).is_file():
        if arch not in ("x86_64", "aarch64"):
            return None
        return (Path(appimage).resolve(), "appimage",
                f"Twitch.Drops.Miner.Linux.AppImage-{arch}.zip")
    if not getattr(sys, "frozen", False):
        return None  # Never replace a source checkout or its Python interpreter.
    executable = Path(sys.executable).resolve()
    if sys.platform == "win32":
        # Only the existing one-file distribution is replaceable as a single exe.
        if (executable.parent / "_internal").is_dir():
            return None
        return executable, "windows", "Twitch.Drops.Miner.Windows.zip"
    if sys.platform == "darwin":
        for parent in executable.parents:
            if parent.suffix == ".app":
                return parent, "macos", "Twitch.Drops.Miner.MacOS.zip"
        return None
    if sys.platform == "linux" and arch in ("x86_64", "aarch64"):
        if (executable.parent / "_internal").is_dir():
            return None
        return (executable, "linux",
                f"Twitch.Drops.Miner.Linux.PyInstaller-{arch}.zip")
    return None


def new_stage(target: Path) -> Path:
    # Same filesystem as the application, so replacement can use atomic renames.
    return Path(tempfile.mkdtemp(prefix=".tdm-update-", dir=target.parent))


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def cleanup_completed(target: Path) -> None:
    for stage in target.parent.glob(".tdm-update-*"):
        marker = stage / "complete.json"
        try:
            if not stage.is_symlink() and marker.is_file():
                if json.loads(marker.read_text(encoding="utf8"))["target"] == str(target):
                    shutil.rmtree(stage)
        except (OSError, ValueError, KeyError):
            pass


def _unpack(archive: Path, stage: Path, kind: str) -> Path:
    destination = stage / "payload"
    destination.mkdir()
    if archive.suffix.lower() == ".exe" and kind == "windows":
        payload = destination / (APP_NAME + ".exe")
        shutil.copyfile(archive, payload)
        return payload
    expected = APP_NAME + (".exe" if kind == "windows" else "")
    with zipfile.ZipFile(archive) as package:
        entries = package.infolist()
        if kind != "macos":
            candidates = [
                item for item in entries if not item.is_dir() and (
                    PurePosixPath(item.filename).name.endswith(".AppImage")
                    if kind == "appimage" else PurePosixPath(item.filename).name == expected
                )
            ]
            if len(candidates) != 1:
                raise ValueError("Release package must contain exactly one application")
            payload = destination / ("miner.AppImage" if kind == "appimage" else expected)
            with package.open(candidates[0]) as source, payload.open("wb") as output:
                shutil.copyfileobj(source, output)
            payload.chmod(0o755)
            return payload
        # Extract only the app bundle, preserving executable modes and safe symlinks.
        app_root = f"{APP_NAME}.app"
        payload = destination / app_root
        links: list[tuple[Path, str]] = []
        for item in entries:
            parts = PurePosixPath(item.filename).parts
            if app_root not in parts:
                continue
            relative = PurePosixPath(*parts[parts.index(app_root):])
            if ".." in relative.parts or "\\" in item.filename:
                raise ValueError("Invalid path in macOS package")
            out = destination.joinpath(*relative.parts)
            mode = item.external_attr >> 16
            if stat.S_ISLNK(mode):
                link = package.read(item).decode("utf8")
                if Path(link).is_absolute() or not (out.parent / link).resolve().is_relative_to(payload):
                    raise ValueError("Invalid symlink in macOS package")
                links.append((out, link))
            elif item.is_dir():
                out.mkdir(parents=True, exist_ok=True)
            else:
                out.parent.mkdir(parents=True, exist_ok=True)
                with package.open(item) as source, out.open("wb") as output:
                    shutil.copyfileobj(source, output)
                out.chmod((mode & 0o777) or 0o644)
        for out, link in links:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.symlink_to(link)
        executable = payload / "Contents" / "MacOS" / APP_NAME
        if not executable.is_file():
            raise ValueError("Release has no macOS executable")
        executable.chmod(0o755)
        return payload


def _check_macos_architecture(executable: Path) -> None:
    # A generic MacOS.zip from a different runner must not replace an Intel app
    # with an ARM-only binary, or vice versa. Universal binaries are accepted.
    cpu = {"x86_64": 0x01000007, "arm64": 0x0100000C}.get(platform.machine())
    with executable.open("rb") as source:
        header = source.read(8)
        if len(header) != 8 or cpu is None:
            raise ValueError("Unsupported macOS executable architecture")
        magic = header[:4]
        if magic in (b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf"):
            endian = "<" if magic == b"\xcf\xfa\xed\xfe" else ">"
            supported = [struct.unpack(endian + "I", header[4:])[0]]
        elif magic in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
            count = struct.unpack(">I", header[4:])[0]
            entry_size = 32 if magic[-1] == 0xBF else 20
            supported = []
            for _ in range(min(count, 32)):
                entry = source.read(entry_size)
                if len(entry) != entry_size:
                    raise ValueError("Truncated macOS executable")
                supported.append(struct.unpack(">I", entry[:4])[0])
        else:
            raise ValueError("Invalid macOS executable")
    if cpu not in supported:
        raise ValueError("Release does not support this Mac's architecture")


def prepare_update(stage: Path, archive: Path, target: Path, kind: str, tag: str) -> Path:
    payload = _unpack(archive, stage, kind)
    if kind == "macos":
        _check_macos_architecture(payload / "Contents" / "MacOS" / APP_NAME)
    # Run a copy of the OLD program as helper; neither installed nor downloaded
    # executable is held open by the helper when Windows performs the replacement.
    if kind == "macos":
        helper_bundle = stage / "helper.app"
        shutil.copytree(target, helper_bundle, symlinks=True,
                        ignore=shutil.ignore_patterns(*STATE_FILES, "lock.file"))
        helper = helper_bundle / "Contents" / "MacOS" / APP_NAME
    else:
        helper = stage / ("helper.exe" if kind == "windows" else "helper.AppImage"
                          if kind == "appimage" else "helper")
        shutil.copy2(target, helper)
        helper.chmod(0o755)
    request = stage / "request.json"
    request.write_text(json.dumps({
        "target": str(target), "payload": str(payload), "helper": str(helper),
        "kind": kind, "tag": tag, "pid": os.getpid(),
        "args": sys.argv[1:], "cwd": os.getcwd(),
    }), encoding="utf8")
    return request


def _spawn(command: list[str], cwd: str, *, headless: bool = False) -> subprocess.Popen:
    env = os.environ.copy()
    # A restarted PyInstaller executable must unpack into its own runtime directory.
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    if sys.platform == "linux":
        # Restore the loader environment before starting another bundled runtime.
        for name in ("LD_LIBRARY_PATH", "LD_PRELOAD"):
            original = env.pop(name + "_ORIG", None)
            if original is None:
                env.pop(name, None)
            else:
                env[name] = original
        if "APPIMAGE" in env:
            appdir = env.get("APPDIR", "")
            if appdir:
                env["PATH"] = os.pathsep.join(
                    entry for entry in env.get("PATH", "").split(os.pathsep)
                    if not entry.startswith(appdir + "/")
                )
            for name in ("APPIMAGE", "APPDIR", "ARGV0", "PYTHONHOME", "PYTHONPATH",
                         "APPDIR_LIBRARY_PATH", "TCL_LIBRARY", "TK_LIBRARY", "TKPATH"):
                env.pop(name, None)
    kwargs: dict[str, Any] = {"start_new_session": True}
    if sys.platform == "win32":
        kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW}
    return subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                            stdout=None if headless else subprocess.DEVNULL,
                            stderr=None if headless else subprocess.DEVNULL, **kwargs)


def launch_update(request: Path) -> None:
    data = json.loads(request.read_text(encoding="utf8"))
    _spawn([data["helper"], "--apply-update", str(request)], str(request.parent),
           headless="--headless" in data["args"])


def _wait_for_exit(pid: int, timeout: float = 120) -> None:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            if ctypes.get_last_error() == 87:  # parent already exited
                return
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if kernel.WaitForSingleObject(handle, int(timeout * 1000)) != 0:
                raise TimeoutError("Miner did not exit; update was not installed")
        finally:
            kernel.CloseHandle(handle)
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.25)
    raise TimeoutError("Miner did not exit; update was not installed")


def _rename(source: Path, target: Path) -> None:
    # The PyInstaller parent bootloader can briefly retain the exe after Python exits.
    deadline = time.monotonic() + 60
    while True:
        try:
            source.replace(target)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.5)


def apply_update(request: Path) -> int:
    stage = request.resolve().parent
    data = json.loads(request.read_text(encoding="utf8"))
    target = Path(data["target"])
    payload = Path(data["payload"])
    if (not stage.name.startswith(".tdm-update-") or stage.parent != target.parent
            or not payload.resolve().is_relative_to(stage / "payload")):
        raise ValueError("Invalid update staging directory")
    backup = target.with_name(target.name + ".previous")
    executable = target / "Contents" / "MacOS" / APP_NAME if data["kind"] == "macos" else target
    moved = False
    stopped = False
    try:
        _wait_for_exit(data["pid"])
        stopped = True
        if data["kind"] == "macos":
            # This app keeps state beside its executable, inside Contents/MacOS.
            for name in STATE_FILES:
                old = target / "Contents" / "MacOS" / name
                new = payload / "Contents" / "MacOS" / name
                if old.is_dir():
                    shutil.copytree(old, new, dirs_exist_ok=True)
                elif old.is_file():
                    shutil.copy2(old, new)
        _remove(backup)
        _rename(target, backup)
        moved = True
        _rename(payload, target)
        (target.parent / "update-error.txt").unlink(missing_ok=True)
        _spawn([str(executable), *data["args"]], data["cwd"],
               headless="--headless" in data["args"])
    except Exception as exc:
        if moved:
            _remove(target)
            _rename(backup, target)
        (target.parent / "update-error.txt").write_text(json.dumps({
            "target": str(target), "tag": data["tag"], "error": str(exc),
        }), encoding="utf8")
        if stopped:
            _spawn([str(executable), *data["args"]], data["cwd"],
                   headless="--headless" in data["args"])
        return 1
    finally:
        (stage / "complete.json").write_text(json.dumps({"target": str(target)}), encoding="utf8")
    return 0


def handle_update_command() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--apply-update":
        raise SystemExit(apply_update(Path(sys.argv[2])))
