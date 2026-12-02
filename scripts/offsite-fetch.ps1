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
Assert-SafeDirectory $Base $Base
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
    Copy-Item -LiteralPath (Join-Path $unpack 'runtime.env.age') -Destination (Join-Path $Base 'runtime.env.age') -Force
    @{ status='completed'; timestamp=[DateTime]::UtcNow.ToString('o'); snapshot=$snapshot[0].Name } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $Base 'status.json') -Encoding UTF8
} finally {
    if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Force }
    Assert-SafeDirectory $unpack (Join-Path $Base 'incoming')
    if (Test-Path -LiteralPath $unpack) { Remove-Item -LiteralPath $unpack -Recurse -Force }
}
