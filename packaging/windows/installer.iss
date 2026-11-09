#ifndef AppVersion
  #error Ejecuta scripts/build-windows.ps1 para obtener la versión del paquete.
#endif
#define OBSInstaller "OBS-Studio-32.2.2-Windows-x64-Installer.exe"
#define OBSUrl "https://github.com/obsproject/obs-studio/releases/download/32.2.2/" + OBSInstaller
#define OBSHash "c3a0b880adbe64dc4bcb68f93016916ab5b55ae43fd227115287bf80257d92dc"
#define FFmpegFolder "ffmpeg-9.0.2-essentials_build"
#define FFmpegArchive FFmpegFolder + ".7z"
#define FFmpegUrl "https://github.com/GyanD/codexffmpeg/releases/download/9.0.2/" + FFmpegArchive
#define FFmpegHash "4705843ccaaf54257c16ad90f3e952ece33c17df964ecf7bfdbb0f49c7171077"
[Setup]
AppId={{BEFB3D94-359C-42D3-83F3-B098419AD4A5}
AppName=Psycode Agent
AppVersion={#AppVersion}
VersionInfoVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\Psycode Agent
PrivilegesRequired=lowest
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
MinVersion=10.0.17763
OutputDir=..\..\dist
OutputBaseFilename=PsycodeAgent-Setup-{#AppVersion}-x64
SetupIconFile=psycode.ico
UninstallDisplayIcon={app}\PsycodeAgent.exe
InfoBeforeFile=AVISOS.txt
Compression=lzma2
SolidCompression=yes
WizardStyle=modern dynamic
ArchiveExtraction=basic
CloseApplications=no
RestartApplications=no
DisableDirPage=yes
DisableProgramGroupPage=yes
AppMutex=Local\PsycodeAgent.Assistant
[Languages]
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"
[Files]
Source: "..\..\dist\PsycodeAgent\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "AVISOS.txt"; DestDir: "{app}"
Source: "..\..\build\windows-notices\*"; DestDir: "{app}\Licencias"; Flags: recursesubdirs createallsubdirs
Source: "{tmp}\{#FFmpegFolder}\*"; DestDir: "{app}\FFmpeg"; Flags: external ignoreversion recursesubdirs createallsubdirs skipifsourcedoesntexist
[Icons]
Name: "{userprograms}\Psycode Agent"; Filename: "{app}\PsycodeAgent.exe"
Name: "{userprograms}\Psycode Agent - Avisos"; Filename: "{app}\AVISOS.txt"
[Registry]
Root: HKCU; Subkey: "Software\Psycode\Agent"; ValueType: string; ValueName: "Version"; ValueData: "{#AppVersion}"; Flags: uninsdeletevalue uninsdeletekeyifempty
[Code]
var
  DownloadPage: TDownloadWizardPage;

procedure InitializeWizard;
begin
  DownloadPage := CreateDownloadPage('Preparando el equipo',
    'Descargando las dependencias necesarias para la captura.', nil);
  DownloadPage.ShowBaseNameInsteadOfUrl := True;
end;

function OBSInFolder(Folder: String): Boolean;
begin
  Result := (Folder <> '') and FileExists(AddBackslash(Folder) + 'bin\64bit\obs64.exe');
end;

function OBSInRegistry(Root: Integer): Boolean;
var
  Folder: String;
begin
  Result := RegQueryStringValue(Root, 'Software\OBS Studio', '', Folder) and OBSInFolder(Folder);
end;

function OBSInstalled: Boolean;
begin
  Result := OBSInFolder(ExpandConstant('{commonpf64}\obs-studio')) or
    OBSInRegistry(HKLM64) or OBSInRegistry(HKLM32) or OBSInRegistry(HKCU64) or OBSInRegistry(HKCU32);
end;

function FFmpegInFolder(Folder: String): Boolean;
begin
  Result := (Folder <> '') and FileExists(AddBackslash(Folder) + 'ffmpeg.exe') and
    FileExists(AddBackslash(Folder) + 'ffprobe.exe');
end;

function FFmpegInstalled: Boolean;
var
  Found: String;
begin
  Found := FileSearch('ffmpeg.exe', GetEnv('PATH'));
  Result := FFmpegInFolder(ExpandConstant('{app}\FFmpeg\bin')) or
    ((Found <> '') and FFmpegInFolder(ExtractFileDir(Found)));
end;

function PrepareDependencies: String;
var
  NeedOBS, NeedFFmpeg: Boolean;
  ExitCode: Integer;
begin
  Result := '';
  NeedOBS := not OBSInstalled;
  NeedFFmpeg := not FFmpegInstalled;
  if not (NeedOBS or NeedFFmpeg) then
    Exit;

  DownloadPage.Clear;
  if NeedOBS then
    DownloadPage.Add('{#OBSUrl}', '{#OBSInstaller}', '{#OBSHash}');
  if NeedFFmpeg then
    DownloadPage.Add('{#FFmpegUrl}', '{#FFmpegArchive}', '{#FFmpegHash}');
  DownloadPage.Show;
  try
    try
      DownloadPage.Download;
    except
      Log(GetExceptionMessage);
      Result := 'No se pudo descargar o verificar OBS o FFmpeg. Comprueba la conexión y vuelve a intentar.';
    end;
  finally
    DownloadPage.Hide;
  end;
  if Result <> '' then
    Exit;

  if NeedFFmpeg then begin
    try
      ExtractArchive(ExpandConstant('{tmp}\{#FFmpegArchive}'), ExpandConstant('{tmp}'), '', True, nil);
    except
      Log(GetExceptionMessage);
    end;
    if not FFmpegInFolder(ExpandConstant('{tmp}\{#FFmpegFolder}\bin')) then begin
      Result := 'No se pudo preparar FFmpeg. Comprueba el espacio disponible y vuelve a intentar.';
      Exit;
    end;
  end;
  if NeedOBS then begin
    if not ShellExec('runas', ExpandConstant('{tmp}\{#OBSInstaller}'), '/S', '',
        SW_SHOWNORMAL, ewWaitUntilTerminated, ExitCode) or (ExitCode <> 0) or not OBSInstalled then begin
      Log(Format('Instalación de OBS: código %d.', [ExitCode]));
      Result := 'No se pudo instalar OBS Studio. Autoriza el permiso de administrador y vuelve a intentar.';
    end;
  end;
end;

function AgentMaintenance(Action: String): Boolean;
var
  ExitCode: Integer;
  ProgramPath: String;
begin
  ProgramPath := ExpandConstant('{app}\PsycodeAgent.exe');
  Result := not FileExists(ProgramPath);
  if not Result then
    Result := Exec(ProgramPath, Action, '', SW_HIDE, ewWaitUntilTerminated, ExitCode)
      and (ExitCode = 0);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  InstalledVersion, PackageVersion: Int64;
  InstalledText: String;
begin
  Result := '';
  if RegQueryStringValue(HKCU, 'Software\Psycode\Agent', 'Version', InstalledText)
      and StrToVersion(InstalledText, InstalledVersion)
      and StrToVersion('{#AppVersion}', PackageVersion)
      and (ComparePackedVersion(InstalledVersion, PackageVersion) > 0) then
    Result := 'Ya hay una versión más reciente de Psycode Agent instalada.'
  else
    Result := PrepareDependencies;
  if (Result = '') and not AgentMaintenance('maintenance-stop') then
    Result := 'No se pudo confirmar el cierre del agente. Comprueba el diagnóstico y vuelve a intentarlo.';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    if not AgentMaintenance('maintenance-resume') then
      SuppressibleMsgBox('Abre el asistente y usa Guardar e iniciar para recuperar el inicio automático.',
        mbInformation, MB_OK, IDOK);
end;

function InitializeUninstall(): Boolean;
begin
  Result := AgentMaintenance('maintenance-remove');
  if not Result then
    SuppressibleMsgBox('No se pudo detener el agente o retirar su inicio automático. Vuelve a intentarlo.',
      mbError, MB_OK, IDOK);
end;
[Run]
Filename: "{app}\PsycodeAgent.exe"; Description: "Abrir el asistente de Psycode Agent"; Flags: postinstall nowait skipifsilent
