"""Everything the installer does, without UI: finding the OpenCore ESP, GitHub releases, copying, config.plist."""

import hashlib
import json
import os
import plistlib
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

APP_VERSION = "1.4.0"
OWNER = "Howarddj"
ESP_GUID = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
WINDOWS = sys.platform == "win32"


# ----------------------------------------------------------------------------------------------------- the tools
@dataclass
class ToolFile:
    asset: str      # release asset name
    subdir: str     # under EFI/OC


@dataclass
class Tool:
    key: str
    name: str
    repo: str
    blurb: str
    files: list
    entries: list   # (section, dict) for config.plist; section is "Tools" or "Drivers"


def _tool_entry(name, path, comment, realpath, nvram=False):
    return {"Arguments": "", "Auxiliary": False, "Comment": comment, "Enabled": True, "Flavour": "Auto",
            "FullNvramAccess": nvram, "Name": name, "Path": path, "RealPath": realpath, "TextMode": True}


TOOLS = [
    Tool("partmgr", "Partition Manager", "opencore-partmgr",
         "GParted-style partition editor in the OpenCore picker",
         [ToolFile("PartMgr.efi", "Tools")],
         [("Tools", _tool_entry("Partition Manager", "PartMgr.efi",
                                "Partition Manager (github.com/Howarddj/opencore-partmgr)", True))]),
    Tool("rgb", "Keyboard RGB", "opencore-l5p-rgb",
         "Legion / LOQ 4-zone keyboard colours at boot, with a setup screen",
         [ToolFile("L5pRgbDxe.efi", "Drivers"), ToolFile("L5pRgbSetup.efi", "Tools")],
         [("Drivers", {"Arguments": "", "Comment": "Legion keyboard RGB (github.com/Howarddj/opencore-l5p-rgb)",
                       "Enabled": True, "LoadEarly": False, "Path": "L5pRgbDxe.efi"}),
          ("Tools", _tool_entry("Keyboard RGB", "L5pRgbSetup.efi",
                                "Keyboard lighting (github.com/Howarddj/opencore-l5p-rgb)", False))]),
    Tool("bootmgr", "Boot Option Manager", "opencore-bootmgr",
         "Edit the firmware's Boot#### / BootOrder entries from the OpenCore picker",
         [ToolFile("BootMgr.efi", "Tools")],
         # FullNvramAccess: it edits the firmware's real Boot#### variables (see its README).
         [("Tools", _tool_entry("Boot Option Manager", "BootMgr.efi",
                                "Boot Option Manager (github.com/Howarddj/opencore-bootmgr)", False, nvram=True))]),
]
TOOL_BY_KEY = {t.key: t for t in TOOLS}


class InstallError(Exception):
    pass


def _hidden():
    """subprocess kwargs that keep console windows from flashing up in the Windows GUI build."""
    if WINDOWS:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        return {"startupinfo": si, "creationflags": 0x08000000}  # CREATE_NO_WINDOW
    return {}


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **_hidden(), **kw)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def is_admin():
    if WINDOWS:
        import ctypes
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    return os.geteuid() == 0


# ----------------------------------------------------------------------------------------------------- GitHub
def _ssl_context():
    # A Linux binary built on Ubuntu doesn't find Arch's CA store by itself, so use certifi's when it's bundled.
    custom = os.environ.get("SSL_CERT_FILE") or os.environ.get("REQUESTS_CA_BUNDLE")
    if custom and os.path.isfile(custom):
        return ssl.create_default_context(cafile=custom)
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


_CTX = _ssl_context()


def http_get(url, accept=None):
    headers = {"User-Agent": f"opencore-tools-installer/{APP_VERSION}"}
    if accept:
        headers["Accept"] = accept
    tok = os.environ.get("GITHUB_TOKEN")
    if tok and url.startswith("https://api.github.com/"):
        headers["Authorization"] = f"Bearer {tok}"
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60, context=_CTX) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 404, 410, 451):
                raise
            last = e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = e
        time.sleep(1 + attempt * 2)
    raise last


@dataclass
class Release:
    tool: Tool
    tag: str = ""
    error: str = ""                                 # set when there's no usable release
    urls: dict = field(default_factory=dict)        # asset -> download url
    sha: dict = field(default_factory=dict)         # asset -> sha256 (from the API's digest or SHA256SUMS)
    extra: dict = field(default_factory=dict)       # other assets we may use: name -> (url, sha256 or "")


def latest_release(tool):
    rel = Release(tool)
    try:
        data = json.loads(http_get(f"https://api.github.com/repos/{OWNER}/{tool.repo}/releases/latest",
                                   "application/vnd.github+json"))
    except urllib.error.HTTPError as e:
        rel.error = "no release published yet" if e.code == 404 else f"GitHub said {e.code} {e.reason}"
        return rel
    except Exception as e:
        rel.error = f"couldn't reach GitHub ({e})"
        return rel
    rel.tag = data.get("tag_name", "")
    assets = {a["name"]: a for a in data.get("assets", [])}
    for f in tool.files:
        a = assets.get(f.asset)
        if not a:
            rel.error = f"{rel.tag} has no {f.asset}"
            return rel
        rel.urls[f.asset] = a["browser_download_url"]
        d = a.get("digest") or ""
        if d.startswith("sha256:"):
            rel.sha[f.asset] = d[7:].lower()
    if "SHA256SUMS" in assets:
        try:
            for line in http_get(assets["SHA256SUMS"]["browser_download_url"]).decode().splitlines():
                m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(\S+)$", line.strip())
                if m and m.group(2) in rel.urls:
                    rel.sha.setdefault(m.group(2), m.group(1).lower())
        except Exception as e:
            rel.error = f"couldn't read SHA256SUMS ({e})"
    for name in ("tools-entry.plist", DAEMON_ASSET):
        if name in assets:
            d = assets[name].get("digest") or ""
            rel.extra[name] = (assets[name]["browser_download_url"], d[7:].lower() if d.startswith("sha256:") else "")
    return rel


def download(rel, dest_dir):
    """Download a release's files into dest_dir and check their SHA-256. Returns {asset: path}."""
    out = {}
    for f in rel.tool.files:
        p = os.path.join(dest_dir, f.asset)
        with open(p, "wb") as fh:
            fh.write(http_get(rel.urls[f.asset]))
        want = rel.sha.get(f.asset)
        if want and sha256_file(p) != want:
            raise InstallError(f"{f.asset}: checksum mismatch, not installing")
        out[f.asset] = p
    return out


# ----------------------------------------------------------------------------------------------------- the ESP
@dataclass
class Esp:
    root: str           # folder that holds EFI/
    label: str          # what to show
    device: str = ""


def has_oc(root):
    return (os.path.isfile(os.path.join(root, "EFI", "OC", "OpenCore.efi"))
            and os.path.isfile(os.path.join(root, "EFI", "OC", "config.plist")))


class EspFinder:
    """Finds partitions with EFI/OC/OpenCore.efi, mounting (Linux) or lettering (Windows) them as needed.
    Call release() to undo every mount / drive letter it made."""

    def __init__(self, log=print):
        self.log = log
        self._mounted = []      # Linux mount points we made
        self._letters = []      # Windows (disk, part, letter) we assigned

    # -- Linux
    def _linux(self):
        found, seen = [], set()
        try:
            data = json.loads(run(["lsblk", "-Jpo", "PATH,PARTTYPE,FSTYPE,SIZE,PKNAME,MOUNTPOINT"]).stdout)
        except Exception:
            data = {"blockdevices": []}

        def walk(devs):
            for d in devs:
                yield d
                yield from walk(d.get("children") or [])

        models = {}
        try:
            for d in json.loads(run(["lsblk", "-Jdpo", "PATH,MODEL"]).stdout)["blockdevices"]:
                models[d["path"]] = (d.get("model") or "").strip()
        except Exception:
            pass
        for d in walk(data.get("blockdevices", [])):
            if (d.get("parttype") or "").lower() != ESP_GUID:
                continue
            mp = d.get("mountpoint")
            if not mp:
                mp = tempfile.mkdtemp(prefix="octools-esp-")
                r = run(["mount", "-t", "vfat", d["path"], mp])
                if r.returncode:
                    os.rmdir(mp)
                    self.log(f"couldn't mount {d['path']}: {r.stderr.strip()}")
                    continue
                self._mounted.append(mp)
            if has_oc(mp):
                model = models.get(d.get("pkname") or "", "")
                found.append(Esp(mp, f"{d['path']}  ·  {d.get('size', '')}  ·  {model or 'disk'}", d["path"]))
                seen.add(d["path"])
        for mp in ("/boot", "/efi", "/boot/efi"):
            if has_oc(mp):
                src = run(["findmnt", "-nro", "SOURCE", "-T", mp]).stdout.strip()
                if src not in seen:
                    found.append(Esp(mp, f"{src}  ·  {mp}", src))
                    seen.add(src)
        return found

    # -- Windows
    def _ps(self, script):
        r = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script])
        return r.stdout

    @staticmethod
    def _free_letter():
        for l in "STUVWXYQPONMLKJ":
            if not os.path.exists(f"{l}:\\"):
                return l
        raise InstallError("no free drive letter")

    def _diskpart(self, lines):
        fd, path = tempfile.mkstemp(suffix=".txt")
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(lines) + "\n")
        try:
            return run(["diskpart", "/s", path])
        finally:
            os.remove(path)

    def _windows(self):
        found = []
        out = self._ps(
            "Get-Partition | Where-Object { $_.GptType -eq '{" + ESP_GUID + "}' } | Select-Object DiskNumber,"
            "PartitionNumber,Size,@{n='Letter';e={([string]$_.DriveLetter).Trim([char]0)}},"
            "@{n='Disk';e={(Get-Disk -Number $_.DiskNumber).FriendlyName}} | ConvertTo-Json -Compress")
        try:
            parts = json.loads(out) if out.strip() else []
        except ValueError:
            parts = []
        if isinstance(parts, dict):
            parts = [parts]
        for p in parts:
            letter = (p.get("Letter") or "").strip()
            if not letter:
                letter = self._free_letter()
                self._diskpart([f"select disk {p['DiskNumber']}", f"select partition {p['PartitionNumber']}",
                                f"assign letter={letter} noerr"])
                for _ in range(20):
                    if os.path.exists(f"{letter}:\\"):
                        break
                    time.sleep(0.25)
                if not os.path.exists(f"{letter}:\\"):
                    self.log(f"couldn't open disk {p['DiskNumber']} partition {p['PartitionNumber']}")
                    continue
                self._letters.append((p["DiskNumber"], p["PartitionNumber"], letter))
            root = f"{letter}:\\"
            if has_oc(root):
                size = round((p.get("Size") or 0) / 1048576)
                found.append(Esp(root, f"{p.get('Disk') or 'Disk ' + str(p['DiskNumber'])}  ·  partition "
                                       f"{p['PartitionNumber']}  ·  {size} MB", f"{p['DiskNumber']}:{p['PartitionNumber']}"))
        # MBR USB sticks: any lettered volume with EFI\OC on it.
        for l in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            root = f"{l}:\\"
            if not any(e.root == root for e in found) and os.path.exists(root) and has_oc(root):
                found.append(Esp(root, f"Drive {l}:", root))
        return found

    def find(self):
        return self._windows() if WINDOWS else self._linux()

    def keep_only(self, esp):
        """Release every mount / letter except the one for esp."""
        if WINDOWS:
            keep = [x for x in self._letters if f"{x[2]}:\\" == (esp.root if esp else None)]
            self._letters = [x for x in self._letters if x not in keep]
            self.release()
            self._letters = keep
        else:
            keep = [m for m in self._mounted if esp and m == esp.root]
            self._mounted = [m for m in self._mounted if m not in keep]
            self.release()
            self._mounted = keep

    def release(self):
        for disk, part, letter in self._letters:
            self._diskpart([f"select disk {disk}", f"select partition {part}", f"remove letter={letter} noerr"])
        self._letters = []
        for mp in self._mounted:
            run(["sync"])
            if run(["umount", mp]).returncode == 0:
                try:
                    os.rmdir(mp)
                except OSError:
                    pass
        self._mounted = []


# ----------------------------------------------------------------------------------------------------- state
def oc_dir(esp):
    return os.path.join(esp.root, "EFI", "OC")


def installed_state(esp, rel):
    """'missing', 'current', 'other' (installed, not the latest) or 'partial'."""
    states = []
    for f in rel.tool.files:
        p = os.path.join(oc_dir(esp), f.subdir, f.asset)
        if not os.path.isfile(p):
            states.append("missing")
        elif f.asset in rel.sha:
            states.append("current" if sha256_file(p) == rel.sha[f.asset] else "other")
        else:
            states.append("other")
    if all(s == "missing" for s in states):
        return "missing"
    if any(s == "missing" for s in states):
        return "partial"
    return "current" if all(s == "current" for s in states) else "other"


def installed_any(esp, tool):
    return any(os.path.isfile(os.path.join(oc_dir(esp), f.subdir, f.asset)) for f in tool.files)


# ----------------------------------------------------------------------------------------------------- config.plist
# Edits are made on the XML tree (ElementTree keeps every element's surrounding whitespace), so only the added or
# removed entries change in the file; ProperTree / OpenCore formatting is kept. The result is checked with plistlib
# against the same edit made on the parsed plist before it replaces the file.

def _el_value(e):
    return (e.text or "") if e is not None else ""


def _elems(parent):
    return [k for k in parent if isinstance(k.tag, str)]   # skips comments


def _dict_get(d, key):
    kids = _elems(d)
    for i in range(len(kids) - 1):
        if kids[i].tag == "key" and _el_value(kids[i]) == key:
            return kids[i + 1]
    return None


def _entry_path(e):
    p = _el_value(e) if e.tag == "string" else _el_value(_dict_get(e, "Path"))
    return re.split(r"[\\/]", p)[-1].lstrip("#").lower()


def _py_path(e):
    p = e if isinstance(e, str) else e.get("Path", "")
    return re.split(r"[\\/]", p)[-1].lstrip("#").lower()


def _ws_before(parent, child):
    """The whitespace in front of child (so: its indentation)."""
    kids = list(parent)
    i = kids.index(child)
    return (kids[i - 1].tail if i else parent.text) or "\n"


def _make_el(value, indent):
    """indent = the whitespace in front of the new element."""
    if isinstance(value, bool):
        return ET.Element("true" if value else "false")
    if isinstance(value, int):
        e = ET.Element("integer"); e.text = str(value); return e
    if isinstance(value, str):
        e = ET.Element("string"); e.text = value; return e
    if isinstance(value, list) and not value:
        return ET.Element("array")
    if isinstance(value, dict):
        d = ET.Element("dict")
        if not value:
            return d
        inner = indent + "\t"
        d.text = inner
        kids = []
        for k, v in value.items():
            ke = ET.Element("key"); ke.text = k
            kids += [ke, _make_el(v, inner)]
        for i, c in enumerate(kids):
            c.tail = inner if i < len(kids) - 1 else indent
            d.append(c)
        return d
    raise TypeError(value)


def _open_slot(container, ws_before_container):
    """Make room for one more child at the end. Returns (whitespace before it, whitespace after it)."""
    if len(container):
        first, closing = container.text, container[-1].tail
        container[-1].tail = first
    else:
        first, closing = ws_before_container + "\t", ws_before_container
        container.text = first
    return first, closing


def _append(arr, value, ws_before_arr):
    first, closing = _open_slot(arr, ws_before_arr)
    el = _make_el(value, first)
    el.tail = closing
    arr.append(el)


def _append_key(d, key, value, ws_before_d):
    first, closing = _open_slot(d, ws_before_d)
    ke = ET.Element("key"); ke.text = key; ke.tail = first
    ve = _make_el(value, first); ve.tail = closing
    d.append(ke); d.append(ve)


def _remove(arr, child):
    kids = list(arr)
    i = kids.index(child)
    if i == len(kids) - 1 and i > 0:
        kids[i - 1].tail = child.tail
    arr.remove(child)
    if not len(arr):
        arr.text = None


def _serialize(root, head):
    body = ET.tostring(root, encoding="unicode", short_empty_elements=True)
    body = re.sub(r"<(string|data|key) />", r"<\1></\1>", body)
    body = re.sub(r"<(\w+) />", r"<\1/>", body)
    return head + body + "\n"


_BACKED_UP = set()      # config.plist files already backed up in this run


def new_run():
    """Start of an Install/Remove: the first config.plist change of each run gets a backup."""
    _BACKED_UP.clear()


def _load_cfg(cfg_path):
    raw = open(cfg_path, "rb").read()
    model = plistlib.loads(raw)
    text = raw.decode("utf-8-sig")
    m = re.search(r"<plist\b", text)
    if not m:
        raise InstallError("config.plist has no <plist> element")
    head = text[:m.start()]
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    root = ET.fromstring(text[m.start():], parser=parser)
    top = root.find("dict")
    if top is None:
        raise InstallError("config.plist has no top-level <dict>")
    return head, root, top, model


def _write_cfg(cfg_path, head, root, model, dry, log):
    out = _serialize(root, head)
    # The edited text must parse to exactly the edited model, or nothing is written.
    if plistlib.loads(out.encode()) != model:
        raise InstallError("internal check failed: the edited config.plist didn't match the intended change; "
                           "nothing was written")
    if dry:
        return
    if cfg_path not in _BACKED_UP:
        base = f"{cfg_path}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        bak, n = base, 2
        while os.path.exists(bak):          # never overwrite an earlier backup, even within the same second
            bak, n = f"{base}-{n}", n + 1
        shutil.copy2(cfg_path, bak)
        _BACKED_UP.add(cfg_path)
        log(f"  ✓ config.plist backed up to {os.path.basename(bak)}")
    tmp = cfg_path + ".octools-tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(out)
    os.replace(tmp, cfg_path)


def edit_config(cfg_path, mode, tool_keys, tools_entry_override=None, dry=False, log=print):
    """Add or remove the config.plist entries for tool_keys. Returns True if the file changed (or would)."""
    head, root, top, model = _load_cfg(cfg_path)

    def section(name, sub):
        """(xml array, model list) for Misc->Tools or UEFI->Drivers, created if missing."""
        d = _dict_get(top, name)
        if d is None:
            _append_key(top, name, {}, _ws_before(root, top))
            d = _dict_get(top, name)
            model[name] = {}
        a = _dict_get(d, sub)
        if a is None:
            _append_key(d, sub, [], _ws_before(top, d))
            a = _dict_get(d, sub)
            model[name][sub] = []
        return a, model[name][sub], _ws_before(d, a)

    misc_xml, misc_py, misc_ws = section("Misc", "Tools")
    drv_xml, drv_py, drv_ws = section("UEFI", "Drivers")
    changed = False
    for key in tool_keys:
        tool = TOOL_BY_KEY[key]
        for sec, entry in tool.entries:
            if key == "partmgr" and tools_entry_override:
                entry = tools_entry_override
            arr_xml, arr_py, ws = (misc_xml, misc_py, misc_ws) if sec == "Tools" else (drv_xml, drv_py, drv_ws)
            where = "Misc → Tools" if sec == "Tools" else "UEFI → Drivers"
            want = entry["Path"].lower()
            hits = [e for e in _elems(arr_xml) if e.tag in ("dict", "string") and _entry_path(e) == want]
            if mode == "add":
                if hits:
                    h = hits[0]
                    en = _dict_get(h, "Enabled") if h.tag == "dict" else None
                    off = (en is not None and en.tag == "false") or (h.tag == "string" and (h.text or "").startswith("#"))
                    log(f"  = {where}: {entry['Path']} already there" + (" (disabled, left as you set it)" if off else ""))
                    continue
                strings = arr_py and all(isinstance(x, str) for x in arr_py)
                value = entry["Path"] if (sec == "Drivers" and strings) else entry
                _append(arr_xml, value, ws)
                arr_py.append(value)
                log(f"  + {where}: added {entry['Path']}")
                changed = True
            else:
                for h in hits:
                    _remove(arr_xml, h)
                    changed = True
                    log(f"  - {where}: removed {entry['Path']}")
                arr_py[:] = [x for x in arr_py if _py_path(x) != want]
    if mode == "add" and "bootmgr" in tool_keys and \
            model.get("UEFI", {}).get("Quirks", {}).get("RequestBootVarRouting") is True:
        log("  ! UEFI → Quirks → RequestBootVarRouting is on: OpenCore may redirect Boot Option Manager's changes, "
            "so they can vanish after a restart. Take a backup (B) in it before your first edit.")
    if mode == "add" and "rgb" in tool_keys and model.get("NVRAM", {}).get("WriteFlash") is False:
        log("  ! NVRAM → WriteFlash is false: colours saved from Keyboard RGB won't survive a reboot. Set it to true.")
    if not changed:
        return False
    _write_cfg(cfg_path, head, root, model, dry, log)
    return True



# Driver Arguments for L5pRgbDxe.efi: space-separated words, "key=value" or a bare flag ("verbose").
RGB_DRIVER = "L5pRgbDxe.efi"


def _split_args(s):
    return [w for w in (s or "").split() if w]


def _arg_get(words, key):
    for w in words:
        k, _, v = w.partition("=")
        if k.lower() == key:
            return v
    return None


def driver_args(cfg_path):
    """The L5pRgbDxe.efi entry's Arguments, '' if empty, or None if there's no (dict-style) entry."""
    model = plistlib.load(open(cfg_path, "rb"))
    for d in model.get("UEFI", {}).get("Drivers", []):
        if isinstance(d, dict) and _py_path(d) == RGB_DRIVER.lower():
            return d.get("Arguments", "")
    return None


def driver_pid(cfg_path):
    """A pid=XXXX in the RGB driver's Arguments, as an int, or None."""
    try:
        v = _arg_get(_split_args(driver_args(cfg_path) or ""), "pid")
        return int(v, 16) if v else None
    except (OSError, ValueError):
        return None


def boot_options(cfg_path):
    """(animate_on, profile_name_or_None) as the driver will see them."""
    words = _split_args(driver_args(cfg_path) or "")
    animate = (_arg_get(words, "animate") or "on").lower() != "off"
    return animate, _arg_get(words, "profile") or None


def set_driver_options(cfg_path, changes, dry=False, log=print):
    """changes: {key: value or None}. None removes the word; other words in Arguments are kept as they are.
    Returns True if the file changed (or would)."""
    head, root, top, model = _load_cfg(cfg_path)
    uefi = _dict_get(top, "UEFI")
    drivers = _dict_get(uefi, "Drivers") if uefi is not None else None
    entry = None
    if drivers is not None:
        entry = next((e for e in _elems(drivers) if e.tag == "dict" and _entry_path(e) == RGB_DRIVER.lower()), None)
    if entry is None:
        log(f"  ! {RGB_DRIVER} has no dict entry in UEFI → Drivers, so its boot options can't be set")
        return False
    py = next(d for d in model["UEFI"]["Drivers"] if isinstance(d, dict) and _py_path(d) == RGB_DRIVER.lower())
    words = _split_args(py.get("Arguments", ""))
    new = list(words)
    for key, val in changes.items():
        idx = [i for i, w in enumerate(new) if w.partition("=")[0].lower() == key]
        if val is None:
            new = [w for i, w in enumerate(new) if i not in idx]
        elif idx:
            new[idx[0]] = f"{key}={val}"
            new = [w for i, w in enumerate(new) if i not in idx[1:]]
        else:
            new.append(f"{key}={val}")
    if new == words:
        return False
    text = " ".join(new)
    arg_el = _dict_get(entry, "Arguments")
    if arg_el is None:
        _append_key(entry, "Arguments", text, _ws_before(drivers, entry))
    else:
        arg_el.text = text or None
        if arg_el.tag != "string":
            raise InstallError(f"{RGB_DRIVER}: Arguments isn't a string")
    py["Arguments"] = text
    _write_cfg(cfg_path, head, root, model, dry, log)
    log(f"  ✓ UEFI → Drivers → {RGB_DRIVER} Arguments: \"{text}\"" if text else
        f"  ✓ UEFI → Drivers → {RGB_DRIVER} Arguments: (empty, the driver uses its defaults)")
    return True


# Profiles: EFI/OC/RgbProfiles/NAME.cfg, made by L5pRgbSetup. The installer never writes them.
PROFILE_RE = re.compile(r"^[A-Za-z0-9_-]{1,24}$")


def profiles_dir(esp):
    return os.path.join(oc_dir(esp), "RgbProfiles")


def list_profiles(esp):
    d = profiles_dir(esp)
    try:
        names = [f[:-4] for f in os.listdir(d) if f.lower().endswith(".cfg") and os.path.isfile(os.path.join(d, f))]
    except OSError:
        return []
    return sorted((n for n in names if PROFILE_RE.match(n)), key=str.lower)



# ----------------------------------------------------------------------------------------------------- RGB keyboard check
# The USB IDs opencore-l5p-rgb's driver recognises (src/l5p.c, mKnownPids): ITE 048d:c9xx four-zone controllers.
ITE_VID = 0x048D
RGB_KNOWN_PIDS = {
    0xC995: "2024 Legion 5 Pro", 0xC994: "2024 Legion 5", 0xC993: "2024 LOQ",
    0xC985: "2023 Legion 5 Pro", 0xC984: "2023 Legion 5", 0xC983: "2023 LOQ",
    0xC975: "2022 Legion 5", 0xC973: "2022 IdeaPad Gaming 3",
    0xC965: "2021 Legion 5", 0xC963: "2021 IdeaPad Gaming 3",
    0xC955: "2020 Legion 5",
}


@dataclass
class RgbCheck:
    status: str         # "supported", "maybe" (ITE c9xx not in the list), "none" (no such keyboard), "unknown"
    message: str
    model: str = ""     # this computer's model name, when it could be read
    pid: int = 0


def _usb_ids_linux():
    ids = []
    base = "/sys/bus/usb/devices"
    try:
        names = os.listdir(base)
    except OSError:
        return None
    for n in names:
        try:
            v = open(os.path.join(base, n, "idVendor")).read().strip()
            p = open(os.path.join(base, n, "idProduct")).read().strip()
            ids.append((int(v, 16), int(p, 16)))
        except (OSError, ValueError):
            continue
    return ids


def _usb_ids_windows():
    out = run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
               "Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | "
               "Where-Object { $_.InstanceId -match 'VID_048D&PID_' } | ForEach-Object { $_.InstanceId }"])
    if out.returncode:
        return None
    ids = []
    for m in re.finditer(r"VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", out.stdout.upper()):
        ids.append((int(m.group(1), 16), int(m.group(2), 16)))
    return ids


def _model_name():
    try:
        if WINDOWS:
            out = run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                       "$p = Get-CimInstance Win32_ComputerSystemProduct; \"$($p.Vendor)|$($p.Version)|$($p.Name)\""])
            vendor, version, name = (out.stdout.strip().split("|") + ["", "", ""])[:3]
        else:
            rd = lambda f: open(f"/sys/class/dmi/id/{f}").read().strip()
            vendor, version, name = rd("sys_vendor"), rd("product_version"), rd("product_name")
        # Lenovo puts the marketing name (e.g. "LOQ 15APH8") in product_version and a type number in product_name.
        label = version if vendor.upper().startswith("LENOVO") and version else name
        return f"{vendor} {label}".strip()
    except Exception:
        return ""


def check_rgb_keyboard(extra_pid=None):
    """Is there a keyboard the RGB driver can drive on THIS computer? extra_pid: a pid= from the driver's Arguments."""
    model = _model_name()
    ids = _usb_ids_windows() if WINDOWS else _usb_ids_linux()
    on = f" on this computer ({model})" if model else " on this computer"
    if ids is None:
        return RgbCheck("unknown", "Couldn't check this computer's keyboard.", model)
    known = dict(RGB_KNOWN_PIDS)
    if extra_pid:
        known.setdefault(extra_pid, "accepted with pid= in the driver's Arguments")
    for v, p in ids:
        if v == ITE_VID and p in known:
            return RgbCheck("supported", f"Supported keyboard found: 048d:{p:04x} ({known[p]}).", model, p)
    near = [p for v, p in ids if v == ITE_VID and (p & 0xFF00) == 0xC900]
    if near:
        p = near[0]
        return RgbCheck("maybe", f"Found an ITE 048d:{p:04x} keyboard controller{on} that the driver doesn't know. "
                                 f"It may work if you add pid={p:04x} to the driver's Arguments.", model, p)
    return RgbCheck("none", f"No supported RGB keyboard{on}. The Keyboard RGB tool only works on 2020–2024 Lenovo "
                            "Legion 5 / 5 Pro, LOQ and IdeaPad Gaming 3 laptops with a 4-zone RGB keyboard "
                            "(USB 048d:c9xx). Installed here it does nothing.", model)


# ----------------------------------------------------------------------------------------------------- l5prgbd
# The Linux service from opencore-l5p-rgb that keeps the effects going after boot. It is installed with the
# install.sh in its release tarball, so this app does exactly what the README's "Linux install" describes.
DAEMON_ASSET = "l5prgbd-linux.tar.gz"
DAEMON_BIN = "/usr/local/bin/l5prgbd"
DAEMON_FILES = [DAEMON_BIN, "/etc/systemd/system/l5prgbd.service", "/etc/udev/rules.d/99-l5prgb.rules"]


def daemon_supported():
    return sys.platform.startswith("linux")


@dataclass
class DaemonPkg:
    dir: str            # unpacked l5prgbd-linux/
    bin_sha: str        # sha256 of the l5prgbd binary inside


def fetch_daemon(rel, work):
    """Download and unpack the release's l5prgbd tarball into work. Returns DaemonPkg or None if the release
    has none."""
    import tarfile
    if DAEMON_ASSET not in rel.extra:
        return None
    url, want = rel.extra[DAEMON_ASSET]
    tgz = os.path.join(work, DAEMON_ASSET)
    with open(tgz, "wb") as f:
        f.write(http_get(url))
    if want and sha256_file(tgz) != want:
        raise InstallError(f"{DAEMON_ASSET}: checksum mismatch, not installing")
    out = os.path.join(work, "daemon")
    with tarfile.open(tgz) as t:
        try:
            t.extractall(out, filter="data")
        except TypeError:   # Python < 3.12 without the filter argument
            for m in t.getmembers():
                if m.name.startswith(("/", "..")) or ".." in m.name.split("/") or not (m.isfile() or m.isdir()):
                    raise InstallError(f"{DAEMON_ASSET}: unexpected entry {m.name}")
            t.extractall(out)
    d = os.path.join(out, "l5prgbd-linux")
    for need in ("install.sh", "l5prgbd"):
        if not os.path.isfile(os.path.join(d, need)):
            raise InstallError(f"{DAEMON_ASSET} has no {need}")
    return DaemonPkg(d, sha256_file(os.path.join(d, "l5prgbd")))


def daemon_state(pkg=None):
    """'missing', 'current', 'other' (installed, differs from pkg) or 'installed' (no pkg to compare), plus
    systemd's view of the service ('active', 'inactive', 'failed', ... or '')."""
    if not os.path.isfile(DAEMON_BIN):
        return "missing", ""
    state = "installed" if pkg is None else ("current" if sha256_file(DAEMON_BIN) == pkg.bin_sha else "other")
    try:
        active = run(["systemctl", "is-active", "l5prgbd.service"]).stdout.strip()
    except OSError:
        active = ""
    return state, active


def _run_logged(cmd, log, cwd=None):
    p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **_hidden())
    for line in p.stdout:
        log("    " + line.rstrip())
    return p.wait()


def install_daemon(pkg, dry=False, log=print):
    log("l5prgbd (Linux service)")
    cmd = ["sh", os.path.join(pkg.dir, "install.sh")] + (["--dry-run"] if dry else [])
    if _run_logged(cmd, log, cwd=pkg.dir):
        raise InstallError("l5prgbd's install.sh failed (see the log)")
    if dry:
        log("  · dry run, nothing changed")
    else:
        active = daemon_state(pkg)[1]
        log("  ✓ l5prgbd installed" + (f", service {active}" if active else
                                     " (no systemd here: start /usr/local/bin/l5prgbd from your init system)"))


def remove_daemon(pkg=None, dry=False, log=print):
    """Uninstall with the release's install.sh when we have it, otherwise remove the same files by hand."""
    log("l5prgbd (Linux service)")
    if not os.path.isfile(DAEMON_BIN) and not any(os.path.exists(f) for f in DAEMON_FILES):
        log("  = not installed")
        return
    if pkg:
        cmd = ["sh", os.path.join(pkg.dir, "install.sh"), "--uninstall"] + (["--dry-run"] if dry else [])
        if _run_logged(cmd, log, cwd=pkg.dir):
            raise InstallError("l5prgbd's install.sh --uninstall failed (see the log)")
        return
    if dry:
        log("  · would stop the service and remove " + ", ".join(DAEMON_FILES))
        return
    def maybe(cmd):     # systemctl / udevadm may not exist (no systemd); the files go either way
        if shutil.which(cmd[0]):
            run(cmd)
    maybe(["systemctl", "disable", "--now", "l5prgbd.service"])
    for f in DAEMON_FILES:
        if os.path.exists(f):
            os.remove(f)
            log(f"  ✓ removed {f}")
    maybe(["systemctl", "daemon-reload"])
    maybe(["udevadm", "control", "--reload-rules"])
    log("  ✓ kept /etc/default/l5prgbd (your options)")


# ----------------------------------------------------------------------------------------------------- actions
def install(esp, releases, config=True, dry=False, log=print, boot=None, daemon=None):
    """Install/update the tools whose releases are given. Returns the keys installed.
    boot: {"animate": None|"off", "profile": None|NAME} for the RGB driver's Arguments (None = leave as is).
    daemon: a DaemonPkg to install or update l5prgbd with (Linux)."""
    new_run()
    oc = oc_dir(esp)
    work = tempfile.mkdtemp(prefix="octools-")
    done = []
    try:
        files, override = {}, None
        for rel in releases:
            log(f"Downloading {rel.tool.repo} {rel.tag}")
            d = os.path.join(work, rel.tool.key)
            os.makedirs(d)
            files[rel.tool.key] = download(rel, d)
            checked = all(f.asset in rel.sha for f in rel.tool.files)
            log("  ✓ checksums match" if checked else "  · release publishes no checksums to check against")
            if rel.tool.key == "partmgr" and "tools-entry.plist" in rel.extra:
                try:
                    override = plistlib.loads(http_get(rel.extra["tools-entry.plist"][0]))
                except Exception:
                    override = None
        need = sum(os.path.getsize(p) for fs in files.values() for p in fs.values())
        if shutil.disk_usage(esp.root).free < need + 65536:
            raise InstallError("not enough free space on the EFI partition")
        log(f"Installing to {oc}")
        for rel in releases:
            for f in rel.tool.files:
                src = files[rel.tool.key][f.asset]
                dest_dir = os.path.join(oc, f.subdir)
                dest = os.path.join(dest_dir, f.asset)
                if os.path.isfile(dest) and sha256_file(dest) == sha256_file(src):
                    log(f"  ✓ {f.subdir}/{f.asset} is already {rel.tag}")
                    continue
                what = "updated" if os.path.isfile(dest) else "installed"
                if not dry:
                    os.makedirs(dest_dir, exist_ok=True)
                    shutil.copyfile(src, dest + ".new")
                    os.replace(dest + ".new", dest)
                log(f"  ✓ {f.subdir}/{f.asset} {what} ({rel.tag})")
            done.append(rel.tool.key)
        if config and done:
            log("config.plist")
            changed = edit_config(os.path.join(oc, "config.plist"), "add", done, override, dry, log)
            if boot and "rgb" in done:
                changed |= set_driver_options(os.path.join(oc, "config.plist"), boot, dry, log)
            if not changed:
                log("  nothing to change")
        if boot and boot.get("profile") and not os.path.isfile(os.path.join(profiles_dir(esp), boot["profile"] + ".cfg")):
            log(f"  ! profile {boot['profile']} isn't in EFI/OC/RgbProfiles; the driver will skip it")
        if daemon is not None:
            install_daemon(daemon, dry, log)
        return done
    finally:
        shutil.rmtree(work, ignore_errors=True)


def remove(esp, tool_keys, config=True, dry=False, log=print, profiles=False, daemon=False, daemon_pkg=None):
    """profiles: also delete EFI/OC/RgbProfiles. daemon: also uninstall l5prgbd (Linux)."""
    new_run()
    oc = oc_dir(esp)
    for key in tool_keys:
        for f in TOOL_BY_KEY[key].files:
            p = os.path.join(oc, f.subdir, f.asset)
            if os.path.isfile(p):
                if not dry:
                    os.remove(p)
                log(f"  ✓ removed {f.subdir}/{f.asset}")
    if "rgb" in tool_keys:
        names = list_profiles(esp)
        if profiles and os.path.isdir(profiles_dir(esp)):
            if not dry:
                shutil.rmtree(profiles_dir(esp))
            log(f"  ✓ removed RgbProfiles ({len(names)} profile{'s' if len(names) != 1 else ''})")
        elif names:
            log(f"  = kept RgbProfiles: {', '.join(names)}")
    if "bootmgr" in tool_keys:
        # Boot Option Manager writes its boot-configuration backups to the root of the partition it runs from.
        kept = [b for b in ("BootMgr.bak", "BootMgr.auto.bak") if os.path.isfile(os.path.join(esp.root, b))]
        if kept:
            log(f"  = kept your boot configuration backups: {', '.join(kept)} (in the partition's root)")
    if config:
        log("config.plist")
        if not edit_config(os.path.join(oc, "config.plist"), "remove", tool_keys, None, dry, log):
            log("  nothing to change")
    if daemon and "rgb" in tool_keys:
        remove_daemon(daemon_pkg, dry, log)
