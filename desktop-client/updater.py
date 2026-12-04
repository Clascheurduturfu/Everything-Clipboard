"""Explicit, checksum-verified updates from Stable or Preview GitHub releases.

The branch-manifest transport remains available for isolated legacy fixtures.
Published packages and their manifest live on releases, outside tracked source.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import platform
import posixpath
import re
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import threading
import urllib.request
import zipfile

import certifi

REPO = "Clascheurduturfu/Everything-Clipboard"
MANIFEST_PATH = "desktop-client/build-output/latest.json"
CHANNELS = ("main", "preview")
# Overridable so the full download/install path can be tested locally.
UPDATE_BASE = os.environ.get("CLIPSYNC_UPDATE_BASE", f"https://raw.githubusercontent.com/{REPO}")
RELEASE_API = f"https://api.github.com/repos/{REPO}/releases?per_page=100"
MAX_PACKAGE_BYTES = 400 * 1024 * 1024
UPDATE_DIR = os.path.join(os.path.expanduser("~/.clipsync"), "update")

_IS_WINDOWS = platform.system() == "Windows"
_IS_MACOS = platform.system() == "Darwin"
_IS_LINUX = platform.system() == "Linux"


class UpdateError(Exception):
    pass


_REAL_URLOPEN = urllib.request.urlopen


def _happy_eyeballs_connect(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    host, port = address
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    if not infos:
        raise OSError("getaddrinfo returns an empty list")

    first_family = infos[0][0]
    primary = [info for info in infos if info[0] == first_family]
    secondary = [info for info in infos if info[0] != first_family]
    if not secondary:
        return socket.create_connection(address, timeout=timeout, source_address=source_address)

    effective_timeout = None if timeout is socket._GLOBAL_DEFAULT_TIMEOUT else timeout
    lock = threading.Lock()
    done = threading.Event()
    winner: list[socket.socket | None] = [None]
    last_err: list[BaseException | None] = [None]
    remaining = [2]

    def try_group(group):
        try:
            for af, socktype, proto, _, sa in group:
                if done.is_set():
                    return
                sock = None
                try:
                    sock = socket.socket(af, socktype, proto)
                    if effective_timeout is not None:
                        sock.settimeout(effective_timeout)
                    if source_address:
                        sock.bind(source_address)
                    sock.connect(sa)
                    with lock:
                        if winner[0] is None:
                            winner[0] = sock
                            done.set()
                            return
                    sock.close()
                    return
                except BaseException as exc:
                    if sock is not None:
                        try:
                            sock.close()
                        except OSError:
                            pass
                    with lock:
                        last_err[0] = exc
        finally:
            with lock:
                remaining[0] -= 1
                if remaining[0] == 0:
                    done.set()

    t1 = threading.Thread(target=try_group, args=(primary,), daemon=True)
    t1.start()
    if not done.wait(0.25):
        t2 = threading.Thread(target=try_group, args=(secondary,), daemon=True)
        t2.start()
    else:
        with lock:
            remaining[0] -= 1
    done.wait()
    if winner[0] is not None:
        return winner[0]
    if last_err[0] is not None:
        raise last_err[0]
    raise OSError("Could not connect")


class _HappyEyeballsHTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        sock = _happy_eyeballs_connect((self.host, self.port), self.timeout, self.source_address)
        if getattr(self, "_tunnel_host", None):
            self.sock = sock
            self._tunnel()
            server_hostname = self._tunnel_host
        else:
            server_hostname = self.host
        self.sock = self._context.wrap_socket(sock, server_hostname=server_hostname)


class _HappyEyeballsHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_HappyEyeballsHTTPSConnection, req, context=self._context)


def _https_context() -> ssl.SSLContext:
    """Keep OS trust and add packaged Mozilla roots for standalone Python builds."""
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=certifi.where())
    return context


def _open_url(request, timeout):
    context = _https_context()
    if urllib.request.urlopen is not _REAL_URLOPEN:
        return urllib.request.urlopen(request, timeout=timeout, context=context)
    opener = urllib.request.build_opener(_HappyEyeballsHTTPSHandler(context=context))
    return opener.open(request, timeout=timeout)


def parse_version(text: str) -> tuple:
    """'2.0 beta 2' -> (2, 0, 0, 0, 2). Betas < release candidates < releases."""
    match = re.match(r"\s*(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[\s-]*(beta|rc)[\s.-]*(\d+))?\s*$", text or "", re.I)
    if not match:
        return (0,)
    major, minor, patch = (int(part or 0) for part in match.groups()[:3])
    phase = (match.group(4) or "").lower()
    # The mistakenly labeled 2.0.1-beta.2 hotfix belongs just before the 2.0
    # RC line. Keep beta.1's normal ordering and normalize only beta.2+ here.
    if phase == "beta" and patch == 1 and int(match.group(5) or 0) >= 2:
        patch = 0
        phase = "rc"
    stage = {"beta": 0, "rc": 1}.get(phase, 2)
    return (major, minor, patch, stage, int(match.group(5) or 0))


def platform_key() -> str | None:
    if _IS_WINDOWS:
        return "windows"
    if _IS_MACOS:
        return "macos"
    if _IS_LINUX:
        return "linux"
    return None


def install_root() -> str | None:
    """Folder (Windows/Linux) or .app bundle (macOS) of the running packaged app."""
    if not getattr(sys, "frozen", False):
        return None
    exe = os.path.abspath(sys.executable)
    if _IS_WINDOWS or _IS_LINUX:
        root = os.path.dirname(exe)
        return root if os.path.isdir(os.path.join(root, "_internal")) else None
    if _IS_MACOS:
        bundle = os.path.dirname(os.path.dirname(os.path.dirname(exe)))
        return bundle if bundle.endswith(".app") else None
    return None


def _url(channel: str, path: str) -> str:
    return f"{UPDATE_BASE}/{channel}/{path}"


def check(current_version: str, channel: str = "main", timeout: float = 10) -> dict | None:
    """Return the newer package for this platform on *channel*, or None."""
    key = platform_key()
    if key is None or channel not in CHANNELS:
        return None
    if UPDATE_BASE == f"https://raw.githubusercontent.com/{REPO}":
        return _release_check(current_version, channel, key, timeout)
    try:
        with _open_url(_url(channel, MANIFEST_PATH), timeout) as response:
            manifest = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise UpdateError(f"Could not check for updates: {exc}") from exc
    entry = manifest.get(key)
    if not entry or parse_version(entry.get("version", "")) <= parse_version(current_version):
        return None
    return {**entry, "channel": channel, "url": _url(channel, entry["path"])}


def _release_check(current_version: str, channel: str, key: str, timeout: float) -> dict | None:
    def read(url, limit):
        request = urllib.request.Request(url, headers={"User-Agent": "ClipSync-Updater", "Accept": "application/vnd.github+json" if url == RELEASE_API else "application/octet-stream"})
        with _open_url(request, timeout) as response:
            data = response.read(limit + 1)
        if len(data) > limit:
            raise UpdateError("Update metadata is too large")
        return data

    def release_asset(assets, name):
        found = [asset for asset in assets if asset.get("name") == name]
        if len(found) != 1:
            raise UpdateError(f"Release is missing a unique {name} asset")
        asset = found[0]
        url = asset.get("browser_download_url", "")
        if not url.startswith(f"https://github.com/{REPO}/releases/download/"):
            raise UpdateError("Unexpected update download location")
        digest = asset.get("digest", "")
        if not re.fullmatch(r"sha256:[a-fA-F0-9]{64}", digest):
            raise UpdateError("Release has no verified SHA-256 digest")
        if not 0 < asset.get("size", 0) <= MAX_PACKAGE_BYTES:
            raise UpdateError("Invalid update package size")
        return asset, url, digest[7:].lower()

    try:
        releases = json.loads(read(RELEASE_API, 2 * 1024 * 1024))
        candidates = [release for release in releases if not release.get("draft")
                      and bool(release.get("prerelease")) == (channel == "preview")
                      and parse_version(release.get("tag_name", "").removeprefix("v")) != (0,)]
        candidates.sort(key=lambda release: parse_version(release["tag_name"].removeprefix("v")), reverse=True)
        newest_missing_platform = None
        for release in candidates:
            assets = release.get("assets", [])
            # Older stable releases did not carry the update manifest.
            if not any(asset.get("name") == "latest.json" for asset in assets):
                continue
            _, manifest_url, manifest_digest = release_asset(assets, "latest.json")
            raw = read(manifest_url, 64 * 1024)
            if hashlib.sha256(raw).hexdigest() != manifest_digest:
                raise UpdateError("Update manifest checksum mismatch")
            entry = json.loads(raw).get(key)
            if not entry:
                release_version = release["tag_name"].removeprefix("v")
                if parse_version(release_version) > parse_version(current_version):
                    newest_missing_platform = release_version
                continue
            if parse_version(entry.get("version", "")) <= parse_version(current_version):
                continue
            name = {"windows": "ClipSync.zip", "macos": "ClipSync.dmg", "linux": "ClipSync-linux.tar.gz"}[key]
            asset, url, digest = release_asset(assets, name)
            if entry.get("sha256") != digest or entry.get("size") != asset["size"]:
                raise UpdateError("Release package does not match its manifest")
            return {"version": entry["version"], "path": name, "url": url, "sha256": digest,
                    "size": asset["size"], "asset_id": asset["id"], "release_id": release["id"], "channel": channel}
        if newest_missing_platform:
            platform_name = {"windows": "Windows", "macos": "macOS", "linux": "Linux"}[key]
            channel_name = "Preview" if channel == "preview" else "Stable"
            raise UpdateError(f"{platform_name} package is not available for {channel_name} {newest_missing_platform} yet.")
        return None
    except UpdateError:
        raise
    except Exception as exc:
        raise UpdateError(f"Could not check GitHub releases: {exc}") from exc


def download(update: dict, timeout: float = 60) -> str:
    """Download the package and verify its SHA-256. Returns the local path."""
    os.makedirs(UPDATE_DIR, exist_ok=True)
    target = os.path.join(UPDATE_DIR, os.path.basename(update["path"]))
    digest = hashlib.sha256()
    received = 0
    try:
        with _open_url(update["url"], timeout) as response, open(target, "wb") as out:
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                received += len(chunk)
                if received > min(update.get("size", MAX_PACKAGE_BYTES), MAX_PACKAGE_BYTES):
                    raise UpdateError("Downloaded package exceeds its expected size")
                digest.update(chunk)
                out.write(chunk)
    except Exception as exc:
        if os.path.exists(target):
            os.remove(target)
        raise UpdateError(f"Download failed: {exc}") from exc
    if digest.hexdigest() != update.get("sha256") or received != update.get("size", received):
        os.remove(target)
        raise UpdateError("Downloaded update is damaged (checksum mismatch)")
    return target


def apply(package: str, app_root: str, pid: int) -> None:
    """Start a detached helper that waits for *pid* to exit, swaps the app in
    place, and relaunches it. The caller must quit right after this returns."""
    if _IS_WINDOWS:
        _apply_windows(package, app_root, pid)
    elif _IS_MACOS:
        _apply_macos(package, app_root, pid)
    elif _IS_LINUX:
        _apply_linux(package, app_root, pid)
    else:
        raise UpdateError("Updates are not supported on this system")


def _apply_windows(package: str, app_root: str, pid: int) -> None:
    _validate_windows_package(package)
    stage = os.path.join(UPDATE_DIR, "stage")
    update_root = os.path.abspath(UPDATE_DIR)
    if os.path.commonpath([update_root, os.path.abspath(stage)]) != update_root or os.path.abspath(stage) == update_root:
        raise UpdateError("Unsafe update staging directory")
    shutil.rmtree(stage, ignore_errors=True)
    with zipfile.ZipFile(package) as archive:
        archive.extractall(stage)
    new_root = stage
    if not os.path.isfile(os.path.join(new_root, "ClipSync.exe")):
        raise UpdateError("Update package does not contain ClipSync.exe")

    # The old _internal is kept until the new copy is complete, so a failed
    # copy rolls back instead of leaving a broken install.
    script = os.path.join(UPDATE_DIR, "apply-update.cmd")
    with open(script, "w", encoding="utf-8") as f:
        f.write(f"""@echo off
chcp 65001 >nul
:wait
tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul && (ping -n 2 127.0.0.1 >nul & goto wait)
if exist "{app_root}\\_internal.old" rmdir /s /q "{app_root}\\_internal.old"
move "{app_root}\\_internal" "{app_root}\\_internal.old" >nul
robocopy "{new_root}" "{app_root}" /E /R:3 /W:1 /NFL /NDL /NJH /NJS /NP >nul
if not exist "{app_root}\\ClipSync.exe" goto restore
if not exist "{app_root}\\_internal" goto restore
rmdir /s /q "{app_root}\\_internal.old"
goto launch
:restore
if exist "{app_root}\\_internal" rmdir /s /q "{app_root}\\_internal"
move "{app_root}\\_internal.old" "{app_root}\\_internal" >nul
:launch
start "" "{app_root}\\ClipSync.exe"
rmdir /s /q "{stage}"
del "{package}"
""")
    subprocess.Popen(
        ["cmd", "/c", script],
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


def _validate_windows_package(package: str) -> None:
    try:
        with zipfile.ZipFile(package) as archive:
            expanded = 0
            for info in archive.infolist():
                parts = info.filename.replace("\\", "/").split("/")
                if not parts or any(part in ("..", ".") or ":" in part for part in parts):
                    raise UpdateError("Unsafe path in update ZIP")
                if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                    raise UpdateError("Unexpected link in Windows update ZIP")
                expanded += info.file_size
                if expanded > 1024 * 1024 * 1024:
                    raise UpdateError("Expanded update ZIP is too large")
            if "ClipSync.exe" not in archive.namelist():
                raise UpdateError("Update package does not contain ClipSync.exe")
    except zipfile.BadZipFile as exc:
        raise UpdateError("Invalid update ZIP") from exc


def _apply_macos(package: str, app_root: str, pid: int) -> None:
    if not os.access(os.path.dirname(app_root), os.W_OK):
        raise UpdateError(f"No permission to replace {app_root}")
    script = os.path.join(UPDATE_DIR, "apply-update.sh")
    with open(script, "w", encoding="utf-8") as f:
        f.write(f"""#!/bin/sh
while kill -0 {pid} 2>/dev/null; do sleep 0.5; done
MNT=$(mktemp -d /tmp/clipsync-update.XXXXXX)
if hdiutil attach -nobrowse -readonly -mountpoint "$MNT" "{package}" >/dev/null; then
  if [ -d "$MNT/ClipSync.app" ]; then
    rm -rf "{app_root}.old"
    if mv "{app_root}" "{app_root}.old" && ditto "$MNT/ClipSync.app" "{app_root}"; then
      rm -rf "{app_root}.old"
    else
      rm -rf "{app_root}"
      mv "{app_root}.old" "{app_root}"
    fi
  fi
  hdiutil detach "$MNT" -quiet
fi
rmdir "$MNT" 2>/dev/null
rm -f "{package}"
open "{app_root}"
""")
    subprocess.Popen(
        ["/bin/sh", script],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _normalize_tar_member(name: str) -> str:
    clean = name.replace("\\", "/")
    while clean.startswith("./"):
        clean = clean[2:]
    return clean.rstrip("/")


def _validate_linux_package(package: str) -> list[tarfile.TarInfo]:
    """Validate archive safety before extracting a Linux .tar.gz update."""
    try:
        with tarfile.open(package, "r:gz") as archive:
            members = archive.getmembers()
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise UpdateError("Invalid update archive") from exc

    expanded = 0
    has_binary = False
    has_internal = False
    for member in members:
        raw_name = member.name
        if "\x00" in raw_name or "\\" in raw_name or raw_name.startswith("/"):
            raise UpdateError("Unsafe path in Linux update archive")
        norm = _normalize_tar_member(raw_name)
        if norm in ("", "."):
            if member.isdir():
                continue
            raise UpdateError("Unsafe path in Linux update archive")
        parts = [p for p in norm.split("/") if p]
        if any(part in ("..", ".") for part in parts):
            raise UpdateError("Unsafe path in Linux update archive")
        if member.isdev() or member.ischr() or member.isblk() or member.isfifo() or member.islnk():
            raise UpdateError("Unsupported entry type in Linux update archive")
        if member.issym():
            target = member.linkname
            if not target or target.startswith("/") or "\x00" in target:
                raise UpdateError("Unsafe symlink in Linux update archive")
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(norm), target))
            if resolved == ".." or resolved.startswith("../") or resolved.startswith("/"):
                raise UpdateError("Unsafe symlink escape in Linux update archive")
        elif member.isreg():
            expanded += member.size
            if expanded > 1024 * 1024 * 1024:
                raise UpdateError("Expanded Linux update archive is too large")
            if norm == "ClipSync":
                has_binary = True
            if norm.startswith("_internal/"):
                has_internal = True
        elif member.isdir():
            if norm == "_internal":
                has_internal = True
        else:
            raise UpdateError("Unsupported entry type in Linux update archive")

    if not has_binary or not has_internal:
        raise UpdateError("Update archive does not contain ClipSync and _internal")
    return members


def _apply_linux(package: str, app_root: str, pid: int) -> None:
    if os.path.exists(os.path.join(app_root, ".package-managed")):
        raise UpdateError("ClipSync is installed via system package; download the latest .deb to update")
    if not os.access(app_root, os.W_OK) or not os.access(os.path.dirname(app_root), os.W_OK):
        raise UpdateError(f"No permission to replace {app_root}")

    _validate_linux_package(package)

    stage = os.path.join(UPDATE_DIR, "stage")
    update_root = os.path.abspath(UPDATE_DIR)
    if os.path.commonpath([update_root, os.path.abspath(stage)]) != update_root or os.path.abspath(stage) == update_root:
        raise UpdateError("Unsafe update staging directory")
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage, exist_ok=True)
    with tarfile.open(package, "r:gz") as archive:
        # Members were validated above (including bounded internal relative symlinks).
        archive.extractall(stage)

    new_exe = os.path.join(stage, "ClipSync")
    new_internal = os.path.join(stage, "_internal")
    if not os.path.isfile(new_exe) or not os.path.isdir(new_internal):
        raise UpdateError("Update archive does not contain ClipSync and _internal")

    script = os.path.join(UPDATE_DIR, "apply-update.sh")
    q_root = shlex.quote(app_root)
    q_stage = shlex.quote(stage)
    q_pkg = shlex.quote(package)
    with open(script, "w", encoding="utf-8") as f:
        f.write(f"""#!/bin/sh
while kill -0 {int(pid)} 2>/dev/null; do sleep 0.3; done
APP_ROOT={q_root}
STAGE={q_stage}
PKG={q_pkg}
rm -rf "$APP_ROOT/_internal.old" "$APP_ROOT/ClipSync.old"
if [ -d "$APP_ROOT/_internal" ]; then mv "$APP_ROOT/_internal" "$APP_ROOT/_internal.old" || exit 1; fi
if [ -f "$APP_ROOT/ClipSync" ]; then mv "$APP_ROOT/ClipSync" "$APP_ROOT/ClipSync.old" || exit 1; fi
if cp -a "$STAGE/." "$APP_ROOT/" && [ -f "$APP_ROOT/ClipSync" ] && [ -d "$APP_ROOT/_internal" ]; then
  chmod +x "$APP_ROOT/ClipSync"
  rm -rf "$APP_ROOT/_internal.old" "$APP_ROOT/ClipSync.old"
else
  rm -rf "$APP_ROOT/_internal" "$APP_ROOT/ClipSync"
  if [ -d "$APP_ROOT/_internal.old" ]; then mv "$APP_ROOT/_internal.old" "$APP_ROOT/_internal"; fi
  if [ -f "$APP_ROOT/ClipSync.old" ]; then mv "$APP_ROOT/ClipSync.old" "$APP_ROOT/ClipSync"; fi
fi
rm -rf "$STAGE" "$PKG"
"$APP_ROOT/ClipSync" >/dev/null 2>&1 &
""")
    os.chmod(script, 0o700)
    subprocess.Popen(
        ["/bin/sh", script],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
