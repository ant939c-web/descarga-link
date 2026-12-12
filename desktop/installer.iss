; Instalador de Windows (Inno Setup 6). Se instala para el usuario actual, sin pedir permisos de administrador.
#define AppName "Video Downloader Pro"
#define AppVersion GetEnv("VDP_VERSION")
#if AppVersion == ""
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{8F3C1B52-6E2A-4D7B-9C41-5A0E2F9B7D11}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppName}
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=VideoDownloaderPro-Setup-{#AppVersion}
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\VideoDownloaderPro.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Languages]
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\VideoDownloaderPro\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\VideoDownloaderPro.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\VideoDownloaderPro.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\VideoDownloaderPro.exe"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
