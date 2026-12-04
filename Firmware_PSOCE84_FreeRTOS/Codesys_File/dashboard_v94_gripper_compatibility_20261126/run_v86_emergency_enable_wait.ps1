$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$candidateDir = $PSScriptRoot
$codesysExe = "C:\Program Files\CODESYS 3.5.19.20\CODESYS\Common\CODESYS.exe"
$profileName = "CODESYS V3.5 SP19 Patch 2"
$builder = Join-Path $candidateDir "build_v86_emergency_enable_wait.py"
$sourceProject = Join-Path (Split-Path $candidateDir -Parent) "dashboard_v77_emergency_20261124\PSOC_E84_SCARA_v77_EmergencyDashboard_candidate.project"
$sourceReport = Join-Path (Split-Path $candidateDir -Parent) "dashboard_v77_emergency_20261124\v77_emergency_build_report.txt"
$sourceNative = Join-Path (Split-Path $candidateDir -Parent) "dashboard_v77_emergency_20261124\v77_emergency_postverify_device.native"
$sourceProjectXml = Join-Path (Split-Path $candidateDir -Parent) "dashboard_v77_emergency_20261124\PSOC_E84_SCARA_v77_EmergencyDashboard_candidate.Device.Application.xml"
$fbSource = Join-Path $candidateDir "FB_SCARA_EmergencyRearmRecovery.st"
$outputProject = Join-Path $candidateDir "PSOC_E84_SCARA_v94_GripperCompatibility_candidate.project"
$outputNative = Join-Path $candidateDir "v86_emergency_postverify_device.native"
$freshNative = Join-Path $candidateDir "v86_emergency_source_device.native"
$report = Join-Path $candidateDir "v86_emergency_build_report.txt"
$stopModelReport = Join-Path $candidateDir "v86_emergency_stop_report.txt"
$stopTraceReport = Join-Path $candidateDir "v86_stop_producer_trace.txt"
$attemptStamp = Get-Date -Format "yyyyMMdd_HHmmss_fff"
$stdout = Join-Path $candidateDir ("codesys_v86_emergency_" + $attemptStamp + "_stdout.txt")
$stderr = Join-Path $candidateDir ("codesys_v86_emergency_" + $attemptStamp + "_stderr.txt")

foreach ($requiredPath in @($codesysExe, $builder, $sourceProject, $sourceReport, $sourceNative, $sourceProjectXml, $fbSource, $stopModelReport, $stopTraceReport)) {
    if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) {
        throw "Required offline source/build input is missing: $requiredPath"
    }
}
$sourceReportText = [System.IO.File]::ReadAllText($sourceReport)
foreach ($marker in @(
    "V77_EMERGENCY_DASHBOARD_BUILD_AND_REOPEN_PASS=TRUE",
    "REOPEN_EMERGENCY_SOURCE_AND_EXISTING_MAPPING_CHECKS_PASS=TRUE",
    "SOURCE_PROJECT_UNCHANGED=TRUE"
)) {
    if (-not $sourceReportText.Contains($marker)) {
        throw "v77 baseline evidence is missing marker: $marker"
    }
}
$stopModelText = [System.IO.File]::ReadAllText($stopModelReport)
foreach ($marker in @(
    "AUTOMATIC_STOP_COALESCE_MODEL_TESTS=PASS",
    "FIRST_FALLBACK_STOP_ALWAYS_SENT=PASS",
    "COALESCE_REQUIRES_FRESH_SAME_BOOT_LATCH_PROOF=PASS",
    "PRIMARY_SAMPLE_ADVANCE_DOES_NOT_RESET_EPISODE=PASS",
    "BOOT_OR_LATCH_LOSS_RESETS_EPISODE=PASS",
    "SAFE_FALSE_AND_SAFE_TRUE_RECONCILE=PASS",
    "RECONCILE_OTHER_GATES_FAIL_CLOSED=PASS",
    "RECONCILE_REQUIRES_SAME_BOOT_ADVANCING_EXACT_IMAGE=PASS",
    "RECONCILE_DOES_NOT_REQUEST_KR=PASS",
    "STALE_OR_UNSAFE_PROOF_REOPENS_PRIORITY_STOP=PASS",
    "EXPLICIT_STOP_PATHS_REMAIN_INDEPENDENT=PASS",
    "DIAGNOSTIC_WATCH_FIELDS_MODEL=PASS",
    "DIAGNOSTIC_TERMINAL_SNAPSHOTS_STABLE=PASS",
    "DIAGNOSTIC_PREFLIGHT_AND_CANCELLATION_CAPTURE=PASS",
    "DIAGNOSTICS_HAVE_NO_CONTROL_SIDE_EFFECTS=PASS",
    "NEW_BOOT_RECONCILE_MODEL_TESTS=PASS",
    "NEW_BOOT_REQUIRES_FRESH_CONFIRMED_PRIMARY_EVIDENCE=PASS",
    "NEW_BOOT_REVOKES_OWNER_AND_REQUIRES_NEW_SESSION=PASS",
    "NEW_BOOT_RECONCILIATION_NEVER_REPLAYS_KR=PASS",
    "SAME_BOOT_KR_RECONCILIATION_UNCHANGED=PASS",
    "DIAGNOSTIC_DISPATCH_ERROR_GENERATION_CORRELATED=PASS",
    "DURABLE_STOP_PROOF_LATCHES_ONLY_AFTER_DONE_ACK_FAULT_FREE=PASS",
    "DURABLE_PROOF_SURVIVES_SAMPLE_ADVANCE_AND_STOPPING=PASS",
    "PENDING_STOP_IS_DISTINGUISHED_FROM_OTHER_COMMAND=PASS",
    "UA_REFERENCE_RESET_PRESERVES_EXACT_PENDING_STOP=PASS",
    "MOTION_OR_FAULT_REOPENS_AUTOMATIC_STOP=PASS"
)) {
    if (-not $stopModelText.Contains($marker)) {
        throw "STOP-frame regression evidence is missing marker: $marker"
    }
}
$nativeHashMatch = [regex]::Match($sourceReportText, "(?m)^POSTVERIFY_NATIVE_SHA256=([0-9a-fA-F]{64})\r?$")
if (-not $nativeHashMatch.Success) { throw "v77 report has no post-reopen native hash" }
$referenceNativeHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $sourceNative).Hash.ToLower()
if ($referenceNativeHash -ne $nativeHashMatch.Groups[1].Value.ToLower()) {
    throw "v77 post-reopen native export differs from its report"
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

$sourceHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $sourceProject).Hash.ToLower()
$arguments = '--profile="' + $profileName + '" --runscript="' + $builder + '" --noUI --enablescripttracing'
Write-Output "V86_EMERGENCY_PREFLIGHT_PASS source_sha256=$sourceHash ide_processes=0"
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
$sourceHashAfter = (Get-FileHash -Algorithm SHA256 -LiteralPath $sourceProject).Hash.ToLower()
$requiredMarkers = @(
    "Compile complete -- 0 errors, 0 warnings",
    "Additional code checks complete -- 0 errors",
    "INITIAL_BUILD_CALL_RETURNED=TRUE",
    "OPENED_V77_MAPS_MATCH_PERSISTED_REPORT=TRUE",
    "REOPEN_SOURCE_SYMBOL_AND_CRITICAL_MAPPING_CHECKS_PASS=TRUE",
    "SOURCE_PROJECT_UNCHANGED=TRUE",
    "OPCUA_GRIPPER_READ_ONLY_VERIFIED=TRUE",
    "AUTOMATIC_TRANSPORT_STOP_COALESCE_SOURCE_MODEL=PASS",
    "STOP_PRODUCER_TRACE_REVIEWED=TRUE",
    "FAILURE_RECONCILIATION_SAFE_INDEPENDENCE_MODEL=PASS",
    "DIAGNOSTIC_WATCH_FIELDS_MODEL=PASS",
    "DIAGNOSTIC_TERMINAL_SNAPSHOTS_STABLE=PASS",
    "DIAGNOSTIC_PREFLIGHT_AND_CANCELLATION_CAPTURE=PASS",
    "DIAGNOSTICS_HAVE_NO_CONTROL_SIDE_EFFECTS=PASS",
    "NEW_BOOT_RECONCILE_MODEL_TESTS=PASS",
    "NEW_BOOT_REQUIRES_FRESH_CONFIRMED_PRIMARY_EVIDENCE=PASS",
    "NEW_BOOT_REVOKES_OWNER_AND_REQUIRES_NEW_SESSION=PASS",
    "NEW_BOOT_RECONCILIATION_NEVER_REPLAYS_KR=PASS",
    "SAME_BOOT_KR_RECONCILIATION_UNCHANGED=PASS",
    "DIAGNOSTIC_DISPATCH_ERROR_GENERATION_CORRELATED=PASS",
    "DURABLE_STOP_PROOF_LATCHES_ONLY_AFTER_DONE_ACK_FAULT_FREE=PASS",
    "DURABLE_PROOF_SURVIVES_SAMPLE_ADVANCE_AND_STOPPING=PASS",
    "PENDING_STOP_IS_DISTINGUISHED_FROM_OTHER_COMMAND=PASS",
    "UA_REFERENCE_RESET_PRESERVES_EXACT_PENDING_STOP=PASS",
    "MOTION_OR_FAULT_REOPENS_AUTOMATIC_STOP=PASS",
    "COALESCE_REQUIRES_FRESH_SAME_BOOT_LATCH_PROOF=PASS",
    "V86_EMERGENCY_DURABLE_STOP_COALESCE_BUILD_AND_REOPEN_PASS=TRUE",
    "TARGET_OPERATIONS=NONE"
)
$missingMarkers = @($requiredMarkers | Where-Object { -not $reportText.Contains($_) })
if ($sourceHashAfter -ne $sourceHash) { throw "v77 baseline project changed during v86 build" }
if ($process.ExitCode -ne 0 -or $reportText.Contains("SCRIPT_ERROR") -or $missingMarkers.Count -gt 0) {
    throw "v86 report failed compile/reopen/preservation gates. Missing: $($missingMarkers -join '; ')"
}
foreach ($artifact in @($freshNative, $outputProject, $outputNative)) {
    if (-not (Test-Path -LiteralPath $artifact -PathType Leaf) -or
        (Get-Item -LiteralPath $artifact).Length -le 0) {
        throw "Candidate artifact is missing or empty: $artifact"
    }
}
Write-Output "V86_EMERGENCY_DURABLE_STOP_COALESCE_BUILD_AND_REOPEN_PASS source_sha256=$sourceHashAfter"
