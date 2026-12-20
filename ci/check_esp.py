"""CI check of an ESP after the installer ran:
    python3 ci/check_esp.py ESP installed|removed ORIGINAL_PLIST [DRIVER_ARGUMENTS] [--profiles yes|no]"""
import os
import plistlib
import sys

argv = sys.argv[1:]
profiles = None
if "--profiles" in argv:
    i = argv.index("--profiles")
    profiles = argv[i + 1] == "yes"
    del argv[i:i + 2]
esp, state, orig = argv[:3]
want_args = argv[3] if len(argv) > 3 else None
if want_args == "EMPTY":    # an empty argument is awkward to pass from PowerShell
    want_args = ""
oc = os.path.join(esp, "EFI", "OC")
files = ["Tools/PartMgr.efi", "Drivers/L5pRgbDxe.efi", "Tools/L5pRgbSetup.efi", "Tools/BootMgr.efi"]
cfg = os.path.join(oc, "config.plist")
pl = plistlib.load(open(cfg, "rb"))
tools = [t["Path"] for t in pl["Misc"]["Tools"]]
drivers = [d["Path"] if isinstance(d, dict) else d for d in pl["UEFI"]["Drivers"]]
want = state == "installed"
for f in files:
    assert os.path.isfile(os.path.join(oc, f)) == want, f"{f}: expected {state}"
for p in ("PartMgr.efi", "L5pRgbSetup.efi", "BootMgr.efi"):
    assert tools.count(p) == (1 if want else 0), f"Misc/Tools {p}: {tools.count(p)}"
assert drivers.count("L5pRgbDxe.efi") == (1 if want else 0), "UEFI/Drivers L5pRgbDxe.efi"
if want:
    pm = next(t for t in pl["Misc"]["Tools"] if t["Path"] == "PartMgr.efi")
    assert pm["RealPath"] is True and pm["TextMode"] is True and pm["Enabled"] is True
    bm = next(t for t in pl["Misc"]["Tools"] if t["Path"] == "BootMgr.efi")
    assert bm["FullNvramAccess"] is True and bm["RealPath"] is False and bm["TextMode"] is True, bm
    if want_args is not None:
        drv = next(d for d in pl["UEFI"]["Drivers"] if isinstance(d, dict) and d["Path"] == "L5pRgbDxe.efi")
        assert drv.get("Arguments", "") == want_args, f"driver Arguments {drv.get('Arguments')!r} != {want_args!r}"
else:
    a, b = open(orig, "rb").read(), open(cfg, "rb").read()
    assert a.replace(b"\r\n", b"\n") == b.replace(b"\r\n", b"\n"), "config.plist differs from the original after remove"
if profiles is not None:
    have = os.path.isfile(os.path.join(oc, "RgbProfiles", "Gaming.cfg"))
    assert have == profiles, f"RgbProfiles/Gaming.cfg: expected {'present' if profiles else 'gone'}"
print(f"OK: {state}" + (f", Arguments {want_args!r}" if want_args is not None else ""))
