param([string]$Base = "$env:LOCALAPPDATA\BestbooksBackup")
$ErrorActionPreference = 'Stop'
if (-not [System.IO.Path]::IsPathRooted($Base)) { throw 'Backup directory must be absolute' }
$Base = [System.IO.Path]::GetFullPath($Base).TrimEnd('\')
$source = Join-Path $Base 'backup-age.key'
$directory = Join-Path $Base 'recovery'
$destination = Join-Path $directory 'age-key.dpapi'
New-Item -ItemType Directory -Force -Path $directory | Out-Null
foreach ($dir in @($Base, $directory)) {
    $resolved = (Resolve-Path -LiteralPath $dir).Path.TrimEnd('\')
    if (-not [string]::Equals($resolved, $dir, [System.StringComparison]::OrdinalIgnoreCase) -or ((Get-Item -LiteralPath $dir -Force).Attributes -band [System.IO.FileAttributes]::ReparsePoint)) { throw 'Unsafe recovery directory' }
}
Add-Type -AssemblyName System.Security
$entropy = [System.Text.Encoding]::UTF8.GetBytes('BookFactory backup key v1')
$original = [System.IO.File]::ReadAllBytes($source)
$protected = [System.Security.Cryptography.ProtectedData]::Protect($original, $entropy, [System.Security.Cryptography.DataProtectionScope]::CurrentUser)
$candidate = Join-Path $directory 'age-key.dpapi.tmp'
[System.IO.File]::WriteAllBytes($candidate, $protected)
$roundTrip = [System.Security.Cryptography.ProtectedData]::Unprotect([System.IO.File]::ReadAllBytes($candidate), $entropy, [System.Security.Cryptography.DataProtectionScope]::CurrentUser)
$sha = [System.Security.Cryptography.SHA256]::Create()
try {
    if ([Convert]::ToBase64String($sha.ComputeHash($original)) -ne [Convert]::ToBase64String($sha.ComputeHash($roundTrip))) { throw 'Protected backup key did not round-trip' }
} finally { $sha.Dispose() }
Move-Item -LiteralPath $candidate -Destination $destination -Force
Write-Output 'Backup key protected for the current Windows user and verified'
