$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$packagingGuards = Join-Path $projectRoot 'packaging\PackagingGuards.psm1'
Import-Module -Name $packagingGuards -Force
$iscc = Get-Command 'ISCC.exe' -ErrorAction SilentlyContinue
if (-not $iscc) {
    throw 'Inno Setup 6 is required to build the installer. Install it, then ensure ISCC.exe is on PATH.'
}
$standalone = Join-Path $projectRoot 'deployment\SCARAStudio.dist\SCARAStudio.exe'
if (-not (Test-Path -LiteralPath $standalone -PathType Leaf)) {
    throw "Standalone build is missing: $standalone. Run build_windows.ps1 first."
}
$installerScript = Join-Path $projectRoot 'packaging\SCARAStudio.iss'
$expectedInstaller = Join-Path $projectRoot 'deployment\SCARAStudio-Setup-0.1.107.exe'
if (Test-Path -LiteralPath $expectedInstaller) {
    throw "Refusing to overwrite existing installer: $expectedInstaller. Review it and bump the version or move it aside before rebuilding."
}
& $iscc $installerScript
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup failed with exit code $LASTEXITCODE."
}
Assert-InstallerArtifact -ExpectedInstaller $expectedInstaller
Write-Host "Installer created and verified: $expectedInstaller"
