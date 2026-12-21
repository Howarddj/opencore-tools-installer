"""The app updating itself from its own GitHub releases.

check()  -> the latest release, and whether it's newer than this build
apply()  -> download the binary for this OS, check its SHA-256, put it in place of the running one
restart() -> start the new binary and let this process exit

Linux: a running file can be replaced, so the new binary is written next to it and renamed over it (keeping the old
file's owner and mode, since the app runs as root through pkexec).
Windows: a running .exe can't be overwritten but can be renamed, so it becomes <name>.old, the new one takes its
name, and the next start deletes the .old.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field

from . import core

REPO = "opencore-tools-installer"
ASSET = "OpenCore-Tools-Installer.exe" if core.WINDOWS else "opencore-tools-installer-linux-x86_64"


def frozen():
    """True for the built binary; a source checkout updates with git instead."""
    return bool(getattr(sys, "frozen", False))


def binary_path():
    return os.path.realpath(sys.executable)


def parse_version(s):
    m = re.match(r"^v?(\d+)\.(\d+)(?:\.(\d+))?", (s or "").strip())
    return tuple(int(x or 0) for x in m.groups()) if m else None


@dataclass
class Update:
    tag: str = ""
    newer: bool = False
    notes: str = ""
    url: str = ""          # download for this OS
    sha: str = ""          # its SHA-256 (from the API digest or SHA256SUMS)
    page: str = ""
    error: str = ""
    extra: dict = field(default_factory=dict)


def check():
    """The newest published release that has a binary for this system. A release whose build is still running
    (no binary yet) is passed over, so nobody is offered an update they can't download."""
    up = Update()
    try:
        releases = json.loads(core.http_get(f"https://api.github.com/repos/{core.OWNER}/{REPO}/releases?per_page=15",
                                            "application/vnd.github+json"))
    except Exception as e:
        up.error = f"couldn't check for updates ({e})"
        return up
    usable = []
    for r in releases:
        if r.get("draft") or r.get("prerelease") or not parse_version(r.get("tag_name", "")):
            continue
        if any(a["name"] == ASSET for a in r.get("assets", [])):
            usable.append(r)
    if not usable:
        up.error = f"no release has {ASSET} yet"
        return up
    data = max(usable, key=lambda r: parse_version(r["tag_name"]))
    up.tag, up.notes, up.page = data.get("tag_name", ""), data.get("body") or "", data.get("html_url", "")
    latest, mine = parse_version(up.tag), parse_version(core.APP_VERSION)
    up.newer = bool(latest and mine and latest > mine)
    assets = {a["name"]: a for a in data.get("assets", [])}
    a = assets[ASSET]
    up.url = a["browser_download_url"]
    d = a.get("digest") or ""
    up.sha = d[7:].lower() if d.startswith("sha256:") else ""
    if not up.sha and "SHA256SUMS" in assets:
        try:
            for line in core.http_get(assets["SHA256SUMS"]["browser_download_url"]).decode().splitlines():
                m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(\S+)$", line.strip())
                if m and m.group(2) == ASSET:
                    up.sha = m.group(1).lower()
        except Exception:
            pass
    return up


def cleanup_old():
    """Windows: delete the <name>.old left by the last update. Harmless elsewhere."""
    if not frozen():
        return
    old = binary_path() + ".old"
    for _ in range(10):
        if not os.path.exists(old):
            return
        try:
            os.remove(old)
            return
        except OSError:
            import time
            time.sleep(0.3)   # the old process may still be exiting


def apply(up, log=print, target=None):
    """Replace the running binary (or target) with up's download. Returns the path that now holds the new
    version. Nothing is replaced unless the download's SHA-256 matches."""
    if not up.url:
        raise core.InstallError(up.error or "no download for this system in the latest release")
    if not up.sha:
        raise core.InstallError(f"{up.tag} publishes no checksum for {ASSET}, so it isn't installed")
    path = target or binary_path()
    folder = os.path.dirname(path)
    log(f"Downloading {ASSET} {up.tag}")
    data = core.http_get(up.url)
    import hashlib
    if hashlib.sha256(data).hexdigest() != up.sha:
        raise core.InstallError("the download's checksum doesn't match, so nothing was changed")
    log("  ✓ checksum matches")
    fd, tmp = tempfile.mkstemp(prefix=".octools-update-", dir=folder)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if core.WINDOWS:
            old = path + ".old"
            if os.path.exists(old):
                try:
                    os.remove(old)
                except OSError:
                    old = f"{path}.{os.getpid()}.old"
            os.replace(path, old)           # a running .exe can be renamed, not overwritten
            try:
                os.replace(tmp, path)
            except OSError:
                os.replace(old, path)       # put the old one back
                raise
        else:
            st = os.stat(path)
            os.chmod(tmp, st.st_mode & 0o7777 or 0o755)
            try:
                os.chown(tmp, st.st_uid, st.st_gid)   # we're root through pkexec; keep it the user's file
            except (PermissionError, AttributeError):
                pass
            os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    log(f"  ✓ updated to {up.tag}: {path}")
    return path


def restart(path=None, args=None):
    """Start the (new) binary with the same arguments. The caller exits right after."""
    path = path or binary_path()
    env = dict(os.environ)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"   # a fresh instance, not a child of this one's unpacked files
    kw = {}
    if core.WINDOWS:
        kw["creationflags"] = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    subprocess.Popen([path, *(sys.argv[1:] if args is None else args)], env=env, close_fds=True, **kw)
