$ErrorActionPreference='Stop'
$source=Join-Path $PSScriptRoot '..\offsite-fetch.ps1'
$tokens=$null;$errors=$null
$tree=[System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path -LiteralPath $source),[ref]$tokens,[ref]$errors)
if ($errors.Count) { throw 'Retention script did not parse' }
foreach ($name in @('Assert-SafeDirectory','Get-OffsiteRetentionCandidates','Assert-VerifiedSnapshot','Invoke-OffsiteRetention')) {
    $definition=$tree.FindAll({param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name},$true)
    if ($definition.Count -ne 1) { throw "Function $name not found" }
    Invoke-Expression $definition[0].Extent.Text
}
$tempRoot=[System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath()).TrimEnd('\')
$testRoot=Join-Path $tempRoot ('bestbooks-retention-test-'+[Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $testRoot | Out-Null
try {
    $root=Join-Path $testRoot 'snapshots';New-Item -ItemType Directory -Path $root | Out-Null
    $now=[DateTime]::SpecifyKind([DateTime]'2026-12-03T00:00:00',[DateTimeKind]::Utc)
    for($i=0;$i -lt 200;$i++){
        $time=$now.AddDays(-$i)
        New-Item -ItemType Directory -Path (Join-Path $root ('auto-'+$time.ToString('yyyyMMddTHHmmssZ')+'-fixture')) | Out-Null
    }
    $active='auto-'+$now.AddDays(-3).ToString('yyyyMMddTHHmmssZ')+'-fixture'
    $newest='auto-'+$now.ToString('yyyyMMddTHHmmssZ')+'-fixture'
    $activePath=Join-Path $root $active
    $lines=@()
    foreach($name in @('database.pgdump.age','blobs.tar.gz.age','manifest.json.age')){
        $path=Join-Path $activePath $name;Set-Content -LiteralPath $path -Value 'fixture' -NoNewline
        $lines+=(Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()+'  '+$name
    }
    Set-Content -LiteralPath (Join-Path $activePath 'SHA256SUMS') -Value $lines
    $unknown=Join-Path $root 'manual-keep';New-Item -ItemType Directory -Path $unknown | Out-Null
    $future=Join-Path $root 'auto-20991203T000000Z-future';New-Item -ItemType Directory -Path $future | Out-Null
    $deleted=Invoke-OffsiteRetention $root $active $now
    if ($deleted -le 0) { throw 'Expected old snapshots to be removed' }
    foreach($name in @($active,$newest,'manual-keep','auto-20991203T000000Z-future')){
        if (-not (Test-Path -LiteralPath (Join-Path $root $name))) { throw "Required snapshot was removed: $name" }
    }
    for($i=0;$i -lt 48;$i++){
        $name='auto-'+$now.AddDays(-$i).ToString('yyyyMMddTHHmmssZ')+'-fixture'
        if (-not (Test-Path -LiteralPath (Join-Path $root $name))) { throw 'Recent retention bucket missing' }
    }
    $remaining=@(Get-ChildItem -LiteralPath $root -Directory)
    $months=@($remaining | Where-Object Name -Match '^auto-2026' | ForEach-Object {$_.Name.Substring(5,6)} | Select-Object -Unique)
    if ($months.Count -lt 6) { throw 'Monthly retention buckets missing' }
    New-Item -ItemType Directory -Path (Join-Path $root 'auto-20200101T000000Z-stale') | Out-Null
    Set-Content -LiteralPath (Join-Path $activePath 'database.pgdump.age') -Value 'corrupted'
    $before=@(Get-ChildItem -LiteralPath $root -Directory).Count
    try { Invoke-OffsiteRetention $root $active $now | Out-Null; throw 'Corrupt active snapshot was accepted' }
    catch { if ($_.Exception.Message -eq 'Corrupt active snapshot was accepted') { throw } }
    if (@(Get-ChildItem -LiteralPath $root -Directory).Count -ne $before) { throw 'Deleted copies with unverified active snapshot' }
    Set-Content -LiteralPath (Join-Path $activePath 'database.pgdump.age') -Value 'fixture' -NoNewline
    if ($IsWindows -or $env:OS -eq 'Windows_NT') {
        $outside=Join-Path $testRoot 'outside';New-Item -ItemType Directory -Path $outside | Out-Null
        Set-Content -LiteralPath (Join-Path $outside 'sentinel') -Value 'keep'
        $link=Join-Path $root 'auto-20200102T000000Z-link'
        New-Item -ItemType Junction -Path $link -Target $outside | Out-Null
        try {
            try { Invoke-OffsiteRetention $root $active $now | Out-Null; throw 'Unsafe link was accepted' }
            catch { if ($_.Exception.Message -eq 'Unsafe link was accepted') { throw } }
            if (-not (Test-Path -LiteralPath (Join-Path $outside 'sentinel'))) { throw 'Outside target changed' }
        } finally {
            $resolvedLink=[System.IO.Path]::GetFullPath($link)
            if ($resolvedLink -ne (Join-Path $root 'auto-20200102T000000Z-link') -or
                -not ((Get-Item -LiteralPath $link -Force).Attributes -band [System.IO.FileAttributes]::ReparsePoint)) { throw 'Unsafe junction cleanup target' }
            # Delete the junction entry itself; never recurse into its target.
            [System.IO.Directory]::Delete($resolvedLink,$false)
            if (-not (Test-Path -LiteralPath (Join-Path $outside 'sentinel'))) { throw 'Junction target changed during cleanup' }
        }
    }
    Write-Output "Offsite retention: PASS; removed $deleted test snapshots, preserved active, newest, buckets and unknown paths."
} finally {
    $resolved=(Resolve-Path -LiteralPath $testRoot).Path
    if (-not $resolved.StartsWith($tempRoot+[System.IO.Path]::DirectorySeparatorChar,[System.StringComparison]::OrdinalIgnoreCase) -or
        -not ([System.IO.Path]::GetFileName($resolved) -match '^bestbooks-retention-test-[a-f0-9]{32}$')) { throw 'Unsafe test cleanup path' }
    Remove-Item -LiteralPath $resolved -Recurse -Force
}
