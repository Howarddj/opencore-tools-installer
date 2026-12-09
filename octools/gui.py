"""Tk window for the installer."""

import queue
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from . import core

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

        root.title("OpenCore Tools Installer")
        root.configure(bg=self.c["bg"])
        root.minsize(640, 600)
        root.protocol("WM_DELETE_WINDOW", self.close)
        _pick_fonts(root)
        self._style()
        self._build()
        root.after(80, self._pump)
        self.refresh()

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
        for st in ("TCheckbutton", "Panel.TCheckbutton"):
            s.layout(st, [("Checkbutton.padding", {"sticky": "nswe", "children": [
                ("Tick.indicator", {"side": "left", "sticky": ""}),
                ("Checkbutton.focus", {"side": "left", "sticky": "w", "children": [
                    ("Checkbutton.label", {"sticky": "nswe"})]})]})])
        s.configure("TCheckbutton", padding=(0, 2))
        s.configure("Panel.TCheckbutton", background=c["panel"], foreground=c["fg"], indicatorbackground=c["panel2"],
                    indicatorforeground=c["fg"], font=(FONT, 12, "bold"))
        s.map("Panel.TCheckbutton", background=[("active", c["panel"])],
              indicatorbackground=[("selected", c["accent"]), ("active", c["panel2"])])
        s.configure("TCheckbutton", background=c["bg"], foreground=c["fg"], indicatorbackground=c["panel2"])
        s.map("TCheckbutton", background=[("active", c["bg"])], indicatorbackground=[("selected", c["accent"])])
        s.configure("TButton", background=c["panel2"], foreground=c["fg"], borderwidth=0, padding=(14, 8))
        s.map("TButton", background=[("disabled", c["panel"]), ("active", c["border"])],
              foreground=[("disabled", c["dim"])])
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

        ttk.Label(outer, text="EFI PARTITION", style="Section.TLabel").pack(anchor="w", pady=(18, 6))
        row = ttk.Frame(outer)
        row.pack(fill="x")
        self.esp_box = ttk.Combobox(row, textvariable=self.esp_var, state="readonly", font=(FONT, 10))
        self.esp_box.pack(side="left", fill="x", expand=True)
        self.esp_box.bind("<<ComboboxSelected>>", lambda e: self._show_state())
        self.rescan_btn = ttk.Button(row, text="Rescan", command=self.refresh)
        self.rescan_btn.pack(side="left", padx=(8, 0))

        ttk.Label(outer, text="TOOLS", style="Section.TLabel").pack(anchor="w", pady=(18, 6))
        for t in core.TOOLS:
            card = tk.Frame(outer, bg=c["panel"], highlightthickness=1, highlightbackground=c["border"])
            card.pack(fill="x", pady=(0, 8))
            inner = ttk.Frame(card, style="Panel.TFrame", padding=(14, 10))
            inner.pack(fill="x")
            top = ttk.Frame(inner, style="Panel.TFrame")
            top.pack(fill="x")
            ttk.Checkbutton(top, text=t.name, variable=self.sel[t.key], style="Panel.TCheckbutton").pack(side="left")
            v = ttk.Label(top, text="", style="Dim.TLabel")
            v.pack(side="right")
            self.version_labels[t.key] = v
            ttk.Label(inner, text=f"{t.blurb}  ·  github.com/{core.OWNER}/{t.repo}", style="Dim.TLabel"
                      ).pack(anchor="w", padx=(26, 0))
            files = ", ".join(f"{f.subdir}/{f.asset}" for f in t.files)
            st = tk.Label(inner, text=files, bg=c["panel"], fg=c["dim"], font=(FONT, 10, "bold"), anchor="w")
            st.pack(fill="x", padx=(26, 0), pady=(4, 0))
            self.status_labels[t.key] = st

        opt = ttk.Frame(outer)
        opt.pack(fill="x", pady=(6, 0))
        ttk.Checkbutton(opt, text="Add / remove the config.plist entries (config.plist is backed up first)",
                        variable=self.config_var).pack(side="left")

        btns = ttk.Frame(outer)
        btns.pack(fill="x", pady=(14, 12))
        self.install_btn = ttk.Button(btns, text="Install / Update", style="Accent.TButton", command=self.do_install)
        self.install_btn.pack(side="left")
        self.remove_btn = ttk.Button(btns, text="Remove", command=self.do_remove)
        self.remove_btn.pack(side="left", padx=(8, 0))
        self.status = ttk.Label(btns, text="", style="BgDim.TLabel")
        self.status.pack(side="right")

        logf = tk.Frame(outer, bg=c["log"], highlightthickness=1, highlightbackground=c["border"])
        logf.pack(fill="both", expand=True)
        self.log = tk.Text(logf, bg=c["log"], fg=c["fg"], insertbackground=c["fg"], relief="flat", height=10,
                           font=(MONO, 9), wrap="word", padx=10, pady=8, state="disabled", borderwidth=0)
        sb = ttk.Scrollbar(logf, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        for tag, col in (("ok", c["ok"]), ("warn", c["warn"]), ("bad", c["bad"]), ("head", c["accent_hi"])):
            self.log.tag_configure(tag, foreground=col)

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
        for b in (self.install_btn, self.remove_btn, self.rescan_btn):
            b.configure(state=st)
        self.esp_box.configure(state="disabled" if busy else "readonly")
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

            def apply():
                self.esps, self.releases = esps, rels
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

    def _chosen(self):
        keys = [k for k, v in self.sel.items() if v.get()]
        if not keys:
            messagebox.showinfo("OpenCore Tools Installer", "Tick at least one tool.")
        return keys

    # ------------------------------------------------------------------------------------------------- actions
    def do_install(self):
        esp = self.current_esp()
        if not esp:
            messagebox.showerror("OpenCore Tools Installer", "No OpenCore EFI partition selected.")
            return
        keys = self._chosen()
        if not keys:
            return
        rels = [self.releases[k] for k in keys if self.releases.get(k)]
        bad = [r for r in rels if r.error or not r.tag]
        ok = [r for r in rels if not (r.error or not r.tag)]
        if bad:
            messagebox.showwarning("OpenCore Tools Installer", "Skipping:\n" + "\n".join(
                f"• {r.tool.repo}: {r.error}" for r in bad))
        if not ok:
            return

        def work():
            core.install(esp, ok, config=self.config_var.get(), log=self._log_threadsafe)
            self._log_threadsafe("Done. Reboot and pick the new entries in the OpenCore picker.")
        self._worker(work, "Installing…")

    def do_remove(self):
        esp = self.current_esp()
        keys = self._chosen() if esp else []
        if not esp or not keys:
            return
        names = ", ".join(core.TOOL_BY_KEY[k].name for k in keys)
        if not messagebox.askyesno("OpenCore Tools Installer", f"Remove {names} from this EFI partition?"):
            return

        def work():
            self._log_threadsafe(f"Removing {names}")
            core.remove(esp, keys, config=self.config_var.get(), log=self._log_threadsafe)
            self._log_threadsafe("Done.")
        self._worker(work, "Removing…")

    def close(self):
        if self.busy and not messagebox.askyesno("OpenCore Tools Installer", "It's still working. Quit anyway?"):
            return
        try:
            self.finder.release()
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
