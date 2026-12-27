# 从源码构建 Windows x64 便携版

以下命令在仓库根目录的 PowerShell 中执行。需要 Windows x64、WebView2 Runtime、Git、Node.js 24、pnpm 11、带 pip 的 Python 3.12 或更高版本，以及 Rust 工具链。使用默认 MSVC 工具链时，安装 Visual Studio 的「使用 C++ 的桌面开发」和 Windows SDK。首次准备依赖需要联网。

## 准备运行时

```powershell
python -I -B windows/scripts/prepare-runtime.py
Set-Location windows
pnpm install --frozen-lockfile --ignore-scripts
pnpm build
Set-Location ..
```

脚本固定 Python 3.12.10 x64 嵌入包和四个 wheel 的 SHA-256，在 `windows/src-tauri/python` 生成运行时。再次执行会检查已有目录。前端默认使用仓库中的图像原件，无需额外安装图像转换工具。

## 编译与打包

```powershell
Set-Location windows/src-tauri
cargo build --locked --profile portable --features tauri/custom-protocol --bin tokei
if ($LASTEXITCODE) { throw "Cargo build failed" }
$target = (cargo metadata --format-version 1 --no-deps --locked | ConvertFrom-Json).target_directory
$release = Join-Path $target 'portable'
Set-Location ../..
$version = (Get-Content windows/package.json -Raw | ConvertFrom-Json).version
$output = Join-Path $PWD "out/QuotaLens-Standalone-$version"
./windows/scripts/package-accounts.ps1 -ReleaseDirectory $release -Destination $output
& "$output/python/python.exe" -I -B windows/scripts/check-account-runtime.py "$release/python"
if ($LASTEXITCODE) { throw "Embedded runtime verification failed" }
$zip = "$output-Windows-x64.zip"
Compress-Archive -LiteralPath $output -DestinationPath $zip
Get-FileHash -LiteralPath $zip -Algorithm SHA256
```

在打包前选用不存在的输出目录。保留 Cargo 缓存和前端依赖，许可汇总脚本会离线读取它们。原生构建目标名为 `tokei`，打包步骤将可执行文件命名为 `QuotaLens.exe`。分享前检查产物中是否有本机绝对路径，需要时使用 Rust 的 `--remap-path-prefix` 重新编译。

## 本地测试

```powershell
Set-Location windows
node --test --test-concurrency=2
Set-Location ..
python -B -X utf8 -m unittest discover -s tests -p "test_*.py"
node --test tests/test_doubaowork_quota_js.cjs
```

测试使用独立临时目录及模拟数据。部分运行时检查需要先完成依赖准备。来自上游的 macOS 专用检查在此 Windows 仓库会跳过。
