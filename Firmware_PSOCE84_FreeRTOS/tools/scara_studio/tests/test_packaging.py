from __future__ import annotations

import configparser
import os
import re
import shutil
import struct
import subprocess
from email.parser import Parser
from pathlib import Path, PureWindowsPath

import PySide6
import pytest
import scara_studio
import tomllib
from scara_studio.app import _application_icon

PROJECT = Path(__file__).resolve().parents[1]


def _run_powershell(
    script: str,
    tmp_path: Path,
    env_updates: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    executable = shutil.which("pwsh") or shutil.which("powershell")
    if executable is None:
        pytest.skip("PowerShell is required to exercise installer artifact guards")
    temporary_script = tmp_path / "guard-test.ps1"
    temporary_script.write_text(script, encoding="utf-8")
    environment = os.environ.copy()
    if env_updates is not None:
        environment.update(env_updates)
    return subprocess.run(
        [
            executable,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(temporary_script),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
        env=environment,
    )


def _powershell_literal(path: Path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def _run_installer_builder(
    create_installer: bool,
    tmp_path: Path,
    iscc_exit_code: int = 0,
):
    project = tmp_path / "installer-project"
    packaging_dir = project / "packaging"
    distribution_dir = project / "deployment" / "SCARAStudio.dist"
    packaging_dir.mkdir(parents=True)
    distribution_dir.mkdir(parents=True)
    shutil.copy2(PROJECT / "build_installer.ps1", project / "build_installer.ps1")
    shutil.copy2(
        PROJECT / "packaging" / "PackagingGuards.psm1",
        packaging_dir / "PackagingGuards.psm1",
    )
    (packaging_dir / "SCARAStudio.iss").write_text("; mock ISCC input\n", encoding="utf-8")
    (distribution_dir / "SCARAStudio.exe").write_bytes(b"standalone stub")

    project_version = tomllib.loads(
        (PROJECT / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]["version"]
    expected_installer = project / "deployment" / f"SCARAStudio-Setup-{project_version}.exe"
    builder = project / "build_installer.ps1"
    test_script = f"""
$ErrorActionPreference = 'Stop'
function global:ISCC.exe {{
    if ($env:SCARA_MOCK_ISCC_CREATE -eq '1') {{
        [System.IO.File]::WriteAllText($env:SCARA_MOCK_EXPECTED_INSTALLER, 'mock installer')
    }}
    $global:LASTEXITCODE = [int]$env:SCARA_MOCK_ISCC_EXIT_CODE
}}
try {{
    . {_powershell_literal(builder)}
}} catch {{
    if ($_.Exception.Message -like '*expected installer was not found*') {{ exit 0 }}
    Write-Error $_
    exit 8
}}
"""
    if create_installer:
        test_script += f"""
if (-not (Test-Path -LiteralPath {_powershell_literal(expected_installer)} -PathType Leaf)) {{ exit 7 }}
"""
    else:
        test_script += f"""
if (Test-Path -LiteralPath {_powershell_literal(expected_installer)}) {{ exit 7 }}
"""
    result = _run_powershell(
        test_script,
        tmp_path,
        {
            "SCARA_MOCK_ISCC_CREATE": "1" if create_installer else "0",
            "SCARA_MOCK_EXPECTED_INSTALLER": str(expected_installer),
            "SCARA_MOCK_ISCC_EXIT_CODE": str(iscc_exit_code),
        },
    )
    return result, expected_installer


def test_standalone_profile_and_nuitka_pin_are_consistent():
    spec = configparser.ConfigParser(interpolation=None)
    assert spec.read(PROJECT / "pysidedeploy.spec", encoding="utf-8")
    spec_text = (PROJECT / "pysidedeploy.spec").read_text(encoding="utf-8")
    package_requirements = (PROJECT / "packaging-requirements.txt").read_text(encoding="utf-8")
    build_script = (PROJECT / "build_windows.ps1").read_text(encoding="utf-8")
    pinned_version = re.search(r"(?m)^Nuitka==([^\s;]+)$", package_requirements)
    assert pinned_version is not None

    assert spec["app"]["title"] == "SCARAStudio"
    assert spec["app"]["input_file"] == "launcher.py"
    assert spec["nuitka"]["mode"] == "standalone"
    assert r"D:\Senoir_Project" not in spec_text
    icon_config = spec["app"]["icon"].strip()
    assert icon_config == "src/scara_studio/data/scara_studio.ico"
    assert (PROJECT / icon_config).is_file()
    assert spec["python"]["python_path"].strip() == ""
    for section, key in (("app", "icon"), ("python", "python_path")):
        configured_path = spec[section][key].strip()
        assert not Path(configured_path).is_absolute()
        assert not PureWindowsPath(configured_path).is_absolute()
    assert f"Nuitka=={pinned_version.group(1)}" in spec["python"]["packages"]
    assert "SCARAStudio.exe" in spec["nuitka"]["extra_args"]
    plugin_root = Path(PySide6.__file__).resolve().parent / "plugins"
    plugins = [plugin.strip() for plugin in spec["qt"]["plugins"].split(",")]
    assert plugins
    assert all((plugin_root / plugin).is_dir() for plugin in plugins)
    assert (plugin_root / "platforms" / "qwindows.dll").is_file()
    assert '"--config-file=$deployConfigName"' in build_script
    assert "-ReplaceExistingOutput" in build_script
    assert "Nuitka version mismatch" in build_script
    assert "build_archives" in build_script
    assert "build_logs" in build_script
    assert "Move-Item -LiteralPath $outputDir -Destination $backupDeployment" in build_script
    assert "pyside6-deploy removes this entire directory at build startup" in build_script
    assert "$expectedExecutable = Join-Path $outputDir 'SCARAStudio.dist\\SCARAStudio.exe'" in build_script
    assert "$expectedDistribution" not in build_script
    assert "Get-Command 'cl.exe', 'clang-cl.exe'" in build_script
    assert build_script.index('No MSVC/clang-cl compiler is available') < build_script.index('Move-Item -LiteralPath $outputDir -Destination $backupDeployment')
    assert "$pysideInit = & $python -c 'import PySide6; print(PySide6.__file__)'" in build_script
    assert "$pysideImportExit = $LASTEXITCODE" in build_script
    assert "$pysidePackageDir = Split-Path -Parent $pysideInit" in build_script
    assert "$deployScript = Join-Path (Join-Path $pysidePackageDir 'scripts') 'deploy.py'" in build_script
    assert '& $python $deployScript \'launcher.py\' "--config-file=$deployConfigName"' in build_script
    assert "& $deploy 'launcher.py'" not in build_script
    assert "$previousVirtualEnv = $env:VIRTUAL_ENV" in build_script
    assert "$previousErrorActionPreference = $ErrorActionPreference" in build_script
    assert "$env:VIRTUAL_ENV = Split-Path -Parent (Split-Path -Parent $python)" in build_script
    assert build_script.index("$env:VIRTUAL_ENV = Split-Path -Parent (Split-Path -Parent $python)") < build_script.index("& $python $deployScript 'launcher.py'")
    assert "Remove-Item Env:VIRTUAL_ENV -ErrorAction SilentlyContinue" in build_script
    assert "$env:VIRTUAL_ENV = $previousVirtualEnv" in build_script
    assert build_script.index("$env:VIRTUAL_ENV = $previousVirtualEnv") > build_script.index("} finally {")
    assert "$ErrorActionPreference = 'Continue'" in build_script
    assert "$deployExitCode = $LASTEXITCODE" in build_script
    assert "$ErrorActionPreference = $previousErrorActionPreference" in build_script
    assert r"\[DEPLOY\] Exception occurred:" in build_script
    assert "failed with error Command .*return_code" in build_script
    assert "if ($deployExitCode -ne 0 -or $nestedDeployFailure)" in build_script
    native_invocation_index = build_script.index(
        "& $python $deployScript 'launcher.py' \"--config-file=$deployConfigName\""
    )
    error_preference_continue_index = build_script.index("$ErrorActionPreference = 'Continue'")
    error_preference_restore_index = build_script.index("$ErrorActionPreference = $previousErrorActionPreference")
    deploy_exit_check_index = build_script.index(
        "if ($deployExitCode -ne 0 -or $nestedDeployFailure)"
    )
    assert error_preference_continue_index < native_invocation_index < error_preference_restore_index < deploy_exit_check_index


def test_build_uses_disposable_deploy_config_and_cleans_it_in_finally():
    build_script = (PROJECT / "build_windows.ps1").read_text(encoding="utf-8")
    source_spec = (PROJECT / "pysidedeploy.spec").read_text(encoding="utf-8")
    deploy_config_assignment = (
        "$deployConfigName = 'pysidedeploy.build_{0}_{1}.spec' -f $PID, "
        "[guid]::NewGuid().ToString('N')"
    )
    deploy_invocation = (
        '& $python $deployScript \'launcher.py\' "--config-file=$deployConfigName"'
    )

    assert "$deployConfigSource = Join-Path $projectRoot 'pysidedeploy.spec'" in build_script
    assert deploy_config_assignment in build_script
    assert "$deployConfig = Join-Path $projectRoot $deployConfigName" in build_script
    assert "if (Test-Path -LiteralPath $deployConfig)" in build_script
    assert "Copy-Item -LiteralPath $deployConfigSource -Destination $deployConfig" in build_script
    assert "$deployConfigCreated = $true" in build_script
    assert "--assume-yes-for-downloads" not in build_script
    assert "AllowNuitkaDependencyDownload" not in build_script
    assert "--assume-yes-for-downloads" not in source_spec
    assert deploy_invocation in build_script
    assert "'--config-file=pysidedeploy.spec'" not in build_script

    invocation_index = build_script.index(deploy_invocation)
    cleanup_finally_index = build_script.index("} finally {", invocation_index)
    cleanup_index = build_script.index(
        "Remove-Item -LiteralPath $deployConfig -Force", cleanup_finally_index
    )
    push_location_index = build_script.index("Push-Location $projectRoot")
    build_try_index = build_script.index("try {", push_location_index)
    assert build_try_index < invocation_index < cleanup_finally_index
    assert "$deployConfigCreated -and (Test-Path -LiteralPath $deployConfig -PathType Leaf)" in (
        build_script[cleanup_finally_index:]
    )
    assert cleanup_index > cleanup_finally_index
    assert cleanup_index < build_script.index("$expectedExecutable", cleanup_index)


def test_packaged_json_resources_and_installer_product_version_are_consistent():
    project_metadata = tomllib.loads((PROJECT / "pyproject.toml").read_text(encoding="utf-8"))
    project_version = project_metadata["project"]["version"]
    package_info = Parser().parsestr(
        (PROJECT / "src" / "scara_studio.egg-info" / "PKG-INFO").read_text(encoding="utf-8")
    )
    assert scara_studio.__version__ == project_version
    assert package_info["Version"] == project_version

    package_data = project_metadata["tool"]["setuptools"]["package-data"]["scara_studio"]
    assert "data/*.json" in package_data
    assert "data/*.svg" in package_data
    assert "data/*.ico" in package_data
    assert (PROJECT / "src" / "scara_studio" / "data" / "example.simulation.json").is_file()
    assert (PROJECT / "src" / "scara_studio" / "data" / "program.schema.json").is_file()
    assert (PROJECT / "src" / "scara_studio" / "data" / "scara_studio.svg").is_file()
    assert (PROJECT / "src" / "scara_studio" / "data" / "scara_studio.ico").is_file()

    spec = configparser.ConfigParser(interpolation=None)
    assert spec.read(PROJECT / "pysidedeploy.spec", encoding="utf-8")
    assert "--include-package-data=scara_studio.data" in spec["nuitka"]["extra_args"]
    assert "--windows-console-mode=disable" in spec["nuitka"]["extra_args"]

    installer = (PROJECT / "packaging" / "SCARAStudio.iss").read_text(encoding="utf-8")
    installer_builder = (PROJECT / "build_installer.ps1").read_text(encoding="utf-8")
    installer_version = re.search(r'(?m)^#define MyAppVersion "([^"]+)"$', installer)
    installer_output = re.search(r"SCARAStudio-Setup-([^'\\]+)\.exe", installer_builder)
    assert installer_version is not None
    assert installer_output is not None
    assert installer_version.group(1) == project_version
    assert installer_output.group(1) == project_version

    app_source = (PROJECT / "src" / "scara_studio" / "app.py").read_text(
        encoding="utf-8"
    )
    assert "app.setWindowIcon(_application_icon())" in app_source
    assert "self.setWindowIcon(_application_icon())" in app_source
    assert (
        'icon_path = files("scara_studio").joinpath("data", "scara_studio.ico")'
        in app_source
    )


def test_branded_icon_is_multi_resolution_and_loads_in_qt(qtbot):
    icon_path = PROJECT / "src" / "scara_studio" / "data" / "scara_studio.ico"
    icon_data = icon_path.read_bytes()
    reserved, resource_type, image_count = struct.unpack_from("<HHH", icon_data)
    assert (reserved, resource_type, image_count) == (0, 1, 4)

    entries = []
    for entry_index in range(image_count):
        entry = struct.unpack_from("<BBBBHHII", icon_data, 6 + 16 * entry_index)
        width = 256 if entry[0] == 0 else entry[0]
        height = 256 if entry[1] == 0 else entry[1]
        _color_count, _reserved, _planes, bit_count, byte_count, image_offset = entry[2:]
        assert bit_count == 32
        assert image_offset + byte_count <= len(icon_data)
        assert icon_data[image_offset : image_offset + 8] == b"\x89PNG\r\n\x1a\n"
        entries.append((width, height))
    assert entries == [(16, 16), (32, 32), (48, 48), (256, 256)]

    icon = _application_icon()
    assert not icon.isNull()
    assert sorted((size.width(), size.height()) for size in icon.availableSizes()) == entries


def test_installer_identity_is_stable_and_user_data_stays_outside_install_tree():
    installer = (PROJECT / "packaging" / "SCARAStudio.iss").read_text(encoding="utf-8")
    user_paths = (PROJECT / "src" / "scara_studio" / "user_paths.py").read_text(encoding="utf-8")

    app_id_lines = [line.strip() for line in installer.splitlines() if line.startswith("AppId=")]
    assert app_id_lines == ["AppId={{DAF3D315-8E4A-4B42-9A74-8FAE963F12A9}"]
    assert "[UninstallDelete]" not in installer

    files_section = installer.split("[Files]", maxsplit=1)[1].split("\n[", maxsplit=1)[0]
    assert "{userdocs}" not in files_section.lower()
    assert "{localappdata}" not in files_section.lower()
    assert "StandardLocation.DocumentsLocation" in user_paths
    assert "StandardLocation.AppLocalDataLocation" in user_paths


def test_installer_paths_match_builder_and_success_checks_expected_artifact():
    installer_path = PROJECT / "packaging" / "SCARAStudio.iss"
    installer = installer_path.read_text(encoding="utf-8")
    installer_builder = (PROJECT / "build_installer.ps1").read_text(encoding="utf-8")
    standalone_builder = (PROJECT / "build_windows.ps1").read_text(encoding="utf-8")

    output_dir = re.search(r"(?m)^OutputDir=([^\r\n]+)$", installer)
    output_base = re.search(r"(?m)^OutputBaseFilename=([^\r\n]+)$", installer)
    app_version = re.search(r'(?m)^#define MyAppVersion "([^"]+)"$', installer)
    files_source = re.search(r'(?m)^Source:\s*"([^"]+)"', installer)
    expected_installer = re.search(
        r"(?m)^\$expectedInstaller = Join-Path \$projectRoot '([^']+)'$",
        installer_builder,
    )
    standalone = re.search(
        r"(?m)^\$standalone = Join-Path \$projectRoot '([^']+)'$",
        installer_builder,
    )
    expected_executable = re.search(
        r"(?m)^\$expectedExecutable = Join-Path \$outputDir '([^']+)'$",
        standalone_builder,
    )
    assert output_dir is not None
    assert output_base is not None
    assert app_version is not None
    assert files_source is not None
    assert expected_installer is not None
    assert standalone is not None
    assert expected_executable is not None

    inno_output_dir = (installer_path.parent / output_dir.group(1).replace("\\", "/")).resolve()
    builder_installer = (PROJECT / PureWindowsPath(expected_installer.group(1)).as_posix()).resolve()
    assert inno_output_dir == builder_installer.parent
    inno_output_name = output_base.group(1).replace("{#MyAppVersion}", app_version.group(1)) + ".exe"
    assert inno_output_name == builder_installer.name

    source_dir = files_source.group(1).replace("\\", "/").removesuffix("/*")
    inno_source_dir = (installer_path.parent / source_dir).resolve()
    builder_standalone = (PROJECT / PureWindowsPath(standalone.group(1)).as_posix()).resolve()
    expected_build_executable = (
        PROJECT / "deployment" / PureWindowsPath(expected_executable.group(1)).as_posix()
    ).resolve()
    assert inno_source_dir == builder_standalone.parent
    assert builder_standalone == expected_build_executable

    exit_check = installer_builder.index("if ($LASTEXITCODE -ne 0)")
    iscc_invocation = installer_builder.index("& $iscc $installerScript")
    artifact_check = installer_builder.index("Assert-InstallerArtifact -ExpectedInstaller $expectedInstaller")
    success_message = installer_builder.index("Installer created and verified: $expectedInstaller")
    assert iscc_invocation < exit_check < artifact_check < success_message
    guard_module = PROJECT / "packaging" / "PackagingGuards.psm1"
    assert guard_module.is_file()
    assert "Join-Path $projectRoot 'packaging\\PackagingGuards.psm1'" in installer_builder


def test_installer_builder_rejects_success_without_expected_artifact(tmp_path):
    result, expected_installer = _run_installer_builder(False, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Installer created and verified" not in result.stdout
    assert not expected_installer.exists()


def test_installer_builder_accepts_artifact_created_by_successful_iscc(tmp_path):
    result, expected_installer = _run_installer_builder(True, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Installer created and verified" in result.stdout
    assert expected_installer.read_text(encoding="utf-8") == "mock installer"


def test_installer_builder_reports_nonzero_iscc_even_when_artifact_exists(tmp_path):
    result, expected_installer = _run_installer_builder(True, tmp_path, iscc_exit_code=42)
    output = result.stdout + result.stderr

    assert result.returncode != 0, output
    assert expected_installer.read_text(encoding="utf-8") == "mock installer"
    assert "Inno Setup failed with exit code 42." in output
    assert "Installer created and verified:" not in output
