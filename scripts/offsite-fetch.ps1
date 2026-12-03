param([string]$Base = "$env:LOCALAPPDATA\BestbooksBackup")
$ErrorActionPreference = 'Stop'
if (-not [System.IO.Path]::IsPathRooted($Base)) { throw 'Backup directory must be absolute' }
$Base = [System.IO.Path]::GetFullPath($Base).TrimEnd('\')
$key = Join-Path $Base 'ssh\id_ed25519'
$knownHosts = Join-Path $Base 'ssh\known_hosts'
$partial = Join-Path $Base 'transfer.tmp'
$unpack = Join-Path $Base 'incoming'
New-Item -ItemType Directory -Force -Path $Base | Out-Null
function Assert-SafeDirectory([string]$Path, [string]$Expected) {
    $actual = [System.IO.Path]::GetFullPath($Path).TrimEnd('\')
    if (-not [string]::Equals($actual, $Expected, [System.StringComparison]::OrdinalIgnoreCase)) { throw 'Unexpected directory target' }
    if (Test-Path -LiteralPath $actual) {
        $item = Get-Item -LiteralPath $actual -Force
        if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -or
            -not [string]::Equals((Resolve-Path -LiteralPath $actual).Path.TrimEnd('\'), $Expected, [System.StringComparison]::OrdinalIgnoreCase)) { throw 'Unsafe directory link' }
        if (Get-ChildItem -LiteralPath $actual -Force -Recurse | Where-Object { $_.Attributes -band [System.IO.FileAttributes]::ReparsePoint }) { throw 'Unsafe nested link' }
    }
}
function Get-OffsiteRetentionCandidates([System.IO.DirectoryInfo[]]$Items, [string]$ActiveName, [DateTime]$NowUtc) {
    # Keep one newest snapshot in each of 48 half-hour, 7 day, 4 week and 6
    # month buckets, plus the active snapshot and newest known snapshot.
    $valid = @()
    foreach ($item in $Items) {
        if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { continue }
        if ($item.Name -notmatch '^auto-(\d{8}T\d{6}Z)-[A-Za-z0-9]+$') { continue }
        $stamp = [DateTime]::MinValue
        $styles = [System.Globalization.DateTimeStyles]::AssumeUniversal -bor [System.Globalization.DateTimeStyles]::AdjustToUniversal
        if (-not [DateTime]::TryParseExact($Matches[1], "yyyyMMdd'T'HHmmss'Z'", [System.Globalization.CultureInfo]::InvariantCulture, $styles, [ref]$stamp)) { continue }
        # A future clock or unexpected directory is never a reason to delete it.
        if ($stamp -gt $NowUtc.AddMinutes(5)) { continue }
        $valid += [PSCustomObject]@{ Item=$item; Stamp=$stamp }
    }
    $valid = @($valid | Sort-Object -Property Stamp -Descending)
    $keep = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    [void]$keep.Add($ActiveName)
    if ($valid.Count) { [void]$keep.Add($valid[0].Item.Name) }
    $half = @{}; $days = @{}; $weeks = @{}; $months = @{}
    foreach ($entry in $valid) {
        $date = $entry.Stamp
        $halfKey = $date.ToString('yyyyMMddHH') + [string][Math]::Floor($date.Minute / 30)
        $dayKey = $date.ToString('yyyyMMdd')
        $monday = $date.Date.AddDays(-(([int]$date.DayOfWeek + 6) % 7))
        $weekKey = $monday.ToString('yyyyMMdd')
        $monthKey = $date.ToString('yyyyMM')
        foreach ($bucket in @(@($half,$halfKey,48), @($days,$dayKey,7), @($weeks,$weekKey,4), @($months,$monthKey,6))) {
            $seen=$bucket[0]; $key=$bucket[1]; $limit=$bucket[2]
            if (-not $seen.ContainsKey($key) -and $seen.Count -lt $limit) { $seen[$key]=$true; [void]$keep.Add($entry.Item.Name) }
        }
    }
    return @($valid | Where-Object { -not $keep.Contains($_.Item.Name) } | ForEach-Object { $_.Item })
}
function Assert-VerifiedSnapshot([string]$Directory) {
    $manifest=Join-Path $Directory 'SHA256SUMS'
    $required=@('database.pgdump.age','blobs.tar.gz.age','manifest.json.age')
    $seen=[System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::Ordinal)
    foreach ($line in Get-Content -LiteralPath $manifest) {
        if ($line -notmatch '^([a-f0-9]{64})\s+\*?([A-Za-z0-9.\-]+)$') { throw 'Invalid stored snapshot manifest' }
        $expectedHash=$Matches[1];$name=$Matches[2]
        if ($name -notin $required -or -not $seen.Add($name)) { throw 'Unexpected stored snapshot member' }
        $actual=(Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $Directory $name)).Hash.ToLowerInvariant()
        if ($actual -ne $expectedHash) { throw 'Stored active snapshot checksum mismatch' }
    }
    if ($seen.Count -ne $required.Count) { throw 'Incomplete stored snapshot manifest' }
}
function Invoke-OffsiteRetention([string]$Snapshots, [string]$ActiveName, [DateTime]$NowUtc) {
    $root=[System.IO.Path]::GetFullPath($Snapshots).TrimEnd('\')
    Assert-SafeDirectory $root $root
    if ($ActiveName -notmatch '^auto-\d{8}T\d{6}Z-[A-Za-z0-9]+$') { throw 'Invalid active snapshot name' }
    $active=Join-Path $root $ActiveName
    Assert-SafeDirectory $active (Join-Path $root $ActiveName)
    Assert-VerifiedSnapshot $active
    $items=@(Get-ChildItem -LiteralPath $root -Directory -Force)
    $remove=@(Get-OffsiteRetentionCandidates $items $ActiveName $NowUtc)
    # Validate every target before the first deletion, then check it again.
    foreach ($item in $remove) { Assert-SafeDirectory $item.FullName (Join-Path $root $item.Name) }
    foreach ($item in $remove) {
        if ($item.Name -eq $ActiveName) { throw 'Refusing to delete active snapshot' }
        Assert-SafeDirectory $item.FullName (Join-Path $root $item.Name)
        Remove-Item -LiteralPath $item.FullName -Recurse -Force
    }
    return $remove.Count
}
Assert-SafeDirectory $Base $Base
$lockPath=Join-Path $Base 'transfer.lock'
if ((Test-Path -LiteralPath $lockPath) -and ((Get-Item -LiteralPath $lockPath -Force).Attributes -band [System.IO.FileAttributes]::ReparsePoint)) { throw 'Unsafe lock file' }
$lock=[System.IO.File]::Open($lockPath,[System.IO.FileMode]::OpenOrCreate,[System.IO.FileAccess]::ReadWrite,[System.IO.FileShare]::None)
try {
Assert-SafeDirectory $unpack (Join-Path $Base 'incoming')
if (Test-Path -LiteralPath $unpack) { Remove-Item -LiteralPath $unpack -Recurse -Force }
New-Item -ItemType Directory -Path $unpack | Out-Null
try {
    $start = [System.Diagnostics.ProcessStartInfo]::new()
    $start.FileName = 'ssh.exe'
    $start.UseShellExecute = $false
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.Arguments = '-i "' + $key + '" -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile="' + $knownHosts + '" root@132.243.234.163 fetch'
    $process = [System.Diagnostics.Process]::Start($start)
    $out = [System.IO.File]::Create($partial)
    try { $process.StandardOutput.BaseStream.CopyTo($out) } finally { $out.Dispose() }
    $errorText = $process.StandardError.ReadToEnd()
    $process.WaitForExit()
    if ($process.ExitCode -ne 0) { throw "Offsite transfer failed: $errorText" }
    $members = @(& tar.exe -tf $partial)
    if ($LASTEXITCODE -ne 0 -or $members.Count -lt 2) { throw 'Invalid transfer archive' }
    foreach ($member in $members) {
        if ($member -notmatch '^(auto-[A-Za-z0-9-]+(/(database\.pgdump\.age|blobs\.tar\.gz\.age|manifest\.json(\.age)?|SHA256SUMS|app-version))?/?|runtime\.env\.age)$') { throw 'Unexpected transfer archive path' }
    }
    $details = @(& tar.exe -tvf $partial)
    if ($LASTEXITCODE -ne 0 -or ($details | Where-Object { $_ -notmatch '^[-d]' })) { throw 'Archive contains an unsafe member type' }
    & tar.exe -xf $partial -C $unpack
    if ($LASTEXITCODE -ne 0) { throw 'Archive extraction failed' }
    $snapshot = @(Get-ChildItem -LiteralPath $unpack -Directory)
    if ($snapshot.Count -ne 1) { throw 'Expected exactly one snapshot' }
    foreach ($line in Get-Content -LiteralPath (Join-Path $snapshot[0].FullName 'SHA256SUMS')) {
        if ($line -notmatch '^([a-f0-9]{64})\s+\*?([A-Za-z0-9.\-]+)$') { throw 'Invalid checksum manifest' }
        $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $snapshot[0].FullName $Matches[2])).Hash.ToLowerInvariant()
        if ($actual -ne $Matches[1]) { throw 'Offsite checksum mismatch' }
    }
    $snapshots = Join-Path $Base 'snapshots'
    Assert-SafeDirectory $snapshots (Join-Path $Base 'snapshots')
    New-Item -ItemType Directory -Force -Path $snapshots | Out-Null
    $destination = Join-Path $snapshots $snapshot[0].Name
    Assert-SafeDirectory $snapshot[0].FullName (Join-Path $unpack $snapshot[0].Name)
    Assert-SafeDirectory $destination (Join-Path $snapshots $snapshot[0].Name)
    if (-not (Test-Path -LiteralPath $destination)) { Move-Item -LiteralPath $snapshot[0].FullName -Destination $destination }
    Assert-VerifiedSnapshot $destination
    Copy-Item -LiteralPath (Join-Path $unpack 'runtime.env.age') -Destination (Join-Path $Base 'runtime.env.age') -Force
    $retention='completed';$removed=0
    try { $removed=Invoke-OffsiteRetention $snapshots $snapshot[0].Name ([DateTime]::UtcNow) }
    catch { $retention='failed'; Write-Warning 'Retention failed; previously verified backup is retained.' }
    @{ status='completed'; timestamp=[DateTime]::UtcNow.ToString('o'); snapshot=$snapshot[0].Name; retention=$retention; removed=$removed } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $Base 'status.json') -Encoding UTF8
} finally {
    if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Force }
    Assert-SafeDirectory $unpack (Join-Path $Base 'incoming')
    if (Test-Path -LiteralPath $unpack) { Remove-Item -LiteralPath $unpack -Recurse -Force }
}
} finally { $lock.Dispose() }
