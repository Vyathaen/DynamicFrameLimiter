; Inno Setup script for the Dynamic Frame Limiter installer.
;
; Everything it packages comes out of release/, the same folder the portable zip
; is cut from, so an installed app and an unzipped one are the same bytes.
; release.py --installer runs this; by hand:
;
;   "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" ^
;       /DMyAppVersion=0.2.0 ^
;       /DMyRepo=https://github.com/... ^
;       /DMyPresentMon=PresentMon-2.6.1-x64.exe ^
;       build\DynamicFrameLimiter.iss
;
; The installer is unsigned, like the exe, so SmartScreen will still ask once.

#ifndef MyAppVersion
  #define MyAppVersion "0.2.0"
#endif
#ifndef MyRepo
  #define MyRepo "https://github.com/Vyathaen/DynamicFrameLimiter"
#endif
#ifndef MyPresentMon
  #define MyPresentMon "PresentMon-2.6.1-x64.exe"
#endif

#define MyAppName "Dynamic Frame Limiter"
#define MyAppExe "DynamicFrameLimiter.exe"
#define MySourceDir AddBackslash(SourcePath) + "..\release"

[Setup]
; A fixed AppId is what makes an upgrade an upgrade instead of a second copy.
AppId={{9F1B0C24-6D3A-4B7E-9A55-2C6D41B8E7F3}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=Vyathaen
AppPublisherURL={#MyRepo}
AppSupportURL={#MyRepo}/issues
AppUpdatesURL={#MyRepo}/releases
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; Windows 10 or 11, 64-bit, as the app itself asks for.
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Installing beside Program Files needs administrator, and the app asks for it
; anyway: the driver's settings and the frame trace are administrator-only.
PrivilegesRequired=admin
LicenseFile={#MySourceDir}\LICENSE
OutputDir={#MySourceDir}
OutputBaseFilename=DynamicFrameLimiter-{#MyAppVersion}-Setup
SetupIconFile=..\assets\dfl.ico
UninstallDisplayIcon={app}\{#MyAppExe}
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
; Windows' restart manager asks a running player to close the app instead of
; failing the upgrade on a locked file. It does not know this app (it registers
; with nothing), which is why the code below asks for itself.
CloseApplications=yes
RestartApplications=no
VersionInfoVersion={#MyAppVersion}.0
VersionInfoDescription={#MyAppName} installer
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
VersionInfoCompany=Vyathaen
VersionInfoCopyright=Copyright (c) 2026 Vyathaen

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#MySourceDir}\{#MyAppExe}"; DestDir: "{app}"; Flags: ignoreversion
; The frame capture cannot measure anything without this file beside the exe:
; they are installed together so they cannot be separated by accident.
Source: "{#MySourceDir}\{#MyPresentMon}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MySourceDir}\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MySourceDir}\CHANGELOG.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MySourceDir}\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MySourceDir}\LICENSE-PresentMon.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MySourceDir}\SHA256SUMS.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; Tasks: desktopicon

[Run]
; The app's own manifest asks for administrator, so it can only ever start
; elevated. Setup is normally elevated too and the app then starts with no
; second prompt - but if Setup was somehow started without it, a plain
; CreateProcess fails with error 740 and the player sees "Unable to execute
; file". shellexec goes through the shell instead, so Windows asks for the
; elevation the app needs rather than refusing to start it.
Filename: "{app}\{#MyAppExe}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent shellexec

[Code]
// A copy left in the tray holds the exe and its PresentMon open, and this app
// registers with nothing the restart manager can see. Killing it here would
// leave a frame cap in the driver - the app restores that on its way out - so
// the install stops and says what to do instead.
function RunningCopy(): Boolean;
var
  TempFile: String;
  Lines: TArrayOfString;
  Index: Integer;
  ResultCode: Integer;
begin
  Result := False;
  TempFile := ExpandConstant('{tmp}\dfl-running.txt');
  if not Exec(ExpandConstant('{cmd}'),
              '/C tasklist /FI "IMAGENAME eq {#MyAppExe}" /NH > "' + TempFile + '"',
              '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    exit;
  if LoadStringsFromFile(TempFile, Lines) then
    for Index := 0 to GetArrayLength(Lines) - 1 do
      if Pos('{#MyAppExe}', Lines[Index]) > 0 then
        Result := True;
  DeleteFile(TempFile);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if RunningCopy() then
    Result := 'Dynamic Frame Limiter is still running. Quit it from the tray ' +
              'icon (right-click, Quit) so it puts your driver settings back, ' +
              'then run this installer again.';
end;
