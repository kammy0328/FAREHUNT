; FAREHUNT installer (Inno Setup 6). Built by CI:  iscc /DAppVer=1.2.3 /DSrc=..\distdir\FAREHUNT installer\FAREHUNT.iss
#ifndef AppVer
  #define AppVer "0.0.0"
#endif
#ifndef Src
  #define Src "..\distdir\FAREHUNT"
#endif

[Setup]
AppId={{6F1C2B7A-4E8D-4C55-9A3E-FAREHUNT0001}
AppName=FAREHUNT
AppVersion={#AppVer}
AppVerName=FAREHUNT {#AppVer}
AppPublisher=FAREHUNT
AppPublisherURL=https://github.com/kammy0328/FAREHUNT
DefaultDirName={localappdata}\Programs\FAREHUNT
DefaultGroupName=FAREHUNT
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=FAREHUNT_Setup
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\FAREHUNT.exe
UninstallDisplayName=FAREHUNT
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
RestartApplications=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
#if FileExists(CompilerPath + "Languages\Korean.isl")
Name: "ko"; MessagesFile: "compiler:Languages\Korean.isl"
#endif
#if FileExists(CompilerPath + "Languages\Japanese.isl")
Name: "ja"; MessagesFile: "compiler:Languages\Japanese.isl"
#endif
Name: "en"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
ko.DesktopIcon=바탕화면 바로가기 만들기
ja.DesktopIcon=デスクトップにショートカットを作成
en.DesktopIcon=Create a desktop shortcut
ko.AutoStart=Windows 시작 시 자동 실행 (트레이에서 감시)
ja.AutoStart=Windows 起動時に自動で開始（トレイで監視）
en.AutoStart=Start with Windows (watch from the tray)
ko.Launch=FAREHUNT 실행
ja.Launch=FAREHUNT を起動
en.Launch=Launch FAREHUNT

[Tasks]
Name: "desktopicon"; Description: "{cm:DesktopIcon}"
Name: "autostart"; Description: "{cm:AutoStart}"; Flags: unchecked

[InstallDelete]
; old version's bundled libraries, so nothing stale is left behind after an update
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#Src}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\FAREHUNT"; Filename: "{app}\FAREHUNT.exe"
Name: "{autodesktop}\FAREHUNT"; Filename: "{app}\FAREHUNT.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "FAREHUNT"; ValueData: """{app}\FAREHUNT.exe"" --minimized"; Tasks: autostart
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueName: "FAREHUNT"; Flags: uninsdeletevalue dontcreatekey

[Run]
; also runs after a silent in-app update, so the app comes back by itself
Filename: "{app}\FAREHUNT.exe"; Description: "{cm:Launch}"; Flags: nowait postinstall

[UninstallRun]
Filename: "{cmd}"; Parameters: "/c taskkill /im FAREHUNT.exe /f"; Flags: runhidden; RunOnceId: "KillApp"

; Watches, price history and settings live in %APPDATA%\FAREHUNT and are kept on uninstall.
