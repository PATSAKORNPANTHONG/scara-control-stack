#define MyAppName "SCARA Studio"
#define MyAppVersion "0.1.107"
#define MyAppPublisher "SCARA Studio"
#define MyAppExeName "SCARAStudio.exe"

[Setup]
AppId={{DAF3D315-8E4A-4B42-9A74-8FAE963F12A9}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\SCARA Studio
DefaultGroupName={#MyAppName}
OutputDir=..\deployment
OutputBaseFilename=SCARAStudio-Setup-{#MyAppVersion}
ArchitecturesInstallIn64BitMode=x64
PrivilegesRequired=admin
UninstallDisplayIcon={app}\{#MyAppExeName}
SetupIconFile=..\src\scara_studio\data\scara_studio.ico
WizardStyle=modern

[Files]
Source: "..\deployment\SCARAStudio.dist\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: postinstall nowait skipifsilent
