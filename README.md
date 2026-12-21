# OpenCore Tools Installer

A small app for Linux and Windows that installs and updates three OpenCore tools on your OpenCore EFI partition:

| Tool | Files | config.plist entries |
|---|---|---|
| [opencore-partmgr](https://github.com/Howarddj/opencore-partmgr): Partition Manager | `EFI/OC/Tools/PartMgr.efi` | Misc → Tools: *Partition Manager* |
| [opencore-l5p-rgb](https://github.com/Howarddj/opencore-l5p-rgb): Keyboard RGB | `EFI/OC/Drivers/L5pRgbDxe.efi`, `EFI/OC/Tools/L5pRgbSetup.efi` | UEFI → Drivers: *L5pRgbDxe.efi*; Misc → Tools: *Keyboard RGB* |
| [opencore-bootmgr](https://github.com/Howarddj/opencore-bootmgr): Boot Option Manager | `EFI/OC/Tools/BootMgr.efi` | Misc → Tools: *Boot Option Manager*, with `FullNvramAccess` on |

![The app](docs/screenshot.png)

## Download

From the [latest release](../../releases/latest):

- **Windows:** `OpenCore-Tools-Installer.exe`. Double-click it and allow the administrator prompt. Windows needs administrator rights to open the EFI partition.
- **Linux:** `opencore-tools-installer-linux-x86_64`. Run `chmod +x opencore-tools-installer-linux-x86_64`, then start it. It asks for your password through polkit (pkexec). Without polkit, start it with `sudo -E ./opencore-tools-installer-linux-x86_64`.

Neither needs Python or anything else installed.

## What it does

- **Finds the EFI partition** that has `EFI/OC/OpenCore.efi` on it. It mounts it if needed on Linux, or gives it a drive letter on Windows, and undoes that when you close the app. If there's more than one, you pick from the list.
- **Shows each tool's state:** not installed, up to date, or update available. It works this out by comparing the files on the partition with the SHA-256 of the latest GitHub release.
- **Each tool has its own button**: *Install*, *Update* or *Reinstall*, depending on what's on the partition. It installs just that tool. *Reinstall* also puts back config.plist entries that have gone missing.
- **Install / Update all ticked**, at the bottom, does the same for every ticked tool. Each download is checked against the SHA-256 that GitHub publishes, only changed files are copied, and any missing config.plist entries are added.
- **Remove ticked** deletes the ticked tools' files and their config.plist entries.
- **Keyboard check:** the Keyboard RGB card says whether this computer has a keyboard the tool supports. Those are the 2020–2024 Lenovo Legion 5 / 5 Pro, LOQ and IdeaPad Gaming 3 4-zone RGB keyboards, USB `048d:c9xx`. If it doesn't, the card shows a red warning and installing Keyboard RGB asks first. From *Install all*, you can skip just that tool. If there's an ITE `048d:c9xx` controller that the driver doesn't list, it suggests adding `pid=XXXX` to the driver's Arguments, and once you have, it counts as supported. The check looks at the computer the app runs on, so ignore it if you're preparing a partition for another laptop.

**config.plist:** before changing it, the app saves a copy as `config.plist.bak-<date>`. It changes only the entries it adds or removes, so the rest of the file stays exactly as it was. Before it writes, it re-reads the edited file to make sure it says exactly what was intended. Each run makes one backup, and never overwrites an earlier one. Entries you already have are left alone, including disabled ones. It warns you if `NVRAM → WriteFlash` is false, because then colours saved from Keyboard RGB won't survive a reboot. Untick *Add / remove the config.plist entries* to only copy files.

## Updating the app itself

When it starts, the app asks GitHub whether this repo has a newer release; *Check for updates* asks again. If there is one, a bar under the title shows the new version, with **What's new** for the release notes and **Update now**.

**Update now** downloads the binary for your system from that release. It's only used if its SHA-256 matches the one GitHub publishes. The app then puts it in place of itself and restarts, and nothing on the EFI partition is touched.
- **Linux:** the new file replaces the old one at the same path, with the same owner and permissions, so updating while running through pkexec doesn't leave a root-owned file.
- **Windows:** a running `.exe` can't be overwritten, so it's renamed to `OpenCore-Tools-Installer.exe.old` and the new one takes its name. The next start deletes the `.old` file.

From a terminal: `--cli --update` updates and exits. Other `--cli` runs print a line when a newer version exists; `--no-update-check` turns that off. Running from a source checkout, it tells you to `git pull` instead.

## Keyboard RGB extras

The Keyboard RGB card also covers the newer parts of [opencore-l5p-rgb](https://github.com/Howarddj/opencore-l5p-rgb) (v0.5.0 and later):

- **Keep animated effects running until the OS starts**: when unticked, this adds `animate=off` to the driver's `Arguments`. Use it if the OpenCore picker misbehaves with an animated effect.
- **Boot profile**: lists the profiles you saved in the Keyboard RGB setup screen (`EFI/OC/RgbProfiles/*.cfg`). Picking one adds `profile=NAME` to the driver's `Arguments`, so that look is used at every boot without saving to NVRAM. *None* uses the look saved with *Save for boot*. If config.plist names a profile whose file is missing, the app tells you.

  Both settings are written when you press **Install / Update**. Any other words you put in the driver's `Arguments` yourself, such as `effect=` or `verbose`, are kept.
- **Linux service l5prgbd** (Linux only): installs, updates or removes the helper that keeps animated and key-press effects playing after Linux starts. The app downloads `l5prgbd-linux.tar.gz` from the same release, checks its SHA-256 and runs its own `install.sh`. That sets up the systemd service, the udev rule and `/etc/default/l5prgbd`, and installs hidapi if it's missing. The card shows whether the service is installed, up to date and running. Nothing for it goes on the EFI partition.
- **Profiles are kept when you remove the tool.** Remove asks whether to delete them as well.

## Boot Option Manager

Boot Option Manager edits the firmware's real `Boot####` / `BootOrder` variables, so its Misc → Tools entry gets `FullNvramAccess` set to true, as its README asks.

If **UEFI → Quirks → RequestBootVarRouting** is on, the app warns you. It's on in OpenCore's sample config and in most configs. With it on, OpenCore may redirect boot-entry changes into its own storage, so an edit can look applied and be gone after a restart. Take a backup (`B`) in Boot Option Manager before your first real edit.

Removing the tool keeps the backups it wrote to the root of the partition (`BootMgr.bak`, `BootMgr.auto.bak`).

## Command line

The same binary works without the window:

```sh
sudo ./opencore-tools-installer-linux-x86_64 --cli                 # all three tools
sudo ./opencore-tools-installer-linux-x86_64 --cli --only bootmgr  # or partmgr, rgb (warns if this computer has no supported RGB keyboard)
sudo ./opencore-tools-installer-linux-x86_64 --cli --remove
sudo ./opencore-tools-installer-linux-x86_64 --cli --dry-run       # show what would happen
sudo ./opencore-tools-installer-linux-x86_64 --cli --esp /efi -y   # this ESP, no questions
```

Keyboard RGB options:

```sh
sudo ./opencore-tools-installer-linux-x86_64 --cli --boot-profile Gaming   # or --boot-profile none
sudo ./opencore-tools-installer-linux-x86_64 --cli --animate off           # or on
sudo ./opencore-tools-installer-linux-x86_64 --cli --service               # also install/update l5prgbd (Linux)
sudo ./opencore-tools-installer-linux-x86_64 --cli --no-service            # leave l5prgbd alone
sudo ./opencore-tools-installer-linux-x86_64 --cli --remove --service --remove-profiles   # remove everything
```

Without `--service` or `--no-service`, an l5prgbd that's already installed is kept up to date, and one that isn't installed is left uninstalled. `--remove` keeps l5prgbd and your profiles unless you add `--service` or `--remove-profiles`.

On Windows: `OpenCore-Tools-Installer.exe --cli ...` from an administrator terminal. `--esp` also works with the window, to skip the search.

Optional: set `GITHUB_TOKEN` to avoid GitHub's limit of 60 API requests an hour without a token. A normal run makes two or three.

## Build

```sh
pip install pyinstaller certifi
pyinstaller --onefile --windowed --name opencore-tools-installer --collect-data certifi octools-installer.py
# or run it straight from the checkout:
sudo -E python3 octools-installer.py
```

It needs Python 3.9 or newer with Tk 8.6 (`pacman -S tk`). The CI builds both binaries on every push. It then uses each binary to install all three tools into OpenCore 1.0.8's EFI folder and checks the files and config.plist. It sets and clears the Keyboard RGB boot options with a test profile, re-runs, then removes everything and checks that profiles are kept unless asked and that config.plist matches the original byte for byte. On Linux it also installs, updates and removes the l5prgbd service on the runner. It also runs the partition search on the runner's real EFI partition and starts the window. For the self-update, it builds a copy that says it's version 1.0.0, has it update itself from the latest release, and checks that the file is then byte-for-byte that release's binary. On Windows it also checks that a leftover `.old` file is deleted at start. Pushing a `v*` tag publishes a release with both binaries and `SHA256SUMS`.

MIT licence.
