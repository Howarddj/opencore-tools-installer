# OpenCore Tools Installer

A small app for Linux and Windows that installs and updates two OpenCore tools on your OpenCore EFI partition:

| Tool | Files | config.plist entries |
|---|---|---|
| [opencore-partmgr](https://github.com/Howarddj/opencore-partmgr): Partition Manager | `EFI/OC/Tools/PartMgr.efi` | Misc → Tools: *Partition Manager* |
| [opencore-l5p-rgb](https://github.com/Howarddj/opencore-l5p-rgb): Keyboard RGB | `EFI/OC/Drivers/L5pRgbDxe.efi`, `EFI/OC/Tools/L5pRgbSetup.efi` | UEFI → Drivers: *L5pRgbDxe.efi*; Misc → Tools: *Keyboard RGB* |

![The app](docs/screenshot.png)

## Download

From the [latest release](../../releases/latest):

- **Windows:** `OpenCore-Tools-Installer.exe`. Double-click it and allow the administrator prompt. Windows needs administrator rights to open the EFI partition.
- **Linux:** `opencore-tools-installer-linux-x86_64`. Run `chmod +x opencore-tools-installer-linux-x86_64`, then start it. It asks for your password through polkit (pkexec). Without polkit, start it with `sudo -E ./opencore-tools-installer-linux-x86_64`.

Neither needs Python or anything else installed.

## What it does

- **Finds the EFI partition** that has `EFI/OC/OpenCore.efi` on it. It mounts it if needed on Linux, or gives it a drive letter on Windows, and undoes that when you close the app. If there's more than one, you pick from the list.
- **Shows each tool's state:** not installed, up to date, or update available. It works this out by comparing the files on the partition with the SHA-256 of the latest GitHub release.
- **Install / Update** downloads the latest release of each ticked tool and checks it against the SHA-256 that GitHub publishes. It copies only the files that changed, then adds any missing config.plist entries.
- **Remove** deletes the files and their config.plist entries.

**config.plist:** before changing it, the app saves a copy as `config.plist.bak-<date>`. It changes only the entries it adds or removes, so the rest of the file stays exactly as it was. Before it writes, it re-reads the edited file to make sure it says exactly what was intended. Entries you already have are left alone, including disabled ones. It warns you if `NVRAM → WriteFlash` is false, because then colours saved from Keyboard RGB won't survive a reboot. Untick *Add / remove the config.plist entries* to only copy files.

## Command line

The same binary works without the window:

```sh
sudo ./opencore-tools-installer-linux-x86_64 --cli                 # both tools
sudo ./opencore-tools-installer-linux-x86_64 --cli --only partmgr  # or --only rgb
sudo ./opencore-tools-installer-linux-x86_64 --cli --remove
sudo ./opencore-tools-installer-linux-x86_64 --cli --dry-run       # show what would happen
sudo ./opencore-tools-installer-linux-x86_64 --cli --esp /efi -y   # this ESP, no questions
```

On Windows: `OpenCore-Tools-Installer.exe --cli ...` from an administrator terminal. `--esp` also works with the window, to skip the search.

Optional: set `GITHUB_TOKEN` to avoid GitHub's limit of 60 API requests an hour without a token. A normal run makes two or three.

## Build

```sh
pip install pyinstaller certifi
pyinstaller --onefile --windowed --name opencore-tools-installer --collect-data certifi octools-installer.py
# or run it straight from the checkout:
sudo -E python3 octools-installer.py
```

It needs Python 3.9 or newer with Tk 8.6 (`pacman -S tk`). The CI builds both binaries on every push. It then uses each binary to install both tools into OpenCore 1.0.8's EFI folder, checks the files and config.plist, re-runs, removes everything, and checks that config.plist matches the original byte for byte. It also runs the partition search on the runner's real EFI partition and starts the window. Pushing a `v*` tag publishes a release with both binaries and `SHA256SUMS`.

MIT licence.
