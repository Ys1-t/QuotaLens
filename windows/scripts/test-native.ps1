# On Windows-GNU the lib test binary does not inherit the GUI executable's
# common-controls manifest. Run isolated test copies next to the runtime DLL.
[CmdletBinding()]
param([switch]$Offline, [string]$WebViewLoader)

$ErrorActionPreference = 'Stop'
$native = (Resolve-Path (Join-Path $PSScriptRoot '../src-tauri')).Path
$manifest = '<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0"><dependency><dependentAssembly><assemblyIdentity type="win32" name="Microsoft.Windows.Common-Controls" version="6.0.0.0" processorArchitecture="*" publicKeyToken="6595b64144ccf1df" language="*"/></dependentAssembly></dependency></assembly>'
Push-Location -LiteralPath $native
try {
    $flags = @('test','--release','--lib','--bin','tokei','--no-run','--features','tauri/custom-protocol','--locked','--message-format=json-render-diagnostics')
    if ($Offline) { $flags += '--offline' }
    $binaries = @(& cargo.exe @flags | ForEach-Object {
        if ($_.StartsWith('{')) {
            $artifact = $_ | ConvertFrom-Json
            if ($artifact.reason -eq 'compiler-artifact' -and $artifact.profile.test -and $artifact.executable) {
                $artifact.executable
            }
        }
    })
    if ($LASTEXITCODE -ne 0 -or $binaries.Count -ne 2) { throw 'Could not build both native test binaries' }
    $target = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { Join-Path $native 'target' }
    if (-not $WebViewLoader) { $WebViewLoader = Join-Path $target 'release/WebView2Loader.dll' }
    $run = Join-Path $target ('test-ql-' + [Guid]::NewGuid().ToString('N'))
    [void][IO.Directory]::CreateDirectory($run)
    if (Test-Path -LiteralPath $WebViewLoader -PathType Leaf) {
        Copy-Item -LiteralPath $WebViewLoader -Destination (Join-Path $run 'WebView2Loader.dll')
    }
    foreach ($binary in $binaries) {
        $path = Join-Path $run ([IO.Path]::GetFileName($binary))
        [IO.File]::WriteAllText("$path.manifest", $manifest, [Text.UTF8Encoding]::new($false))
        Copy-Item -LiteralPath $binary -Destination $path
        (Get-Item -LiteralPath $path).LastWriteTime = Get-Date
        & $path --test-threads=2 | ForEach-Object { Write-Output $_ }
        if ($LASTEXITCODE -ne 0) { throw "Native tests failed with exit code $LASTEXITCODE" }
    }
} finally {
    Pop-Location
}
