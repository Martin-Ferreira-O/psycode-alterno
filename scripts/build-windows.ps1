param(
    [string]$Iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    [string]$Python = '3.12',
    [string]$TclTkNotices
)
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw 'Construye el instalador en Windows x64.' }
if (-not (Test-Path -LiteralPath $Iscc -PathType Leaf)) { throw 'Indica la ruta de ISCC.exe de Inno Setup 6.5 o posterior.' }
$Iscc = (Resolve-Path -LiteralPath $Iscc).Path
if ($TclTkNotices) { $TclTkNotices = (Resolve-Path -LiteralPath $TclTkNotices).Path }
$Root = Split-Path $PSScriptRoot -Parent
$BuildWorkspace = $null
Push-Location $Root
try {
    # Setuptools reutiliza build/lib y puede copiar módulos retirados de src.
    $StalePackage = Join-Path $Root 'build\lib\psycode_agent'
    if (Test-Path -LiteralPath $StalePackage) {
        Remove-Item -LiteralPath $StalePackage -Recurse -Force
    }
    & uv sync --locked --no-editable --extra smile --group windows-build --python $Python --reinstall-package psycode-agent
    if ($LASTEXITCODE -ne 0) { throw 'Fallo la preparacion del entorno de construccion.' }

    & uv run --no-sync python -c "import platform, struct, tkinter; assert platform.machine().lower() == 'amd64' and struct.calcsize('P') == 8; tkinter.Tcl().eval('info patchlevel')"
    if ($LASTEXITCODE -ne 0) { throw 'Usa CPython x64 con Tcl/Tk instalado.' }
    & uv run --no-sync pytest -q
    if ($LASTEXITCODE -ne 0) { throw 'Fallaron las pruebas del agente.' }
    $Version = & uv run --no-sync python -c "from importlib.metadata import version; print(version('psycode-agent'))"
    if ($LASTEXITCODE -ne 0 -or $Version -notmatch '^\d+\.\d+\.\d+$') { throw 'La version del paquete debe ser X.Y.Z.' }

    $NoticeArgs = @('packaging/windows/collect_notices.py', 'build/windows-notices')
    if ($TclTkNotices) { $NoticeArgs += $TclTkNotices }
    & uv run --no-sync python @NoticeArgs
    if ($LASTEXITCODE -ne 0) { throw 'Falta recopilar avisos del runtime.' }

    $BuildWorkspace = Join-Path ([IO.Path]::GetTempPath()) ('psycode-build-' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $BuildWorkspace | Out-Null

    $Icon = Join-Path $Root 'packaging\windows\psycode.ico'
    & uv run --no-sync pyinstaller --noconfirm --clean --onedir --windowed --noupx --name PsycodeAgent `
        --specpath $BuildWorkspace --workpath (Join-Path $BuildWorkspace 'work') --distpath (Join-Path $Root 'dist') `
        --icon $Icon --copy-metadata psycode-agent --collect-data tzdata --collect-data psycode_agent `
        --hidden-import psycode_agent.__main__ `
        --add-data "${Icon}:psycode_agent" packaging/windows/entry.py
    if ($LASTEXITCODE -ne 0) { throw 'Fallo el empaquetado del ejecutable.' }
    $Agent = Join-Path $Root 'dist\PsycodeAgent\PsycodeAgent.exe'
    $env:PSYCODE_BUILD_CHECK_LOG = Join-Path $Root 'build\self-check.log'
    Remove-Item -LiteralPath $env:PSYCODE_BUILD_CHECK_LOG -ErrorAction SilentlyContinue
    foreach ($Check in @('self-check', 'self-check-ui', '-m psycode_agent.smile_scraper --help')) {
        Write-Host "Comprobando el ejecutable: $Check"
        $Smoke = Start-Process -FilePath $Agent -ArgumentList $Check -PassThru
        if (-not $Smoke.WaitForExit(30000)) {
            try {
                $Smoke.Refresh()
                if ($Smoke.MainWindowHandle -ne 0) {
                    Write-Host $Smoke.MainWindowTitle
                    Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
                    $Dialog = [Windows.Automation.AutomationElement]::FromHandle($Smoke.MainWindowHandle)
                    $Dialog.FindAll([Windows.Automation.TreeScope]::Descendants, [Windows.Automation.Condition]::TrueCondition) |
                        ForEach-Object { Write-Host $_.Current.Name }
                }
            } finally {
                Stop-Process -Id $Smoke.Id -ErrorAction SilentlyContinue
            }
            throw "La comprobacion del ejecutable excedio el plazo: $Check"
        }
        if ($Smoke.ExitCode -ne 0) {
            if (Test-Path -LiteralPath $env:PSYCODE_BUILD_CHECK_LOG) { Get-Content -LiteralPath $env:PSYCODE_BUILD_CHECK_LOG }
            throw "Fallo la comprobacion del ejecutable: $Check (salida $($Smoke.ExitCode))"
        }
    }
    & $Iscc "/DAppVersion=$Version" packaging/windows/installer.iss
    if ($LASTEXITCODE -ne 0) { throw 'Fallo la compilacion del instalador.' }
    $Setup = Get-Item -LiteralPath "dist\PsycodeAgent-Setup-$Version-x64.exe"
    $Hash = (Get-FileHash -LiteralPath $Setup.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    "$Hash  $($Setup.Name)" | Set-Content -LiteralPath "$($Setup.FullName).sha256" -Encoding ascii
    Write-Host "$Hash  $($Setup.Name)"
} finally {
    try {
        if ($BuildWorkspace -and (Test-Path -LiteralPath $BuildWorkspace)) {
            Remove-Item -LiteralPath $BuildWorkspace -Recurse -Force
        }
    } finally {
        Remove-Item Env:PSYCODE_BUILD_CHECK_LOG -ErrorAction SilentlyContinue
        Pop-Location
    }
}
