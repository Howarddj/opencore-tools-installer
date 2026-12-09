#!/usr/bin/env bash
# install-octools.sh - install or update Howarddj's OpenCore EFI tools on the OpenCore ESP.
#
#   opencore-partmgr  -> EFI/OC/Tools/PartMgr.efi        + Misc -> Tools entry
#   opencore-l5p-rgb  -> EFI/OC/Drivers/L5pRgbDxe.efi    + UEFI -> Drivers entry
#                        EFI/OC/Tools/L5pRgbSetup.efi    + Misc -> Tools entry
#
# Pulls the latest GitHub release of each tool, checks SHA256SUMS when the release has one, finds the ESP that holds
# EFI/OC/OpenCore.efi (mounting it if needed), copies the files, and adds the config.plist entries if they're missing.
# config.plist is backed up first. Re-run it any time to update; unchanged files are left alone.
#
# Usage: sudo ./install-octools.sh [options]
#   --only partmgr|rgb   install just one tool (default: both)
#   --esp PATH           use this ESP (a mount point or a partition like /dev/nvme0n1p1) instead of searching
#   --no-config          copy the files only, don't touch config.plist
#   --build              if a tool has no release yet, build it from the main branch (needs make + its toolchain)
#   --remove             uninstall: delete the files and remove their config.plist entries
#   --dry-run            show what would happen, change nothing
#   -y, --yes            don't ask for confirmation
#   GITHUB_TOKEN=...     optional, avoids GitHub's 60 requests/hour anonymous API limit

set -euo pipefail

OWNER=Howarddj
ONLY=all ESP_ARG='' NO_CONFIG=0 BUILD=0 REMOVE=0 DRY=0 YES=0

die()  { printf '\e[31merror:\e[0m %s\n' "$*" >&2; exit 1; }
info() { printf '\e[36m::\e[0m %s\n' "$*"; }
ok()   { printf '\e[32m  ✓\e[0m %s\n' "$*"; }
warn() { printf '\e[33m  !\e[0m %s\n' "$*"; }
run()  { if ((DRY)); then printf '  [dry-run] %s\n' "$*"; else "$@"; fi; }

while (($#)); do
    case $1 in
        --only) ONLY=${2:-}; shift ;;
        --esp) ESP_ARG=${2:-}; shift ;;
        --no-config) NO_CONFIG=1 ;;
        --build) BUILD=1 ;;
        --remove|--uninstall) REMOVE=1 ;;
        --dry-run) DRY=1 ;;
        -y|--yes) YES=1 ;;
        -h|--help) sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) die "unknown option: $1 (see --help)" ;;
    esac
    shift
done
case $ONLY in all|partmgr|rgb) ;; *) die "--only takes partmgr or rgb" ;; esac
((EUID == 0)) || ((DRY)) || die "run it as root (sudo $0 $*), it has to write to the EFI partition"
command -v curl >/dev/null || die "curl is needed (pacman -S curl)"
PY=$(command -v python3 || command -v python || true)

WORK=$(mktemp -d /tmp/octools.XXXXXX)
MOUNTED_BY_US=()
cleanup() {
    local m
    for m in "${MOUNTED_BY_US[@]}"; do umount "$m" 2>/dev/null && rmdir "$m" 2>/dev/null || true; done
    rm -rf "$WORK"
}
trap cleanup EXIT

# ---------------------------------------------------------------- tools
# name | repo | files to install (asset:dest-dir) | build command | build output dir
want() { [[ $ONLY == all || $ONLY == "$1" ]]; }
TOOLS=()
want partmgr && TOOLS+=(partmgr)
want rgb && TOOLS+=(rgb)
repo_of()  { case $1 in partmgr) echo opencore-partmgr ;; rgb) echo opencore-l5p-rgb ;; esac; }
files_of() { case $1 in partmgr) echo "PartMgr.efi:Tools" ;; rgb) echo "L5pRgbDxe.efi:Drivers L5pRgbSetup.efi:Tools" ;; esac; }
build_of() { case $1 in partmgr) echo "make|.|gnu-efi (pacman -S gnu-efi)" ;; rgb) echo "make all|build|clang + lld (pacman -S clang lld)" ;; esac; }

# ---------------------------------------------------------------- find the OpenCore ESP
ESP_GUID=c12a7328-f81f-11d2-ba4b-00a0c93ec93b
has_oc() { [[ -f $1/EFI/OC/OpenCore.efi && -f $1/EFI/OC/config.plist ]]; }

mount_part() {   # mount_part /dev/xxx -> prints mount point (existing or new)
    local dev=$1 mp
    mp=$(findmnt -nro TARGET -S "$dev" 2>/dev/null | head -n1 || true)
    if [[ -n $mp ]]; then echo "$mp"; return; fi
    mp=$(mktemp -d /tmp/octools-esp.XXXXXX)
    if mount -t vfat "$dev" "$mp" 2>/dev/null; then MOUNTED_BY_US+=("$mp"); echo "$mp"; else rmdir "$mp"; return 1; fi
}

find_esp() {
    if [[ -n $ESP_ARG ]]; then
        local mp=$ESP_ARG
        [[ -b $ESP_ARG ]] && { mp=$(mount_part "$ESP_ARG") || die "couldn't mount $ESP_ARG"; }
        has_oc "$mp" || die "$ESP_ARG has no EFI/OC/OpenCore.efi + config.plist"
        ESP=$mp; ESP_DEV=$(findmnt -nro SOURCE -T "$mp" || echo "$mp"); return
    fi
    local cands=() devs=() dev ptype mp
    while read -r dev ptype; do
        [[ ${ptype,,} == "$ESP_GUID" ]] || continue
        mp=$(mount_part "$dev") || { warn "couldn't mount $dev, skipped"; continue; }
        has_oc "$mp" && { cands+=("$mp"); devs+=("$dev"); }
    done < <(lsblk -rnpo PATH,PARTTYPE 2>/dev/null)
    # Also accept an OpenCore folder on a mounted vfat that isn't typed as ESP (USB sticks made with MBR, ...).
    for mp in /boot /efi /boot/efi; do
        if has_oc "$mp"; then
            dev=$(findmnt -nro SOURCE -T "$mp")
            [[ " ${devs[*]} " == *" $dev "* ]] || { cands+=("$mp"); devs+=("$dev"); }
        fi
    done
    ((${#cands[@]})) || die "no EFI partition with EFI/OC/OpenCore.efi found (use --esp PATH)"
    local i=0
    if ((${#cands[@]} > 1)); then
        info "More than one OpenCore ESP:"
        for i in "${!cands[@]}"; do
            printf '   %d) %s  (%s, %s)\n' $((i + 1)) "${devs[i]}" "$(lsblk -dno MODEL "$(lsblk -dnpo PKNAME "${devs[i]}" 2>/dev/null)" 2>/dev/null | xargs)" "$(lsblk -dno SIZE "${devs[i]}" 2>/dev/null | xargs)"
        done
        ((YES)) && die "pick one with --esp"
        read -rp "   Which one? [1-${#cands[@]}] " i
        [[ $i =~ ^[0-9]+$ ]] && ((i >= 1 && i <= ${#cands[@]})) || die "no ESP chosen"
        i=$((i - 1))
    fi
    ESP=${cands[i]} ESP_DEV=${devs[i]}
}

# ---------------------------------------------------------------- GitHub
gh_api() {
    local auth=()
    [[ -n ${GITHUB_TOKEN:-} ]] && auth=(-H "Authorization: Bearer $GITHUB_TOKEN")
    curl -fsSL --retry 3 -H 'Accept: application/vnd.github+json' "${auth[@]}" "https://api.github.com/$1"
}
json_get() {  # json_get FILE tag | json_get FILE url NAME
    if [[ -n $PY ]]; then
        "$PY" -I - "$@" <<'EOF'
import json, sys
d = json.load(open(sys.argv[1]))
if sys.argv[2] == "tag": print(d.get("tag_name", ""))
else:
    for a in d.get("assets", []):
        if a["name"] == sys.argv[3]: print(a["browser_download_url"])
EOF
    elif [[ $2 == tag ]]; then
        grep -o '"tag_name": *"[^"]*"' "$1" | head -n1 | sed 's/.*"\([^"]*\)"$/\1/' || true
    else
        grep -o '"browser_download_url": *"[^"]*/'"$3"'"' "$1" | head -n1 | sed 's/.*"\(http[^"]*\)"$/\1/' || true
    fi
}

# fetch TOOL -> fills $WORK/TOOL/ with the .efi files, sets VER_<tool>
fetch() {
    local t=$1 repo dir rel tag f asset url
    repo=$(repo_of "$t"); dir=$WORK/$t; mkdir -p "$dir"; rel=$dir/release.json
    info "$repo: checking GitHub"
    if gh_api "repos/$OWNER/$repo/releases/latest" >"$rel" 2>/dev/null && tag=$(json_get "$rel" tag) && [[ -n $tag ]]; then
        for f in $(files_of "$t"); do
            asset=${f%%:*}
            url=$(json_get "$rel" url "$asset")
            [[ -n $url ]] || die "$repo $tag has no $asset asset"
            curl -fsSL --retry 3 -o "$dir/$asset" "$url" || die "download of $asset failed"
        done
        url=$(json_get "$rel" url SHA256SUMS)
        [[ $t == partmgr ]] && { u2=$(json_get "$rel" url tools-entry.plist); [[ -n $u2 ]] && curl -fsSL -o "$dir/tools-entry.plist" "$u2" || true; }
        if [[ -n $url ]]; then
            curl -fsSL -o "$dir/SHA256SUMS" "$url" || die "download of SHA256SUMS failed"
            for f in $(files_of "$t"); do
                asset=${f%%:*}
                (cd "$dir" && grep -E "  \*?$asset\$" SHA256SUMS | sha256sum -c --quiet -) || die "$asset: checksum mismatch, not installing"
            done
            ok "$tag downloaded, checksums match"
        else
            ok "$tag downloaded (release has no SHA256SUMS to check)"
        fi
        eval "VER_$t=\$tag"
        return
    fi
    # No release.
    if ((!BUILD)); then
        warn "$repo has no published release yet."
        warn "Publish one (push a v* tag), or re-run with --build to build it from the main branch."
        return 1
    fi
    IFS='|' read -r cmd out needs <<<"$(build_of "$t")"
    command -v make >/dev/null || die "--build needs make"
    info "$repo: no release, building main (needs $needs)"
    curl -fsSL --retry 3 -o "$dir/src.tar.gz" "https://codeload.github.com/$OWNER/$repo/tar.gz/refs/heads/main" || die "download of the source failed"
    mkdir -p "$dir/src" && tar -xzf "$dir/src.tar.gz" -C "$dir/src" --strip-components=1
    # Build as the invoking user, not root, when run with sudo.
    local as=()
    [[ -n ${SUDO_USER:-} ]] && { chown -R "$SUDO_USER" "$dir/src"; as=(sudo -u "$SUDO_USER"); }
    (cd "$dir/src" && "${as[@]}" $cmd) >"$dir/build.log" 2>&1 || die "build failed, see the log: $(tail -n5 "$dir/build.log")"
    for f in $(files_of "$t"); do cp "$dir/src/$out/${f%%:*}" "$dir/"; done
    [[ $t == partmgr && -f $dir/src/tools-entry.plist ]] && cp "$dir/src/tools-entry.plist" "$dir/"
    eval "VER_$t=main@\$(date +%Y-%m-%d)"
    ok "built from main"
}

# ---------------------------------------------------------------- config.plist
# One Python helper does add and remove. It edits the plist in place with plistlib, keeping key order.
plist_edit() {   # plist_edit add|remove CONFIG TOOLS...
    "$PY" -I - "$@" <<'EOF'
import plistlib, sys, os
mode, cfg, tools = sys.argv[1], sys.argv[2], sys.argv[3:]
dry = os.environ.get("DRY") == "1"
with open(cfg, "rb") as f:
    pl = plistlib.load(f)

def tool(name, path, comment, realpath):
    return {"Arguments": "", "Auxiliary": False, "Comment": comment, "Enabled": True, "Flavour": "Auto",
            "FullNvramAccess": False, "Name": name, "Path": path, "RealPath": realpath, "TextMode": True}

entries = {   # tool -> list of (section, entry)
    "partmgr": [("Tools", tool("Partition Manager", "PartMgr.efi", "Partition Manager (github.com/Howarddj/opencore-partmgr)", True))],
    "rgb": [("Drivers", {"Arguments": "", "Comment": "Legion keyboard RGB (github.com/Howarddj/opencore-l5p-rgb)",
                         "Enabled": True, "LoadEarly": False, "Path": "L5pRgbDxe.efi"}),
            ("Tools", tool("Keyboard RGB", "L5pRgbSetup.efi", "Keyboard lighting (github.com/Howarddj/opencore-l5p-rgb)", False))],
}
# Use the release's own tools-entry.plist for PartMgr when there is one.
te = os.environ.get("PARTMGR_ENTRY")
if te and os.path.isfile(te):
    try:
        with open(te, "rb") as f:
            entries["partmgr"][0] = ("Tools", plistlib.load(f))
    except Exception:
        pass

misc_tools = pl.setdefault("Misc", {}).setdefault("Tools", [])
drivers = pl.setdefault("UEFI", {}).setdefault("Drivers", [])

def path_of(e):
    p = e if isinstance(e, str) else e.get("Path", "")
    return p.split("/")[-1].split("\\")[-1].lower()  # older configs may hold "Drivers/x.efi"-style or "#x.efi"

changed = False
for t in tools:
    for section, entry in entries[t]:
        arr = misc_tools if section == "Tools" else drivers
        want = entry["Path"].lower()
        hits = [e for e in arr if path_of(e).lstrip("#") == want]
        where = "Misc -> Tools" if section == "Tools" else "UEFI -> Drivers"
        if mode == "add":
            if hits:
                h = hits[0]
                on = h.get("Enabled", True) if isinstance(h, dict) else not h.startswith("#")
                print(f"  = {where}: {entry['Path']} already there" + ("" if on else " (disabled, left as you set it)"))
                continue
            # Very old configs list drivers as plain strings.
            arr.append(entry["Path"] if section == "Drivers" and arr and all(isinstance(e, str) for e in arr) else entry)
            print(f"  + {where}: added {entry['Path']}")
            changed = True
        else:
            for h in hits:
                arr.remove(h); changed = True
                print(f"  - {where}: removed {entry['Path']}")

if mode == "add" and "rgb" in tools:
    wf = pl.get("NVRAM", {}).get("WriteFlash")
    if wf is False:
        print("  ! NVRAM -> WriteFlash is false: colours saved from Keyboard RGB won't survive a reboot. Set it to true.")

if changed and not dry:
    tmp = cfg + ".octools-tmp"
    with open(tmp, "wb") as f:
        plistlib.dump(pl, f, sort_keys=False)
    with open(tmp, "rb") as f:
        plistlib.load(f)   # re-read before replacing
    os.replace(tmp, cfg)
print("CHANGED" if changed else "UNCHANGED")
EOF
}

# ---------------------------------------------------------------- main
find_esp
OC=$ESP/EFI/OC
info "OpenCore ESP: $ESP_DEV mounted at $ESP"

if ((!YES && !DRY)); then
    if ((REMOVE)); then q="Remove ${TOOLS[*]} from this ESP?"; else q="Install/update ${TOOLS[*]} on this ESP?"; fi
    read -rp "   $q [Y/n] " a; [[ -z $a || $a =~ ^[Yy] ]] || exit 0
fi

STAMP=$(date +%Y%m%d-%H%M%S)
backup_config() {
    [[ -n ${BACKED_UP:-} ]] && return
    run cp -p "$OC/config.plist" "$OC/config.plist.bak-$STAMP"
    ok "config.plist backed up to config.plist.bak-$STAMP"
    BACKED_UP=1
}

edit_config() {   # edit_config add|remove TOOLS...
    if ((NO_CONFIG)); then return; fi
    if [[ -z $PY ]]; then
        warn "python3 isn't installed, so config.plist wasn't edited. Add the entries by hand (see each repo's README)."
        return
    fi
    # First a dry pass to see whether anything changes, so a backup is only made when needed.
    local out
    out=$(DRY=1 PARTMGR_ENTRY=$WORK/partmgr/tools-entry.plist plist_edit "$1" "$OC/config.plist" "${@:2}") || die "couldn't read config.plist (is it valid?)"
    if [[ $out == *CHANGED && $out != *UNCHANGED ]]; then
        ((DRY)) || backup_config
        out=$(DRY=$DRY PARTMGR_ENTRY=$WORK/partmgr/tools-entry.plist plist_edit "$1" "$OC/config.plist" "${@:2}") || die "config.plist edit failed (backup: config.plist.bak-$STAMP)"
    fi
    printf '%s\n' "$out" | grep -v -e '^CHANGED$' -e '^UNCHANGED$' || true
}

if ((REMOVE)); then
    for t in "${TOOLS[@]}"; do
        for f in $(files_of "$t"); do
            p=$OC/${f#*:}/${f%%:*}
            [[ -f $p ]] && { run rm -f "$p"; ok "removed ${f#*:}/${f%%:*}"; }
        done
    done
    edit_config remove "${TOOLS[@]}"
    run sync
    info "Done."
    exit 0
fi

GOT=()
for t in "${TOOLS[@]}"; do
    if fetch "$t"; then GOT+=("$t"); fi
done
((${#GOT[@]})) || die "nothing to install"

# Room check: FAT ESPs are often small.
need=0
for t in "${GOT[@]}"; do for f in $(files_of "$t"); do need=$((need + $(stat -c %s "$WORK/$t/${f%%:*}"))); done; done
free=$(($(df -PB1 "$ESP" | awk 'NR==2{print $4}')))
((free > need + 65536)) || die "not enough space on the ESP ($free bytes free, $need needed)"

info "Installing to $OC"
for t in "${GOT[@]}"; do
    v=VER_$t
    for f in $(files_of "$t"); do
        asset=${f%%:*} sub=${f#*:}
        dest=$OC/$sub/$asset
        run mkdir -p "$OC/$sub"
        if [[ -f $dest ]] && cmp -s "$WORK/$t/$asset" "$dest"; then
            ok "$sub/$asset is already ${!v}"
        else
            [[ -f $dest ]] && what=updated || what=installed
            run cp "$WORK/$t/$asset" "$dest.new" && run mv -f "$dest.new" "$dest"
            ok "$sub/$asset $what (${!v})"
        fi
    done
done

edit_config add "${GOT[@]}"
run sync
info "Done. Reboot and pick the new entries in the OpenCore picker."
