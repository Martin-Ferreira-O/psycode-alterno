# SCRUM-92 — Vigilancia continua de audio y supervisor independiente de captura

**Proyecto:** Psycode Alterno
**Rama de desarrollo:** `feat/watchdog-captura`
**Fecha de revisión:** 6 de noviembre de 2026
**Estado de validación:** implementación y pruebas de laboratorio satisfactorias, con limitaciones operativas documentadas en la sección [Limitaciones y aceptación](#9-limitaciones-y-aceptación)
**Dependencia:** SCRUM-91 — continuidad de captura y recuperación local

> **Alcance de la evidencia:** los resultados registrados corresponden a pruebas automatizadas y a un entorno de laboratorio de dos computadores. Las mediciones obtenidas no representan garantías de operación en cualquier topología o condición de falla.

## 1. Objetivo, alcance y criterios

**Descripción de SCRUM-92:** ampliar la comprobación de primer audio y el temporizador existentes mediante vigilancia continua y supervisión independiente.
**Propósito:** detectar interrupciones del audio y asegurar el corte aunque falle el proceso principal.

Criterios de aceptación originales:

1. Detectar ausencia de avance de muestras o fragmentos aunque FFmpeg siga vivo y distinguir silencio de falta de audio.
2. Publicar estados observados de OBS/captura, último avance y antigüedad de la observación.
3. Ejecutar un supervisor independiente que asegure el corte por vencimiento de autorización o fallo vigilado.
4. Distinguir solicitud, ejecución, confirmación y fallo de STOP; una orden repetida no debe reiniciar la sesión.
5. Definir y medir un tiempo máximo de detención con el agente terminado, bloqueado y sin respuesta de red.
6. Probar suspensión, reanudación y cambios de reloj; respetar el término autorizado y reconciliar sin reactivar sesiones vencidas.

**Fuera de alcance:** interfaz de instalación, inicio manual sin autorización, validación de hardware clínico y reimplementación de los mecanismos de continuidad de SCRUM-91.

## 2. Relación con SCRUM-91

SCRUM-91 proporciona mecanismos de continuidad ante fallos de HTTPS/WSS, persistencia de fragmentos, cola de envíos, confirmaciones, recuperación de archivos, eventos de conectividad y autonomía de almacenamiento. SCRUM-92 **no reemplaza** esa funcionalidad: agrega detección de fallos de audio y supervisión de la detención física.

Referencias existentes en la rama principal del repositorio:

- [`docs/CONTINUIDAD-CAPTURA.md`](CONTINUIDAD-CAPTURA.md): política de continuidad, recuperación, almacenamiento y compatibilidad.
- [`docs/VERIFICACION-CONTINUIDAD.json`](VERIFICACION-CONTINUIDAD.json): evidencia sintética de SCRUM-91 del 2 de noviembre de 2026, incluyendo cinco agentes simulados y pruebas de continuidad. No acredita por sí misma la validación física de SCRUM-92.

**Integración:** la pérdida del backend no extiende una autorización ni implica por sí misma un fallo de captura. La vigilancia diferencia los problemas de audio/OBS de los problemas de envío o comunicación con el servidor. Los contratos de control existentes mantienen su esquema y no incorporan campos incompatibles.

## 3. Arquitectura y funcionamiento

### 3.1 Topología de laboratorio

```text
PC 2 (OBS Studio)
  OBS WebSocket :4455  <──────────── PC 1 (agente + supervisor independiente)
  Grabación local                                │
  Streaming SRT ────────────> MediaMTX (PC 1)    │
                                    RTSP ────────> FFmpeg → PCM → fragmentos
```

- **PC 1:** agente Psycode, supervisor, MediaMTX y procesamiento PCM.
- **PC 2:** OBS Studio con WebSocket habilitado, grabación y transmisión controladas remotamente.
- Ejemplo de entorno probado: OBS WebSocket en `192.168.1.99:4455`; MediaMTX/RTSP en `192.168.1.84:8554`, ruta `/sala1`.
- La ruta de grabación de OBS se configura en el **equipo que ejecuta OBS** mediante `OBSW_RECORD_DIR`, y no mediante una ruta local del PC del agente.
- Se utilizó una autorización **sintética de laboratorio**, sin pacientes ni backend institucional.

### 3.2 Vigilancia continua de audio

`pcm_progress.py` y su integración con `audio_chunker.py`, `capture_runner.py` y `runtime.py` supervisan el avance efectivo de PCM y fragmentos. La vigilancia se basa en el progreso de las muestras, no solamente en que el proceso FFmpeg exista. De esa forma puede distinguir un tramo de silencio válido (siguen llegando muestras) de una captura estancada (no llegan muestras nuevas).

`CaptureRunner.diagnostics()` presenta al menos:

```json
{
  "capture_state": "active",
  "pcm_progress": {
    "state": "...",
    "stalled": false,
    "samples_received": 0,
    "last_fragment_sequence": null,
    "last_pcm_age_seconds": null,
    "last_signal": null
  },
  "watchdog_fault": null
}
```

El objeto es **ilustrativo de la forma de los datos**, no una captura de valores reales. Los estados y contadores efectivos dependen del momento consultado.

### 3.3 Supervisión independiente

Los módulos principales son:

| Archivo | Función |
|---|---|
| `src/psycode_agent/pcm_progress.py` | Seguimiento del avance de PCM y detección de estancamiento. |
| `src/psycode_agent/supervisor_policy.py` | Política de vencimiento, heartbeat, solicitud y estados de STOP. |
| `src/psycode_agent/supervisor_session.py` | Creación y ciclo de vida del supervisor en un proceso distinto del principal; archivos de autorización y heartbeat. |
| `src/psycode_agent/supervisor_worker.py` | Vigilancia independiente y STOP físico de OBS con comprobación posterior. |
| `src/psycode_agent/session_coordinator.py` | Coordinación de autorización, START/STOP, recuperación y supervisión. |
| `src/psycode_agent/runtime.py` | Integración de monitoreo, pulsos de supervisión y observabilidad. |
| `src/psycode_agent/obs_controller.py` / `config.py` | Control de OBS WebSocket y configuración de carpeta de grabación del PC remoto. |
| `src/psycode_agent/filesystem.py` | Operaciones durables y tolerancia a bloqueos temporales de archivos en Windows. |

El supervisor dispone de una autorización con fin explícito y de un archivo de heartbeat. Si la autorización expira, llega un fallo de captura o deja de recibir actividad del agente, solicita detener las salidas OBS y **confirma su estado físico**. Si OBS no responde, se registra un fallo de parada y se permite el reintento; no se registra falsamente como confirmado.

Estados empleados en el flujo del supervisor:

```text
watching → requested → executing → confirmed
                         │
                         └──→ failed ──→ executing (reintento)
```

Los STOP repetidos no convierten una sesión terminada en una nueva autorización. La supervisión y el inicio coordinan su acceso mediante un bloqueo para limitar carreras entre START y STOP.

### 3.4 Diagnósticos y publicación

La revisión posterior corrigió un problema de aislamiento: los diagnósticos no deben escribirse en la carpeta de comandos de SCRUM-91, porque sus archivos podrían confundirse con entradas del `CommandJournal` y terminar en cuarentena.

La **publicación detallada local** se realiza bajo:

```text
<AGENT_STATE_ROOT>/<box>/observations/current.json
```

Se incluyen observación de OBS, estado de captura, información de avance PCM y, cuando corresponde, datos del supervisor. La consulta local (`psycode-agent status` / `diagnose`) calcula la antigüedad de la observación y la marca como obsoleta cuando supera el umbral de **15 segundos**. El estado simplificado enviado por WebSocket sigue respetando el contrato existente (`unknown`, `ready`, `busy`, `unavailable`); **no** se ha acreditado el envío de todos los campos detallados al backend central.

También se incorporó la medición `stop_elapsed_seconds` desde la solicitud hasta la confirmación física de STOP (incluidos reintentos cuando corresponda). Esta métrica **no es idéntica** al tiempo total desde la caída del agente hasta el cierre físico: ese tiempo incluye la detección del problema.

### 3.5 Recuperación al reiniciar

Si permanece una autorización/lease de supervisión anterior, la reconciliación solo puede retirarla después de verificar que OBS no esté grabando ni transmitiendo. Cuando OBS siga activo o su estado no sea verificable, el mecanismo conserva el bloqueo en lugar de suponer un cierre exitoso. Una sesión con autorización vencida no se reactiva mediante el proceso de recuperación.

## 4. Ambiente de pruebas

| Elemento | Configuración verificada |
|---|---|
| Sistema | Windows, PowerShell, entorno Python administrado con `uv`. |
| Rama | `feat/watchdog-captura`. |
| Box de laboratorio | `box-3`. |
| OBS | PC 2, controlado por WebSocket desde PC 1. |
| Audio | OBS → SRT → MediaMTX → RTSP → FFmpeg/PCM. |
| Datos | Audio y sesiones sintéticas; sin grabaciones clínicas. |
| Suite final reportada | **289 passed, 2 skipped**, sin fallos, ejecutada el **6 de noviembre de 2026**. |
| Script externo de validación | `VALIDAR-SCRUM92.py`, ejecutado desde el repositorio (archivo de apoyo, no parte obligatoria de la aplicación). |

Configuración de referencia para el laboratorio en PowerShell:

```powershell
$env:BOX_ID = "box-3"
$env:OBSW_HOST = "<IP_PC_OBS>"
$env:OBSW_PORT = "4455"
$env:STREAM_URL = "rtsp://<IP_MEDIAMTX>:8554/sala1"
$env:OBSW_RECORD_DIR = "<RUTA_DE_GRABACION_EN_PC_OBS>"
# OBSW_PASSWORD se proporciona mediante configuración local y no forma parte del repositorio
```

## 5. Resultados de pruebas automatizadas

Comando ejecutado en el PC 1:

```powershell
uv run --no-sync python -m pytest -q
```

**Resultado final registrado:**

```text
289 passed, 2 skipped in 21.67s
```

La ejecución posterior del script de validación devolvió asimismo `289 passed, 2 skipped in 21.37s` y `Diagnósticos: APROBADO (CLI, observación reciente/obsoleta, PCM, sin cuarentena)`.

Los grupos de pruebas agregados o ampliados abarcan:

- Avance PCM, silencio frente a estancamiento y detección de fallos en ejecución.
- Diagnósticos de captura y observaciones recientes/obsoletas; aislamiento de archivos del journal.
- Política del supervisor, motivos de STOP, idempotencia, reintentos y temporización.
- Supervisor como proceso separado, caída del agente y bloqueo sin heartbeats.
- Vencimiento de autorizaciones durante el inicio y protección frente a carreras.
- Cambios de reloj simulados, reanudación lógica y rechazo de autorizaciones expiradas.
- Reconciliación de leases y comportamiento seguro cuando OBS todavía está activo.

**Interpretación:** pasar la suite confirma esos escenarios automatizados, pero las dos pruebas omitidas deben conservar su estado real; no se consideran aprobadas por inferencia.

## 6. Pruebas físicas con OBS y resultados

El script de laboratorio se ejecutó con OBS real en PC 2 y supervisor independiente en PC 1. Antes de cada prueba las salidas de OBS se encontraban detenidas. En los casos de cierre, la condición de éxito fue la confirmación física de que **grabación y streaming quedaron en `False`**.

| Escenario | Motivo registrado | Resultado |
|---|---|---|
| Proceso principal terminado | `AGENT_UNRESPONSIVE` | **APROBADO**: STOP físico confirmado. |
| Proceso principal bloqueado sin heartbeats | `AGENT_UNRESPONSIVE` | **APROBADO**: STOP físico confirmado. |
| Fallo PCM comunicado al supervisor | `CAPTURE_FAULT` | **APROBADO**: STOP físico confirmado. |
| Solicitud STOP repetida / idempotencia | `AGENT_STOPPED` | **APROBADO**: STOP físico confirmado, sin reinicio. |
| Autorización vencida con heartbeats activos | `AUTHORIZATION_ENDED` | **APROBADO**: STOP físico confirmado. |

**Mediciones reales anteriores aportadas por la ejecución de laboratorio:**

| Condición | Medición observada | Interpretación |
|---|---:|---|
| Cese de heartbeats | **16,38 s** desde la simulación hasta el STOP confirmado | Incluye detección del heartbeat y parada física. |
| Fin autorizado, con heartbeats todavía presentes | **1,01 s** posteriores al vencimiento | Retraso observado entre vencimiento y cierre físico confirmado. |

No se dispone en este documento de un resumen numérico por cada una de las cinco pruebas físicas posteriores; sus resultados `APROBADO` sí aparecen en el registro compartido. **Estas mediciones no se presentan como cotas máximas garantizadas.**

### 6.1 Criterio 5: límite de prueba definido y medición

Se formaliza el criterio temporal usando **el punto de referencia, el umbral y la condición de aprobación que ejecuta la batería real** `VALIDAR-SCRUM92.py`. Los umbrales son *límites de aceptación de la prueba en laboratorio*, no un SLA universal del sistema:

| Escenario | Inicio de medición | Límite de aceptación de la prueba | Evidencia obtenida |
|---|---|---:|---|
| Proceso del agente terminado (`caida`) | Inicio de la espera de confirmación tras detectar la captura activa y terminar el proceso de prueba. | **36 s** | `APROBADO`: `AGENT_UNRESPONSIVE`, grabación y streaming inactivos. |
| Proceso del agente bloqueado (`bloqueo`) | Inicio de la espera de confirmación con el proceso vivo pero sin heartbeats. | **36 s** | `APROBADO`: `AGENT_UNRESPONSIVE`, grabación y streaming inactivos. |
| Fallo de avance PCM (`pcm`) | Inicio de la espera de confirmación tras reportar el fallo. | **36 s** | `APROBADO`: `CAPTURE_FAULT`, grabación y streaming inactivos. |
| Solicitud de STOP repetida (`idempotencia`) | Inicio de la espera de confirmación de STOP. | **36 s** | `APROBADO`: `AGENT_STOPPED`, sin reiniciar la captura. |
| Vencimiento de autorización (`deadline`) | Inicio de la espera de confirmación, antes de que venza la ventana autorizada. | **48 s** | `APROBADO`: `AUTHORIZATION_ENDED`, grabación y streaming inactivos. |
| OBS sin respuesta de red | Intento de STOP al fallar el acceso al OBS. | **No existe límite físico garantizable mientras dure la desconexión** | `APROBADO` en simulación de transición `failed` → `confirmed` tras recuperar la conexión; sin prueba física durante partición permanente. |

**Condición de aprobación utilizada por la batería:** antes de que venza el límite, `supervisor.status` debe registrar `stop_state=confirmed` y una consulta posterior a OBS debe devolver `recording=false` y `streaming=false`; si no ocurre, la prueba termina `NO_VALIDADO`. Los umbrales de **36 s** y **48 s** provienen del propio script de pruebas y **no demuestran** que el controlador cierre siempre dentro de esos plazos en cualquier entorno.

**Mediciones puntuales efectivas:** 16,38 s desde la interrupción de heartbeats hasta la confirmación de STOP; 1,01 s desde el fin autorizado hasta la confirmación. Las cinco ejecuciones físicas posteriores acreditan que terminaron dentro de sus ventanas de aceptación, pero los tiempos exactos de cada ejecución están en los archivos `resultado.json` de la evidencia local y no constan en el registro de consola aportado. La métrica `stop_elapsed_seconds` mide desde `requested` hasta `confirmed` e incluye los reintentos; **no** sustituye el tiempo total desde la caída o el bloqueo.

La política de supervisión utiliza **15 s** como timeout de heartbeat y un ciclo de evaluación de **0,5 s**. Estos son parámetros de detección (sin contar pausas del sistema operativo, bloqueos ni latencias de OBS), por lo que **no constituyen por sí solos un tiempo máximo de STOP físico**. El cliente OBS WebSocket configura un timeout de **5 s por solicitud**, y la comprobación de cierre puede esperar hasta **10 s**, pero los reintentos no tienen un número máximo que garantice el STOP durante una partición de red.

**Alcance del requisito “sin respuesta de red”:** una interrupción HTTPS/WSS del backend es distinta de una interrupción entre el supervisor y OBS. La primera no invalida la autorización local ni impide la vigilancia; la segunda impide comprobar físicamente el cierre hasta recuperar la comunicación. En una topología operativa con supervisor y OBS en el mismo equipo, el fallo de red hacia el backend puede aislarse de la vía de STOP; esa condición debe verificarse en el despliegue correspondiente.

**Estado del criterio 5:** las situaciones de agente terminado y bloqueado, junto a los umbrales de prueba y las mediciones reales, están **validadas en el laboratorio**. La falta de respuesta de OBS está validada en su **transición segura de fallo y reintento**. No se certifica una detención física con plazo finito durante una pérdida permanente de conectividad entre supervisor y OBS; sería técnicamente incorrecto considerarla demostrada.

## 7. Prueba de red

Se ejecutó:

```powershell
uv run --no-sync python $prueba --modo red
```

Resultado:

```text
APROBADO: falla OBS => failed; vuelve OBS => retry => confirmed
red_obs_simulada APROBADO
```

La simulación acredita la máquina de estados cuando el control OBS falla y posteriormente se restablece: primero `failed` con error `AGENT_OBS_STOP_FAILED`, después `confirmed` tras recuperar la conexión y reintentar. **No acredita** un cierre físico en tiempo finito durante una interrupción permanente entre los PC.

Debe distinguirse entre:

1. **Caída del backend HTTPS/WSS:** la autonomía de SCRUM-91 conserva la ventana autorizada y sus pendientes; el supervisor no debe depender del backend para vigilar el plazo local.
2. **Caída de la conexión desde el supervisor a OBS:** en la topología actual el PC 1 pierde la capacidad de ordenar o confirmar físicamente STOP al OBS del PC 2. La parada sigue pendiente hasta recuperar conectividad.

## 8. Suspensión, reanudación y reloj

La prueba real de suspensión usó una autorización sintética de aproximadamente **65 segundos**, con OBS inicialmente detenido; el operador debía suspender el **PC 1** al menos 75 segundos, reanudarlo y confirmar manualmente el regreso a la consola.

Historial comunicado:

- Los **dos primeros intentos** finalizaron `NO_VALIDADO`: la reanudación ocurrió antes del vencimiento autorizado.
- Dos intentos posteriores se cancelaron preventivamente porque OBS estaba activo al comenzar (`OBS YA ESTA ACTIVO`).
- El **último intento** terminó `suspension APROBADO`: autorización vencida al reanudar, STOP confirmado y rechazo de un nuevo inicio basado en esa autorización.
- Se consultó el registro de Windows mediante el proveedor `Microsoft-Windows-Kernel-Power`, evento **ID 42** (entrada a suspensión), y se observaron registros de suspensión el día de las pruebas.

**Alcance de esa prueba:** acredita la reconciliación de una autorización vencida después de suspensión declarada por el operador, con OBS **detenido**. No demuestra la capacidad del supervisor —que también se suspende si corre en PC 1— de cerrar OBS remoto **durante** el período en que PC 1 está dormido.

Los tests de política también verifican, con relojes simulados, que un reloj de pared retrocedido no amplíe indebidamente el vencimiento monotónico y que un reinicio del reloj monotónico falle de forma segura. No se modificó físicamente el reloj de Windows como parte de la evidencia comunicada.

## 9. Limitaciones y aceptación

### 9.1 Matriz de criterios

| Criterio | Evidencia | Evaluación |
|---|---|---|
| 1. Vigilancia de muestras/fragmentos, silencio vs falta de audio | Monitor PCM integrado; tests automatizados. | **Validado en pruebas automatizadas**. |
| 2. Estados OBS/captura, avance y antigüedad | Diagnósticos locales, CLI, frescura/caducidad, suite aprobada. | **Validado mediante publicación local y consulta CLI**; el contrato central solo recibe el estado abreviado. |
| 3. Supervisor independiente y corte por vencimiento/fallo | Proceso separado, cinco pruebas físicas con OBS y verificación de estado final. | **Validado en laboratorio con conectividad OBS disponible**. |
| 4. Estados STOP y no reiniciar ante orden repetida | `requested`, `executing`, `confirmed`, `failed`; reintentos e idempotencia. | **Validado con pruebas**. |
| 5. Tiempo máximo con agente terminado, bloqueado y red sin respuesta | Límites de aceptación de laboratorio definidos: 36 s para caída/bloqueo y 48 s para el escenario completo de vencimiento; pruebas físicas aprobadas; mediciones de 16,38 s y 1,01 s; fallo/reintento de red simulado. Véase §6.1. | **Validado para el laboratorio conectado**; **no garantizado** durante una partición permanente entre supervisor y OBS. |
| 6. Suspensión, reanudación, cambios de reloj y no reactivación | Suspensión manual final aprobada con OBS parado; eventos de Windows; reloj simulado. | **Validación parcial**: no se probó suspensión con OBS activo ni ajuste físico del reloj. |

### 9.2 Riesgo arquitectónico prioritario

En el laboratorio el **supervisor reside en PC 1**, mientras **OBS reside en PC 2**. Si se pierde la conexión entre ambos, ni el supervisor ni el proceso principal pueden garantizar el STOP de OBS durante el corte. Es una limitación estructural, no un resultado fallido de la prueba simulada.

Para garantizar detención bajo pérdida de red hacia el backend, la instancia de vigilancia que tiene capacidad de STOP debe estar **junto a OBS en cada box**, con control local y límites de falla medidos. Esto requiere validación en la topología de despliegue prevista; no es suficiente declarar una cota basada en una única medición remota.

### 9.3 Conclusión de aceptación técnica

La implementación de SCRUM-92 dispone de una batería automatizada satisfactoria y de pruebas físicas que confirman la detención de OBS ante pérdida de heartbeats, bloqueo del agente, falla reportada de captura, solicitud de STOP y vencimiento de autorización. Las cinco comprobaciones físicas registraron la confirmación de cierre de grabación y streaming.

El alcance de aceptación demostrado es **funcionamiento en laboratorio con conectividad entre supervisor y OBS**. Las restricciones que permanecen fuera de la evidencia actual son:

- **Tiempo máximo bajo partición de red:** se definieron límites de aceptación para las pruebas de laboratorio (36 s y 48 s) y se verificó su cumplimiento en los casos físicos ejecutados, pero no se ha establecido una cota finita de STOP físico ante una pérdida indefinida de conectividad entre PC 1 y PC 2.
- **Topología de ejecución:** el supervisor remoto del laboratorio depende de la comunicación con OBS. La supervisión local en cada box constituye una condición arquitectónica para el cierre autónomo frente a aislamiento de red.
- **Suspensión y reloj:** se comprobó la recuperación de autorización vencida tras suspensión con OBS previamente detenido y se ensayaron cambios de reloj mediante simulación; no existe evidencia de captura activa durante suspensión ni de modificación física del reloj de Windows.
- **Publicación de diagnósticos:** los detalles se consultan localmente; el estado abreviado transmitido por WebSocket conserva el contrato existente.

En consecuencia, los resultados acreditan la implementación y validación funcional de SCRUM-92 en el entorno descrito. **No acreditan una garantía universal de detención física para todas las condiciones de red y energía.**

## 10. Reproducción y trazabilidad de las pruebas

Comandos utilizados en el entorno de laboratorio:

```powershell
uv run --no-sync python -m pytest -q

$prueba = "$env:USERPROFILE\Downloads\VALIDAR-SCRUM92.py"
uv run --no-sync python $prueba --modo automaticas
uv run --no-sync python $prueba --modo red
uv run --no-sync python $prueba --modo obs
uv run --no-sync python $prueba --modo suspension
```

Las pruebas físicas se realizaron con OBS WebSocket disponible en PC 2 y las salidas detenidas antes de cada escenario. Se utilizaron autorizaciones y datos sintéticos. El escenario de interrupción permanente de red entre supervisor y OBS no formó parte de la batería física, por la limitación de control remoto descrita en la sección 9.

Los reportes locales quedaron registrados bajo `%TEMP%\SCRUM92-evidencias\`:

| Modo | Reporte |
|---|---|
| Automatizadas | `resumen-automaticas-20261106-065027.json` |
| Red simulada | `resumen-red-20261106-065031.json` |
| OBS físico | `resumen-obs-20261106-065153.json` |
| Suspensión | `resumen-suspension-20261106-065638.json` |

Los archivos JSON contienen los resultados de cada ejecución; el modo físico genera además carpetas de evidencia por escenario. El registro de pruebas reportó **289 aprobadas y 2 omitidas**, cinco escenarios físicos de OBS aprobados, una simulación de recuperación de conectividad aprobada y un último intento de suspensión aprobado.

La revisión de formato con `git diff --check` no reportó errores. Los avisos de conversión LF/CRLF correspondieron a la configuración de saltos de línea de Git en Windows.

## 11. Conclusiones

SCRUM-92 amplía la captura autorizada con vigilancia de progreso PCM, detección de interrupciones no identificables únicamente por la vida del proceso FFmpeg y supervisión independiente para la detención física de OBS. La implementación conserva los mecanismos de continuidad y recuperación asociados a SCRUM-91 y separa los diagnósticos del almacenamiento de comandos.

Las pruebas automatizadas en Windows finalizaron con **289 pruebas aprobadas, 2 omitidas y ninguna fallida**. En laboratorio, el supervisor independiente confirmó el cierre físico de OBS en los cinco escenarios evaluados. Los límites de aceptación de la batería física fueron **36 segundos** para casos de caída, bloqueo y fallo, y **48 segundos** para el ensayo completo de vencimiento (contados desde el inicio de la observación en cada prueba). Las mediciones puntuales disponibles fueron **16,38 segundos** tras el cese de heartbeats y **1,01 segundos** después del término autorizado. La recuperación posterior a una suspensión también resultó satisfactoria bajo las condiciones descritas.

El resultado es **satisfactorio para la validación funcional de laboratorio**. La capacidad de detener OBS durante una pérdida indefinida de conexión entre ambos computadores y la definición de una cota máxima universal permanecen fuera de las garantías demostradas por estas pruebas.
