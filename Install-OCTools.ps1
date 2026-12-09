<#
.SYNOPSIS
  Install or update Howarddj's OpenCore EFI tools on the OpenCore EFI partition (Windows).

.DESCRIPTION
  opencore-partmgr  -> EFI\OC\Tools\PartMgr.efi        + Misc -> Tools entry
  opencore-l5p-rgb  -> EFI\OC\Drivers\L5pRgbDxe.efi    + UEFI -> Drivers entry
                       EFI\OC\Tools\L5pRgbSetup.efi    + Misc -> Tools entry

  Pulls the latest GitHub release of each tool, checks SHA256SUMS when the release has one, finds the EFI partition
  that holds EFI\OC\OpenCore.efi (giving it a drive letter for the run), copies the files and adds the config.plist
  entries if they're missing. config.plist is backed up first. Re-run it any time to update.

.EXAMPLE
  .\Install-OCTools.ps1                 # both tools
  .\Install-OCTools.ps1 -Only partmgr   # just the partition manager
  .\Install-OCTools.ps1 -Remove         # uninstall
  .\Install-OCTools.ps1 -Esp S:\        # an ESP that already has a drive letter
#>
[CmdletBinding()]
param(
    [ValidateSet('all', 'partmgr', 'rgb')] [string]$Only = 'all',
    [string]$Esp,
    [switch]$NoConfig,
    [switch]$Remove,
    [switch]$DryRun,
    [switch]$Yes
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # Invoke-WebRequest is very slow with the progress bar on
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$Owner = 'Howarddj'
$EspGuid = '{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}'

function Info($m) { Write-Host ":: $m" -ForegroundColor Cyan }
function Ok($m)   { Write-Host "  + $m" -ForegroundColor Green }
function Warn($m) { Write-Host "  ! $m" -ForegroundColor Yellow }
function Die($m)  { Write-Host "error: $m" -ForegroundColor Red; throw $m }

# ---------------------------------------------------------------- admin
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    Info 'Restarting as administrator (needed to open the EFI partition)...'
    $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-NoExit', '-File', "`"$PSCommandPath`"", '-Only', $Only)
    if ($Esp) { $argList += @('-Esp', "`"$Esp`"") }
    foreach ($s in 'NoConfig', 'Remove', 'DryRun', 'Yes') { if ((Get-Variable $s).Value) { $argList += "-$s" } }
    $exe = (Get-Process -Id $PID).Path
    Start-Process $exe -Verb RunAs -ArgumentList $argList
    return
}

$Tools = @{
    partmgr = @{ Repo = 'opencore-partmgr'; Files = @(@{ Asset = 'PartMgr.efi'; Dir = 'Tools' }) }
    rgb     = @{ Repo = 'opencore-l5p-rgb'; Files = @(@{ Asset = 'L5pRgbDxe.efi'; Dir = 'Drivers' }, @{ Asset = 'L5pRgbSetup.efi'; Dir = 'Tools' }) }
}
$Selected = if ($Only -eq 'all') { @('partmgr', 'rgb') } else { @($Only) }

$Work = Join-Path ([IO.Path]::GetTempPath()) ("octools-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Work | Out-Null
$Assigned = @()   # drive letters this script gave to ESPs, removed at the end

function Remove-Letters {
    foreach ($a in $script:Assigned) {
        try { Remove-PartitionAccessPath -DiskNumber $a.Disk -PartitionNumber $a.Part -AccessPath "$($a.Letter):\" -ErrorAction Stop }
        catch { "select disk $($a.Disk)`nselect partition $($a.Part)`nremove letter=$($a.Letter) noerr`n" | diskpart | Out-Null }
    }
    $script:Assigned = @()
}

# ---------------------------------------------------------------- find the OpenCore ESP
function Test-OC($root) { (Test-Path -LiteralPath (Join-Path $root 'EFI\OC\OpenCore.efi')) -and (Test-Path -LiteralPath (Join-Path $root 'EFI\OC\config.plist')) }

function Get-FreeLetter {
    $used = (Get-PSDrive -PSProvider FileSystem).Name + (Get-Volume | Where-Object DriveLetter | ForEach-Object { [string]$_.DriveLetter })
    foreach ($l in 'S', 'T', 'U', 'V', 'W', 'Q', 'P', 'O', 'N', 'M', 'L', 'K', 'J') { if ($used -notcontains $l) { return $l } }
    Die 'no free drive letter'
}

function Mount-Esp($p) {
    if ($p.DriveLetter -and [char]$p.DriveLetter -ne [char]0) { return "$($p.DriveLetter):\" }
    $l = Get-FreeLetter
    # Windows won't give an ESP a letter through Add-PartitionAccessPath on every build; diskpart always can.
    "select disk $($p.DiskNumber)`nselect partition $($p.PartitionNumber)`nassign letter=$l noerr`n" | diskpart | Out-Null
    for ($i = 0; $i -lt 20 -and -not (Test-Path "$($l):\"); $i++) { Start-Sleep -Milliseconds 250 }
    if (-not (Test-Path "$($l):\")) { return $null }
    $script:Assigned += @{ Disk = $p.DiskNumber; Part = $p.PartitionNumber; Letter = $l }
    return "$($l):\"
}

function Find-Esp {
    if ($Esp) {
        if (-not (Test-OC $Esp)) { Die "$Esp has no EFI\OC\OpenCore.efi + config.plist" }
        return @{ Root = $Esp; Label = $Esp }
    }
    $found = @()
    foreach ($p in Get-Partition | Where-Object { $_.GptType -eq $EspGuid }) {
        $root = Mount-Esp $p
        if (-not $root) { Warn "couldn't open disk $($p.DiskNumber) partition $($p.PartitionNumber), skipped"; continue }
        $disk = Get-Disk -Number $p.DiskNumber
        $label = "disk $($p.DiskNumber) ($($disk.FriendlyName)), partition $($p.PartitionNumber), $([math]::Round($p.Size / 1MB)) MB"
        if (Test-OC $root) { $found += @{ Root = $root; Label = $label; Disk = $p.DiskNumber; Part = $p.PartitionNumber } }
    }
    # MBR USB sticks: an EFI\OC folder on any FAT volume with a letter.
    foreach ($v in Get-Volume | Where-Object { $_.DriveLetter -and $_.FileSystem -match 'FAT' }) {
        $root = "$($v.DriveLetter):\"
        if ((Test-OC $root) -and -not ($found | Where-Object { $_.Root -eq $root })) { $found += @{ Root = $root; Label = "$root ($($v.FileSystemLabel))" } }
    }
    if ($found.Count -eq 0) { Remove-Letters; Die 'no EFI partition with EFI\OC\OpenCore.efi found (use -Esp X:\)' }
    $pick = $found[0]
    if ($found.Count -gt 1) {
        Info 'More than one OpenCore ESP:'
        for ($i = 0; $i -lt $found.Count; $i++) { Write-Host ("   {0}) {1}" -f ($i + 1), $found[$i].Label) }
        if ($Yes) { Remove-Letters; Die 'pick one with -Esp' }
        $n = Read-Host "   Which one? [1-$($found.Count)]"
        if (-not ($n -as [int]) -or [int]$n -lt 1 -or [int]$n -gt $found.Count) { Remove-Letters; Die 'no ESP chosen' }
        $pick = $found[[int]$n - 1]
    }
    # Drop the letters of the ESPs we aren't using.
    $keep = $script:Assigned | Where-Object { "$($_.Letter):\" -eq $pick.Root }
    $script:Assigned = @($script:Assigned | Where-Object { "$($_.Letter):\" -ne $pick.Root })
    Remove-Letters
    $script:Assigned = @($keep | Where-Object { $_ })
    return $pick
}

# ---------------------------------------------------------------- GitHub
function Invoke-GH($path) {
    $h = @{ Accept = 'application/vnd.github+json'; 'User-Agent' = 'octools-installer' }
    if ($env:GITHUB_TOKEN) { $h.Authorization = "Bearer $env:GITHUB_TOKEN" }
    Invoke-RestMethod -Uri "https://api.github.com/$path" -Headers $h -UseBasicParsing
}
function Get-File($url, $out) {
    Invoke-WebRequest -Uri $url -OutFile $out -UseBasicParsing -Headers @{ 'User-Agent' = 'octools-installer' }
}

function Get-Tool($t) {
    $tool = $Tools[$t]; $dir = Join-Path $Work $t
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
    Info "$($tool.Repo): checking GitHub"
    try { $rel = Invoke-GH "repos/$Owner/$($tool.Repo)/releases/latest" }
    catch {
        $code = try { [int]$_.Exception.Response.StatusCode } catch { 0 }
        if ($code -eq 404) { Warn "$($tool.Repo) has no published release yet (push a v* tag to publish one). Skipped." }
        else { Warn "couldn't reach GitHub for $($tool.Repo): $($_.Exception.Message). Skipped." }
        return $false
    }
    foreach ($f in $tool.Files) {
        $a = $rel.assets | Where-Object name -eq $f.Asset | Select-Object -First 1
        if (-not $a) { Die "$($tool.Repo) $($rel.tag_name) has no $($f.Asset) asset" }
        Get-File $a.browser_download_url (Join-Path $dir $f.Asset)
    }
    if ($t -eq 'partmgr') {
        $te = $rel.assets | Where-Object name -eq 'tools-entry.plist' | Select-Object -First 1
        if ($te) { Get-File $te.browser_download_url (Join-Path $dir 'tools-entry.plist') }
    }
    $sums = $rel.assets | Where-Object name -eq 'SHA256SUMS' | Select-Object -First 1
    if ($sums) {
        $sf = Join-Path $dir 'SHA256SUMS'; Get-File $sums.browser_download_url $sf
        foreach ($f in $tool.Files) {
            $re = "^([0-9a-fA-F]{64})\s+\*?$([regex]::Escape($f.Asset))$"
            $line = Get-Content $sf | Where-Object { $_ -match $re } | Select-Object -First 1
            if (-not ($line -and $line -match $re)) { Die "$($f.Asset) isn't listed in SHA256SUMS" }
            $expect = $Matches[1]
            $got = (Get-FileHash (Join-Path $dir $f.Asset) -Algorithm SHA256).Hash
            if ($got -ne $expect) { Die "$($f.Asset): checksum mismatch, not installing" }
        }
        Ok "$($rel.tag_name) downloaded, checksums match"
    } else {
        Ok "$($rel.tag_name) downloaded (release has no SHA256SUMS to check)"
    }
    $tool.Version = $rel.tag_name
    return $true
}

# ---------------------------------------------------------------- config.plist (plain XML DOM, formatting kept)
function New-PlistDict($doc, [System.Collections.Specialized.OrderedDictionary]$map) {
    $d = $doc.CreateElement('dict')
    foreach ($k in $map.Keys) {
        $ke = $doc.CreateElement('key'); $ke.InnerText = $k; [void]$d.AppendChild($ke)
        $v = $map[$k]
        if ($v -is [bool]) { $ve = $doc.CreateElement($(if ($v) { 'true' } else { 'false' })) }
        else { $ve = $doc.CreateElement('string'); $ve.InnerText = [string]$v; $ve.IsEmpty = $false }
        [void]$d.AppendChild($ve)
    }
    return $d
}
function Get-DictValue($dict, $key) {
    $kids = @($dict.ChildNodes | Where-Object { $_.NodeType -eq 'Element' })
    for ($i = 0; $i -lt $kids.Count - 1; $i++) { if ($kids[$i].Name -eq 'key' -and $kids[$i].InnerText -eq $key) { return $kids[$i + 1] } }
    return $null
}
function Get-OrAdd($doc, $dict, $key, $type) {
    $v = Get-DictValue $dict $key
    if ($v) { return $v }
    $ke = $doc.CreateElement('key'); $ke.InnerText = $key; [void]$dict.AppendChild($ke)
    $ve = $doc.CreateElement($type); [void]$dict.AppendChild($ve); return $ve
}
function Get-EntryPath($node) {
    $p = if ($node.Name -eq 'string') { $node.InnerText } else { $v = Get-DictValue $node 'Path'; if ($v) { $v.InnerText } else { '' } }
    return ($p -split '[\\/]')[-1].TrimStart('#').ToLower()
}
# Append a child to an array, copying the indentation used by its existing entries.
function Add-ArrayItem($arr, $item) {
    $indent = "`n`t`t`t"
    $ws = $arr.ChildNodes | Where-Object { $_.NodeType -eq 'Whitespace' -or $_.NodeType -eq 'SignificantWhitespace' } | Select-Object -First 1
    if ($ws) { $indent = $ws.Value } elseif ($arr.PreviousSibling -and $arr.PreviousSibling.NodeType -match 'Whitespace') { $indent = $arr.PreviousSibling.Value + "`t" }
    $closing = $arr.LastChild
    if (-not ($closing -and $closing.NodeType -match 'Whitespace')) { $closing = $null }
    [void]$arr.InsertBefore($arr.OwnerDocument.CreateWhitespace($indent), $closing)
    [void]$arr.InsertBefore($item, $closing)
    if (-not $closing) { [void]$arr.AppendChild($arr.OwnerDocument.CreateWhitespace($indent.Substring(0, [math]::Max(1, $indent.Length - 1)))) }
    # Indent the new dict's own children one level deeper.
    if ($item.Name -eq 'dict') {
        foreach ($c in @($item.ChildNodes)) { [void]$item.InsertBefore($item.OwnerDocument.CreateWhitespace($indent + "`t"), $c) }
        [void]$item.AppendChild($item.OwnerDocument.CreateWhitespace($indent))
    }
}

function Edit-Config($mode, $tools, $ocDir) {
    if ($NoConfig) { return }
    $cfg = Join-Path $ocDir 'config.plist'
    $doc = New-Object System.Xml.XmlDocument
    $doc.PreserveWhitespace = $true
    $doc.XmlResolver = $null
    $rs = New-Object System.Xml.XmlReaderSettings
    $rs.DtdProcessing = 'Parse'; $rs.XmlResolver = $null   # keeps the DOCTYPE, never fetches it
    $r = [System.Xml.XmlReader]::Create($cfg, $rs); try { $doc.Load($r) } finally { $r.Close() }
    $root = $doc.DocumentElement.SelectSingleNode('dict')
    if (-not $root) { Die 'config.plist has no top-level <dict>' }
    $misc = Get-OrAdd $doc $root 'Misc' 'dict'; $mtools = Get-OrAdd $doc $misc 'Tools' 'array'
    $uefi = Get-OrAdd $doc $root 'UEFI' 'dict'; $drivers = Get-OrAdd $doc $uefi 'Drivers' 'array'

    function ToolEntry($name, $path, $comment, $realpath) {
        [ordered]@{ Arguments = ''; Auxiliary = $false; Comment = $comment; Enabled = $true; Flavour = 'Auto'
            FullNvramAccess = $false; Name = $name; Path = $path; RealPath = $realpath; TextMode = $true }
    }
    $entries = @{
        partmgr = @(@{ Sec = 'Tools'; Map = (ToolEntry 'Partition Manager' 'PartMgr.efi' 'Partition Manager (github.com/Howarddj/opencore-partmgr)' $true) })
        rgb     = @(
            @{ Sec = 'Drivers'; Map = [ordered]@{ Arguments = ''; Comment = 'Legion keyboard RGB (github.com/Howarddj/opencore-l5p-rgb)'; Enabled = $true; LoadEarly = $false; Path = 'L5pRgbDxe.efi' } },
            @{ Sec = 'Tools'; Map = (ToolEntry 'Keyboard RGB' 'L5pRgbSetup.efi' 'Keyboard lighting (github.com/Howarddj/opencore-l5p-rgb)' $false) })
    }
    $changed = $false
    foreach ($t in $tools) {
        foreach ($e in $entries[$t]) {
            $arr = if ($e.Sec -eq 'Tools') { $mtools } else { $drivers }
            $where = if ($e.Sec -eq 'Tools') { 'Misc -> Tools' } else { 'UEFI -> Drivers' }
            $want = $e.Map.Path.ToLower()
            $hits = @($arr.ChildNodes | Where-Object { $_.NodeType -eq 'Element' -and (Get-EntryPath $_) -eq $want })
            if ($mode -eq 'add') {
                if ($hits.Count) { Write-Host "  = ${where}: $($e.Map.Path) already there"; continue }
                $elems = @($arr.ChildNodes | Where-Object NodeType -eq 'Element')
                if ($e.Sec -eq 'Drivers' -and $elems.Count -and -not ($elems | Where-Object Name -ne 'string')) {
                    $item = $doc.CreateElement('string'); $item.InnerText = $e.Map.Path   # very old string-style Drivers
                } else { $item = New-PlistDict $doc $e.Map }
                Add-ArrayItem $arr $item
                Write-Host "  + ${where}: added $($e.Map.Path)" -ForegroundColor Green
                $changed = $true
            } else {
                foreach ($h in $hits) {
                    if ($h.PreviousSibling -and $h.PreviousSibling.NodeType -match 'Whitespace') { [void]$arr.RemoveChild($h.PreviousSibling) }
                    [void]$arr.RemoveChild($h); $changed = $true
                    Write-Host "  - ${where}: removed $($e.Map.Path)"
                }
            }
        }
    }
    if ($mode -eq 'add' -and $tools -contains 'rgb') {
        $nv = Get-DictValue $root 'NVRAM'
        if ($nv) { $wf = Get-DictValue $nv 'WriteFlash'; if ($wf -and $wf.Name -eq 'false') { Warn "NVRAM -> WriteFlash is false: colours saved from Keyboard RGB won't survive a reboot. Set it to true." } }
    }
    if (-not $changed -or $DryRun) { return }
    $bak = "$cfg.bak-$(Get-Date -Format yyyyMMdd-HHmmss)"
    Copy-Item -LiteralPath $cfg -Destination $bak
    Ok "config.plist backed up to $(Split-Path -Leaf $bak)"
    $ws = New-Object System.Xml.XmlWriterSettings
    $ws.Encoding = New-Object System.Text.UTF8Encoding($false)
    $ws.NewLineChars = "`n"; $ws.NewLineHandling = 'None'
    $tmp = "$cfg.octools-tmp"
    $ms = New-Object System.IO.MemoryStream
    $w = [System.Xml.XmlWriter]::Create($ms, $ws); try { $doc.Save($w) } finally { $w.Close() }
    $text = [System.Text.Encoding]::UTF8.GetString($ms.ToArray())
    # .NET writes <true />; write <true/> like Apple's tools, ProperTree and OpenCore's samples do.
    $text = [regex]::Replace($text, '<(true|false|dict|array|string|data|integer) />', '<$1/>')
    $text = $text -replace '^<\?xml version="1.0" encoding="utf-8"\?>', '<?xml version="1.0" encoding="UTF-8"?>'
    [System.IO.File]::WriteAllText($tmp, $text, (New-Object System.Text.UTF8Encoding($false)))
    # Re-read before replacing, so a broken write never replaces a working config.
    $chk = New-Object System.Xml.XmlDocument; $chk.XmlResolver = $null
    $r = [System.Xml.XmlReader]::Create($tmp, $rs); try { $chk.Load($r) } finally { $r.Close() }
    Move-Item -LiteralPath $tmp -Destination $cfg -Force
}

# ---------------------------------------------------------------- main
try {
    $pick = Find-Esp
    $oc = Join-Path $pick.Root 'EFI\OC'
    Info "OpenCore ESP: $($pick.Label)"
    if (-not $Yes -and -not $DryRun) {
        $q = if ($Remove) { "Remove $($Selected -join ' + ') from this ESP?" } else { "Install/update $($Selected -join ' + ') on this ESP?" }
        $a = Read-Host "   $q [Y/n]"
        if ($a -and $a -notmatch '^[Yy]') { return }
    }

    if ($Remove) {
        foreach ($t in $Selected) {
            foreach ($f in $Tools[$t].Files) {
                $p = Join-Path $oc "$($f.Dir)\$($f.Asset)"
                if (Test-Path -LiteralPath $p) { if (-not $DryRun) { Remove-Item -LiteralPath $p -Force }; Ok "removed $($f.Dir)\$($f.Asset)" }
            }
        }
        Edit-Config 'remove' $Selected $oc
        Info 'Done.'
        return
    }

    $got = @($Selected | Where-Object { Get-Tool $_ })
    if (-not $got.Count) { Die 'nothing to install' }

    $need = 0; foreach ($t in $got) { foreach ($f in $Tools[$t].Files) { $need += (Get-Item (Join-Path $Work "$t\$($f.Asset)")).Length } }
    $free = (New-Object System.IO.DriveInfo($pick.Root)).AvailableFreeSpace
    if ($free -lt $need + 65536) { Die "not enough space on the ESP ($free bytes free, $need needed)" }

    Info "Installing to $oc"
    foreach ($t in $got) {
        foreach ($f in $Tools[$t].Files) {
            $src = Join-Path $Work "$t\$($f.Asset)"
            $destDir = Join-Path $oc $f.Dir; $dest = Join-Path $destDir $f.Asset
            if ((Test-Path -LiteralPath $dest) -and (Get-FileHash $dest).Hash -eq (Get-FileHash $src).Hash) {
                Ok "$($f.Dir)\$($f.Asset) is already $($Tools[$t].Version)"; continue
            }
            $what = if (Test-Path -LiteralPath $dest) { 'updated' } else { 'installed' }
            if (-not $DryRun) {
                New-Item -ItemType Directory -Path $destDir -Force | Out-Null
                Copy-Item -LiteralPath $src -Destination "$dest.new" -Force
                Move-Item -LiteralPath "$dest.new" -Destination $dest -Force
            }
            Ok "$($f.Dir)\$($f.Asset) $what ($($Tools[$t].Version))"
        }
    }
    Edit-Config 'add' $got $oc
    Info 'Done. Reboot and pick the new entries in the OpenCore picker.'
}
finally {
    Remove-Letters
    Remove-Item -LiteralPath $Work -Recurse -Force -ErrorAction SilentlyContinue
}
