# Package a built Windows release without installer or changes to the original Tokei.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$ReleaseDirectory,
    [Parameter(Mandatory=$true)][string]$Destination
)
$ErrorActionPreference = "Stop"
$windows = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$repo = (Resolve-Path -LiteralPath (Join-Path $windows "..")).Path
$release = (Resolve-Path -LiteralPath $ReleaseDirectory).Path
$output = [System.IO.Path]::GetFullPath($Destination)
if (Test-Path -LiteralPath $output) {
    throw "Choose a new output directory to avoid merging different releases: $output"
}
$collector = Join-Path $output "collector"
$runtime = Join-Path $release "python"
if (!(Test-Path -LiteralPath (Join-Path $runtime "python.exe"))) { throw "Missing embedded Python" }
New-Item -ItemType Directory -Path $collector -Force | Out-Null
Copy-Item -LiteralPath (Join-Path $release "tokei.exe") -Destination (Join-Path $output "QuotaLens.exe")
if (Test-Path -LiteralPath (Join-Path $release "WebView2Loader.dll")) {
    Copy-Item -LiteralPath (Join-Path $release "WebView2Loader.dll") -Destination $output
}
foreach ($name in @("usage.30s.py","pricing.json","pricing_overrides.json")) {
    Copy-Item -LiteralPath (Join-Path $repo $name) -Destination $collector
}
foreach ($name in @("account_usage.py","account_antigravity.py","account_identity.py","quota_clients.py","quota_store.py","quota_codex_profiles.py","quota_codex_cli.py","quota_agy_cli.py","quota_agy_grant.py","quota_agy_json.py","quota_local.py","quota_local_agy.py","quota_cockpit.py","quota_cockpit_usage.py","quota_cockpit_points.py","quota_cockpit_codex.py","quota_cockpit_agy.py","quota_cockpit_cache.py","quota_timeline.py","quota_poll.py","quota_signup.py","quota_json.py","quota_oauth.py","quota_connect.py","token_series.py","token_owners.py","usage_audit.py")) {
    Copy-Item -LiteralPath (Join-Path $windows $name) -Destination $collector
}
foreach ($name in @("model_versions.py", "model_versions_codex.py", "model_versions_agy.py", "model_reports.py")) {
    Copy-Item -LiteralPath (Join-Path $windows $name) -Destination $collector
}
Copy-Item -LiteralPath (Join-Path $windows "native_bridge.py") -Destination (Join-Path $collector "windows_native.py")
# Skip only development artifacts from the bundled wheels. Keep both zstandard
# backends, all Python and native code, headers, licenses and package metadata.
$developmentFiles = @(
    'Lib/site-packages/bin/cffi-gen-src.exe',
    'Lib/site-packages/cryptography/py.typed',
    'Lib/site-packages/zstandard/py.typed',
    'Lib/site-packages/zstandard/__init__.pyi'
)
foreach ($file in Get-ChildItem -LiteralPath $runtime -File -Recurse) {
    $relative = $file.FullName.Substring($runtime.Length + 1).Replace('\', '/')
    if ($file.Extension -eq ".pyc" -or $relative -match '(^|/)__pycache__/') { continue }
    if ($relative -in $developmentFiles -or
        $relative -match '^Lib/site-packages/cryptography/hazmat/bindings/_rust/(openssl/)?[a-z0-9_]+\.pyi$') { continue }
    $dest = Join-Path (Join-Path $output "python") $relative
    [System.IO.Directory]::CreateDirectory([System.IO.Path]::GetDirectoryName($dest)) | Out-Null
    Copy-Item -LiteralPath $file.FullName -Destination $dest
}
Copy-Item -LiteralPath (Join-Path $windows "ACCOUNTS.md") -Destination (Join-Path $output "README.md")
Copy-Item -LiteralPath (Join-Path $windows "OPENAI-ICON-LICENSE.txt") -Destination $output
foreach ($name in @("LICENSE", "THIRD_PARTY_NOTICES.md")) {
    Copy-Item -LiteralPath (Join-Path $repo $name) -Destination $output
}
& (Join-Path $runtime "python.exe") -I -B (Join-Path $PSScriptRoot "collect-notices.py") (Join-Path $output "THIRD_PARTY_LICENSES.txt")
if ($LASTEXITCODE) { throw "Could not collect third-party notices" }
Copy-Item -LiteralPath (Join-Path $windows "accounts-example.csv") -Destination $output
& (Join-Path $output "python\python.exe") -I -B -c "import sqlite3, zstandard, ssl, cryptography; from cryptography.hazmat.primitives.ciphers.aead import AESGCM; print('Runtime OK', sqlite3.sqlite_version)"
if ($LASTEXITCODE) { throw "Invalid embedded runtime" }
Write-Output $output
