# Topología y alternativa local de MediaMTX

La fuente SCRUM-72 describe OBS → SRT → MediaMTX → RTSP y observó versiones de
laboratorio Windows 11, OBS 32.2.1, MediaMTX 1.20.1 y FFmpeg 8.0.1. Son antecedentes,
no versiones verificadas en esta ejecución. No se encontró configuración que
identifique la ubicación institucional efectiva de MediaMTX.

Alternativa si el servidor RTSP remoto no resulta accesible: ejecutar MediaMTX
en la misma PC, publicar desde OBS a su listener SRT local y configurar
`STREAM_URL=rtsp://127.0.0.1:8554/sala3` (cambiar sala por box). Mantener el mismo
perfil de audio OBS y la ruta del stream que ya funcione. Validar la configuración
con la versión de MediaMTX instalada; no se incluyó un YAML supuesto ni se cambió
la instalación existente.

Comprobación local bajo la cuenta de OBS:

1. Iniciar OBS/MediaMTX y comprobar listeners limitados a loopback o firewall local.
2. Ejecutar `psycode-agent diagnose` para OBS/ffmpeg/ffprobe.
3. Con una sesión sintética autorizada por el servidor, verificar pista RTSP,
   primer audio, muestras WAV 16000/mono/PCM16 y ventana de corte.
4. Interrumpir WSS, comprobar cierre por plazo y recuperación sin reinicio ciego.
5. Reiniciar la sesión Windows y verificar permisos, arranque y retención.

La validación de red institucional, cinco boxes y captura real está pendiente.
No se usa `audio_chunker` como CLI de captura manual durante operación normal.
