# Revisión de funcionamiento y validaciones pendientes

> Este informe corresponde a la integración histórica con OBS. Para la versión
> con micrófono directo, consulta [Captura local](CAPTURA-LOCAL.md) y
> [Validación de aceptación en Windows](INSTALACION-WINDOWS.md#validación-de-aceptación-en-windows).

> Actualización documental del 28 de octubre de 2026: el fallo de fixture cruzado
> descrito en este informe histórico fue corregido después en consultoria-bn
> (`tests/cross/test_http_integration.py` registra el journal y el ACK de inicio).
> La revisión del servidor lo documenta en `docs/REVISION-FUNCIONAMIENTO-SERVIDOR.md`.
> Los workflows del agente fueron retirados. Para probar las revisiones actuales,
> seguir [Pruebas con el servidor](PRUEBAS-CON-SERVIDOR.md); los resultados que
> siguen corresponden a la ejecución original y no se reescriben como evidencia nueva.

Fecha local: 27 de octubre de 2026 (America/Santiago).
Repositorio revisado: `psycode-agent`, desde
`8738dad698a4d88fb6e316d625c7c3a6623cb97f`, más los cambios locales de esta revisión.
Plan de referencia: `consultoria-bn/docs/PLAN-SEPARACION-AGENTE-SERVIDOR.md`.

**Resultado:** las pruebas ordinarias del agente pasan en macOS. Se encontraron
y corrigieron errores reales; esto no acredita ausencia absoluta de bugs ni
aprueba todavía el funcionamiento institucional en Windows. La suite cruzada
del servidor conserva un fallo de fixture descrito abajo. No se modificó código
del servidor ni se publicó, desplegó o instaló inicio automático.

## Evidencia nueva

Entorno: macOS 26.6.1 arm64, Python 3.12.13. Dependencias instaladas desde `uv.lock`:
httpx 0.28.1, websockets 16.1.1, obsws-python 1.8.0 y pytest 8.4.2.

| Comprobación | Resultado / alcance |
|---|---|
| `uv sync --locked --no-editable --extra smile --reinstall-package psycode-agent` | Instalación reconstruida; todos los `.py` instalados coinciden byte a byte con `src/psycode_agent/`. |
| `uv run --no-sync pytest -q` | 145 pruebas aprobadas; unitarias, contratos e integración local. Sin OBS ni FFmpeg real. |
| `uv run --no-sync psycode-agent --help` | Entrada ejecutable correcta; sin iniciar captura. |
| `uv build --wheel` | Wheel construido; todos sus módulos coinciden byte a byte con el código revisado. |
| Contratos | Hashes y fixtures aprobados; los ocho archivos versionados coinciden con los del servidor disponible durante la revisión. |
| Separación | La prueba de imports prohíbe backend, Django, MongoDB y Speechmatics. La integración cruzada también instala el agente en un entorno aislado. |
| Smile | Pruebas sintéticas de normalización, alcance, descarga fallida y reintento estable; hash de procedencia conservado. Sin login institucional. |
| `git diff --check` | Sin errores de whitespace. |
| FFmpeg/ffprobe | No están en el PATH de este Mac. Las tres pruebas optativas de `tests/hardware` no se ejecutaron. |
| Windows, Linux y Python 3.13 | No ejecutados en esta revisión. El workflow existente contempla Windows/Linux y Python 3.12/3.13; no se atribuyen resultados de CI. |

Wheel: `dist/psycode_agent-1.0.0-py3-none-any.whl`.
SHA-256: `2b3acf48a1d795a2ac496b9ffa89f45faba14a4332b2a681e288947a2d1528d4`.
El wheel está ignorado por Git; reconstruirlo para una distribución posterior.

La primera ejecución dio 120 pruebas sobre una instalación preexistente que no
coincidía con dos módulos del checkout. Ese resultado **no se usa para validar
el código fuente**. La evidencia válida es la ejecución posterior a reinstalar y
comparar los archivos. No se reutilizaron las cifras históricas de
`RESULTADO-SEPARACION.md` ni `VERIFICACION-SEPARACION.json` como resultado actual.

## Correcciones realizadas y regresiones

Se escribieron pruebas que fallaron antes de aplicar las correcciones.

| Problema reproducido | Corrección / prueba |
|---|---|
| Subidor global y recuperación enviaban antes del ACK de inicio. | `UploadQueue` consulta el inicio confirmado de **esa sesión** en `CommandJournal`, antes de consumir intentos. `test_runtime_uploads.py` cubre ACK demorado y perdido con runtime/coordinador/runner reales y dependencias externas simuladas. `test_upload_authorization.py` cubre journal ausente, preparado, ejecutado, confirmado y otra sesión. |
| Un ACK tardío activaba una captura vencida, revocada o fallida. | El coordinador verifica estado y plazo bajo un lock antes de activarla. Conserva el ACK durable y permite el cierre conservador. `test_late_start_receipt.py`. |
| Un inicio entregado después de una detención podía reabrir esa misma sesión. | Se comprueba la intención durable de corte antes de crear el runner, también tras reiniciar el coordinador. `test_start_delivered_after_stop_cannot_reopen_same_session`. |
| Revocar durante el ACK cortaba FFmpeg, pero OBS podía seguir esperando la red. | `request_stop` solicita el corte y detiene las salidas en un hilo independiente; se espera su finalización antes de liberar el coordinador. `test_stop_command_cuts_obs_while_start_ack_is_blocked`. |
| Fallo parcial al iniciar OBS podía omitir otro intento de corte. | Se intenta detener después de un inicio parcialmente fallido; se cancela el timer y se solicita detener el runner. `test_partial_obs_start_failure_still_attempts_both_output_shutdown`. |
| Un fallo en `stop_stream` impedía intentar `stop_record`. | Se intentan ambas salidas y se verifica el estado final; no se confirma éxito si siguen activas. `test_obs_controller.py`. |
| Al pasar de ACK de detención fallido a exitoso, el outbox podía conservar el fallo si se perdía la nueva respuesta. | La transición a éxito se persiste **antes** de enviarla; se valida la respuesta anterior. Reproducción y replay tras reinicio en `test_control.py`. |
| Cerrar WS antes de `ready`, o recibir HTTP 503, terminaba el agente sin su política de reconexión. | Cierre/EOF y HTTP 500/502/503/504 se traducen a fallos transitorios; 401/403 siguen siendo rechazos. Se cierran conexiones incompletas. `test_control.py`, incluido socket local real. |
| `retry-uploads` no negociaba audio v2 ni reenviaba ACK pendientes. | Abre control, reenvía ACK, negocia capacidades y recién entonces restablece intentos. Conserva metadatos temporales; también exige journal confirmado. `test_operational_cli.py`. |
| `cleanup-recordings` podía borrar sin comprobar OBS detenido. | Exige estado explícito de ambas salidas inactivas antes de borrar. Si OBS no está disponible, conserva archivos. `test_operational_cli.py`. |
| Las instrucciones podían probar una instalación vieja. | README y AGENTS exigen `--reinstall-package psycode-agent` después de cambiar fuentes con instalación no editable. |

El heartbeat del hilo independiente usa ahora el intervalo negociado. No se
cambiaron contratos, dependencias, el extractor Smile ni la autorización central.

Los WAV antiguos sin journal de inicio confirmado quedan pendientes sin consumir
intentos. **No crear ni editar confirmaciones manualmente para habilitarlos.**
Restaurar el journal original y reconciliar con el servidor; si falta evidencia,
mantener intervención explícita. El script de migración copia fragmentos, pero
no sustituye la migración de journals documentada en el README.

## Integración cruzada: fallo histórico corregido posteriormente en el servidor

Se ejecutó desde el servidor, con el wheel identificado arriba:

```sh
uv run --no-sync python -m tests.cross.run --agent-wheel /ruta/absoluta/psycode_agent-1.0.0-py3-none-any.whl
```

El proceso avanzó por las comprobaciones de dos procesos ASGI, agente instalado
aislado, WS/HTTP reales, sustitución de conexión, ACK perdido tras commit,
upload idempotente, agenda durable/coordinador, detención/secuencia, análisis
simulado con hablante desconocido y runtime autónomo con OBS/FFmpeg simulados.
Después falló en el bloque final de seis pruebas históricas: **cinco pasan y una
falla**. La suite completa devuelve código 1; no se declara aprobada.

Fallo exacto:
`tests/cross/test_http_integration.py::AgentHTTPIntegrationTests.test_upload_queue_contra_api_django`.
Espera `uploaded == 1`, obtiene `0`.

El fixture crea un WAV y usa `AgentConfig` autónoma sin `agent_state_root` temporal
ni journal local de inicio. La nueva protección lo retiene correctamente aunque
la sesión del fixture central ya esté activa. Además, ese fixture puede consultar
la raíz de estado predeterminada del usuario; debe aislarla.

Acción para el responsable del servidor: en el fixture, usar una raíz temporal
explícita y representar el inicio sintético con su orden/journal confirmado por
el control simulado. Conservar el caso inverso: sin confirmación, cero uploads,
cero intentos y WAV intacto. No desactivar la protección en producción ni marcar
audio real como confirmado para hacer verde una prueba. Repetir los seis casos y
la suite cruzada completa con un wheel nuevo si cambian las fuentes. Este cambio
de fixture quedó pendiente para no modificar el servidor como efecto lateral.

## Lista para los compañeros: Windows y entorno real

Usar una PC de prueba, datos sintéticos y el servidor de pruebas. No usar audio
clínico ni claves de proveedores. Registrar evidencia por versión y por box.
Las siguientes casillas están **pendientes**, no son resultados aprobados.

1. [ ] **Instalación Windows limpia, Python 3.12 y 3.13.** Ejecutar los comandos
   siguientes. Confirmar que el módulo proviene de la instalación prevista y que
   no necesita el checkout del servidor. Repetir en Linux o revisar un run de CI
   correspondiente al cambio exacto para cerrar también esa plataforma.

   ```powershell
   uv sync --locked --no-editable --extra smile --reinstall-package psycode-agent
   uv run --no-sync pytest -q
   uv run --no-sync psycode-agent --help
   uv build --wheel
   ```

2. [ ] **FFmpeg sintético.** Instalar FFmpeg/ffprobe según el entorno institucional
   y comprobar su PATH bajo la cuenta operadora y bajo la tarea programada.
   Ejecutar `uv run --no-sync pytest -q tests/hardware`. Son tres pruebas:
   fragmentación 10/10/7 s con solapamiento exacto, captura continua detenible y
   captura que continúa durante un upload lento. No prueban OBS/RTSP real.
3. [ ] **ACL, atomicidad y locks Windows.** Bajo una cuenta sin privilegios, probar
   estado en NTFS, rutas con espacios/acentos, creación/reemplazo de manifiestos,
   exclusión de otro proceso y reapertura tras cierre forzado. Comprobar que otra
   cuenta ordinaria no puede leer `.env`, audio, journals ni reportes. Revisar
   reparse points/enlaces y ACL heredadas en carpetas preexistentes. La rama
   `ctypes`/`msvcrt` de `filesystem.py` no se ejecuta en macOS.
4. [ ] **Inicio automático.** Revisar y probar `scripts/install-startup.ps1` bajo
   la cuenta interactiva de OBS. Verificar política de ejecución PowerShell, PATH,
   directorio de trabajo, permisos, login, reinicio y ausencia de procesos dobles.
   No se demuestra funcionamiento de OBS sin sesión interactiva. Detener mediante
   `psycode-agent stop` y esperar salida antes de actualizar.
5. [ ] **OBS → SRT → MediaMTX → RTSP → FFmpeg.** Confirmar dónde está MediaMTX y
   las rutas/puertos reales de cada box; el repositorio no demuestra su ubicación
   institucional. Con una orden central sintética, medir primer audio, canales,
   PCM16/16 kHz/mono, checksum, perfil 10 s/1 s y copia completa de OBS.
6. [ ] **Revocación y fin autorizado físicos.** Revocar a mitad de fragmento y
   mientras se espera ACK/upload. Cortar WSS, bloquear RTSP y adelantar/atrasar el
   reloj. Medir por separado fin de WAV y fin de grabación/streaming OBS. Acordar
   y registrar la cota de detención aceptable; los mocks no miden drivers,
   buffers, MediaMTX ni la serialización de operaciones OBS.
7. [ ] **ACK perdido y recuperación real.** Demorar el ACK más que el primer
   fragmento; comprobar que no sale HTTP antes de confirmación. Perder la respuesta
   después del commit, duplicar órdenes y reiniciar. No duplicar captura ni cambiar
   instante, bytes, checksum o identidad; un ACK tardío no debe reactivar captura.
   Verificar journal/outbox y `last_sequence`, incluido `-1` sin audio.
8. [ ] **Disco y cortes de energía/proceso.** Simular disco bajo y error de escritura
   en un volumen de prueba; verificar parada controlada. Forzar cierre durante
   publicación de WAV/manifiesto/ACK y recuperar sin sobrescribir pendientes.
   Actualizar con backlog y comprobar conservación. Los tests de simulación no
   demuestran durabilidad ante un apagón real ni comportamiento del antivirus.
9. [ ] **Transporte institucional.** Validar HTTPS/WSS, certificados/CA, proxy,
   firewall, autenticación por box, carga máxima, desconexión y reconexión. Las
   pruebas locales no verifican el certificado ni la red del despliegue real.
   Mantener validación TLS; nunca incluir credenciales en URLs.
10. [ ] **Smile real, solo colector designado.** Con el extractor HTTP incluido, verificar
    login, zona horaria, campos y boxes asignados, reporte vacío válido frente a
    descarga fallida, antigüedad de revisiones y reintento de los mismos bytes.
    Probar red institucional, TLS y acceso al perfil bajo la cuenta operadora. Si se usa `SMILE_COMMAND`,
    revisar expresamente rutas Windows con espacios/comillas: su tokenización
    usa `shlex` y no fue validada con CreateProcess. El camino incluido usa una
    lista de argumentos separada y también requiere validación institucional.
11. [ ] **Capacidad y recuperación con cinco boxes.** Sesiones simultáneas,
    backlog/reintentos, disco, CPU, red, recolección independiente, parada ordenada
    y actualización conservando estado. No se ejecutó carga de cinco equipos.
12. [ ] **Alcance Smile y servidor.** El contrato extraído tiene ocho campos de
    cita/box, sin pacientes, psicólogos ni supervisores. El plan esperaba un
    alcance mayor: aclararlo con el responsable y, si corresponde, versionar el
    contrato en ambos lados. Esta revisión no inventa ni añade identidades.
    Confirmar también despliegue/migraciones/coordinador y trabajadores centrales;
    las pruebas locales no certifican su operación en el VPS.

Plantilla de evidencia para cada casilla: responsable, fecha, Windows/Python y
versiones OBS/MediaMTX/FFmpeg, revisión/wheel, box sintético, pasos, resultado
esperado/observado, métricas, fallo técnico y ubicación de evidencia saneada.
No adjuntar secretos, reportes institucionales ni audio real.

## Referencias de documentación consultadas

- [websockets 16: cliente síncrono](https://github.com/python-websockets/websockets/blob/16.0/docs/reference/sync/client.md),
  consultado mediante Context7 para excepciones de conexión/recepción.
- [uv: caché y reinstalación](https://github.com/astral-sh/uv/blob/main/docs/concepts/cache.md),
  consultado mediante Context7 para evitar validar instalaciones desactualizadas.
- `docs/CAPTURA-LOCAL.md`, `docs/SMILE-ORIGEN.md` y
  `docs/SMILE-PROVENANCE.json`: topología y procedencia conservadas.
