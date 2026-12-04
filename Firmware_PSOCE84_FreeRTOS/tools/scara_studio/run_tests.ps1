param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$PytestArgs,
    [string[]]$TestFiles,
    [switch]$Offline
)

$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$python = Join-Path $projectRoot 'tmp\scara_studio_venv\Scripts\python.exe'
$tempRoot = Join-Path $projectRoot 'tmp'

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "SCARA Studio project venv not found: $python"
}
if (-not (Test-Path -LiteralPath $tempRoot -PathType Container)) {
    New-Item -ItemType Directory -Path $tempRoot | Out-Null
}

# pytest clears --basetemp before use. A unique, workspace-local path avoids
# the sandbox-managed Windows Temp ACL failure and never reuses user data.
$baseTemp = Join-Path $tempRoot ('pytest_scara_' + [guid]::NewGuid().ToString('N'))
if (Test-Path -LiteralPath $baseTemp) {
    throw "Refusing to reuse existing pytest basetemp: $baseTemp"
}

$env:QT_QPA_PLATFORM = 'offscreen'
$testsRoot = (Resolve-Path (Join-Path $PSScriptRoot 'tests')).Path
$testTargets = @($testsRoot)
if ($TestFiles.Count -gt 0) {
    $testTargets = @(foreach ($testFile in $TestFiles) {
        $resolvedTest = (Resolve-Path -LiteralPath (Join-Path $testsRoot $testFile)).Path
        if (-not $resolvedTest.StartsWith($testsRoot + '\', [StringComparison]::OrdinalIgnoreCase) -or
            -not (Test-Path -LiteralPath $resolvedTest -PathType Leaf) -or
            [IO.Path]::GetExtension($resolvedTest) -ne '.py') {
            throw "Focused test must be a Python file inside $testsRoot`: $resolvedTest"
        }
        $resolvedTest
    })
}
Push-Location $projectRoot
try {
    if ($Offline) {
        & $python (Join-Path $testsRoot 'offline_pytest.py') @testTargets --basetemp $baseTemp @PytestArgs
    } else {
        & $python -m pytest @testTargets --basetemp $baseTemp @PytestArgs
    }
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
