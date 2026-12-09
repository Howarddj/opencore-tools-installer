# opencore-tools-installer

Installs or updates two OpenCore tools on your OpenCore EFI partition, using each one's latest GitHub release:

| Tool | Files | config.plist entries |
|---|---|---|
| [opencore-partmgr](https://github.com/Howarddj/opencore-partmgr) | `EFI/OC/Tools/PartMgr.efi` | Misc → Tools: *Partition Manager* |
| [opencore-l5p-rgb](https://github.com/Howarddj/opencore-l5p-rgb) | `EFI/OC/Drivers/L5pRgbDxe.efi`, `EFI/OC/Tools/L5pRgbSetup.efi` | UEFI → Drivers: *L5pRgbDxe.efi*; Misc → Tools: *Keyboard RGB* |

What it does:

1. It finds the EFI partition that has `EFI/OC/OpenCore.efi` on it. If that partition isn't mounted, it mounts it on Linux or gives it a drive letter on Windows, and removes the mount or letter afterwards. If there's more than one, it asks you which to use.
2. It downloads the latest release of each tool. If the release has a `SHA256SUMS` file, it checks the downloads against it and stops if they don't match.
3. It copies the files. Files that are already the latest version are left alone.
4. It adds the config.plist entries if they aren't there yet. Before changing config.plist, it saves a copy as `config.plist.bak-<date>`. Entries already in the file are left as they are, including ones you've disabled. If `NVRAM → WriteFlash` is false, it warns you, because then colours saved from Keyboard RGB won't survive a reboot.

Run it again whenever you want to update.

## Linux

```sh
sudo ./install-octools.sh                 # both tools
sudo ./install-octools.sh --only partmgr  # or --only rgb
sudo ./install-octools.sh --dry-run       # show what it would do
sudo ./install-octools.sh --remove        # uninstall: files and config.plist entries
sudo ./install-octools.sh --esp /dev/nvme0n1p1   # skip the search
```

It needs `curl`. Editing config.plist also needs `python3`; without it, only the files are copied and it tells you to add the entries yourself. For a tool that has no release yet, `--build` builds it from `main` instead. That needs `gnu-efi` for partmgr, or `clang lld` for l5p-rgb, plus `make` (`pacman -S ...`). The build runs as your own user, not as root.

## Windows

Double-click `Install-OCTools.cmd`. It asks for administrator rights, which Windows needs before it lets anything open the EFI partition. You can also run it from PowerShell:

```powershell
.\Install-OCTools.ps1 -Only partmgr
.\Install-OCTools.ps1 -Remove
.\Install-OCTools.ps1 -DryRun
.\Install-OCTools.ps1 -Esp S:\
```

When it edits config.plist, it changes only the entries it adds or removes. The rest of the file, including its layout, stays as it was.

Optional: set `GITHUB_TOKEN` to avoid GitHub's limit of 60 API requests an hour without a token. A normal run makes two.
