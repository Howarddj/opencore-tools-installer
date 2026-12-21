"""Tk window for the installer."""

import os
import queue
import re
import shutil
import tempfile
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from . import core, selfupdate

DARK = dict(bg="#16181d", panel="#20232a", panel2="#2a2e37", fg="#e6e8ee", dim="#9aa1ad", accent="#4c8dff",
            accent_hi="#6aa2ff", ok="#3ecf8e", warn="#f2b84b", bad="#ff6b6b", border="#323743", log="#121418")

FONT = "Segoe UI"
MONO = "Consolas"


def _pick_fonts(root):
    """Segoe UI / Consolas on Windows; on Linux the first good sans and mono the system has."""
    global FONT, MONO
    if core.WINDOWS:
        return
    from tkinter import font
    have = set(font.families(root))
    FONT = next((f for f in ("Inter", "Cantarell", "Noto Sans", "Ubuntu", "DejaVu Sans", "Liberation Sans")
                 if f in have), font.nametofont("TkDefaultFont", root).actual("family"))
    MONO = next((f for f in ("JetBrains Mono", "DejaVu Sans Mono", "Noto Sans Mono", "Liberation Mono")
                 if f in have), font.nametofont("TkFixedFont", root).actual("family"))


class _Cancel(Exception):
    pass


class App:
    def __init__(self, root, fixed_esp=None):
        self.root = root
        self.fixed_esp = fixed_esp
        self.c = DARK
        self.q = queue.Queue()
        self.finder = core.EspFinder(log=self._log_threadsafe)
        self.esps = []
        self.releases = {}
        self.busy = False
        self.sel = {t.key: tk.BooleanVar(value=True) for t in core.TOOLS}
        self.config_var = tk.BooleanVar(value=True)
        self.esp_var = tk.StringVar()
        self.status_labels = {}
        self.version_labels = {}
        self.tool_btns = {}
        self.rgb_check = None
        # Keyboard RGB extras
        self.animate_var = tk.BooleanVar(value=True)
        self.profile_var = tk.StringVar()
        self.daemon_var = tk.BooleanVar(value=False)
        self.daemon_pkg = None
        self.work = tempfile.mkdtemp(prefix="octools-gui-")

        root.title("OpenCore Tools Installer")
        root.configure(bg=self.c["bg"])
        root.minsize(680, 860)
        root.protocol("WM_DELETE_WINDOW", self.close)
        _pick_fonts(root)
        self._style()
        self._build()
        root.after(80, self._pump)
        self.refresh()
        self.check_update()

    # ------------------------------------------------------------------------------------------------- layout
    def _style(self):
        c = self.c
        s = ttk.Style(self.root)
        s.theme_use("clam")
        s.configure(".", background=c["bg"], foreground=c["fg"], font=(FONT, 10), bordercolor=c["border"],
                    focuscolor=c["accent"])
        s.configure("Panel.TFrame", background=c["panel"])
        s.configure("Checkbutton.label", padding=(8, 0))
        s.configure("TLabel", background=c["bg"], foreground=c["fg"])
        s.configure("Panel.TLabel", background=c["panel"])
        s.configure("Dim.TLabel", background=c["panel"], foreground=c["dim"], font=(FONT, 9))
        s.configure("BgDim.TLabel", background=c["bg"], foreground=c["dim"], font=(FONT, 9))
        s.configure("Title.TLabel", font=(FONT, 17, "bold"))
        s.configure("Card.TLabel", background=c["panel"], font=(FONT, 12, "bold"))
        s.configure("Section.TLabel", foreground=c["dim"], font=(FONT, 9, "bold"))
        from .icon import CHECK_ON, CHECK_OFF
        px = 36 if self.root.winfo_fpixels("1i") > 130 else 18
        self._imgs = (tk.PhotoImage(data=CHECK_OFF[px]), tk.PhotoImage(data=CHECK_ON[px]))
        s.element_create("Tick.indicator", "image", self._imgs[0], ("selected", self._imgs[1]), sticky="w")
        for st in ("TCheckbutton", "Panel.TCheckbutton", "Small.TCheckbutton"):
            s.layout(st, [("Checkbutton.padding", {"sticky": "nswe", "children": [
                ("Tick.indicator", {"side": "left", "sticky": ""}),
                ("Checkbutton.focus", {"side": "left", "sticky": "w", "children": [
                    ("Checkbutton.label", {"sticky": "nswe"})]})]})])
        s.configure("TCheckbutton", padding=(0, 2))
        s.configure("Small.TCheckbutton", background=c["panel"], foreground=c["fg"], font=(FONT, 10), padding=(0, 2))
        s.map("Small.TCheckbutton", background=[("active", c["panel"])])
        s.configure("Panel.TCheckbutton", background=c["panel"], foreground=c["fg"], indicatorbackground=c["panel2"],
                    indicatorforeground=c["fg"], font=(FONT, 12, "bold"))
        s.map("Panel.TCheckbutton", background=[("active", c["panel"])],
              indicatorbackground=[("selected", c["accent"]), ("active", c["panel2"])])
        s.configure("TCheckbutton", background=c["bg"], foreground=c["fg"], indicatorbackground=c["panel2"])
        s.map("TCheckbutton", background=[("active", c["bg"])], indicatorbackground=[("selected", c["accent"])])
        s.configure("TButton", background=c["panel2"], foreground=c["fg"], borderwidth=0, padding=(14, 8))
        s.map("TButton", background=[("disabled", c["panel"]), ("active", c["border"])],
              foreground=[("disabled", c["dim"])])
        s.configure("Tool.TButton", background=c["panel2"], foreground=c["fg"], padding=(12, 4), font=(FONT, 9, "bold"))
        s.map("Tool.TButton", background=[("disabled", c["panel"]), ("active", c["accent"])],
              foreground=[("disabled", c["dim"]), ("active", "#ffffff")])
        s.configure("Accent.TButton", background=c["accent"], foreground="#ffffff", font=(FONT, 10, "bold"))
        s.map("Accent.TButton", background=[("disabled", c["panel2"]), ("active", c["accent_hi"])])
        s.configure("TCombobox", fieldbackground=c["panel2"], background=c["panel2"], foreground=c["fg"],
                    arrowcolor=c["fg"], selectbackground=c["panel2"], selectforeground=c["fg"], padding=6)
        s.map("TCombobox", fieldbackground=[("readonly", c["panel2"])], foreground=[("readonly", c["fg"])])
        self.root.option_add("*TCombobox*Listbox.background", c["panel2"])
        self.root.option_add("*TCombobox*Listbox.foreground", c["fg"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", c["accent"])
        s.configure("Vertical.TScrollbar", background=c["panel2"], troughcolor=c["log"], arrowcolor=c["dim"],
                    borderwidth=0)

    def _build(self):
        c = self.c
        outer = ttk.Frame(self.root, padding=(22, 18, 22, 18))
        outer.pack(fill="both", expand=True)

        head = ttk.Frame(outer)
        head.pack(fill="x")
        ttk.Label(head, text="OpenCore Tools Installer", style="Title.TLabel").pack(side="left")
        ttk.Label(head, text=f"v{core.APP_VERSION}", style="BgDim.TLabel").pack(side="left", padx=(10, 0), pady=(7, 0))
        self.check_btn = ttk.Button(head, text="Check for updates", style="Tool.TButton",
                                    command=lambda: self.check_update(manual=True))
        self.check_btn.pack(side="right", pady=(4, 0))

        # Update bar: packed under the title only when a newer release exists.
        self.upd_bar = tk.Frame(outer, bg="#1d2a44", highlightthickness=1, highlightbackground=c["accent"])
        self.upd_anchor = ttk.Frame(outer, height=0)
        self.upd_anchor.pack(fill="x")
        self.upd_text = tk.Label(self.upd_bar, text="", bg="#1d2a44", fg=c["fg"], font=(FONT, 10, "bold"),
                                 anchor="w", justify="left")
        self.upd_text.pack(side="left", padx=(12, 8), pady=8, fill="x", expand=True)
        self.upd_btn = ttk.Button(self.upd_bar, text="Update now", style="Accent.TButton", command=self.do_update)
        self.upd_btn.pack(side="right", padx=(0, 10), pady=6)
        self.notes_btn = ttk.Button(self.upd_bar, text="What's new", style="Tool.TButton", command=self.show_notes)
        self.notes_btn.pack(side="right", padx=(0, 8), pady=6)
        self.update_info = None

        ttk.Label(outer, text="EFI PARTITION", style="Section.TLabel").pack(anchor="w", pady=(18, 6))
        row = ttk.Frame(outer)
        row.pack(fill="x")
        self.esp_box = ttk.Combobox(row, textvariable=self.esp_var, state="readonly", font=(FONT, 10))
        self.esp_box.pack(side="left", fill="x", expand=True)
        self.esp_box.bind("<<ComboboxSelected>>", lambda e: self._show_state())
        self.rescan_btn = ttk.Button(row, text="Rescan", command=self.refresh)
        self.rescan_btn.pack(side="left", padx=(8, 0))

        th = ttk.Frame(outer)
        th.pack(fill="x", pady=(18, 6))
        ttk.Label(th, text="TOOLS", style="Section.TLabel").pack(side="left")
        ttk.Label(th, text="Tick the tools for Install all / Remove at the bottom, or use a tool's own button",
                  style="BgDim.TLabel").pack(side="right")
        for t in core.TOOLS:
            card = tk.Frame(outer, bg=c["panel"], highlightthickness=1, highlightbackground=c["border"])
            card.pack(fill="x", pady=(0, 8))
            inner = ttk.Frame(card, style="Panel.TFrame", padding=(14, 10))
            inner.pack(fill="x")
            top = ttk.Frame(inner, style="Panel.TFrame")
            top.pack(fill="x")
            ttk.Checkbutton(top, text=t.name, variable=self.sel[t.key], style="Panel.TCheckbutton").pack(side="left")
            b = ttk.Button(top, text="Install", style="Tool.TButton",
                           command=lambda k=t.key: self._guard(self.do_install, [k]))
            b.pack(side="right")
            self.tool_btns[t.key] = b
            v = ttk.Label(top, text="", style="Dim.TLabel")
            v.pack(side="right", padx=(0, 12))
            self.version_labels[t.key] = v
            ttk.Label(inner, text=f"{t.blurb}  ·  github.com/{core.OWNER}/{t.repo}", style="Dim.TLabel"
                      ).pack(anchor="w", padx=(26, 0))
            files = ", ".join(f"{f.subdir}/{f.asset}" for f in t.files)
            st = tk.Label(inner, text=files, bg=c["panel"], fg=c["dim"], font=(FONT, 10, "bold"), anchor="w")
            st.pack(fill="x", padx=(26, 0), pady=(4, 0))
            self.status_labels[t.key] = st
            if t.key == "rgb":
                self.compat_label = tk.Label(inner, text="Checking this computer's keyboard…", bg=c["panel"],
                                             fg=c["dim"], font=(FONT, 9), anchor="w", justify="left",
                                             wraplength=600)
                self.compat_label.pack(fill="x", padx=(26, 0), pady=(2, 0))
                self._build_rgb_extras(inner)

        opt = ttk.Frame(outer)
        opt.pack(fill="x", pady=(6, 0))
        ttk.Checkbutton(opt, text="Add / remove the config.plist entries (config.plist is backed up first)",
                        variable=self.config_var).pack(side="left")

        btns = ttk.Frame(outer)
        btns.pack(fill="x", pady=(14, 12))
        self.install_btn = ttk.Button(btns, text="Install / Update all ticked", style="Accent.TButton",
                                      command=lambda: self._guard(self.do_install))
        self.install_btn.pack(side="left")
        self.remove_btn = ttk.Button(btns, text="Remove ticked", command=self.do_remove)
        self.remove_btn.pack(side="left", padx=(8, 0))
        self.status = ttk.Label(btns, text="", style="BgDim.TLabel")
        self.status.pack(side="right")

        logf = tk.Frame(outer, bg=c["log"], highlightthickness=1, highlightbackground=c["border"])
        logf.pack(fill="both", expand=True)
        self.log = tk.Text(logf, bg=c["log"], fg=c["fg"], insertbackground=c["fg"], relief="flat", height=6,
                           font=(MONO, 9), wrap="word", padx=10, pady=8, state="disabled", borderwidth=0)
        sb = ttk.Scrollbar(logf, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        for tag, col in (("ok", c["ok"]), ("warn", c["warn"]), ("bad", c["bad"]), ("head", c["accent_hi"])):
            self.log.tag_configure(tag, foreground=col)

    NO_PROFILE = "None: use the saved look"

    def _build_rgb_extras(self, inner):
        c = self.c
        tk.Frame(inner, bg=c["border"], height=1).pack(fill="x", padx=(26, 0), pady=(10, 8))
        ttk.Label(inner, text="AT BOOT", style="Dim.TLabel", font=(FONT, 8, "bold")).pack(anchor="w", padx=(26, 0))
        self.animate_chk = ttk.Checkbutton(
            inner, text="Keep animated effects running until the OS starts (animate)", variable=self.animate_var,
            style="Small.TCheckbutton")
        self.animate_chk.pack(anchor="w", padx=(26, 0), pady=(4, 0))
        row = ttk.Frame(inner, style="Panel.TFrame")
        row.pack(fill="x", padx=(26, 0), pady=(6, 0))
        ttk.Label(row, text="Boot profile", style="Panel.TLabel").pack(side="left")
        self.profile_box = ttk.Combobox(row, textvariable=self.profile_var, state="readonly", width=28,
                                        font=(FONT, 10))
        self.profile_box.pack(side="left", padx=(10, 0))
        self.profile_info = ttk.Label(row, text="", style="Dim.TLabel")
        self.profile_info.pack(side="left", padx=(10, 0))
        ttk.Label(inner, text="Saved to the driver's Arguments in config.plist when you press Install / Update. "
                              "Profiles are made in the Keyboard RGB screen (P).", style="Dim.TLabel",
                  wraplength=560, justify="left").pack(anchor="w", padx=(26, 0), pady=(4, 0))
        if core.daemon_supported():
            tk.Frame(inner, bg=c["border"], height=1).pack(fill="x", padx=(26, 0), pady=(10, 8))
            ttk.Label(inner, text="AFTER BOOT", style="Dim.TLabel", font=(FONT, 8, "bold")).pack(anchor="w", padx=(26, 0))
            ttk.Checkbutton(inner, text="Linux service l5prgbd: keeps animated and key-press effects playing in Linux",
                            variable=self.daemon_var, style="Small.TCheckbutton").pack(anchor="w", padx=(26, 0),
                                                                                        pady=(4, 0))
            self.daemon_label = tk.Label(inner, text="", bg=c["panel"], fg=c["dim"], font=(FONT, 10, "bold"),
                                         anchor="w")
            self.daemon_label.pack(fill="x", padx=(52, 0), pady=(2, 0))

    # ------------------------------------------------------------------------------------------------- plumbing
    def _log_threadsafe(self, msg):
        self.q.put(("log", msg))

    def _pump(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self._write(payload)
                elif kind == "call":
                    payload()
        except queue.Empty:
            pass
        self.root.after(80, self._pump)

    def _write(self, msg):
        s = msg.lstrip()
        tag = ("ok" if s.startswith(("✓", "+")) else "warn" if s.startswith(("!", "·")) else
               "bad" if s.lower().startswith("error") else "head" if not msg.startswith(" ") else None)
        self.log.configure(state="normal")
        self.log.insert("end", msg + "\n", tag)
        self.log.see("end")
        self.log.configure(state="disabled")

    def _ui(self, fn):
        self.q.put(("call", fn))

    def _set_busy(self, busy, text=""):
        self.busy = busy
        st = "disabled" if busy else "normal"
        for b in (self.install_btn, self.remove_btn, self.rescan_btn, *self.tool_btns.values()):
            b.configure(state=st)
        self.esp_box.configure(state="disabled" if busy else "readonly")
        self.profile_box.configure(state="disabled" if busy else "readonly")
        self.status.configure(text=text)

    def _worker(self, fn, text):
        if self.busy:
            return
        self._set_busy(True, text)

        def go():
            try:
                fn()
            except core.InstallError as e:
                self._log_threadsafe(f"error: {e}")
                self._ui(lambda m=str(e): messagebox.showerror("OpenCore Tools Installer", m))
            except Exception as e:   # anything unexpected still ends up in front of the user
                self._log_threadsafe(f"error: {type(e).__name__}: {e}")
                self._ui(lambda m=f"{type(e).__name__}: {e}": messagebox.showerror("OpenCore Tools Installer", m))
            finally:
                self._ui(lambda: (self._set_busy(False), self._show_state()))

        threading.Thread(target=go, daemon=True).start()

    # ------------------------------------------------------------------------------------------------- state
    def current_esp(self):
        i = self.esp_box.current()
        return self.esps[i] if 0 <= i < len(self.esps) else None

    def refresh(self):
        def work():
            self._log_threadsafe("Looking for OpenCore EFI partitions")
            self.finder.release()
            esps = [core.Esp(self.fixed_esp, f'{self.fixed_esp}  (chosen with --esp)', self.fixed_esp)] \
                if self.fixed_esp and core.has_oc(self.fixed_esp) else self.finder.find()
            rels = {t.key: core.latest_release(t) for t in core.TOOLS}
            try:
                check = core.check_rgb_keyboard()
            except Exception as e:
                check = core.RgbCheck("unknown", f"Couldn't check this computer's keyboard ({e}).")
            pkg = None
            rgb = rels.get("rgb")
            if core.daemon_supported() and rgb and rgb.tag and not rgb.error:
                try:
                    shutil.rmtree(self.work, ignore_errors=True)
                    self.work = tempfile.mkdtemp(prefix="octools-gui-")
                    pkg = core.fetch_daemon(rgb, self.work)
                except Exception as e:
                    self._log_threadsafe(f"  ! couldn't fetch l5prgbd: {e}")

            def apply():
                self.esps, self.releases, self.daemon_pkg, self.rgb_check = esps, rels, pkg, check
                if core.daemon_supported():
                    self.daemon_var.set(core.daemon_state()[0] != "missing")
                self.esp_box["values"] = [e.label for e in esps]
                if esps:
                    self.esp_box.current(0)
                else:
                    self.esp_var.set("No partition with EFI/OC/OpenCore.efi found")
                self._write(f"  {'✓' if esps else '!'} {len(esps)} found")
                for k, r in rels.items():
                    self._write(f"  {'·' if r.error else '✓'} {r.tool.repo}: " + (r.error or f"latest is {r.tag}"))
            self._ui(apply)
        self._worker(work, "Scanning…")

    def _show_state(self):
        c = self.c
        esp = self.current_esp()
        for t in core.TOOLS:
            rel = self.releases.get(t.key)
            vl, sl = self.version_labels[t.key], self.status_labels[t.key]
            if rel is None:
                continue
            vl.configure(text=f"latest {rel.tag}" if rel.tag else "no release")
            btn = self.tool_btns[t.key]
            if rel.error or not rel.tag or not esp:
                btn.configure(text="Install", state="disabled")
            else:
                st0 = core.installed_state(esp, rel)
                btn.configure(text={"missing": "Install", "current": "Reinstall"}.get(st0, "Update"),
                              state="disabled" if self.busy else "normal")
            if rel.error and not rel.tag:
                state = core.installed_any(esp, t) if esp else False
                sl.configure(text=f"{rel.error}" + ("  ·  installed" if state else ""), fg=c["warn"])
                continue
            if not esp:
                sl.configure(text="—", fg=c["dim"])
                continue
            st = core.installed_state(esp, rel)
            txt, col = {
                "missing": ("Not installed", c["dim"]),
                "current": (f"Installed, up to date ({rel.tag})", c["ok"]),
                "other": (f"Installed, update available → {rel.tag}", c["warn"]),
                "partial": ("Partly installed, Install will complete it", c["warn"]),
            }[st]
            sl.configure(text=txt, fg=col)
        self._show_rgb_extras(esp)
        self._show_compat(esp)

    def effective_rgb_check(self, esp=None):
        """The keyboard check, counting a pid= the user already put in the driver's Arguments as supported."""
        chk = self.rgb_check
        esp = esp or self.current_esp()
        if chk and chk.status == "maybe" and esp:
            pid = core.driver_pid(os.path.join(core.oc_dir(esp), "config.plist"))
            if pid and pid == chk.pid:
                return core.RgbCheck("supported", f"Keyboard 048d:{pid:04x} is accepted through pid= in the "
                                                  "driver's Arguments.", chk.model, pid)
        return chk

    def _show_compat(self, esp):
        c = self.c
        chk = self.effective_rgb_check(esp)
        if chk is None:
            return
        icon, col = {"supported": ("✓", c["ok"]), "maybe": ("!", c["warn"]), "none": ("⚠", c["bad"]),
                     "unknown": ("?", c["dim"])}[chk.status]
        self.compat_label.configure(text=f"{icon} {chk.message}", fg=col)

    def _show_rgb_extras(self, esp):
        c = self.c
        names = core.list_profiles(esp) if esp else []
        animate, profile = (True, None)
        cfg = esp and os.path.join(core.oc_dir(esp), "config.plist")
        if cfg and os.path.isfile(cfg):
            try:
                animate, profile = core.boot_options(cfg)
            except Exception:
                pass
        values = [self.NO_PROFILE] + names
        if profile and profile not in names:
            values.append(profile)        # set in config.plist but the file isn't there
        self.profile_box["values"] = values
        self.profile_var.set(profile or self.NO_PROFILE)
        self.animate_var.set(animate)
        if not esp:
            info = ""
        elif profile and profile not in names:
            info = f"{profile}.cfg is missing from EFI/OC/RgbProfiles"
        else:
            info = f"{len(names)} profile{'s' if len(names) != 1 else ''} in EFI/OC/RgbProfiles" if names else \
                "no profiles saved yet"
        self.profile_info.configure(text=info)
        if core.daemon_supported():
            state, active = core.daemon_state(self.daemon_pkg)
            rel = self.releases.get("rgb")
            tag = rel.tag if rel else ""
            run = {"active": "running", "inactive": "not running", "failed": "failed, see systemctl status l5prgbd",
                   "activating": "starting"}.get(active, active or "no systemd")
            txt, col = {
                "missing": ("Not installed" + ("" if self.daemon_pkg else ": this release has no l5prgbd for Linux"),
                            c["dim"]),
                "current": (f"Installed, up to date ({tag}), {run}", c["ok"] if active == "active" else c["warn"]),
                "other": (f"Installed, update available → {tag}, {run}", c["warn"]),
                "installed": (f"Installed, {run}", c["ok"] if active == "active" else c["warn"]),
            }[state]
            self.daemon_label.configure(text=txt, fg=col)

    def boot_choice(self):
        p = self.profile_var.get()
        return {"animate": None if self.animate_var.get() else "off",
                "profile": None if (not p or p == self.NO_PROFILE) else p}

    def _chosen(self):
        keys = [k for k, v in self.sel.items() if v.get()]
        if not keys:
            messagebox.showinfo("OpenCore Tools Installer", "Tick at least one tool.")
        return keys

    # ------------------------------------------------------------------------------------------------- actions
    def do_install(self, keys=None):
        """keys: one tool's own button; None: every ticked tool (the button at the bottom)."""
        esp = self.current_esp()
        if not esp:
            messagebox.showerror("OpenCore Tools Installer", "No OpenCore EFI partition selected.")
            return
        keys = keys or self._chosen()
        if not keys:
            return
        if "rgb" in keys and not self._confirm_rgb(esp, alone=len(keys) == 1):
            if len(keys) == 1:
                return
            keys = [k for k in keys if k != "rgb"]
        rels = [self.releases[k] for k in keys if self.releases.get(k)]
        bad = [r for r in rels if r.error or not r.tag]
        ok = [r for r in rels if not (r.error or not r.tag)]
        if bad:
            messagebox.showwarning("OpenCore Tools Installer", "Skipping:\n" + "\n".join(
                f"• {r.tool.repo}: {r.error}" for r in bad))
        if not ok:
            return

        rgb = any(r.tool.key == "rgb" for r in ok)
        boot = self.boot_choice() if rgb and self.config_var.get() else None
        daemon = None
        if rgb and core.daemon_supported() and self.daemon_var.get():
            if self.daemon_pkg is None:
                messagebox.showwarning("OpenCore Tools Installer",
                                       "The latest opencore-l5p-rgb release has no l5prgbd for Linux, so the "
                                       "service is skipped.")
            else:
                daemon = self.daemon_pkg

        def work():
            core.install(esp, ok, config=self.config_var.get(), log=self._log_threadsafe, boot=boot, daemon=daemon)
            self._log_threadsafe("Done. Reboot and pick the new entries in the OpenCore picker.")
        self._worker(work, "Installing…")

    def _guard(self, fn, *a):
        try:
            fn(*a)
        except _Cancel:
            pass

    def _confirm_rgb(self, esp, alone):
        """Warn before installing the RGB tool on a computer without a keyboard it supports. True = go ahead."""
        chk = self.effective_rgb_check(esp)
        if chk is None or chk.status in ("supported", "unknown"):
            return True
        extra = ("\n\nIf this EFI partition is for another computer that has a supported keyboard, "
                 "installing is fine.")
        if alone:
            return messagebox.askyesno("Keyboard RGB may not work here",
                                       chk.message + extra + "\n\nInstall Keyboard RGB anyway?", icon="warning")
        a = messagebox.askyesnocancel("Keyboard RGB may not work here",
                                      chk.message + extra + "\n\nYes: install it anyway with the others\n"
                                      "No: skip Keyboard RGB, install the others", icon="warning")
        if a is None:
            raise _Cancel()
        return a

    def do_remove(self):
        esp = self.current_esp()
        keys = self._chosen() if esp else []
        if not esp or not keys:
            return
        names = ", ".join(core.TOOL_BY_KEY[k].name for k in keys)
        rgb = "rgb" in keys
        daemon = rgb and core.daemon_supported() and self.daemon_var.get() and core.daemon_state()[0] != "missing"
        msg = f"Remove {names} from this EFI partition?"
        if daemon:
            msg += "\n\nThe l5prgbd Linux service will be removed too (untick it to keep it)."
        if not messagebox.askyesno("OpenCore Tools Installer", msg):
            return
        profiles = False
        profs = core.list_profiles(esp) if rgb else []
        if profs:
            a = messagebox.askyesnocancel(
                "OpenCore Tools Installer",
                f"Also delete your {len(profs)} keyboard profile{'s' if len(profs) != 1 else ''} "
                f"({', '.join(profs)}) from EFI/OC/RgbProfiles?\n\nNo keeps them for when you install it again.")
            if a is None:
                return
            profiles = a

        def work():
            self._log_threadsafe(f"Removing {names}")
            core.remove(esp, keys, config=self.config_var.get(), log=self._log_threadsafe, profiles=profiles,
                        daemon=daemon, daemon_pkg=self.daemon_pkg)
            self._log_threadsafe("Done.")
        self._worker(work, "Removing…")

    # ------------------------------------------------------------------------------------------------- self-update
    def check_update(self, manual=False):
        """Ask GitHub for a newer release of this app, in the background."""
        self.check_btn.configure(state="disabled")

        def work():
            up = selfupdate.check()

            def show():
                self.check_btn.configure(state="normal")
                self.update_info = up
                if up.error and not up.newer:
                    self._write(f"  · {up.error}")
                    if manual:
                        messagebox.showwarning("OpenCore Tools Installer", up.error.capitalize())
                    return
                if not up.newer:
                    if manual:
                        messagebox.showinfo("OpenCore Tools Installer",
                                            f"You have the latest version ({core.APP_VERSION}).")
                    return
                self._write(f"Update available: {up.tag} (you have {core.APP_VERSION})")
                if selfupdate.frozen():
                    self.upd_text.configure(text=f"Version {up.tag.lstrip('v')} is available "
                                                 f"(you have {core.APP_VERSION}).")
                    self.upd_btn.configure(state="normal" if up.url else "disabled")
                    if not up.url:
                        self.upd_text.configure(text=self.upd_text.cget("text") + "  " + up.error)
                else:
                    self.upd_text.configure(text=f"Version {up.tag.lstrip('v')} is available. You're running from "
                                                 "source: update it with git pull.")
                    self.upd_btn.pack_forget()
                self.upd_bar.pack(fill="x", pady=(12, 0), after=self.upd_anchor)
            self._ui(show)
        threading.Thread(target=work, daemon=True).start()

    def show_notes(self):
        up = self.update_info
        if not up:
            return
        notes = re.sub(r"\*\*|`", "", up.notes or "No release notes.").strip()
        if len(notes) > 1500:
            notes = notes[:1500].rsplit("\n", 1)[0] + "\n…"
        messagebox.showinfo(f"What's new in {up.tag}", notes + (f"\n\n{up.page}" if up.page else ""))

    def do_update(self):
        up = self.update_info
        if not up or not up.newer:
            return
        if self.busy:
            messagebox.showinfo("OpenCore Tools Installer", "Wait for the current job to finish first.")
            return
        if not messagebox.askyesno("Update OpenCore Tools Installer",
                                   f"Update to {up.tag} now?\n\nThe app downloads it, checks its checksum, "
                                   "replaces itself and restarts. Nothing on the EFI partition changes."):
            return

        def work():
            path = selfupdate.apply(up, log=self._log_threadsafe)

            def restart():
                self._write("Restarting…")
                self.root.update()
                try:
                    self.finder.release()
                    shutil.rmtree(self.work, ignore_errors=True)
                finally:
                    selfupdate.restart(path)
                    self.root.destroy()
            self._ui(lambda: self.root.after(600, restart))
        self._worker(work, "Updating the app…")

    def close(self):
        if self.busy and not messagebox.askyesno("OpenCore Tools Installer", "It's still working. Quit anyway?"):
            return
        try:
            self.finder.release()
            shutil.rmtree(self.work, ignore_errors=True)
        finally:
            self.root.destroy()


def main(esp=None):
    if core.WINDOWS:
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    root = tk.Tk()
    try:
        from .icon import ICON_PNG
        root.iconphoto(True, tk.PhotoImage(data=ICON_PNG))
    except Exception:
        pass
    App(root, esp)
    root.mainloop()
