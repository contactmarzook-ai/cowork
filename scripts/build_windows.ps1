<#
.SYNOPSIS
  One-command build of the Star Desk Windows installer (SPEC §11.5).

.DESCRIPTION
  1. Checks prerequisites (Python 3.11, Node 20+)
  2. Creates backend\.venv and installs pinned dependencies + PyInstaller
  3. Runs the backend test suite (skip with -SkipTests)
  4. Downloads + SHA-256-verifies the llama.cpp Windows release into resources\bin (if missing)
  5. Downloads the offline embedding model into resources\embeddings (v1.6 semantic search, if missing)
  6. Builds the PyInstaller --onedir backend and runs its --self-test
  6. Builds the Electron/React frontend and packages the NSIS installer with electron-builder
  Output: release\StarDesk-Setup-<version>.exe and release\win-unpacked\ (portable folder)

.EXAMPLE
  .\scripts\build_windows.ps1
  .\scripts\build_windows.ps1 -Variant vulkan -BundleModel D:\models\qwen2.5-3b-instruct-q4_k_m.gguf
#>
[CmdletBinding()]
param(
  [ValidateSet("cpu", "vulkan")] [string] $Variant = "cpu",
  [string] $LlamaTag = "latest",        # e.g. b6890 to pin a llama.cpp release
  [string] $BundleModel = "",           # optional .gguf baked into the installer
  [switch] $SkipTests,
  [switch] $ForceLlama,                 # re-download llama.cpp even if present
  [string] $EmbedModel = "BAAI/bge-small-en-v1.5",  # v1.6 semantic search model, bundled in resources\embeddings
  [switch] $Sign                        # code-sign (needs CSC_LINK / CSC_KEY_PASSWORD env vars)
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..")
$Backend = Join-Path $Root "backend"
$Frontend = Join-Path $Root "frontend"
$Bin = Join-Path $Root "resources\bin"
$ModelsRes = Join-Path $Root "resources\models"

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Fail($msg) { Write-Host "ERROR: $msg" -ForegroundColor Red; exit 1 }
function Run($exe, [string[]]$argv) {
  & $exe @argv
  if ($LASTEXITCODE -ne 0) { Fail "$exe $($argv -join ' ') failed with exit code $LASTEXITCODE" }
}

# ---------------------------------------------------------------- prerequisites
Step "Checking prerequisites"
$py = $null
foreach ($cand in @(@("py", "-3.11"), @("python"))) {
  try {
    $v = & $cand[0] @($cand[1..9] + @("-c", "import sys;print('%d.%d'%sys.version_info[:2])")) 2>$null
    if ($v -eq "3.11") { $py = $cand; break }
  } catch {}
}
if (-not $py) { Fail "Python 3.11 is required (https://www.python.org/downloads/release/python-3119/)" }
$nodeVer = (& node --version) 2>$null
if (-not $nodeVer -or [int]($nodeVer.TrimStart("v").Split(".")[0]) -lt 20) { Fail "Node.js 20+ is required" }
Write-Host "Python: $($py -join ' ')  Node: $nodeVer"

# ---------------------------------------------------------------- backend venv
Step "Setting up backend virtual environment"
$venvPy = Join-Path $Backend ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) { Run $py[0] (@($py[1..9]) + @("-m", "venv", (Join-Path $Backend ".venv"))) }
Run $venvPy @("-m", "pip", "install", "--disable-pip-version-check", "-q", "--upgrade", "pip")
Run $venvPy @("-m", "pip", "install", "--disable-pip-version-check", "-q", "-r", (Join-Path $Backend "requirements-dev.txt"))

if (-not $SkipTests) {
  Step "Running backend tests"
  Push-Location $Backend
  try { Run $venvPy @("-m", "pytest", "-q") } finally { Pop-Location }
}

# ---------------------------------------------------------------- llama.cpp
Step "Preparing llama.cpp ($Variant)"
New-Item -ItemType Directory -Force -Path $Bin | Out-Null
$llamaExe = Join-Path $Bin "llama-server.exe"
if ($ForceLlama -or -not (Test-Path $llamaExe)) {
  $headers = @{ "User-Agent" = "cowork-desktop-build" }
  if ($env:GITHUB_TOKEN) { $headers["Authorization"] = "Bearer $env:GITHUB_TOKEN" }
  $pattern = "bin-win-$Variant-x64\.zip$"
  if ($LlamaTag -eq "latest") {
    # Not every release carries Windows binaries (e.g. package-only tags): take the newest one that does.
    $rels = Invoke-RestMethod -Uri "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=40" -Headers $headers
    $rel = $null
    foreach ($r in @($rels | ForEach-Object { $_ })) {   # Invoke-RestMethod may return the array as one object
      if ($r.draft) { continue }
      if (@($r.assets | Where-Object { $_.name -match $pattern }).Count -gt 0) { $rel = $r; break }
    }
    if (-not $rel) {
      foreach ($r in @($rels | ForEach-Object { $_ }) | Select-Object -First 5) { Write-Host "  $($r.tag_name): $((@($r.assets.name) | Select-Object -First 8) -join ', ')" }
      Fail "No recent llama.cpp release has a win-$Variant-x64 asset"
    }
  } else {
    $rel = Invoke-RestMethod -Uri "https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/$LlamaTag" -Headers $headers
  }
  $asset = $rel.assets | Where-Object { $_.name -match $pattern } | Select-Object -First 1
  if (-not $asset) { Fail "No win-$Variant-x64 asset in llama.cpp release $($rel.tag_name). Assets: $(($rel.assets.name) -join ', ')" }
  $zip = Join-Path $env:TEMP $asset.name
  Write-Host "Downloading $($asset.name) ($([math]::Round($asset.size/1MB,1)) MB) from release $($rel.tag_name)"
  Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $zip -Headers $headers
  if ($asset.digest -and $asset.digest.StartsWith("sha256:")) {
    $expected = $asset.digest.Substring(7).ToLower()
    $actual = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
    if ($expected -ne $actual) { Fail "SHA-256 mismatch for $($asset.name): expected $expected got $actual" }
    Write-Host "SHA-256 verified: $actual"
  } else {
    Write-Warning "Release asset has no published digest; recorded hash: $((Get-FileHash $zip -Algorithm SHA256).Hash)"
  }
  $tmp = Join-Path $env:TEMP ("llama-" + [guid]::NewGuid())
  Expand-Archive -Path $zip -DestinationPath $tmp -Force
  Get-ChildItem $Bin -Exclude ".gitkeep", "README.md" | Remove-Item -Recurse -Force
  Get-ChildItem $tmp -Recurse -Include "llama-server.exe", "*.dll" | Copy-Item -Destination $Bin -Force
  $lic = Get-ChildItem $tmp -Recurse -Filter "LICENSE*" | Select-Object -First 1
  if ($lic) { Copy-Item $lic.FullName (Join-Path $Bin "LICENSE-llama.cpp.txt") }
  Set-Content -Path (Join-Path $Bin "VERSION.txt") -Value "llama.cpp $($rel.tag_name) win-$Variant-x64"
  Remove-Item $tmp -Recurse -Force; Remove-Item $zip -Force
}
if (-not (Test-Path $llamaExe)) { Fail "llama-server.exe missing in $Bin" }
& $llamaExe --version 2>&1 | Select-Object -First 3 | ForEach-Object { Write-Host "  $_" }

# ---------------------------------------------------------------- optional bundled model
New-Item -ItemType Directory -Force -Path $ModelsRes | Out-Null
Get-ChildItem $ModelsRes -Filter *.gguf | Remove-Item -Force
if ($BundleModel) {
  if (-not (Test-Path $BundleModel)) { Fail "Model not found: $BundleModel" }
  Step "Bundling model $(Split-Path $BundleModel -Leaf) into the installer"
  Copy-Item $BundleModel $ModelsRes
}

# ---------------------------------------------------------------- v1.6 embedding model (offline semantic search)
$Embed = Join-Path $Root "resources\embeddings"
Step "Preparing the offline embedding model ($EmbedModel)"
if (-not (Get-ChildItem $Embed -Recurse -Filter *.onnx -ErrorAction SilentlyContinue)) {
  New-Item -ItemType Directory -Force -Path $Embed | Out-Null
  # one-time download at BUILD time; the app itself never downloads (local_files_only)
  Run $venvPy @("-c", "from fastembed import TextEmbedding as T; T(r'$EmbedModel', cache_dir=r'$Embed')")
}
$onnx = Get-ChildItem $Embed -Recurse -Filter *.onnx | Select-Object -First 1
if (-not $onnx) { Fail "Embedding model missing in $Embed" }
Write-Host ("  {0} ({1:N0} MB)" -f $onnx.FullName, ($onnx.Length / 1MB))

# ---------------------------------------------------------------- PyInstaller backend
Step "Building backend sidecar (PyInstaller --onedir)"
Push-Location $Backend
try {
  Run $venvPy @("-m", "PyInstaller", "backend.spec", "--noconfirm", "--clean", "--log-level", "WARN")
  $backendExe = Join-Path $Backend "dist\cowork-backend\cowork-backend.exe"
  if (-not (Test-Path $backendExe)) { Fail "PyInstaller output missing: $backendExe" }
  Step "Backend self-test (frozen bundle: OCR models, Excel, PDF, pywin32, embedding model)"
  $env:COWORK_RESOURCES_DIR = Join-Path $Root "resources"
  $env:STARDESK_REQUIRE_EMBED_MODEL = "1"
  try { Run $backendExe @("--self-test") } finally {
    Remove-Item Env:COWORK_RESOURCES_DIR -ErrorAction SilentlyContinue
    Remove-Item Env:STARDESK_REQUIRE_EMBED_MODEL -ErrorAction SilentlyContinue
  }
} finally { Pop-Location }

# ---------------------------------------------------------------- Electron frontend + installer
Step "Building Electron frontend"
Push-Location $Frontend
try {
  Run "npm" @("ci", "--no-audit", "--no-fund")
  Run "npm" @("test")
  Run "npm" @("run", "build")
  Step "Packaging NSIS installer (electron-builder)"
  if (-not $Sign) { $env:CSC_IDENTITY_AUTO_DISCOVERY = "false" }
  Run "npx" @("electron-builder", "--win", "--x64", "--config", "electron-builder.yml", "--publish", "never")
} finally { Pop-Location }

# ---------------------------------------------------------------- summary
Step "Done"
$release = Join-Path $Root "release"
Get-ChildItem $release -Filter "*.exe" | ForEach-Object {
  $h = (Get-FileHash $_.FullName -Algorithm SHA256).Hash
  Write-Host ("{0}  {1:N0} MB  SHA256 {2}" -f $_.Name, ($_.Length / 1MB), $h) -ForegroundColor Green
}
Write-Host "Portable folder: $(Join-Path $release 'win-unpacked')"
