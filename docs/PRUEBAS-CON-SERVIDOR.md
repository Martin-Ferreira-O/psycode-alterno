# Probar psycode-agent junto con consultoria-bn

Las pruebas de este repositorio comprueban el agente con dependencias simuladas.
Para comprobar además su compatibilidad con el servidor, hay que ejecutar la
**suite cruzada que vive en consultoria-bn**, usando el paquete de este agente.

La guía completa y mantenida está en **`docs/PRUEBAS-SERVIDOR-AGENTE.md` dentro
del repositorio consultoria-bn**. Empieza allí: contiene instalación, comandos para
macOS/Linux y PowerShell, resultados esperados, solución de errores y captura
manual opcional con OBS.

Si guardaste ambos repos como carpetas hermanas, puedes
[abrir la guía directamente](../../consultoria-bn/docs/PRUEBAS-SERVIDOR-AGENTE.md).
Si no, abre ese archivo desde tu copia del servidor. La prueba acepta una ruta
absoluta al paquete y no depende de los nombres ni de la proximidad de carpetas.

## Recorrido rápido

1. Desde la raíz de **psycode-agent**, instala, prueba y construye el paquete:

   ```sh
   uv sync --locked --no-editable --extra smile --reinstall-package psycode-agent
   uv run --no-sync pytest -q
   uv build --wheel
   ```

2. Guarda la ruta absoluta al `.whl` recién generado en `dist/`.
   Si cambiaste `src/`, repite los comandos: el servidor prueba ese archivo,
   no la carpeta del agente ni su `.venv`.
3. Desde la raíz de **consultoria-bn**, prepara el servidor y ejecuta:

   ```sh
   uv sync --locked --no-dev
   uv run --no-sync python -m tests.cross.run --agent-wheel "/ruta/absoluta/psycode_agent-1.0.0-py3-none-any.whl"
   ```

   Cambia la ruta y el nombre por los de tu archivo. En PowerShell puedes usar
   `"C:\ruta\psycode-agent\dist\psycode_agent-1.0.0-py3-none-any.whl"`.
4. El comando debe terminar con código **0** y un JSON con `"result": "passed"`,
   el SHA-256 del wheel y la cobertura comprobada. Si falla, comparte la salida
   y las revisiones de ambos repos sin secretos ni datos reales.

No arranques el agente ni el servidor manualmente para esta suite. Ella crea
bases, credenciales y procesos temporales. No necesita `.env`, OBS, FFmpeg real,
MongoDB, navegador, Smile institucional ni claves de proveedores. Sí puede
necesitar Internet para instalar paquetes, y usa conexiones locales HTTP/WS.

Un resultado aprobado comprueba los contratos y el flujo con captura/proveedores
simulados. No valida el equipo Windows, RTSP real ni cinco boxes simultáneos.
Para eso, sigue el recorrido manual de la guía completa y
[las comprobaciones institucionales pendientes](REVISION-FUNCIONAMIENTO.md#lista-para-los-compañeros-windows-y-entorno-real).

El fallo de fixture HTTP/ACK registrado en la revisión histórica del agente fue
corregido posteriormente en el servidor. No desactives la exigencia de inicio
confirmado para hacer pasar una prueba; actualiza ambos repos y ejecuta la suite.
Actualmente el agente no tiene workflows de CI y el CI del servidor no ejecuta
esta integración: hay que lanzarla explícitamente.
