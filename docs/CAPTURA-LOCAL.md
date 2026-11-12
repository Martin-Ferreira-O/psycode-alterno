# Topología de captura y MediaMTX local

La fuente SCRUM-72 describe OBS → SRT → MediaMTX → RTSP y observó versiones de
laboratorio Windows 11, OBS 32.2.1, MediaMTX 1.20.1 y FFmpeg 8.0.1. Son antecedentes,
no versiones verificadas en esta ejecución. No se encontró configuración que
identifique la ubicación institucional efectiva de MediaMTX.

El instalador Windows prepara MediaMTX 1.21.3 con una configuración local.
El supervisor lo inicia al detectar la fuente predeterminada del box, por
ejemplo `rtsp://127.0.0.1:8554/sala3`. El relay recibe SRT por UDP en
`127.0.0.1:8890` y entrega RTSP por TCP en `127.0.0.1:8554`. Si ya hay un
servidor escuchando en el puerto RTSP, el supervisor utiliza la fuente
configurada sin iniciar otro relay. Para una topología existente con otra
fuente, configura su URL en **Soporte → Cambiar fuente de audio**.

## Configurar la emisión SRT de OBS

Para usar el relay local, abre **Ajustes → Emisión** en OBS Studio. Selecciona
el servicio **Personalizado**, deja vacía la clave y usa el servidor siguiente.

```text
srt://127.0.0.1:8890?streamid=publish:sala3&pkt_size=1316
```

Cambia `sala3` por `salaN` según el box que muestra el asistente. En el perfil
de la sala, verifica el micrófono y la pista de audio seleccionada para emitir.
El agente inicia la emisión y la grabación al recibir una orden autorizada.
[Guía SRT de OBS](https://obsproject.com/kb/srt-protocol-streaming-guide).
[Publicación SRT en MediaMTX](https://mediamtx.org/docs/publish/srt).

Comprobación local bajo la cuenta de OBS:

1. Iniciar el agente desde el asistente y comprobar que MediaMTX atienda solo en loopback.
2. Ejecutar `psycode-agent diagnose` para OBS/ffmpeg/ffprobe.
3. Con una sesión sintética autorizada por el servidor, verificar pista RTSP,
   primer audio, muestras WAV 16000/mono/PCM16 y ventana de corte.
4. Interrumpir WSS, comprobar cierre por plazo y recuperación sin reinicio ciego.
5. Reiniciar la sesión Windows y verificar permisos, arranque y retención.

La validación de red institucional, cinco boxes y captura real está pendiente.
No se usa `audio_chunker` como CLI de captura manual durante operación normal.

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
