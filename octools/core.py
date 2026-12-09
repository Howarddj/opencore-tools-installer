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

APP_VERSION = "1.0.0"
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


def _tool_entry(name, path, comment, realpath):
    return {"Arguments": "", "Auxiliary": False, "Comment": comment, "Enabled": True, "Flavour": "Auto",
            "FullNvramAccess": False, "Name": name, "Path": path, "RealPath": realpath, "TextMode": True}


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
    extra: dict = field(default_factory=dict)       # other assets we may use (tools-entry.plist)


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
    if "tools-entry.plist" in assets:
        rel.extra["tools-entry.plist"] = assets["tools-entry.plist"]["browser_download_url"]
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


def edit_config(cfg_path, mode, tool_keys, tools_entry_override=None, dry=False, log=print):
    """Add or remove the config.plist entries for tool_keys. Returns True if the file changed (or would)."""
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
    if mode == "add" and "rgb" in tool_keys and model.get("NVRAM", {}).get("WriteFlash") is False:
        log("  ! NVRAM → WriteFlash is false: colours saved from Keyboard RGB won't survive a reboot. Set it to true.")
    if not changed:
        return False
    out = _serialize(root, head)
    # The edited text must parse to exactly the edited model, or nothing is written.
    if plistlib.loads(out.encode()) != model:
        raise InstallError("internal check failed: the edited config.plist didn't match the intended change; "
                           "nothing was written")
    if not dry:
        bak = f"{cfg_path}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.copy2(cfg_path, bak)
        log(f"  ✓ config.plist backed up to {os.path.basename(bak)}")
        tmp = cfg_path + ".octools-tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(out)
        os.replace(tmp, cfg_path)
    return True


# ----------------------------------------------------------------------------------------------------- actions
def install(esp, releases, config=True, dry=False, log=print):
    """Install/update the tools whose releases are given. Returns the keys installed."""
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
                    override = plistlib.loads(http_get(rel.extra["tools-entry.plist"]))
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
            if not edit_config(os.path.join(oc, "config.plist"), "add", done, override, dry, log):
                log("  nothing to change")
        return done
    finally:
        shutil.rmtree(work, ignore_errors=True)


def remove(esp, tool_keys, config=True, dry=False, log=print):
    oc = oc_dir(esp)
    for key in tool_keys:
        for f in TOOL_BY_KEY[key].files:
            p = os.path.join(oc, f.subdir, f.asset)
            if os.path.isfile(p):
                if not dry:
                    os.remove(p)
                log(f"  ✓ removed {f.subdir}/{f.asset}")
    if config:
        log("config.plist")
        if not edit_config(os.path.join(oc, "config.plist"), "remove", tool_keys, None, dry, log):
            log("  nothing to change")
