# Psycode Agent 1.0.0

Repositorio: [Martin-Ferreira-O/psycode-alterno](https://github.com/Martin-Ferreira-O/psycode-alterno), rama `main`.
El nombre del paquete Python sigue siendo `psycode-agent`.

Un paquete por sala; cinco configuraciones para box-3 a box-7. Control WebSocket
saliente y uploads HTTPS. No requiere Django, SQL/MongoDB, checkout del servidor,
Speechmatics ni JEV. El servidor autoriza; el programa local no inicia capturas
manuales. No hay interfaz gráfica propia.

## Instalar y ejecutar

Requiere Python 3.12/3.13, OBS con WebSocket, FFmpeg/ffprobe y audio publicado por
MediaMTX. La topología entregada fue OBS SRT → MediaMTX → RTSP/FFmpeg; la ubicación
institucional de MediaMTX no está acreditada por el código. `STREAM_URL` debe apuntar
al servidor accesible desde esa PC. La alternativa local está en
`docs/CAPTURA-LOCAL.md`; requiere validación real y no se activa por cambiar de repo.

```sh
uv sync --locked --no-editable
uv run --no-sync psycode-agent --help
uv run --no-sync psycode-agent diagnose
uv run --no-sync psycode-agent run
```

Copiar `.env.example` a un directorio privado externo a la instalación. Establecer
`PSYCODE_ENV_FILE` a su ruta absoluta. Hay ejemplos sin secretos para cada sala en `config/box-3.env.example` a `box-7.env.example`. Cada cuenta/sala tiene `BOX_ID`, token,
contraseña OBS, RTSP y `AGENT_STATE_ROOT` propios. Nunca versionar secretos o audio.
En macOS el runtime puede marcar `.pth` como ocultos y Python los ignora; la
instalación `--no-editable` usa el wheel y evita depender de esos archivos.

`AGENT_STATE_ROOT` debe ser absoluto: por defecto
`~/.psycode/capture-agent-state`. Puede mantenerse el valor existente. El journal
continúa en `<root>/<box>/<command_id>.json`, con estados prepared/executed/acknowledged.
Los manifiestos WAV conservan campos anteriores y se agregan metadatos temporales
cuando se negocia audio v2. Las carpetas `<root>/fragments`, `<root>/recordings`,
`<root>/<box>/ack-outbox` y `<root>/<box>/smile` sobreviven actualizaciones.
El directorio raíz queda protegido con permisos 0700 en POSIX y ACL en Windows.
Un lock impide dos agentes sobre el mismo estado. No reutilizar una raíz entre PCs.

No cambiar `CHUNK_DURATION`/`CHUNK_OVERLAP` durante una sesión; perfil inicial 10/1 s.
La configuración se carga al construir la CLI, sin efectos al importar módulos.
`COMMAND_POLL_INTERVAL` se retira: `CONTROL_TICK_INTERVAL=0.25` drena órdenes WS,
no consulta un endpoint remoto. Las variables antiguas OBS, HTTP y de estado se
mantienen. WSS/HTTPS son obligatorios salvo loopback de desarrollo. Desajuste de
reloj mayor de 30 s impide iniciar. El fin autorizado usa reloj monotónico y un
watchdog separado de red, uploads y heartbeat. No se extiende al reconectar.

## Parada, diagnóstico y recuperación

```sh
uv run --no-sync psycode-agent status
uv run --no-sync psycode-agent diagnose
uv run --no-sync psycode-agent stop
uv run --no-sync psycode-agent recover
uv run --no-sync psycode-agent retry-uploads
uv run --no-sync psycode-agent retry-smile
uv run --no-sync psycode-agent inventory-recordings
uv run --no-sync psycode-agent cleanup-recordings
```

`stop` pide el cierre mediante un archivo privado; también se aceptan SIGINT/SIGTERM.
La captura cierra primero y los pendientes se drenan con plazo acotado. No usar
Stop-ScheduledTask como parada normal. `recover` requiere que el agente esté parado:
detiene OBS, comunica interrupción y confirma únicamente órdenes centrales de corte;
nunca inicia una sesión nueva. Un journal inconcluso bloquea el arranque normal y
mantiene la evidencia hasta reconciliar. ACK perdidos se reenvían con el mismo
contenido incluso si el servidor ya confirmó y dejó de reentregar la orden.

Reintentos agotados o rechazos permanentes conservan WAV/manifiestos y requieren
intervención. `retry-uploads` es una acción explícita después de corregir red,
credenciales o revisar el rechazo; restablece intentos, sin cambiar bytes, secuencia,
fecha ni sesión. Si la sesión cerrada ya no acepta audio, conservarlo según la
política institucional; no renumerar, reasignar ni reabrir para forzar aceptación.
El borrado automático solo sigue una confirmación completa de archivo aceptado.

La vigilancia de disco corre cada 0.25 s y la escritura comprueba espacio antes de
publicar cada fragmento (reserva inicial 100 MiB). Un problema detiene captura y
conserva evidencia. Las grabaciones completas de OBS se guardan privadamente en
`recordings`, se inventarían por CLI y tienen retención configurable de 7 días.
Solo se limpian copias completas vencidas, al arrancar con OBS detenido o por
`cleanup-recordings`; los WAV pendientes permanecen en otra carpeta y no se borran.
Revisar copias antiguas que OBS haya dejado fuera de esa raíz antes de la migración.

Para fragmentos de la instalación anterior:

```sh
uv run --no-sync python scripts/migrate-state.py --old-fragments /ruta/anterior/fragments --state-root /ruta/persistente
```

La copia exige un destino vacío y valida manifiestos; conserva el origen. No modifica
journals existentes. Respaldar antes de actualizar y mantener las mismas rutas.

## Inicio automático y OBS

Windows: instalar bajo la cuenta interactiva que ejecuta OBS y tiene acceso al
micrófono/audio. Con OBS configurado para arrancar en esa sesión:

```powershell
.\scripts\install-startup.ps1 -Python C:\Psycode\agent\.venv\Scripts\python.exe -EnvFile C:\ProgramData\Psycode\box-3\agent.env
Start-ScheduledTask -TaskName PsycodeAgent
```

La tarea inicia al iniciar sesión, usa un único proceso y reinicios limitados.
No es un servicio de captura en Session 0: no se ha demostrado que OBS/audio
funcionen sin sesión interactiva. El script modifica solo la cuenta elegida al
ser ejecutado por el operador; no se ejecutó durante esta implementación.
La ACL usa SID de sistema/administradores para no depender del idioma de Windows;
validarla bajo la cuenta efectiva de instalación. Para POSIX hay un ejemplo
`psycode-agent.service`; validar acceso a la sesión OBS/audio antes de instalarlo.

## Smile

Solo el colector designado configura `SMILE_SOURCE` y las credenciales Smile.
La CLI existente de `/Users/martin/Downloads/smile_scraper` está incluida sin
cambios en `psycode_agent.smile_scraper`; [procedencia](docs/SMILE-ORIGEN.md).
Instalar sus dependencias y navegador en ese equipo:

```sh
uv sync --locked --no-editable --extra smile
uv run --no-sync python -m playwright install chromium
```

El programa recibe fecha/boxes asignados, escribe JSON privado y no imprime
registros en los logs del agente. `PSYCODE_ENV_FILE` selecciona el .env con
`SMILE_USER`, `SMILE_PASSWORD`, `SMILE_URL` y opciones originales. Se conserva
`interpolate=False` para contraseñas con `${...}` y TLS verificado por defecto.
La recolección corre independientemente de captura/control, con timeout global
configurable de 300 s. Un reintento de upload conserva operación y bytes.
Un error de salida del descargador bloquea nuevos intentos para evitar repetir
credenciales rechazadas: corregir el problema y ejecutar `psycode-agent retry-smile`.
`SMILE_COMMAND` es opcional para envolver otra instalación de la misma integración;
recibe la ruta de salida como último argumento; declarar `SMILE_FORMAT` acorde.

El contrato entregado es un array JSON de ocho campos de cita/box. No devuelve
pacientes, psicólogos ni supervisores; no se inventaron esas relaciones. El
servidor admite `smile.json.v1` y el Excel anterior como `smile.excel.v1`, conserva
el reporte completo y deriva la ocupación. El login/red institucional no se
validaron desde este entorno; no se usaron credenciales ni se abrió Smile.

## Contratos y pruebas

El servidor es la fuente canónica de `contracts/`. Control 1.0, audio v1 compatible
y v2 negociado. Publicar primero el servidor con v1/v2 y después el agente 1.0.0.
El servidor central debe soportar `/ws/v1/agents`; una versión anterior que solo
aceptaba uploads no permite ejecutar este agente autónomo. No hay imports de
producción entre repositorios. [Origen y extracción](docs/EXTRACCION-AGENTE.json).

```sh
uv sync --locked --no-editable
uv run --no-sync pytest -q
uv build --wheel
# Optativas, requieren FFmpeg y solo usan audio sintético:
uv run --no-sync pytest -q tests/hardware
```

La suite ordinaria incluye contratos, privacidad, locks, journal, fragmentación,
ACK perdido tras commit, reconexión y watchdog durante ACK bloqueado. OBS y red
institucional no se ejercen. CI preparada en Linux y Windows, Python 3.12/3.13;
no afirmar ejecución en esos sistemas desde pruebas locales macOS. La suite cruzada
del servidor instala un wheel identificado; no asume este directorio hermano.

Limitaciones: el corte físico de OBS/MediaMTX y el primer PTS deben validarse en
hardware; los WAV se recortan a la ventana comunicada. Un WAV cerrado antes de
conocer una revocación tardía puede rechazarse y queda conservado para revisión.
No se consumen créditos de proveedores en pruebas. Publicar el código no instala ni despliega el agente en equipos institucionales.
