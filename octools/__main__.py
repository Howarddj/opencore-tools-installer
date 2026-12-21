"""Entry point: the window by default, or --cli for a terminal run."""

import argparse
import os
import shutil
import subprocess
import sys

from . import core, selfupdate


def _self_cmd():
    """How to start this program again (frozen binary or python -m octools)."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, "-m", "octools"]


def elevate_linux(args):
    """Restart through pkexec with the display passed on. Returns True if it handed over."""
    if os.environ.get("OCTOOLS_ELEVATED") or not shutil.which("pkexec"):
        return False
    env = ["OCTOOLS_ELEVATED=1"]
    for v in ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "LANG"):
        if os.environ.get(v):
            env.append(f"{v}={os.environ[v]}")
    if "XAUTHORITY" not in os.environ:
        guess = os.path.expanduser("~/.Xauthority")
        if os.path.exists(guess):
            env.append(f"XAUTHORITY={guess}")
    r = subprocess.run(["pkexec", "env", *env, *_self_cmd(), *args])
    # 126/127: the user cancelled the password prompt or pkexec couldn't run it.
    if r.returncode in (126, 127):
        return False
    sys.exit(r.returncode)


def elevate_windows(args):
    import ctypes
    exe, params = (sys.executable, subprocess.list2cmdline(args)) if getattr(sys, "frozen", False) else \
        (sys.executable, subprocess.list2cmdline(["-m", "octools", *args]))
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
    return rc > 32


def _attach_console():
    """The Windows build has no console of its own; print to the one it was started from."""
    if core.WINDOWS and sys.stdout is None:
        import ctypes
        if ctypes.windll.kernel32.AttachConsole(-1):
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)
            sys.stderr = sys.stdout
            sys.stdin = open("CONIN$", "r")


def cli_update(a):
    """--update: replace this binary with the latest release."""
    up = selfupdate.check()
    if up.error and not up.newer:
        sys.exit(f"error: {up.error}")
    if not up.newer:
        print(f":: Already up to date ({core.APP_VERSION}).")
        return
    print(f":: {up.tag} is available (you have {core.APP_VERSION}).")
    if not selfupdate.frozen():
        sys.exit("Running from source: update it with git pull.")
    if not a.yes and input("   Update now? [Y/n] ").strip().lower() not in ("", "y", "yes"):
        return
    try:
        selfupdate.apply(up)
    except (core.InstallError, OSError) as e:
        sys.exit(f"error: {e}")
    print(":: Done. Run it again to use the new version.")


def cli(a):
    _attach_console()
    log = print
    if a.update:
        return cli_update(a)
    if not a.no_update_check:
        up = selfupdate.check()
        if up.newer:
            print(f":: OpenCore Tools Installer {up.tag} is available (you have {core.APP_VERSION}); "
                  "update with --update.")
    if not core.is_admin() and not a.dry_run and not a.update:
        sys.exit("Run it as " + ("administrator" if core.WINDOWS else "root (sudo)") +
                 ": it has to write to the EFI partition.")
    keys = [t.key for t in core.TOOLS] if a.only == "all" else [a.only]
    finder = core.EspFinder(log=log)
    try:
        if a.esp:
            if not core.has_oc(a.esp):
                sys.exit(f"{a.esp} has no EFI/OC/OpenCore.efi + config.plist")
            esp = core.Esp(a.esp, a.esp, a.esp)
        else:
            esps = finder.find()
            if not esps:
                sys.exit("No EFI partition with EFI/OC/OpenCore.efi found (use --esp PATH).")
            esp = esps[0]
            if len(esps) > 1:
                print("More than one OpenCore EFI partition:")
                for i, e in enumerate(esps, 1):
                    print(f"  {i}) {e.label}")
                if a.yes:
                    sys.exit("Pick one with --esp.")
                n = input(f"Which one? [1-{len(esps)}] ").strip()
                if not n.isdigit() or not 1 <= int(n) <= len(esps):
                    sys.exit("No partition chosen.")
                esp = esps[int(n) - 1]
        print(f":: OpenCore EFI: {esp.label} ({esp.root})")
        if "rgb" in keys and not a.remove:
            chk = core.check_rgb_keyboard(core.driver_pid(os.path.join(core.oc_dir(esp), "config.plist")))
            if chk.status in ("none", "maybe"):
                print(f"  ! Keyboard RGB: {chk.message}")
                if a.only == "rgb" and not a.yes and not a.dry_run and \
                        input("   Install Keyboard RGB anyway? [y/N] ").strip().lower() not in ("y", "yes"):
                    return
            else:
                print(f"  {'✓' if chk.status == 'supported' else '?'} Keyboard RGB: {chk.message}")
        if not a.yes and not a.dry_run:
            q = "Remove" if a.remove else "Install/update"
            if input(f"   {q} {' + '.join(keys)} here? [Y/n] ").strip().lower() not in ("", "y", "yes"):
                return
        pkg = None
        work = None
        if "rgb" in keys and core.daemon_supported() and a.service is not False:
            want = a.service or core.daemon_state()[0] != "missing"   # default: keep an installed one up to date
            if want:
                import tempfile
                work = tempfile.mkdtemp(prefix="octools-")
                rel = core.latest_release(core.TOOL_BY_KEY["rgb"])
                pkg = core.fetch_daemon(rel, work) if not rel.error else None
                if pkg is None and not a.remove:
                    print("  ! the latest opencore-l5p-rgb release has no l5prgbd for Linux; service skipped")
        elif a.service and not core.daemon_supported():
            print("  ! l5prgbd (--service) is only installed on Linux")
        boot = {}
        if a.animate:
            boot["animate"] = None if a.animate == "on" else "off"
        if a.boot_profile:
            boot["profile"] = None if a.boot_profile.lower() == "none" else a.boot_profile
        if a.remove:
            core.remove(esp, keys, config=not a.no_config, dry=a.dry_run, log=log, profiles=a.remove_profiles,
                        daemon=bool(a.service), daemon_pkg=pkg)
        else:
            rels = []
            for k in keys:
                r = core.latest_release(core.TOOL_BY_KEY[k])
                if r.error:
                    print(f"  ! {r.tool.repo}: {r.error}, skipped")
                else:
                    print(f"  ✓ {r.tool.repo}: latest is {r.tag}")
                    rels.append(r)
            if not rels:
                sys.exit("Nothing to install.")
            core.install(esp, rels, config=not a.no_config, dry=a.dry_run, log=log, boot=boot or None,
                         daemon=pkg if (a.service is not False and pkg) else None)
        if work:
            import shutil
            shutil.rmtree(work, ignore_errors=True)
        print(":: Done.")
    except core.InstallError as e:
        sys.exit(f"error: {e}")
    finally:
        finder.release()


def main():
    selfupdate.cleanup_old()     # first, so even --version clears a leftover .old
    p = argparse.ArgumentParser(prog="opencore-tools-installer",
                                description="Install or update opencore-partmgr and opencore-l5p-rgb on the OpenCore "
                                            "EFI partition. Opens a window unless --cli is given.")
    p.add_argument("--cli", action="store_true", help="run in the terminal instead of opening a window")
    p.add_argument("--only", choices=["all"] + [t.key for t in core.TOOLS], default="all",
                   help="one tool: " + ", ".join(f"{t.key} ({t.name})" for t in core.TOOLS))
    p.add_argument("--esp", help="the ESP's folder (mount point or drive, e.g. /efi or S:\\) instead of searching")
    p.add_argument("--remove", action="store_true", help="uninstall the files and their config.plist entries")
    p.add_argument("--no-config", action="store_true", help="don't touch config.plist")
    p.add_argument("--dry-run", action="store_true", help="show what would happen, change nothing")
    p.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")
    g = p.add_argument_group("Keyboard RGB (opencore-l5p-rgb)")
    g.add_argument("--animate", choices=["on", "off"],
                   help="keep animated effects running until the OS starts (driver argument animate=)")
    g.add_argument("--boot-profile", metavar="NAME",
                   help="profile from EFI/OC/RgbProfiles to use at every boot (driver argument profile=), or 'none'")
    s = g.add_mutually_exclusive_group()
    s.add_argument("--service", dest="service", action="store_true", default=None,
                   help="Linux: install/update the l5prgbd service (default: update it if it's installed); with "
                        "--remove, remove it too")
    s.add_argument("--no-service", dest="service", action="store_false", help="Linux: leave l5prgbd alone")
    g.add_argument("--remove-profiles", action="store_true", help="with --remove: also delete EFI/OC/RgbProfiles")
    p.add_argument("--update", action="store_true", help="with --cli: update this app to its latest release and exit")
    p.add_argument("--no-update-check", action="store_true", help="with --cli: don't check GitHub for a newer app")
    p.add_argument("--version", action="version", version=core.APP_VERSION)
    a = p.parse_args()

    if a.cli:
        return cli(a)

    if not core.is_admin():
        argv = sys.argv[1:]
        if core.WINDOWS:
            if elevate_windows(argv):
                return
        elif elevate_linux(argv):
            return
        import tkinter as tk
        from tkinter import messagebox
        r = tk.Tk(); r.withdraw()
        messagebox.showerror("OpenCore Tools Installer",
                             "This needs administrator rights to open the EFI partition.\n\n" +
                             ("Right-click it and choose Run as administrator." if core.WINDOWS else
                              "Start it with:  sudo -E " + " ".join(_self_cmd())))
        return
    from . import gui
    gui.main(a.esp)


if __name__ == "__main__":
    main()
