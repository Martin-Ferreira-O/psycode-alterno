#ifndef AppVersion
  #error Ejecuta scripts/build-windows.ps1 para obtener la versión del paquete.
#endif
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
[Icons]
Name: "{userprograms}\Psycode Agent"; Filename: "{app}\PsycodeAgent.exe"
Name: "{userprograms}\Psycode Agent - Avisos"; Filename: "{app}\AVISOS.txt"
[Registry]
Root: HKCU; Subkey: "Software\Psycode\Agent"; ValueType: string; ValueName: "Version"; ValueData: "{#AppVersion}"; Flags: uninsdeletevalue uninsdeletekeyifempty
Root: HKCU; Subkey: "Software\Psycode\Agent"; ValueType: string; ValueName: "InstallDir"; ValueData: "{app}"; Flags: uninsdeletevalue uninsdeletekeyifempty
[Code]
var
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
  Log(Format('Psycode %s: %d', [Action, Result]));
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
  if AutomaticUpdate then begin
    ResumeOnExit := True;
    StopCode := AgentMaintenanceCode('maintenance-stop-idle');
    if StopCode = 2 then begin
      ResumeOnExit := False;
      Result := 'El agente está atendiendo una sesión o una orden. Reabre el asistente y actualiza cuando termine.';
    end else if StopCode <> 0 then
      Result := 'No se pudo confirmar el cierre del agente. Reabre el asistente y comprueba el diagnóstico.';
  end else begin
    ResumeOnExit := True;
    if not AgentMaintenance('maintenance-stop') then
      Result := 'No se pudo confirmar el cierre del agente. Comprueba el diagnóstico y vuelve a intentarlo.';
  end;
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

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep <> usAppMutexCheck then
    Exit;
  if CheckForMutexes('Local\PsycodeAgent.Assistant') then begin
    AgentMaintenance('maintenance-close-assistant');
    if CheckForMutexes('Local\PsycodeAgent.Assistant') then begin
      SuppressibleMsgBox('Cierra Psycode Agent desde el icono junto al reloj con «Salir del asistente» y vuelve a desinstalar.',
        mbError, MB_OK, IDOK);
      Abort;
    end;
  end;
  if not AgentMaintenance('maintenance-remove') then begin
    SuppressibleMsgBox('No se pudo detener el agente o retirar su inicio automático. Abre Soporte → Diagnóstico en Psycode Agent y vuelve a intentarlo.',
      mbError, MB_OK, IDOK);
    Abort;
  end;
end;
[Run]
Filename: "{app}\PsycodeAgent.exe"; Description: "Abrir el asistente de Psycode Agent"; Flags: postinstall nowait skipifsilent
