param(
    [switch]$InstallBuildDependencies,
    [switch]$ReplaceExistingOutput
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot = Resolve-Path (Join-Path $projectRoot '..\..')
$python = Join-Path $repoRoot 'tmp\scara_studio_venv\Scripts\python.exe'
$requirements = Join-Path $projectRoot 'packaging-requirements.txt'
$outputDir = Join-Path $projectRoot 'deployment'
$archiveDir = Join-Path $projectRoot 'build_archives'
$buildLogDir = Join-Path $projectRoot 'build_logs'

if ((Test-Path -LiteralPath $outputDir) -and -not (Test-Path -LiteralPath $outputDir -PathType Container)) {
    throw "The deployment path exists but is not a directory: $outputDir. Move it aside before building."
}
$deploymentItems = @()
if (Test-Path -LiteralPath $outputDir -PathType Container) {
    $deploymentItems = @(Get-ChildItem -LiteralPath $outputDir -Force)
}
if ($deploymentItems.Count -gt 0 -and -not $ReplaceExistingOutput) {
    throw "Refusing to build over non-empty deployment directory: $outputDir. PySide6 pyside6-deploy removes this entire directory at build startup. Rerun with -ReplaceExistingOutput to preserve it as an archive first."
}

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "SCARA Studio virtual environment is missing: $python. Create it from requirements-lock.txt first."
}
$pysideInit = & $python -c 'import PySide6; print(PySide6.__file__)'
$pysideImportExit = $LASTEXITCODE
if ($pysideImportExit -ne 0 -or -not $pysideInit) {
    throw "pyside6-deploy is missing from the SCARA Studio virtual environment. Install the locked application requirements first."
}
$pysideInit = ([string]$pysideInit).Trim()
$pysidePackageDir = Split-Path -Parent $pysideInit
$deployScript = Join-Path (Join-Path $pysidePackageDir 'scripts') 'deploy.py'
if (-not (Test-Path -LiteralPath $deployScript -PathType Leaf)) {
    throw "pyside6-deploy is missing from the SCARA Studio virtual environment. Install the locked application requirements first."
}

$compiler = Get-Command 'cl.exe', 'clang-cl.exe' -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $compiler) {
    $vswhereCandidates = @(
        (Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'),
        (Join-Path $env:ProgramFiles 'Microsoft Visual Studio\Installer\vswhere.exe'))
    $vswhere = $vswhereCandidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
    $vcInstall = $null
    if ($vswhere) {
        $vcInstall = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath 2>$null
    }
    if ($vcInstall) {
        throw "MSVC C++ tools are installed but not available in this shell. Open a Developer PowerShell for '$vcInstall' and rerun; deployment files were not changed."
    }
    throw "No MSVC/clang-cl compiler is available. Install Visual Studio Build Tools with the C++ workload and Windows SDK, then rerun from Developer PowerShell; deployment files were not changed."
}

$nuitkaPin = Select-String -LiteralPath $requirements -Pattern '^Nuitka==([^\s;]+)$' | Select-Object -First 1
if (-not $nuitkaPin) {
    throw "The exact Nuitka version pin is missing from $requirements."
}
$expectedNuitkaVersion = $nuitkaPin.Matches[0].Groups[1].Value
$nuitkaCheck = & $python -m nuitka --version 2>$null
$nuitkaExitCode = $LASTEXITCODE
if ($nuitkaExitCode -ne 0) {
    if (-not $InstallBuildDependencies) {
        throw "Nuitka is not installed. Review $requirements, then rerun with -InstallBuildDependencies to install the pinned build dependency."
    }
    & $python -m pip install -r $requirements
    if ($LASTEXITCODE -ne 0) {
        throw 'Installing the pinned build dependency failed.'
    }
    $nuitkaCheck = & $python -m nuitka --version 2>$null
    $nuitkaExitCode = $LASTEXITCODE
    if ($nuitkaExitCode -ne 0) {
        throw 'Nuitka is still unavailable after installing the pinned build dependency.'
    }
}
$nuitkaVersionText = [string]::Join(' ', @($nuitkaCheck))
if ($nuitkaVersionText -notmatch "(?<!\d)$([regex]::Escape($expectedNuitkaVersion))(?!\d)") {
    throw "Nuitka version mismatch. Expected $expectedNuitkaVersion from $requirements; got '$nuitkaVersionText'."
}

if ($deploymentItems.Count -gt 0) {
    New-Item -ItemType Directory -Path $archiveDir -Force | Out-Null
    $backupName = 'deployment.previous_{0}_{1}_{2}' -f `
        (Get-Date -Format 'yyyyMMdd_HHmmss'), $PID, ([guid]::NewGuid().ToString('N').Substring(0, 8))
    $backupDeployment = Join-Path $archiveDir $backupName
    Move-Item -LiteralPath $outputDir -Destination $backupDeployment
    Write-Host "Existing deployment directory preserved at $backupDeployment"
}
New-Item -ItemType Directory -Path $buildLogDir -Force | Out-Null
$buildLog = Join-Path $buildLogDir "build_windows_$(Get-Date -Format 'yyyyMMdd_HHmmss').log"
$deployConfigSource = Join-Path $projectRoot 'pysidedeploy.spec'
$deployConfigName = 'pysidedeploy.build_{0}_{1}.spec' -f $PID, [guid]::NewGuid().ToString('N')
$deployConfig = Join-Path $projectRoot $deployConfigName
$deployConfigCreated = $false
$previousVirtualEnv = $env:VIRTUAL_ENV
$previousErrorActionPreference = $ErrorActionPreference
Push-Location $projectRoot
try {
    if (Test-Path -LiteralPath $deployConfig) {
        throw "Refusing to overwrite an existing disposable deploy config: $deployConfig"
    }
    Copy-Item -LiteralPath $deployConfigSource -Destination $deployConfig
    $deployConfigCreated = $true

    # Keep PySide6's environment checks consistent with the selected venv interpreter.
    $env:VIRTUAL_ENV = Split-Path -Parent (Split-Path -Parent $python)
    "SCARA Studio standalone build started: $(Get-Date -Format o)" | Set-Content -LiteralPath $buildLog -Encoding utf8
    "Python: $python" | Add-Content -LiteralPath $buildLog -Encoding utf8
    "Nuitka: $nuitkaCheck" | Add-Content -LiteralPath $buildLog -Encoding utf8
    $deployExitCode = $null
    try {
        # PowerShell 5.1 turns native stderr warnings into error records. Keep them non-terminating,
        # then rely on the native exit code below to distinguish a failed build.
        $ErrorActionPreference = 'Continue'
        & $python $deployScript 'launcher.py' "--config-file=$deployConfigName" '--mode=standalone' '--name=SCARAStudio' '--keep-deployment-files' 2>&1 |
            Tee-Object -FilePath $buildLog -Append
        $deployExitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    # pyside6-deploy 6.11 can catch a nested Nuitka RuntimeError, print a
    # nonzero `return_code`, and still exit zero. Treat its explicit failure
    # diagnostics as fatal so a partial EXE cannot pass the file-exists gate.
    $nestedDeployFailure = Select-String -LiteralPath $buildLog -Pattern '\[DEPLOY\] Exception occurred:|failed with error Command .*return_code[ =]?[1-9][0-9]*' -Quiet
    if ($deployExitCode -ne 0 -or $nestedDeployFailure) {
        throw "pyside6-deploy failed or reported a nested Nuitka failure (exit code $deployExitCode). See $buildLog."
    }
} finally {
    try {
        Pop-Location
        if ($null -eq $previousVirtualEnv) {
            Remove-Item Env:VIRTUAL_ENV -ErrorAction SilentlyContinue
        } else {
            $env:VIRTUAL_ENV = $previousVirtualEnv
        }
    } finally {
        if ($deployConfigCreated -and (Test-Path -LiteralPath $deployConfig -PathType Leaf)) {
            Remove-Item -LiteralPath $deployConfig -Force
        }
    }
}

$expectedExecutable = Join-Path $outputDir 'SCARAStudio.dist\SCARAStudio.exe'
if (-not (Test-Path -LiteralPath $expectedExecutable -PathType Leaf)) {
    throw "Build returned success but the expected standalone executable was not found at $expectedExecutable. Inspect $buildLog and the generated deployment folder."
}
Write-Host "Standalone build verified: $expectedExecutable"
Write-Host "Build log: $buildLog"
