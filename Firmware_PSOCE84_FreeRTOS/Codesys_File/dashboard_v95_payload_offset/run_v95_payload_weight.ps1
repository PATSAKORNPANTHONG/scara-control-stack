$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$candidateDir = $PSScriptRoot
$codesysExe = "C:\Program Files\CODESYS 3.5.19.20\CODESYS\Common\CODESYS.exe"
$profileName = "CODESYS V3.5 SP19 Patch 2"
$builder = Join-Path $candidateDir "build_v95_payload_weight.py"
$testScript = Join-Path $candidateDir "test_v95_payload_weight.py"
$baselineDir = Join-Path (Split-Path $candidateDir -Parent) "dashboard_v94_gripper_compatibility_20261126"
$baselineProject = Join-Path $baselineDir "PSOC_E84_SCARA_v94_GripperCompatibility_candidate.project"
$baselineReport = Join-Path $baselineDir "v86_emergency_build_report.txt"
$baselineNative = Join-Path $baselineDir "v86_emergency_postverify_device.native"
$outputProject = Join-Path $candidateDir "PSOC_E84_SCARA_v95_PayloadWeight_candidate.project"
$outputNative = Join-Path $candidateDir "v95_payload_weight_postverify_device.native"
$freshNative = Join-Path $candidateDir "v95_payload_weight_source_device.native"
$report = Join-Path $candidateDir "v95_payload_weight_build_report.txt"
$attemptStamp = Get-Date -Format "yyyyMMdd_HHmmss_fff"
$stdout = Join-Path $candidateDir ("codesys_v95_payload_weight_" + $attemptStamp + "_stdout.txt")
$stderr = Join-Path $candidateDir ("codesys_v95_payload_weight_" + $attemptStamp + "_stderr.txt")

foreach ($requiredPath in @($codesysExe, $builder, $testScript, $baselineProject, $baselineReport, $baselineNative)) {
    if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) {
        throw "Required offline input is missing: $requiredPath"
    }
}
$baselineReportText = [System.IO.File]::ReadAllText($baselineReport)
foreach ($marker in @(
    "V86_EMERGENCY_DURABLE_STOP_COALESCE_BUILD_AND_REOPEN_PASS=TRUE",
    "REOPEN_SOURCE_SYMBOL_AND_CRITICAL_MAPPING_CHECKS_PASS=TRUE",
    "SOURCE_PROJECT_UNCHANGED=TRUE",
    "TARGET_OPERATIONS=NONE"
)) {
    if (-not $baselineReportText.Contains($marker)) {
        throw "Verified v94 baseline report lacks marker: $marker"
    }
}
$nativeHashMatch = [regex]::Match($baselineReportText, "(?m)^POSTVERIFY_NATIVE_SHA256=([0-9a-fA-F]{64})\r?$")
if (-not $nativeHashMatch.Success) { throw "v94 report has no post-reopen native hash" }
$baselineNativeHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $baselineNative).Hash.ToLower()
if ($baselineNativeHash -ne $nativeHashMatch.Groups[1].Value.ToLower()) {
    throw "v94 post-reopen native export differs from its report"
}

$reservedOutputs = @($freshNative, $outputProject, $outputNative, $report, $stdout, $stderr)
$existingOutputs = @($reservedOutputs | Where-Object { Test-Path -LiteralPath $_ })
if ($existingOutputs.Count -gt 0) {
    throw "Refusing to overwrite existing output(s): $($existingOutputs -join '; ')"
}
$ideProcesses = @(Get-Process -Name "CODESYS" -ErrorAction SilentlyContinue)
if ($ideProcesses.Count -gt 0) {
    $details = $ideProcesses | ForEach-Object { "PID=$($_.Id) Title=$($_.MainWindowTitle)" }
    throw "CODESYS is already active; no process was stopped: $($details -join '; ')"
}

Write-Output "Running focused payload frame/offset checks."
& python $testScript
if ($LASTEXITCODE -ne 0) { throw "Focused payload weight tests failed with exit code $LASTEXITCODE" }

$baselineProjectHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $baselineProject).Hash.ToLower()
$arguments = '--profile="' + $profileName + '" --runscript="' + $builder + '" --noUI --enablescripttracing'
Write-Output "V95_PAYLOAD_WEIGHT_PREFLIGHT_PASS baseline_sha256=$baselineProjectHash ide_processes=0"
Write-Output "OFFLINE_ONLY=TRUE; no PLC login, download, Modbus session, flash, or target operation."
$process = Start-Process -FilePath $codesysExe -ArgumentList $arguments -RedirectStandardOutput $stdout -RedirectStandardError $stderr -PassThru -Wait -WindowStyle Hidden
Write-Output "CODESYS offline ScriptEngine exit code: $($process.ExitCode)"

$remainingIde = @(Get-Process -Name "CODESYS" -ErrorAction SilentlyContinue)
if ($remainingIde.Count -gt 0) {
    $details = $remainingIde | ForEach-Object { "PID=$($_.Id) Title=$($_.MainWindowTitle)" }
    throw "CODESYS remains active after the build; it was not stopped: $($details -join '; ')"
}
if (-not (Test-Path -LiteralPath $report -PathType Leaf)) {
    throw "ScriptEngine produced no report; inspect logs and do not retry blindly"
}
$reportText = [System.IO.File]::ReadAllText($report)
$baselineProjectHashAfter = (Get-FileHash -Algorithm SHA256 -LiteralPath $baselineProject).Hash.ToLower()
$requiredMarkers = @(
    "Compile complete -- 0 errors, 0 warnings",
    "Additional code checks complete -- 0 errors",
    "INITIAL_BUILD_PASS=TRUE",
    "ACCESS_BUILD_PASS=TRUE",
    "OPENED_V94_SOURCES_SYMBOLS_AND_MAPS_MATCH_REPORT=TRUE",
    "ONLY_PLC_PRG_AND_NEW_WEIGHT_GVL_SOURCE_CHANGED=TRUE",
    "WEIGHT_GVL_RW_RO_ACL_VERIFIED=TRUE",
    "REOPEN_SYMBOL_TYPES_AND_ACCESS_PASS=TRUE",
    "REOPEN_CRITICAL_MAPPING_AND_MOTION_SOURCE_PASS=TRUE",
    "PAYLOADFRAME_ABI_CHANGE=NONE",
    "CONTROL_GVL_ABI_CHANGE=NONE",
    "V94_BASELINE_PROJECT_AND_NATIVE_UNCHANGED=TRUE",
    "PAYLOAD_WEIGHT_OFFSET_BUILD_AND_REOPEN_PASS=TRUE",
    "TARGET_OPERATIONS=NONE"
)
$missingMarkers = @($requiredMarkers | Where-Object { -not $reportText.Contains($_) })
if ($baselineProjectHashAfter -ne $baselineProjectHash) {
    throw "v94 source project changed during the v95 build"
}
if ($missingMarkers.Count -gt 0 -or $reportText.Contains("SCRIPT_ERROR")) {
    throw "v95 build report is incomplete; missing: $($missingMarkers -join '; '). Inspect $report and the captured logs."
}
Write-Output "PAYLOAD_WEIGHT_OFFSET_BUILD_AND_REOPEN_PASS=TRUE"
Write-Output "BUILD_REPORT=$report"
Write-Output "OUTPUT_PROJECT=$outputProject"
Write-Output "OUTPUT_NATIVE=$outputNative"
