# Continuidad de captura y recuperación local

La captura, el transporte de control y la cola de envío tienen ciclos separados.
Una caída HTTPS/WSS no amplía ni termina anticipadamente la ventana central ya
recibida. El plazo local monotónico y la detención de OBS siguen siendo
obligatorios. Un reinicio reconcilia y detiene restos de captura; no inicia una
grabación sin una orden central vigente.

## Valores iniciales

| Parámetro | Valor |
|---|---|
| `AUTONOMY_HOURS` | 24 horas acumuladas de audio autorizado |
| `WAV_BUDGET_BYTES` | 5368709120 (5 GiB para fragmentos) |
| `CLOSE_RESERVE_BYTES` | 268435456 (256 MiB físicamente asignados) |
| `STORAGE_WARNING_HOURS` | 4 horas restantes |
| `STORAGE_CRITICAL_HOURS` | 1 hora restante |
| `CHECKPOINT_INTERVAL` | 1 segundo como máximo |

WAV PCM16/16 kHz/mono con perfil 10/1 genera aproximadamente 128 MB decimales por
hora, 3,072 GB en 24 horas, más manifiestos. La copia completa de OBS requiere
capacidad adicional según su tasa de escritura observada. El cálculo de
autonomía no convierte espacio compartido con otras aplicaciones en capacidad
garantizada. Usar almacenamiento local privado y dimensionar el volumen antes
de instalación. Aumentar la reserva si el cierre de OBS requiere más espacio.

La reserva se escribe realmente; no se obtiene con un archivo disperso.
Al detectar agotamiento se libera exclusivamente esa reserva, se solicita
detención y se guarda el estado. Ninguna limpieza de capacidad elimina WAV
pendientes. `status`/`diagnose` informan capacidad y reserva, además de la cola.

## Identidad y recuperación

Cada reintento conserva WAV, checksum, `session_id`, secuencia y `captured_at`.
`MAX_RETRIES` limita una solicitud; una caída temporal no agota la vida del
pendiente. Los rechazos permanentes requieren intervención por sesión y no
impiden enviar otras sesiones. Los envíos siguen exigiendo inicio confirmado
durablemente en el journal de esa sesión.

El publicador conserva intención con identidad y checksum antes del WAV. Los
renames y cambios de journal/ACK/manifiesto usan publicación durable. El audio
en curso tiene PCM incremental y metadatos originales; la recuperación produce
un parcial únicamente si su secuencia no estaba publicada. Un WAV ya cerrado
no se regenera. Archivos sin evidencia suficiente se conservan en cuarentena;
no se deducen fechas ni autorizaciones usando `mtime`.

El fin físico se conserva en `<box>/session-state/` antes de depender de la red.
Su confirmación aditiva separa detener la captura de recibir todos los WAV.
Una última secuencia desconocida se comunica como `null`, con intervención
central, en lugar de inventar un ACK de detención exitoso.

Los cortes/reconexiones HTTPS, WSS y almacenamiento se guardan bajo
`<box>/connectivity/`. Cada evento tiene UUID estable, instante, causa técnica
y duración cuando puede determinarse. La sincronización usa
`POST /api/v1/internal/agent-events`; una respuesta perdida reenvía los mismos
UUID. El historial no contiene audio, tokens ni mensajes libres de proveedores.

## Compatibilidad y operación

Actualizar/migrar primero el servidor y después el agente. Los contratos de
audio v1/v2 y ACK existentes conservan su formato. Los endpoints nuevos están
descritos en `agent-events-v1.schema.json` y `capture-ended-v1.schema.json`.
Un servidor antiguo que no ofrece el endpoint de cierre conserva el flujo
legado; los eventos locales se retienen si su endpoint no está disponible.

El servidor ofrece siete días de recuperación automática desde el límite de
captura. Vencer ese plazo deja los archivos pendientes y exige intervención:
`resume_capture_reception` en el servidor. No modifica la autorización ni
permite capturar fuera de ventana. La siguiente sesión puede comenzar una vez
confirmado el cierre físico de la anterior, aunque su recepción esté pendiente.

## Verificación y límites

Las pruebas ordinarias usan audio sintético y simulan red/OBS. Las pruebas de
caída del proceso terminan subprocesos en barreras de escritura y comparan
muestras recuperadas con muestras entregadas al capturador. Registran el máximo
observado y comprueban la identidad de WAV publicados y la idempotencia.

El objetivo de pérdida máxima es **2 segundos de audio en curso**. El checkpoint
de un segundo y las pruebas de proceso no certifican apagón físico, caches del
disco, NTFS, drivers o buffers OBS/MediaMTX/FFmpeg. Medir esos componentes con
audio sintético y marcadores bajo la cuenta Windows prevista, registrando
versiones, muestras, latencia de sincronización y máximo perdido. No presentar
una prueba macOS como evidencia de Windows ni una simulación como apagón real.

La integración cruzada del servidor incluye cinco identidades y raíces, dos
sesiones por raíz, backlog de la anterior, reinicio de objetos persistentes y
respuestas HTTPS perdidas después del commit. La suite de transportes separada
usa procesos ASGI y wheel instalado; conservar ambas verificaciones.

Si los rechazos dejaron una sesión en intervención local, habilitar primero su recepción en el servidor y ejecutar `psycode-agent retry-uploads` con el agente detenido. No editar journals ni reconstruir WAV cerrados. La evidencia de esta revisión está en [VERIFICACION-CONTINUIDAD.json](VERIFICACION-CONTINUIDAD.json).
