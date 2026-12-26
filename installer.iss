; Instalator Open FM App – bez uprawnień administratora (instalacja per-user w %LOCALAPPDATA%\Programs).
; Budowanie: build_installer.bat (wymaga wcześniej zbudowanego dist\OpenFM przez build.bat)

#define AppName "Open FM App"
; to samo co APP_VERSION w openfm.py
#define AppVersion "1.8.0"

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
; aktualizacja z aplikacji (updater.py) jest cicha, więc strony „Uruchom” nie ma – nowa wersja startuje sama
Filename: "{app}\OpenFM.exe"; Flags: nowait skipifnotsilent; Check: StartedByApp

[Code]
// updater.py uruchamia instalator z /OPENFMPID=<numer procesu>, a potem zamyka aplikację. Instalator czeka
// na koniec tego procesu, żeby nie podmieniać plików w użyciu. Gdyby aplikacja się nie zamknęła,
// zostaje standardowe zamykanie programów przez Inno Setup (CloseApplications, domyślnie włączone).
function OpenProcess(Access, Inherit, Pid: LongWord): LongWord; external 'OpenProcess@kernel32.dll stdcall';
function WaitForSingleObject(Handle, Ms: LongWord): LongWord; external 'WaitForSingleObject@kernel32.dll stdcall';
function CloseHandle(Handle: LongWord): LongWord; external 'CloseHandle@kernel32.dll stdcall';

function AppPid: Integer;
begin
  Result := StrToIntDef(ExpandConstant('{param:OPENFMPID|0}'), 0);
end;

var
  Installed: Boolean;

function StartedByApp: Boolean;
begin
  Result := AppPid > 0;
end;

// Czeka najwyżej Ms milisekund; True, gdy procesu aplikacji już nie ma.
function AppEnded(Ms: LongWord): Boolean;
var
  Handle: LongWord;
begin
  Result := True;
  Handle := OpenProcess($00100000, 0, AppPid);  // SYNCHRONIZE
  if Handle <> 0 then
  begin
    Result := WaitForSingleObject(Handle, Ms) = 0;  // WAIT_OBJECT_0
    CloseHandle(Handle);
  end;
end;

function InitializeSetup: Boolean;
begin
  Result := True;
  if StartedByApp then
    AppEnded(30000);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    Installed := True;
end;

// Nieudana albo przerwana aktualizacja: włącz z powrotem dotychczasową aplikację, żeby nie zniknęła bez śladu.
procedure DeinitializeSetup;
var
  Exe: String;
  Code: Integer;
begin
  if StartedByApp and not Installed then
  begin
    Exe := ExpandConstant('{param:OPENFMEXE|}');
    if (Exe <> '') and FileExists(Exe) and AppEnded(0) then
      Exec(Exe, '', ExtractFileDir(Exe), SW_SHOWNORMAL, ewNoWait, Code);
  end;
end;
