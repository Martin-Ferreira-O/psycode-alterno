# Captura de micrófono local

El agente captura audio con `sounddevice` y PortAudio. En Windows utiliza
WASAPI compartido. El dispositivo seleccionado entrega PCM mono de 16 kHz y
16 bits al fragmentador. El proceso de audio valida el inicio preparado en el
journal y usa un plazo monotónico. Se cierra ante una detención, al vencer la
autorización o al perder el canal con el proceso del agente.

## Selección y diagnóstico

1. Conecta el micrófono a la computadora del box e inicia sesión con la cuenta
   que ejecuta el agente. En Windows, habilita el acceso al micrófono para
   aplicaciones de escritorio.
2. En el asistente de Windows, abre **Soporte → Cambiar micrófono**, elige la
   cámara de la sala y confirma. La base local `agent.microphone.sqlite3`, junto
   a `agent.dpapi`, guarda el identificador de Windows para ese box. El agente
   lee la selección al iniciar y la conserva aunque cambie el dispositivo
   predeterminado. Para instalaciones por CLI, `AUDIO_INPUT` sigue aceptando el
   nombre exacto mostrado por `psycode-agent diagnose`. Un valor vacío en la CLI
   o **Predeterminado de Windows** en el asistente sigue la entrada del sistema.
3. Ejecuta el diagnóstico para verificar que se detecta la entrada y se admite
   el formato solicitado. Si la cámara fijada desaparece, el agente rechaza
   el inicio de captura hasta que Windows vuelva a detectar ese identificador
   o se cambie la selección. Si una configuración por nombre coincide con
   varias entradas, el agente también rechaza el inicio.
4. Con una sesión sintética autorizada en Psycode, comprueba que llegan muestras,
   el WAV es PCM 16 kHz mono de 16 bits y el envío comienza tras confirmar el
   inicio. Corta el control WSS y verifica el cierre al final de la ventana.
   Repite con una detención central, desconexión del micrófono y reinicio local.

La detección enumera dispositivos sin grabar. En Windows, PortAudio viene
incluido en el instalador. En Linux, si la biblioteca no está disponible, se
instala con el gestor del sistema, por ejemplo `libportaudio2` en Debian.

## Actualizar desde una instalación con OBS

Detén el agente anterior y comprueba que terminó su grabación y transmisión
antes de instalar la nueva versión. Conserva la configuración privada y
`AGENT_STATE_ROOT`. Para fijar el identificador en una instalación que ya tenía
`AUDIO_INPUT` por nombre, vuelve a confirmar la cámara en **Cambiar micrófono**.
Confirma la selección por box antes de habilitar sesiones.

Los campos `OBSW_*` y `STREAM_URL` quedan obsoletos. Los journals, ACK, WAV y
manifiestos se recuperan desde las rutas existentes. Las copias completas
anteriores quedan bajo la política de retención de la institución. La rama
`main-obs` conserva el código de la integración anterior.

## Perfil operativo sin solapamiento

La capacidad `audio.chunk-config.v2` requiere `audio.v2` para transportar las
cotas PCM. La orden central `inicio` incluye `audio_chunk_duration` y
`audio_chunk_overlap: 0`; el journal conserva ambos. La capacidad v1 se sigue
anunciando y sus órdenes mantienen un segundo de solapamiento. Los perfiles
ya entregados, checkpoints, WAV pendientes y confirmaciones se conservan al
reconectar o actualizar. Un servidor rechaza una reconexión con capacidades
insuficientes para el perfil fijado.

Con 3600 s de audio y duración 600 s se generan secuencias 0 a 5: seis WAV
contiguos, sin cola de solapamiento. Cada intervalo empieza donde termina el
anterior. Si quedan muestras nuevas al detenerse, se conserva un último WAV
parcial. La autorización central y el plazo local siguen limitando la captura;
una hora de ventana autorizada puede contener menos de una hora efectiva de audio.

El diagnóstico incluido negocia `fragment_profile_version=2` por HTTPS y
recibe explícitamente `audio_chunk_overlap: 0`. Su perfil queda fijo durante
PUT/GET/DELETE; v1 conserva 1 s y la ausencia de perfil conserva 10 s/1 s.

Desde 2.0.3, el agente ancla UTC al reloj monotónico mediante el intercambio
`hello/ready`, usa un límite conservador que incluye el viaje de ida y vuelta
y vuelve a validar la orden de inicio con `sync` antes de abrir el micrófono.
La referencia y el plazo quedan fijos durante la captura. Si hay una
discontinuidad de adquisición, se conserva el parcial previo al salto y se
cierra la sesión sin comprimir la pausa. Si ya llegaron muestras y se interrumpe
el micrófono, el agente guarda el audio válido y reporta el cierre físico como
`RECOVERY_STOPPED`. Con la autorización todavía vigente y el cierre recibido,
el coordinador central puede emitir una orden para una nueva sesión. El
intervalo de la interrupción queda sin audio.

**Soporte → Ejecutar diagnóstico** y `psycode-agent status` muestran la última
causa observada. `AGENT_PCM_STALLED` indica que dejaron de llegar muestras.
`MICROPHONE_DISCONTINUITY` indica un salto de adquisición o pérdida de bloques
reportada por el controlador o la cola local. `MICROPHONE_CAPTURE_FAILED`
identifica el fallo del proceso de micrófono o de su canal PCM. El diagnóstico
se guarda localmente y un servidor compatible recibe la causa por sesión en
`fault_code`, dentro de la confirmación de cierre.

Un inicio ejecutado con primera muestra durable se reconcilia desde el journal
si el outbox todavía no existe. Los ACK rechazados de forma definitiva quedan
en `ack-outbox/intervention` junto con su código técnico. El audio de un inicio
sin confirmación permanece retenido. Si una instalación nueva carece del
historial de una detención, recupera el directorio de estado previo o revisa la
sesión en el servidor antes de resolver la secuencia final.
