# Psycode Agents

Agente local instalado en las computadoras de las salas de psicología. El mismo programa se configura para cada sala (`box-N`): recibe órdenes del servidor central, controla la captura de audio y envía los fragmentos. El equipo designado como colector obtiene también la agenda de Smile desde la red institucional.

[Configurar en Windows](#instalación-en-una-sala) · [Configuración por CLI](#instalación-por-cli) · [Desarrollo y pruebas](#desarrollo-y-pruebas)

| Nombre | Uso |
|---|---|
| Psycode Agents | Proyecto del agente de las salas. |
| `psycode-agent` | Paquete Python y comando ejecutable. |
| `psycode_agent` | Módulo Python dentro de `src/`. |

[Borrado durable de WAV aceptados y operación](docs/LIMPIEZA-WAV-ACEPTADOS.md).

## Responsabilidades

| En esta computadora | En el servidor central |
|---|---|
| WebSocket saliente, confirmaciones y estado. | Autorización, agenda consolidada y sesiones persistentes. |
| Captura de micrófono local y fragmentación WAV. | Recepción de archivos, cola y análisis. |
| Journal y cola local que conservan pendientes tras reinicios. | Speechmatics, JEV, resultados, alertas y notificaciones. |
| Recolección de Smile en el colector designado. | Validación y aplicación de revisiones de agenda. |

El control usa **WSS**; los WAV y reportes se envían por **HTTPS**. El agente inicia las conexiones hacia el servidor. La captura comienza únicamente por una orden central vigente y se limita a su ventana autorizada. No hay un comando de inicio manual de grabación en la CLI operativa.

El paquete funciona sin Django, una base de datos central, claves de proveedores ni un checkout del servidor. El instalador Windows incluye PortAudio. El asistente local vincula el box, permite fijar el micrófono y ofrece diagnóstico. Smile se consulta por HTTPS.

## Configuración remota (SCRUM-97)

El control negocia `agent.config.v1` con un servidor compatible. Recibe ajustes
del intervalo de comunicación por PC (1–30 s). La duración de los fragmentos y
los modos «Duración fija»/«Sesión completa» se administran globalmente en
Configuración operativa del servidor. La orden de inicio entrega la duración
resuelta para esa sesión mediante `audio.chunk-config.v1/v2`; v2 usa solapamiento
cero. Los cambios globales se aplican a sesiones nuevas, sin alterar la que está
en curso. El asistente 2.1.1 no ofrece selectores locales de esos modos; los
valores locales CHUNK_DURATION/CHUNK_OVERLAP son respaldo para servidores sin
negociación, no una configuración remota por box. Informa recepción y solo confirma
aplicación después de actualizar el runtime en un punto sin captura ni
intervención de recuperación. No recibe comandos libres, URLs, credenciales,
retención ni actualizaciones del programa. El perfil negociado de una sesión
ya iniciada conserva su duración, autorización y detención.

El journal privado en `<AGENT_STATE_ROOT>/<box>/configuration/` conserva revisión
remota, revisión local, valores efectivos, último perfil válido e intención/ACK
pendientes. Su ámbito usa un hash de endpoint e identidad estable, sin guardar
URLs ni secretos. Está separado del journal de órdenes para que su recuperación
no lo trate como una orden corrupta. Las escrituras usan los mecanismos
existentes de permisos privados, lock y publicación atómica.

Un ACK perdido se repite con el mismo contenido; una versión duplicada u
obsoleta no vuelve a instalarse. Una interrupción durante la aplicación recupera
el último perfil válido y genera un fallo durable. Un recibo fallido también
restaura el perfil válido antes de anunciarlo como efectivo, esperando el fin
de la captura si corresponde. La recuperación siempre conserva la credencial
actual: no recupera secretos del journal.

Al negociar `agent.config.v1`, el heartbeat del perfil local/remoto efectivo
prevalece sobre el valor general de `ready`, también después de reconectar o
reiniciar. Runtime, planificador, coordinador, subidor y control conservan el
mismo intervalo que el journal y el reporte al servidor. Sin esa extensión se
mantiene el intervalo de `ready` del contrato anterior. La negociación, los
plazos autorizados y la prioridad de las detenciones no cambian.

La ruta existente del asistente registra cambios de micrófono después de su
parada coordinada. Los cambios de parámetros en el archivo local se detectan
al reiniciar comparándolos con su última instantánea; guardar una preferencia
sin modificar esos valores no restablece los valores por defecto sobre un
perfil remoto. Se informan también los perfiles anteriores con intervalos
fraccionarios sin redondearlos ni ampliar los parámetros editables remotamente.
Al reconectar, una revisión local nueva rechaza una intención web basada en
una revisión anterior en vez de sobrescribirla silenciosamente.

Se conservan WSS/HTTPS y las CA configuradas. Un servidor sin esta extensión
continúa usando el contrato de control anterior. Las pruebas sintéticas no
certifican micrófono físico, red institucional, tarea programada ni un nuevo
ejecutable. La distribución y validación de ese ejecutable son pasos posteriores.

## Requisitos

- Para la CLI y el desarrollo, Python **3.12 o 3.13** y [uv](https://docs.astral.sh/uv/).
- Micrófono local accesible para la cuenta que ejecuta el agente. Consulta la [guía de captura](docs/CAPTURA-LOCAL.md).
- Servidor central con soporte de `/ws/v1/agents`, credencial de máquina y reloj sincronizado.
- Solo para el colector Smile: extra Python `smile` y acceso a la red y cuenta de Smile.

GitHub Actions ofrece una ejecución manual para construir el instalador de Windows. Las menciones a una matriz Linux/Windows en los reportes de separación son históricas. Ejecutar las pruebas explícitamente y registrar el sistema utilizado. La validación de audio y red institucional se realiza con el equipo y la cuenta previstos.

## Registro y recuperación

La web registra el PC y prepara un código temporal. El agente conserva su
identidad y credencial tras caídas de red; la recuperación de vinculación se
describe en [VINCULACION.md](docs/VINCULACION.md). El comando técnico `supervise`
reinicia el proceso ante fallos y respeta la parada coordinada. La
[guía del instalador Windows](docs/INSTALACION-WINDOWS.md) describe el asistente,
la construcción del `.exe` y la validación de aceptación.

Desde **Soporte → Probar conexión con audio**, un equipo vinculado puede enviar
el audio incluido de cualquiera de los dos escenarios para comprobar la recepción,
el análisis y las alertas de prueba sin una cita. Requiere un servidor con el
diagnóstico de audio habilitado.
[Recorrido de la prueba en Windows](docs/INSTALACION-WINDOWS.md#probar-conexión-con-audio).

La prueba solicita el perfil operativo al servidor: con 600 segundos, el clip
completo de diez minutos se envía como un WAV. Con el perfil v2, 60 segundos
generan 10 WAV para ese clip, sin solapamiento. El panel informa la duración
confirmada. Si el servidor no admite esa negociación, la prueba identifica
explícitamente el perfil legado de 10 segundos. Cambiar la preferencia no altera
una prueba en curso. Los extractos de texto de las alertas son independientes
de la duración del WAV.

## Instalación en una sala

Ejecuta `PsycodeAgent-Setup-<versión>-x64.exe` con la cuenta operadora de Windows y abre
**Psycode Agent** desde Inicio. Si Windows pide autorización al registrar el inicio
automático, confírmala desde la misma cuenta. [Guía del instalador de Windows](docs/INSTALACION-WINDOWS.md).

Las capturas de esta guía muestran un servidor y un equipo de ejemplo.

### 1. Vincula el PC con su box

Genera un código temporal para la sala en **Gestión de PCs**. En **Vinculación**,
escribe la dirección HTTPS de Psycode y el código de cinco caracteres. Pulsa
**Vincular e iniciar**. Si un canje anterior quedó interrumpido, usa
**Recuperar vinculación**.

![Vinculación con los campos Servidor HTTPS y Código temporal y el botón Vincular e iniciar](docs/imagenes/asistente/vinculacion.png)

Cuando aparezca **Vinculado localmente**, comprueba que el box asignado sea el de
la sala y pulsa **Abrir Soporte**.

### 2. Selecciona el micrófono de la sala

En **Soporte**, pulsa **Cambiar micrófono** y selecciona la entrada de la cámara
del box. También puedes elegir **Predeterminado de Windows**. Pulsa
**Guardar micrófono** para aplicar la selección. Si cambiaste la entrada, el
asistente reinicia el agente de forma coordinada. El ajuste se conserva en el PC.

![Soporte con las acciones de diagnóstico, audio, inicio automático y desvinculación](docs/imagenes/asistente/soporte.png)

![Diálogo Micrófono de la sala con Cámara USB seleccionada y el botón Guardar micrófono](docs/imagenes/asistente/microfono.png)

En el equipo designado como colector, usa **Importar perfil Smile**, elige el
archivo privado de la cuenta e introduce la fuente asignada en Psycode.
[Configuración de Smile en Windows](docs/INSTALACION-WINDOWS.md#ajustar-audio-o-smile-desde-soporte).

### 3. Comprueba el estado del agente

Pulsa **Ejecutar diagnóstico**. Revisa el box, el inicio automático, el micrófono
y el último estado del control WSS. Confirma en **Gestión de PCs** que el box
aparece conectado. Si el servidor admite la prueba, **Probar conexión con audio**
permite enviar un clip incluido de cualquiera de los dos escenarios.

![Diagnóstico con tarjetas de equipo, micrófono, protección y almacenamiento, Smile y conexión](docs/imagenes/asistente/diagnostico.png)

Usa **Guardar e iniciar** para reanudar el inicio automático tras **Pausar agente**.
Para renovar la credencial, elige **Soporte → Desvincular** y confirma. El
agente conserva los datos pendientes y vuelve a **Vinculación**. Genera un nuevo
código para el mismo box y servidor.

## Instalación por CLI

Para nuevas altas, usa la [vinculación por CLI con código temporal](docs/VINCULACION.md).
El agente guarda la identidad y la credencial que asigna el servidor.

Desde la raíz de este repositorio:

```sh
uv sync --locked --no-editable --no-dev
uv run --no-sync psycode-agent --help
```

Para la computadora que además consulta Smile, usar en su lugar:

```sh
uv sync --locked --no-editable --no-dev --extra smile
```

Smile usa una sesión HTTP con cookies en memoria; no necesita Chrome, Chromium ni Playwright. Consultar [la integración Smile](docs/SMILE-ORIGEN.md).

### Configuración por box

1. Copiar el ejemplo correspondiente de `config/box-3.env.example` a `config/box-7.env.example` a un archivo privado **fuera del checkout**. Conservar cualquier configuración existente al actualizar.
2. Completar identidad del box, credenciales provisionadas y direcciones del servidor. Si necesitas fijar la entrada, configura `AUDIO_INPUT` con el nombre exacto que muestra el diagnóstico.
3. Ajustar `AGENT_STATE_ROOT` a una ruta absoluta persistente de esa computadora. Los ejemplos usan una ruta Windows; cambiarla al instalar en POSIX.
4. Restringir acceso al archivo a la cuenta operadora y seleccionar su ruta mediante `PSYCODE_ENV_FILE`.

Windows PowerShell:

```powershell
$env:PSYCODE_ENV_FILE = 'C:\ProgramData\Psycode\box-3\agent.env'
uv run --no-sync psycode-agent diagnose
uv run --no-sync psycode-agent run
```

POSIX:

```sh
export PSYCODE_ENV_FILE=/etc/psycode-agent/box-3.env
uv run --no-sync psycode-agent diagnose
uv run --no-sync psycode-agent run
```

Cada proceso necesita su propia configuración. No compartir el token, el box ni el directorio de estado entre computadoras. Los valores de ejemplo no son credenciales utilizables.

Las variables ya definidas en el entorno prevalecen sobre el archivo seleccionado. Cambiar `PSYCODE_ENV_FILE` no elimina valores exportados antes; revisar esto si el proceso sigue usando otro box o servidor. El lector no interpola expresiones `${...}` dentro de las credenciales.

### Duración operativa de fragmentos

Se recomienda mantener `CHUNK_DURATION=60`. El mínimo configurable es 10 segundos;
`CHUNK_DURATION=600` permite evaluar fragmentos de 10 minutos. Cambiar la duración
puede alterar la transcripción, la clasificación y los falsos positivos o negativos.
Los fragmentos más largos retrasan la disponibilidad de resultados. Este ajuste
local debe realizarlo personal técnico entre sesiones y requiere reiniciar el agente.
Las instalaciones que ya tengan `CHUNK_DURATION=10` conservan ese valor explícito;
la actualización no reescribe su configuración privada.

El perfil operativo nuevo negocia solapamiento cero. Una hora de audio con
fragmentos de 600 segundos produce exactamente 6 WAV y 6 trabajos centrales,
sin una cola de muestras repetidas. El último fragmento puede ser más corto
para respetar el fin autorizado y contiene audio nuevo. Los envíos siguen
esperando la confirmación del inicio de sesión.

Con un servidor compatible, la configuración operativa de la web prevalece sobre
`CHUNK_DURATION` en cada nueva sesión. Se negocia la capacidad
`audio.chunk-config.v2`; la orden `inicio` incluye `audio_chunk_overlap: 0` y
`audio_chunk_duration` resuelta
por el servidor (mínimo 10 segundos y como máximo la ventana autorizada, redondeada
hacia arriba). En modo «sesión completa», se usa la duración de esa ventana:
el primer audio puede llegar más tarde y el WAV final será parcial. El corte
local sigue impidiendo capturar fuera del plazo. El perfil permanece fijo y el
journal conserva la duración y el solapamiento recibidos; no se modifican
archivos pendientes ni perfiles ya entregados. Se anuncia también
`audio.chunk-config.v1`: sus órdenes omiten el campo de solapamiento y conservan
1 segundo. Sin negociación se conserva el perfil local existente (por defecto,
solapamiento de 1 segundo).

Instalar primero el servidor compatible y después este agente. Si uno de ambos
no anuncia la capacidad, se conserva el contrato anterior y la duración local;
la web no puede configurar agentes antiguos. No confundir guardar el ajuste con
verificar su aplicación en todos los PCs. El servidor conserva por sesión el ajuste
solicitado y el perfil efectivamente recibido. Los snapshots nuevos incluyen
`analysis_unit: "fragment"` para que el worker central aplique JEV por bloque;
la implementación de ese análisis pertenece al servidor.

### Variables principales

Los nombres y valores completos están en [.env.example](.env.example); su lectura se implementa en [config.py](src/psycode_agent/config.py).

| Variable | Significado / valor inicial |
|---|---|
| `PSYCODE_ENV_FILE` | Ruta del archivo privado; si se omite, se intenta `.env` en el directorio actual. |
| `BOX_ID` | `box-N` con N positivo; lo completa la vinculación. Los boxes 3–7 del despliegue inicial siguen siendo válidos. |
| `PSYCODE_INTERNAL_BASE_URL` | Base HTTPS del servidor central. |
| `PSYCODE_WEBSOCKET_URL` | Dirección WSS de control, normalmente terminada en `/ws/v1/agents`. |
| `PSYCODE_AGENT_TOKEN` | Token de máquina `<agent_id>.<secret>`; no es el hash del servidor ni un JWT profesional. |
| `AUDIO_INPUT` | Nombre exacto del micrófono local. Vacío usa la entrada predeterminada. En el instalador de Windows, la selección guardada en el asistente tiene prioridad. |
| `AGENT_STATE_ROOT` | Raíz absoluta persistente; por defecto `~/.psycode/capture-agent-state`. |
| `CHUNK_DURATION`, `CHUNK_OVERLAP` | Inicialmente `60` y `1` segundos; duración mínima `10`. Configuración técnica: no cambiarlos durante una sesión. |
| `HTTP_TIMEOUT`, `MAX_RETRIES`, `RETRY_BACKOFF` | Timeout HTTP, máximo de intentos por envío y base de espera: `15`, `3`, `2`. |
| `CONTROL_TICK_INTERVAL` | Revisión local de órdenes WS: `0.25` s. No es polling HTTP. |
| `HEARTBEAT_INTERVAL` | Actividad de sesión: inicialmente `30` s; el servidor también publica su intervalo en la negociación. |
| `CONTROL_MAX_FAILURES`, `RECONNECT_MAX` | Límite de fallos consecutivos (`6`) y base máxima de espera de reconexión (`30` s); se aplica jitter. |
| `MAX_CLOCK_SKEW` | Desajuste máximo aceptado frente al servidor: `30` s. |
| `CONTROL_PROXY` | `direct` por defecto; `system` usa el proxy de la cuenta. |
| `CONTROL_CA_FILE` | Bundle CA PEM exclusivo opcional para WSS. Sin este ajuste: `SSL_CERT_FILE` o certifi; se admite `SSL_CERT_DIR` adicional. |
| `MIN_FREE_BYTES` | Reserva de disco: `104857600` bytes. |
| `SMILE_SOURCE` | Fuente asignada al colector; vacío desactiva la recolección. |
| `SMILE_INTERVAL`, `SMILE_TIMEOUT` | Intervalo de recolección y timeout global del descargador: `300` s cada uno. |

La política CA y los códigos TLS del canal WSS se describen en [WSS y certificados CA](docs/WSS-TLS-CA.md). Se mantienen la verificación de certificados y de hostname.

WSS/HTTPS son obligatorios para destinos remotos; WS/HTTP se admiten en loopback para desarrollo. `COMMAND_POLL_INTERVAL` ya no pertenece a la configuración del agente.

## Comandos de operación

Todos usan la configuración seleccionada por `PSYCODE_ENV_FILE`. Ejecutar como `uv run --no-sync psycode-agent <comando>`.

| Comando | Efecto y condiciones |
|---|---|
| `run` | Ejecuta el agente autónomo y espera órdenes centrales. |
| `status` | Muestra box, pendientes y journal inconcluso. Lee estado local; no prueba conexión ni proceso activo. |
| `diagnose` | Enumera micrófonos y comprueba el formato de la entrada elegida. La verificación de muestras requiere una sesión autorizada. |
| `stop` | Solicita cierre con un archivo privado; el proceso debe atenderlo. No significa que ya terminó. |
| `recover` | Con el agente detenido, verifica el cierre del micrófono, recupera WAV y confirma órdenes de corte. |
| `retry-uploads` | Con el agente detenido y tras corregir la causa: reconecta WSS, reenvía ACK pendientes, negocia audio v2 y restablece intentos. Solo envía sesiones con inicio confirmado en el journal. |
| `retry-smile` | Retira el bloqueo de revisión; el siguiente ciclo podrá intentar de nuevo. Corregir primero la causa. |

Para detener normalmente:

```sh
uv run --no-sync psycode-agent stop
```

Esperar la salida del proceso antes de actualizar o ejecutar recuperación. También se atienden SIGINT/SIGTERM. En Windows, no usar `Stop-ScheduledTask` como parada habitual: termina el proceso sin garantizar el cierre coordinado.

### Inicio automático

En Windows, ejecuta el agente bajo la cuenta interactiva con acceso al micrófono. Usa rutas absolutas al instalar el inicio automático.

```powershell
.\scripts\install-startup.ps1 -Python C:\Psycode\agent\.venv\Scripts\python.exe -EnvFile C:\ProgramData\Psycode\box-3\agent.env
Start-ScheduledTask -TaskName PsycodeAgent
```

El script registra una tarea al iniciar sesión y ajusta permisos del directorio de configuración. No equivale a demostrar captura sin sesión interactiva. El ejemplo POSIX está en [scripts/psycode-agent.service](scripts/psycode-agent.service); adaptar usuario, rutas y acceso al micrófono antes de instalarlo.

## Grabaciones, reintentos y actualizaciones

El audio enviado es WAV PCM mono, 16 kHz y 16 bits. La secuencia comienza en cero por sesión. Cada archivo conserva `session_id`, secuencia, fecha original y checksum SHA-256 durante todos sus reintentos.

Una confirmación HTTP válida de aceptación durable permite eliminar el WAV local. No significa que el análisis haya terminado. Timeouts y respuestas ambiguas conservan el archivo. Rechazos permanentes o intentos agotados requieren intervención; no renumerar fragmentos ni asignarlos a otra sesión para conseguir aceptación.

```text
<AGENT_STATE_ROOT>/
  agent.lock
  fragments/<session_id>/             WAV pendientes y manifiestos
  microphone.lock                    Bloqueo del proceso que posee el micrófono
  <box>/<command_id>.json             Journal de órdenes
  <box>/ack-outbox/                   Confirmaciones pendientes
  <box>/smile/                        Recolección y reportes pendientes
```

El journal usa estados `prepared`, `executed`, `acknowledged`. Al arrancar, el agente comprueba que el micrófono esté libre y reconcilia las sesiones inconclusas del journal. Un lock impide dos agentes sobre la misma raíz. Se aplican permisos privados con 0700 en POSIX y ACL en Windows.

En Windows, el asistente ofrece [actualizaciones desde Psycode](docs/INSTALACION-WINDOWS.md#actualizaciones-desde-psycode). Para actualizar por CLI, solicitar parada, comprobar que terminó, respaldar el estado, instalar la nueva versión y conservar `PSYCODE_ENV_FILE` y `AGENT_STATE_ROOT`. Actualizar el código no debe vaciar esas carpetas. Para migrar una instalación anterior, sigue [Actualizar desde una instalación con OBS](docs/CAPTURA-LOCAL.md#actualizar-desde-una-instalación-con-obs).

Para copiar fragmentos de una instalación anterior, con ambos procesos detenidos:

```sh
uv run --no-sync python scripts/migrate-state.py --old-fragments /ruta/anterior/fragments --state-root /ruta/persistente
```

El script conserva el origen y exige un destino de fragmentos vacío. No migra ni reescribe journals existentes.

## Smile

Configurar `SMILE_SOURCE` y credenciales solo en el colector designado por el servidor. La recolección funciona independientemente de la captura y conserva la operación y los bytes si debe repetir un envío.

La configuración incluye `SMILE_USER`, `SMILE_PASSWORD`, `SMILE_URL`, `SMILE_CA_FILE`, `SMILE_TIMEOUT_SECONDS` y `SMILE_TIMEZONE`. `SMILE_COMMAND` permite envolver otra instalación del extractor existente; recibe la ruta de salida como último argumento y requiere `SMILE_FORMAT` coherente. El timeout global `SMILE_TIMEOUT` limita el subproceso; `SMILE_TIMEOUT_SECONDS` limita cada operación de red.

El extractor HTTP tiene procedencia y checksums documentados. Usa el login y formularios del material entregado por el laboratorio; conserva el JSON nativo para sincronizar todos los boxes asignados. La exportación XLSX original por HTTP está disponible con `--formato xlsx --boxes 3 --salida /ruta/privada/agenda.xlsx`. El XLSX integrado exige una recolección central de un solo box; no combina archivos ni amplía el contrato. Se conserva `interpolate=False` al leer el `.env` y la verificación TLS. Si se usa una CA institucional, indicar su PEM en `SMILE_CA_FILE`; la URL debe coincidir con el certificado. `SMILE_IGNORE_HTTPS_ERRORS=true` se rechaza y requiere corregir esa configuración antes de migrar. Un error de salida deja un bloqueo de revisión; corregir su causa antes de ejecutar `retry-smile`.

**Contrato actual:** array JSON con `smile_cita_id`, `box`, `smile_box_id`, `fecha`, `hora_inicio`, `duracion_minutos`, `estado`, `codigo_estado`. Esta versión no extrae pacientes, psicólogos ni supervisores. El servidor admite también el Excel anterior como contrato separado. Ver [origen de Smile](docs/SMILE-ORIGEN.md) y [schema nativo](contracts/smile-native-v1.schema.json).

## Desarrollo y pruebas

Leer [AGENTS.md](AGENTS.md) antes de modificar el programa. El entorno de desarrollo incluye las dependencias `dev` y el extra que usa CI:

```sh
uv sync --locked --no-editable --extra smile
uv run --no-sync pytest -q
uv run --no-sync psycode-agent --help
```

Para ejecutar las pruebas del asistente de Windows con un perfil simulado,
añade `--extra desktop` al comando de sincronización.

**Con `--no-editable`, ejecutar `uv sync --locked --no-editable --extra smile --reinstall-package psycode-agent` después de editar `src/` y antes de probar.** Repetir solamente `uv sync` puede conservar la instalación anterior por su caché. `uv run --no-sync` usa el paquete instalado; por sí solo no incorpora cambios del código fuente. Esta instalación evita problemas observados con archivos `.pth` ocultos en algunos entornos macOS. En un entorno editable compatible puede usarse `uv sync --locked --extra smile`.

`.gitattributes` conserva finales de línea LF también en Windows, incluso con `core.autocrlf=true`, y excluye el Excel binario de la conversión. Los hashes de procedencia de Smile y del manifiesto de contratos verifican bytes exactos: convertir LF a CRLF los invalida aunque el texto se vea igual. Conservar esos hashes; usar un checkout nuevo si uno anterior ya convirtió los archivos a CRLF y reinstalar el paquete antes de probar.

Prueba dirigida y construcción del paquete:

```sh
uv run --no-sync pytest -q tests/unit/test_runtime_safety.py tests/contract
uv build
```

La suite predeterminada comprende `tests/unit`, `tests/contract` y `tests/integration`. Usa micrófonos, red y proveedores simulados.

**Para probar este agente junto con el servidor**, sigue [Pruebas con consultoria-bn](docs/PRUEBAS-CON-SERVIDOR.md). La suite cruzada vive en el servidor e instala un wheel actualizado de este paquete. La guía completa está en `docs/PRUEBAS-SERVIDOR-AGENTE.md` del servidor; explica dónde ejecutar cada comando, el resultado esperado y el recorrido de integración. No se exige que las carpetas sean hermanas.

| Ruta | Responsabilidad |
|---|---|
| `runtime.py`, `__main__.py`, `config.py` | Ciclo autónomo, CLI y configuración. |
| `control.py`, `protocol.py`, `domain.py` | WebSocket, mensajes y DTO locales. |
| `agent_loop.py`, `session_coordinator.py` | Órdenes, confirmaciones y recuperación. |
| `microphone.py`, `audio_chunker.py`, `capture_runner.py` | Detección y captura de micrófono, disponibilidad de PCM y fragmentación. |
| `backend_client.py`, `upload_queue.py`, `upload_worker.py` | Envío HTTPS y cola local. |
| `command_journal.py`, `fragment_store.py`, `filesystem.py` | Persistencia, archivos privados y locks. |
| `smile.py`, `smile_scraper.py`, `smile_http.py` | Colector, extractor y sesión HTTP Smile. |

Las rutas de la tabla son relativas a `src/psycode_agent/`. No introducir dependencias del servidor para facilitar una prueba local.

## Contratos, límites y pendientes

El servidor mantiene la fuente canónica de contratos; este repositorio conserva la versión soportada en [contracts/](contracts/). Control 1.0, audio v1 compatible y v2 negociado. Una ampliación requiere schemas, fixtures, hashes y compatibilidad coordinados. Actualizar primero el servidor compatible y después los agentes.

- Los subidores y `retry-uploads` esperan la confirmación durable del inicio de cada sesión. Los fragmentos históricos sin journal confirmado permanecen recuperables y requieren reconciliación; copiar solo los WAV no los habilita para envío.
- Validar con hardware el cierre de la entrada, el primer audio y los permisos de la cuenta Windows. El fin autorizado tiene vigilancia local independiente de red, pero la cota física requiere medición.
- Un WAV cerrado antes de recibir una revocación tardía puede ser rechazado y conservarse para revisión. Su identidad y bytes no se reescriben.
- La extracción de Smile no cubre las identidades de pacientes, psicólogos y supervisores esperadas en un alcance más amplio. Ese cambio debe definirse y coordinarse con el servidor.
- Las evidencias históricas no equivalen a validar login institucional, cinco boxes simultáneos o una nueva versión del programa.

Documentación adicional: [resultado de separación](docs/RESULTADO-SEPARACION.md), [evidencia histórica](docs/VERIFICACION-SEPARACION.json), [manifiesto de extracción](docs/EXTRACCION-AGENTE.json) y [topología de captura](docs/CAPTURA-LOCAL.md).

Consulta la [validación de aceptación en Windows](docs/INSTALACION-WINDOWS.md#validación-de-aceptación-en-windows) para comprobar esta versión en cada PC.

Referencias de herramientas: [sincronización de entornos con uv](https://docs.astral.sh/uv/concepts/projects/sync/) y [sesiones HTTPX](https://www.python-httpx.org/advanced/clients/).

La política de autonomía, reserva, recuperación de archivos y eventos offline se describe en [Continuidad de captura](docs/CONTINUIDAD-CAPTURA.md).
