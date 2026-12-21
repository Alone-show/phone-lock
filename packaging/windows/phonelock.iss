#ifndef MyAppVersion
  #define MyAppVersion "1.0.6"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\PhoneLock"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist"
#endif

[Setup]
AppId={{8E7F6B0C-5D2B-4D67-9D0A-4B6F2C3E9A11}
AppName=PhoneLock
AppVersion={#MyAppVersion}
AppVerName=PhoneLock {#MyAppVersion}
AppPublisher=PhoneLock
DefaultDirName={localappdata}\Programs\PhoneLock
DefaultGroupName=PhoneLock
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename=PhoneLock-Setup-{#MyAppVersion}-x64
SetupIconFile=..\..\phonelock\assets\icon.ico
UninstallDisplayIcon={app}\PhoneLock.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
DisableWelcomePage=no

[Languages]
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
chinesesimplified.TaskGroupStartup=启动选项：
chinesesimplified.TaskAutostartDescription=登录 Windows 时自动启动 PhoneLock（推荐，确保快捷键随时可用）
chinesesimplified.TaskGroupIcons=附加快捷方式：
chinesesimplified.TaskDesktopIconDescription=创建桌面快捷方式
chinesesimplified.LaunchApp=立即启动 PhoneLock
chinesesimplified.StartMenuReadme=使用说明
chinesesimplified.StartMenuUninstall=卸载 PhoneLock
english.TaskGroupStartup=Startup options:
english.TaskAutostartDescription=Start PhoneLock when I sign in (recommended so hotkeys are always ready)
english.TaskGroupIcons=Additional shortcuts:
english.TaskDesktopIconDescription=Create a desktop shortcut
english.LaunchApp=Launch PhoneLock
english.StartMenuReadme=User Guide
english.StartMenuUninstall=Uninstall PhoneLock

[Tasks]
Name: "autostart"; Description: "{cm:TaskAutostartDescription}"; GroupDescription: "{cm:TaskGroupStartup}"; Flags: checkedonce
Name: "desktopicon"; Description: "{cm:TaskDesktopIconDescription}"; GroupDescription: "{cm:TaskGroupIcons}"; Flags: unchecked

[Files]
Source: "{#SourceDir}\PhoneLock.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceDir}\phonelock-cli.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceDir}\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "README-Windows.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\PhoneLock"; Filename: "{app}\PhoneLock.exe"; WorkingDir: "{app}"
Name: "{group}\{cm:StartMenuReadme}"; Filename: "{app}\README-Windows.txt"; WorkingDir: "{app}"
Name: "{group}\{cm:StartMenuUninstall}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\PhoneLock"; Filename: "{app}\PhoneLock.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "PhoneLock"; ValueData: """{app}\PhoneLock.exe"" --tray"; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\PhoneLock.exe"; Description: "{cm:LaunchApp}"; Flags: nowait postinstall skipifsilent

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
  Prompt: String;
begin
  if CurUninstallStep = usUninstall then
  begin
    // The in-app switch can create these values even when the installer's
    // optional autostart task was not selected, so always remove our own
    // entries before removing the program files.
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'PhoneLock');
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run', 'PhoneLock');
    DataDir := ExpandConstant('{localappdata}\PhoneLock');
    if DirExists(DataDir) then
    begin
      if UninstallSilent() then
        Exit;
      if ActiveLanguage() = 'chinesesimplified' then
        Prompt := '卸载时是否同时删除 PhoneLock 的配置与配对数据？' + #13#10#13#10 +
                  DataDir + #13#10#13#10 +
                  '选择“否”将保留数据，重新安装后无需重新配对。选择“是”会删除所有配对密钥。'
      else
        Prompt := 'Also remove PhoneLock configuration and pairing data?' + #13#10#13#10 +
                  DataDir + #13#10#13#10 +
                  'Choose No to keep the data so paired phones still work after reinstalling. Choose Yes to delete all pairing keys.';
      if MsgBox(Prompt, mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(DataDir, True, True, True);
    end;
  end;
end;
