$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$candidateDir = $PSScriptRoot
$baselineDir = Join-Path (Split-Path $candidateDir -Parent) "dashboard_v76"
$codesysExe = "C:\Program Files\CODESYS 3.5.19.20\CODESYS\Common\CODESYS.exe"
$profileName = "CODESYS V3.5 SP19 Patch 2"
$builder = Join-Path $candidateDir "build_emergency_dashboard_v77.py"
$gvlSource = Join-Path $candidateDir "GVL_SCARA_EMERGENCY.st"
$sourceProject = Join-Path $baselineDir "PSOC_E84_SCARA_v76_StudioPayloadDecision_candidate.project"
$sourceReport = Join-Path $baselineDir "v76_studio_payload_decision_attempt3_build_report.txt"
$sourceNative = Join-Path $baselineDir "v76_studio_payload_decision_postverify_device.native"
$outputProject = Join-Path $candidateDir "PSOC_E84_SCARA_v77_EmergencyDashboard_candidate.project"
$outputNative = Join-Path $candidateDir "v77_emergency_postverify_device.native"
$freshNative = Join-Path $candidateDir "v77_emergency_source_device.native"
$report = Join-Path $candidateDir "v77_emergency_build_report.txt"
$attemptStamp = Get-Date -Format "yyyyMMdd_HHmmss_fff"
$stdout = Join-Path $candidateDir ("codesys_v77_emergency_" + $attemptStamp + "_stdout.txt")
$stderr = Join-Path $candidateDir ("codesys_v77_emergency_" + $attemptStamp + "_stderr.txt")

foreach ($requiredPath in @($codesysExe, $builder, $gvlSource, $sourceProject, $sourceReport, $sourceNative)) {
    if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) {
        throw "Required offline source/build input is missing: $requiredPath"
    }
}
$sourceReportText = [System.IO.File]::ReadAllText($sourceReport)
foreach ($marker in @(
    "V76_BUILD_AND_REOPEN_PASS=TRUE",
    "REOPEN_RELAY_SOURCE_AND_EXISTING_MAPPING_CHECKS_PASS=TRUE",
    "SOURCE_PROJECT_UNCHANGED=TRUE"
)) {
    if (-not $sourceReportText.Contains($marker)) {
        throw "v76 dashboard baseline evidence is missing marker: $marker"
    }
}
$nativeHashMatch = [regex]::Match($sourceReportText, "(?m)^POSTVERIFY_NATIVE_SHA256=([0-9a-fA-F]{64})\r?$")
if (-not $nativeHashMatch.Success) {
    throw "v76 dashboard report has no post-reopen native hash"
}
$referenceNativeHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $sourceNative).Hash.ToLower()
if ($referenceNativeHash -ne $nativeHashMatch.Groups[1].Value.ToLower()) {
    throw "v76 dashboard post-reopen native export differs from its report"
}

$reservedOutputs = @($freshNative, $outputProject, $outputNative, $report, $stdout, $stderr)
$existingOutputs = @($reservedOutputs | Where-Object { Test-Path -LiteralPath $_ })
if ($existingOutputs.Count -gt 0) {
    throw "Refusing to overwrite existing output(s): $($existingOutputs -join '; ')"
}
$ideProcesses = @(Get-Process -Name "CODESYS" -ErrorAction SilentlyContinue)
if ($ideProcesses.Count -gt 0) {
    $details = $ideProcesses | ForEach-Object {
        "PID=$($_.Id) Name=$($_.ProcessName) Title=$($_.MainWindowTitle)"
    }
    throw "CODESYS must be closed for this serialized offline build; no process was stopped: $($details -join '; ')"
}

$sourceHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $sourceProject).Hash.ToLower()
$arguments = '--profile="' + $profileName + '" --runscript="' + $builder + '" --noUI --enablescripttracing'
Write-Output "V77_EMERGENCY_PREFLIGHT_PASS source_sha256=$sourceHash ide_processes=0"
Write-Output "OFFLINE_ONLY=TRUE; no PLC login, download, Modbus session, flash, or target operation."
$process = Start-Process -FilePath $codesysExe -ArgumentList $arguments -RedirectStandardOutput $stdout -RedirectStandardError $stderr -PassThru -Wait -WindowStyle Hidden
Write-Output "CODESYS offline ScriptEngine exit code: $($process.ExitCode)"

$remainingIde = @(Get-Process -Name "CODESYS" -ErrorAction SilentlyContinue)
if ($remainingIde.Count -gt 0) {
    $details = $remainingIde | ForEach-Object {
        "PID=$($_.Id) Name=$($_.ProcessName) Title=$($_.MainWindowTitle)"
    }
    throw "CODESYS remains active after the build; it was not stopped: $($details -join '; ')"
}
if (-not (Test-Path -LiteralPath $report -PathType Leaf)) {
    throw "ScriptEngine produced no build report; inspect logs and do not retry blindly"
}
$reportText = [System.IO.File]::ReadAllText($report)
$sourceHashAfter = (Get-FileHash -Algorithm SHA256 -LiteralPath $sourceProject).Hash.ToLower()
$requiredMarkers = @(
    "Compile complete -- 0 errors, 0 warnings",
    "Additional code checks complete -- 0 errors",
    "INITIAL_BUILD_CALL_RETURNED=TRUE",
    "ACCESS_BUILD_CALL_RETURNED=TRUE",
    "PRE_REOPEN_EMERGENCY_FIELDS_AND_READ_ACCESS_PASS=TRUE",
    "REOPEN_EMERGENCY_FIELDS_AND_READ_ACCESS_PASS=TRUE",
    "REOPEN_EMERGENCY_SAMPLE_SEQUENCE_TYPE=UDINT",
    "REOPEN_EMERGENCY_SOURCE_AND_EXISTING_MAPPING_CHECKS_PASS=TRUE",
    "SOURCE_TELEMETRY_CHANNEL[POSITION_AGE_FRAME]=",
    "SOURCE_PROJECT_UNCHANGED=TRUE",
    "V77_EMERGENCY_DASHBOARD_BUILD_AND_REOPEN_PASS=TRUE",
    "TARGET_OPERATIONS=NONE"
)
$missingMarkers = @($requiredMarkers | Where-Object { -not $reportText.Contains($_) })
if ($sourceHashAfter -ne $sourceHash) {
    throw "v76 dashboard baseline project changed during isolated v77 build"
}
if ($process.ExitCode -ne 0 -or $reportText.Contains("SCRIPT_ERROR") -or $missingMarkers.Count -gt 0) {
    throw "v77 report failed compile/reopen/preservation gates. Missing: $($missingMarkers -join '; ')"
}
foreach ($artifact in @($freshNative, $outputProject, $outputNative)) {
    if (-not (Test-Path -LiteralPath $artifact -PathType Leaf) -or
        (Get-Item -LiteralPath $artifact).Length -le 0) {
        throw "Candidate artifact is missing or empty: $artifact"
    }
}
Write-Output "V77_EMERGENCY_DASHBOARD_BUILD_AND_REOPEN_PASS source_sha256=$sourceHashAfter"
