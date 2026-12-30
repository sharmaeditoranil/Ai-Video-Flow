; Inno Setup script for the standalone AI Video Flow Windows installer.
; Built by packaging\build_windows_app.bat (or CI) after PyInstaller has produced build\dist\AI Video Flow\

#define AppName "AI Video Flow"
#define AppVersion "1.1.30"
#define AppExe "AI Video Flow.exe"

[Setup]
AppId={{825B4728-2F44-4DDF-BCC1-A2527464A5B1}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=AI Video Flow
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\dist
OutputBaseFilename=AI-Video-Flow-Windows-Setup
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
; Windows looks at the icons again after an update instead of showing the one it remembers
ChangesAssociations=yes
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
InfoAfterFile=INSTALL_GUIDE.txt
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Tasks]
Name: "desktopicon"; Description: "Create a &Desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\build\dist\AI Video Flow\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

; The shortcuts take the icon from a file of its own: a new name is never in the icon memory of Windows
Source: "..\assets\icon.ico"; DestDir: "{app}"; DestName: "AI Video Flow Rounded.ico"; Flags: ignoreversion
Source: "INSTALL_GUIDE.txt"; DestDir: "{app}"; DestName: "Install Guide.txt"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"; IconFilename: "{app}\AI Video Flow Rounded.ico"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; IconFilename: "{app}\AI Video Flow Rounded.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent
