"""CI check of an ESP after the installer ran: python3 ci/check_esp.py ESP installed|removed ORIGINAL_PLIST"""
import os
import plistlib
import sys

esp, state, orig = sys.argv[1:4]
oc = os.path.join(esp, "EFI", "OC")
files = ["Tools/PartMgr.efi", "Drivers/L5pRgbDxe.efi", "Tools/L5pRgbSetup.efi"]
cfg = os.path.join(oc, "config.plist")
pl = plistlib.load(open(cfg, "rb"))
tools = [t["Path"] for t in pl["Misc"]["Tools"]]
drivers = [d["Path"] if isinstance(d, dict) else d for d in pl["UEFI"]["Drivers"]]
want = state == "installed"
for f in files:
    assert os.path.isfile(os.path.join(oc, f)) == want, f"{f}: expected {state}"
for p in ("PartMgr.efi", "L5pRgbSetup.efi"):
    assert tools.count(p) == (1 if want else 0), f"Misc/Tools {p}: {tools.count(p)}"
assert drivers.count("L5pRgbDxe.efi") == (1 if want else 0), "UEFI/Drivers L5pRgbDxe.efi"
if want:
    pm = next(t for t in pl["Misc"]["Tools"] if t["Path"] == "PartMgr.efi")
    assert pm["RealPath"] is True and pm["TextMode"] is True and pm["Enabled"] is True
else:
    a, b = open(orig, "rb").read(), open(cfg, "rb").read()
    assert a.replace(b"\r\n", b"\n") == b.replace(b"\r\n", b"\n"), "config.plist differs from the original after remove"
print(f"OK: {state}")
