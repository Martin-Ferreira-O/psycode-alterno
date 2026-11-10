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
#define MediaMTXVersion "v1.21.3"
#define MediaMTXArchive "mediamtx_" + MediaMTXVersion + "_windows_amd64.zip"
#define MediaMTXUrl "https://github.com/bluenviron/mediamtx/releases/download/" + MediaMTXVersion + "/" + MediaMTXArchive
#define MediaMTXHash "b2f5246b07cb72961df03b8d5e8cad43dc657bcf3f49a87bb031bdf22721af74"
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
ArchiveExtraction=full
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
Source: "mediamtx-local.yml"; DestDir: "{app}\MediaMTX"; Flags: ignoreversion
Source: "{tmp}\mediamtx-release\mediamtx.exe"; DestDir: "{app}\MediaMTX"; Flags: external ignoreversion skipifsourcedoesntexist
Source: "{tmp}\mediamtx-release\LICENSE"; DestDir: "{app}\Licencias\MediaMTX"; Flags: external ignoreversion skipifsourcedoesntexist
[Icons]
Name: "{userprograms}\Psycode Agent"; Filename: "{app}\PsycodeAgent.exe"
Name: "{userprograms}\Psycode Agent - Avisos"; Filename: "{app}\AVISOS.txt"
[Registry]
Root: HKCU; Subkey: "Software\Psycode\Agent"; ValueType: string; ValueName: "Version"; ValueData: "{#AppVersion}"; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Psycode\Agent"; ValueType: string; ValueName: "InstallDir"; ValueData: "{app}"; Flags: uninsdeletevalue uninsdeletekeyifempty
[Code]
var
  DownloadPage: TDownloadWizardPage;
  ResumeOnExit: Boolean;

function AutomaticUpdate(): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/PSYCODEUPDATE') = 0 then begin
      Result := True;
      Exit;
    end;
end;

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

function MediaMTXInstalled: Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\MediaMTX\mediamtx.exe')) and
    FileExists(ExpandConstant('{app}\Licencias\MediaMTX\LICENSE'));
end;

function PrepareDependencies(AllowOBSAndFFmpegInstall: Boolean): String;
var
  NeedOBS, NeedFFmpeg, NeedMediaMTX: Boolean;
  MediaMTXFolder: String;
  ExitCode: Integer;
begin
  Result := '';
  NeedOBS := AllowOBSAndFFmpegInstall and not OBSInstalled;
  NeedFFmpeg := AllowOBSAndFFmpegInstall and not FFmpegInstalled;
  NeedMediaMTX := not MediaMTXInstalled;
  if not (NeedOBS or NeedFFmpeg or NeedMediaMTX) then
    Exit;

  DownloadPage.Clear;
  if NeedOBS then
    DownloadPage.Add('{#OBSUrl}', '{#OBSInstaller}', '{#OBSHash}');
  if NeedFFmpeg then
    DownloadPage.Add('{#FFmpegUrl}', '{#FFmpegArchive}', '{#FFmpegHash}');
  if NeedMediaMTX then
    DownloadPage.Add('{#MediaMTXUrl}', '{#MediaMTXArchive}', '{#MediaMTXHash}');
  DownloadPage.Show;
  try
    try
      DownloadPage.Download;
    except
      Log(GetExceptionMessage);
      Result := Format('No se pudo descargar o verificar %s. Comprueba la conexión y vuelve a intentar.',
        [DownloadPage.LastBaseNameOrUrl]);
    end;
  finally
    DownloadPage.Hide;
  end;
  if Result <> '' then
    Exit;

  if NeedMediaMTX then begin
    MediaMTXFolder := ExpandConstant('{tmp}\mediamtx-release');
    try
      if not ForceDirectories(MediaMTXFolder) then
        RaiseException('No se pudo crear el directorio temporal de MediaMTX.');
      ExtractArchive(ExpandConstant('{tmp}\{#MediaMTXArchive}'), MediaMTXFolder, '', True, nil);
      if not (FileExists(AddBackslash(MediaMTXFolder) + 'mediamtx.exe') and
        FileExists(AddBackslash(MediaMTXFolder) + 'LICENSE')) then
        RaiseException('El ZIP verificado no contiene el ejecutable o la licencia de MediaMTX.');
    except
      Log(GetExceptionMessage);
      Result := 'No se pudo preparar MediaMTX. Comprueba el espacio disponible y vuelve a intentar.';
      Exit;
    end;
  end;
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

function AgentMaintenanceCode(Action: String): Integer;
var
  ExitCode: Integer;
  ProgramPath: String;
begin
  ProgramPath := ExpandConstant('{app}\PsycodeAgent.exe');
  Result := 0;
  if FileExists(ProgramPath) then begin
    Result := 1;
    if Exec(ProgramPath, Action, '', SW_HIDE, ewWaitUntilTerminated, ExitCode) then
      Result := ExitCode;
  end;
end;

function AgentMaintenance(Action: String): Boolean;
begin
  Result := AgentMaintenanceCode(Action) = 0;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  InstalledVersion, PackageVersion: Int64;
  InstalledText: String;
  StopCode: Integer;
begin
  Result := '';
  if RegQueryStringValue(HKCU, 'Software\Psycode\Agent', 'Version', InstalledText)
      and StrToVersion(InstalledText, InstalledVersion)
      and StrToVersion('{#AppVersion}', PackageVersion)
      and (ComparePackedVersion(InstalledVersion, PackageVersion) > 0) then
  begin
    Result := 'Ya hay una versión más reciente de Psycode Agent instalada.';
    Exit;
  end;
  Result := PrepareDependencies(not AutomaticUpdate);
  if Result <> '' then
    Exit;
  if AutomaticUpdate then begin
    StopCode := AgentMaintenanceCode('maintenance-stop-idle');
    if StopCode = 2 then
      Result := 'El agente está atendiendo una sesión o una orden. Reabre el asistente y actualiza cuando termine.'
    else if StopCode <> 0 then
      Result := 'No se pudo confirmar el cierre del agente. Reabre el asistente y comprueba el diagnóstico.'
    else
      ResumeOnExit := True;
  end else if not AgentMaintenance('maintenance-stop') then
    Result := 'No se pudo confirmar el cierre del agente. Comprueba el diagnóstico y vuelve a intentarlo.';
end;

procedure RemoveObsoleteMetadata;
var
  Directory: String;
  Found: TFindRec;
begin
  Directory := ExpandConstant('{app}\_internal\');
  if FileExists(Directory + 'psycode_agent-{#AppVersion}.dist-info\METADATA') and
     FindFirst(Directory + 'psycode_agent-*.dist-info', Found) then begin
    try
      repeat
        if (Found.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0) and
           (Found.Name <> 'psycode_agent-{#AppVersion}.dist-info') then
          if not DelTree(Directory + Found.Name, True, True, True) then
            Log('No se pudo retirar metadatos obsoletos de Psycode Agent.');
      until not FindNext(Found);
    finally
      FindClose(Found);
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ExitCode: Integer;
begin
  if CurStep = ssPostInstall then begin
    RemoveObsoleteMetadata;
    if AgentMaintenance('maintenance-resume') then
      ResumeOnExit := False
    else
      SuppressibleMsgBox('Abre el asistente y usa Guardar e iniciar para recuperar el inicio automático.',
        mbInformation, MB_OK, IDOK);
  end else if (CurStep = ssDone) and AutomaticUpdate then
    if not Exec(ExpandConstant('{app}\PsycodeAgent.exe'), '', '', SW_SHOWNORMAL, ewNoWait, ExitCode) then
      SuppressibleMsgBox('La actualización terminó. Abre Psycode Agent desde Inicio.', mbInformation, MB_OK, IDOK);
end;

procedure DeinitializeSetup;
begin
  if ResumeOnExit then
    AgentMaintenance('maintenance-resume');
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
