; Instalator Open FM App – bez uprawnień administratora (instalacja per-user w %LOCALAPPDATA%\Programs).
; Budowanie: build_installer.bat (wymaga wcześniej zbudowanego dist\OpenFM przez build.bat)

#define AppName "Open FM App"
#define AppVersion "1.7.0"

[Setup]
AppId={{B6F2D1A4-7C35-4E0B-9A58-0F3E1D9C4A72}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={autopf}\OpenFM
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=
DisableProgramGroupPage=yes
OutputDir=dist
OutputBaseFilename=Open-FM-App-Windows-setup
SetupIconFile=openfm.ico
UninstallDisplayIcon={app}\OpenFM.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "polish"; MessagesFile: "compiler:Languages\Polish.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "dist\OpenFM\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
; ustawienia nie są nadpisywane przy aktualizacji
Source: "openfm.ini"; DestDir: "{app}"; Flags: onlyifdoesntexist uninsneveruninstall skipifsourcedoesntexist

[InstallDelete]
; skróty sprzed zmiany nazwy na „Open FM App”
Type: files; Name: "{autoprograms}\Open FM.lnk"
Type: files; Name: "{autodesktop}\Open FM.lnk"

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\OpenFM.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\OpenFM.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\OpenFM.exe"; Description: "Uruchom {#AppName}"; Flags: nowait postinstall skipifsilent
