; Build with scripts/installer/build.ps1 after python scripts/build.py.
#ifndef AppVersion
  #define AppVersion "2.1.1"
#endif

[Setup]
AppId={{4F2C9B7E-6A1D-4C3E-9B52-7D8E1A0F6C24}
AppName=Moect ChatLens
AppVersion={#AppVersion}
AppPublisher=ChatLens (unofficial fork)
AppPublisherURL=https://github.com/yuanbaoerer/ChatLens
AppSupportURL=https://github.com/yuanbaoerer/ChatLens/issues
AppUpdatesURL=https://github.com/yuanbaoerer/ChatLens/releases
DefaultDirName={localappdata}\Programs\Moect-ChatLens
DefaultGroupName=Moect ChatLens
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputBaseFilename=Moect-ChatLens-{#AppVersion}-Setup-x64
SetupIconFile=..\icon.ico
UninstallDisplayIcon={app}\Moect.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
WizardSizePercent=110
DisableWelcomePage=yes
DisableDirPage=no
DisableProgramGroupPage=yes
DisableReadyPage=no
DisableStartupPrompt=yes
ShowLanguageDialog=no
UsePreviousAppDir=yes
CloseApplications=yes
CloseApplicationsFilter=Moect.exe,MoectMCP.exe
RestartApplications=no
SetupMutex=MoectChatLensInstaller-4F2C9B7E-6A1D-4C3E-9B52-7D8E1A0F6C24
VersionInfoVersion={#AppVersion}
VersionInfoProductName=Moect ChatLens
VersionInfoDescription=Moect ChatLens 安装程序

[Languages]
Name: "chinesesimp"; MessagesFile: "ChineseSimplified.isl"

[Messages]
WindowsVersionNotSupported=Moect ChatLens 当前桌面版需要 Windows 10 1809（64 位）或更新版本。Windows 7/8 无法运行随附的 Python 3.11 和现代 WebView2，安装兼容模式或更换安装位置无法解决此问题。请在 Windows 10/11 导出后，将完整 HTML 归档复制到旧电脑阅读。
ReadyLabel1=点击“安装”，即可在这台电脑上使用 Moect ChatLens。
ReadyLabel2a=将为当前用户安装软件，并创建开始菜单入口。桌面快捷方式按您的选择创建。已有的配置、聊天快照和导出记录会保留。
FinishedLabel=Moect ChatLens 已安装完成。

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式："

[Files]
Source: "..\..\dist\Moect\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\build-support\MicrosoftEdgeWebview2Setup.exe"; Flags: dontcopy

[InstallDelete]
Type: files; Name: "{app}\修复说明.md"
; Obsolete pywebview HTTPS dependency shipped in 1.4.1.
Type: files; Name: "{app}\_internal\cryptography\hazmat\bindings\_rust.pyd"; Check: FileExists(ExpandConstant('{app}\Moect.exe'))

[Icons]
Name: "{userdesktop}\Moect ChatLens"; Filename: "{app}\Moect.exe"; WorkingDir: "{app}"; Tasks: desktopicon
Name: "{userprograms}\Moect ChatLens"; Filename: "{app}\Moect.exe"; WorkingDir: "{app}"

[Run]
Filename: "{app}\Moect.exe"; Description: "启动 Moect ChatLens"; Flags: nowait postinstall skipifsilent

[Code]
function RuntimeIn(Root: Integer): Boolean;
var
  Version: String;
begin
  Result := RegQueryStringValue(Root,
    'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}',
    'pv', Version) and (Version <> '') and (Version <> '0.0.0.0');
end;

function HasWebView2: Boolean;
begin
  Result := RuntimeIn(HKCU) or RuntimeIn(HKLM32) or RuntimeIn(HKLM64);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ExitCode: Integer;
begin
  Result := '';
  if HasWebView2 then Exit;
  WizardForm.StatusLabel.Caption := '正在准备 Microsoft Edge WebView2 运行环境…';
  ExtractTemporaryFile('MicrosoftEdgeWebview2Setup.exe');
  if not Exec(ExpandConstant('{tmp}\MicrosoftEdgeWebview2Setup.exe'),
      '/silent /install', '', SW_HIDE, ewWaitUntilTerminated, ExitCode) then
    Result := '无法启动 WebView2 安装程序。请安装 Microsoft Edge WebView2 Runtime 后重试。'
  else if not HasWebView2 then
    Result := 'WebView2 尚未安装成功。首次安装此运行环境需要联网，请检查网络后重试。';
end;
