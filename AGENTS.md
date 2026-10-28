# Instrucciones para trabajar en Psycode Agents

## Propósito y alcance

Este repositorio contiene el agente local de las computadoras de psicología. El paquete y ejecutable son `psycode-agent`; el módulo es `psycode_agent`. Se instala el mismo código en los boxes 3 a 7, con identidad y estado propios por equipo.

El agente recibe órdenes centrales por WebSocket, controla OBS/FFmpeg, conserva y envía fragmentos por HTTPS y ejecuta Smile en el colector designado. Autorización, agenda consolidada, bases de datos, análisis, alertas y notificaciones pertenecen al servidor central.

No importar `backend`, Django, MongoDB ni proveedores clínicos. No resolver integración con `PYTHONPATH`, enlaces a un checkout hermano o acceso directo a la base central. Ambos repositorios se comunican mediante contratos de red versionados.

Las instrucciones del usuario tienen prioridad. Explicar cambios y documentar operación en español. Conservar los nombres existentes de paquetes, campos y protocolos.

## Lectura inicial y fuentes de verdad

1. Revisar `git status --short` y las instrucciones aplicables antes de editar. Conservar cambios del usuario.
2. Leer `README.md`, `pyproject.toml`, `.env.example` y el código/pruebas afectados. No leer credenciales privadas para una tarea que no las necesita.
3. Para protocolos, leer `contracts/` y `manifest.json`; el servidor mantiene la fuente canónica. No asumir que está instalado en una ruta específica.
4. Para Smile, leer `docs/SMILE-ORIGEN.md` y `docs/SMILE-PROVENANCE.json`. Para captura, leer `docs/CAPTURA-LOCAL.md`.
5. Usar `docs/RESULTADO-SEPARACION.md` y `docs/VERIFICACION-SEPARACION.json` como antecedentes de su revisión, no como validación de una versión posterior.

Inspeccionar el código actual antes de afirmar que una función existe o un hallazgo está corregido. No copiar cifras de pruebas antiguas como resultados propios.

## Mapa del código

Todo el código de producción está en `src/psycode_agent/`:

- `__main__.py`, `runtime.py`, `config.py`: entrada, ciclo autónomo y configuración.
- `control.py`, `protocol.py`, `domain.py`: WebSocket, validación y DTO locales.
- `agent_loop.py`, `session_coordinator.py`: órdenes y coordinación de sesiones.
- `obs_controller.py`, `capture_runner.py`, `audio_chunker.py`: captura y fragmentación.
- `backend_client.py`, `upload_queue.py`, `upload_worker.py`: transporte HTTPS y envíos.
- `command_journal.py`, `fragment_store.py`, `filesystem.py`: persistencia y archivos.
- `smile.py`, `smile_scraper.py`: colector y extractor existente.
- `recordings.py`: copias completas de OBS y retención.

Las pruebas ordinarias están en `tests/unit`, `tests/contract` y `tests/integration`. `tests/hardware` contiene pruebas optativas. `scripts/` contiene herramientas operativas; `config/` solo ejemplos sin secretos.

## Invariantes que deben conservarse

### Autorización y control

- Solo una orden central vigente destinada al box correcto puede iniciar captura. No agregar un atajo de grabación manual a la CLI operativa.
- Las órdenes se entregan al menos una vez. Deduplicar por `command_id` y conservar intención, ejecución y confirmación en el journal.
- Distinguir mensaje recibido, OBS iniciado, audio disponible y ACK persistido por el servidor. Una respuesta de OBS sin audio no demuestra captura sana.
- Un ACK perdido se reenvía con el mismo contenido aunque la orden ya no aparezca entre las pendientes centrales.
- Aplicar la ventana autorizada localmente, sin extenderla por reconexiones o cambios del reloj de pared. Una sesión vencida o fallida no se reactiva con respuestas tardías.
- La red, Smile, los envíos y las esperas de ACK no deben bloquear la detención ni la vigilancia del plazo. Usar esperas acotadas y sincronización explícita.
- Mantener un único proceso por raíz de estado; no quitar locks para ocultar carreras. Reconciliar journal y OBS tras una interrupción en vez de reiniciar a ciegas.

### Audio, confirmaciones y recuperación

- WAV PCM mono, 16000 Hz, 16 bits. Perfil inicial 10 s/1 s, configurable y estable durante una sesión.
- Secuencia consecutiva desde cero. Conservar `session_id`, secuencia, `captured_at`, checksum y bytes del WAV en cada reintento.
- No enviar fragmentos de una sesión cuyo inicio todavía no fue confirmado. Aplicar la regla al subidor global y a los workers de captura/recuperación.
- Borrar un WAV únicamente después de verificar y persistir una confirmación completa y coincidente. Un timeout no demuestra rechazo ni aceptación.
- Agotar intentos no autoriza borrar, regenerar, renumerar o reasignar audio. Rechazos permanentes necesitan un estado explícito de intervención.
- `last_sequence` representa la última secuencia generada, incluye pendientes y vale `-1` si no hubo fragmentos. No generar nuevas secuencias después de declararla.
- El último fragmento parcial debe contener audio nuevo; no emitir un archivo compuesto solo por solapamiento.
- Separar offsets del WAV de tiempos/muestras de sesión. No usar índices absolutos de sesión para leer dentro de un archivo independiente.
- Actualizaciones y migraciones conservan journals, ACK pendientes, manifiestos y archivos no aceptados. La retención de copias completas de OBS no se aplica a WAV pendientes.

### Smile y datos

- Reutilizar la integración existente; no pedir otra vez el Excel para justificar una reescritura.
- Solo el colector designado consulta la fuente asignada. Smile funciona independientemente de la grabación.
- Conservar identidad de recolección y bytes al repetir un envío. No convertir una descarga fallida en agenda vacía ni reemplazar revisiones nuevas por respuestas antiguas.
- El contrato actual tiene ocho campos de cita/box. No afirmar que contiene pacientes, psicólogos o supervisores ni inventar identidades. Ampliarlo requiere un cambio explícito de contrato y pruebas del servidor.
- `smile_scraper.py` tiene procedencia y hash registrados; una prueba comprueba esa fuente. Si una tarea autoriza cambiarlo, actualizar procedencia y pruebas honestamente; no actualizar hashes solo para silenciar una regresión.
- No registrar audio, reportes, transcripciones, nombres de pacientes, tokens, contraseñas ni respuestas libres de proveedores. Usar datos sintéticos y códigos técnicos en pruebas y diagnósticos.
- Mantener HTTPS/WSS y verificación de certificados. No arreglar errores TLS desactivando su validación global ni incluyendo credenciales en URLs.

## Entorno y comprobaciones

Usar Python 3.12/3.13 y las dependencias declaradas en `pyproject.toml`/`uv.lock`. Desde la raíz:

```sh
uv sync --locked --no-editable --extra smile
uv run --no-sync pytest -q
uv run --no-sync psycode-agent --help
```

**La instalación no es editable.** Después de cambiar `src/`, ejecutar `uv sync --locked --no-editable --extra smile --reinstall-package psycode-agent` antes de probar. Repetir solo `uv sync` puede reutilizar una copia vieja: la caché predeterminada no observa todos los cambios dentro de `src/`. `uv run --no-sync` tampoco reconstruye el paquete. Una suite aprobada sobre una copia instalada vieja no valida el cambio. Un entorno editable compatible puede usar `uv sync --locked --extra smile`; comprobar de dónde se importa el módulo si hay dudas.

Ejecutar primero las pruebas afectadas. Ampliar a la suite ordinaria cuando cambien captura, persistencia, transporte, configuración o contratos. No repetir verificaciones sin cambios o dudas nuevos. Para documentación, comprobar comandos, rutas, enlaces y diferencias; no iniciar captura para validar texto.

```sh
uv run --no-sync pytest -q tests/unit/test_runtime_safety.py tests/contract
uv build --wheel
git diff --check
```

El build corresponde a cambios de empaquetado/distribución, no a toda corrección de texto. El grupo `dev` incluye pytest/jsonschema; una instalación con `--no-dev` necesita sincronizar desarrollo antes de ejecutar la suite.

Las pruebas ordinarias no necesitan navegador instalado, OBS real, red institucional ni claves de proveedores. Simular esas dependencias; no consumir créditos. `uv run --no-sync pytest -q tests/hardware` requiere FFmpeg y usa audio sintético. Ejecutar pruebas institucionales o de hardware dentro de una tarea que las autorice y explicar su alcance.

No inventar herramientas de lint ni comandos no declarados. Verificar los workflows vigentes en `.github/workflows/`. No afirmar validación Windows/Linux por ejecutar pruebas en macOS.

## Uso de Context7

Para sintaxis, configuración, versiones o uso de librerías, SDK, APIs y herramientas CLI, consultar documentación actual con Context7 antes de implementar o aconsejar:

1. Ejecutar `resolve-library-id` con nombre y pregunta, salvo que el usuario entregue un ID exacto `/org/project`.
2. Elegir la coincidencia oficial más pertinente, considerando reputación, cobertura y versión.
3. Ejecutar `query-docs` con el ID y una pregunta concreta. No enviar secretos, datos clínicos o código privado.
4. Si no resuelve la duda, reformular y consultar de nuevo; usar investigación solo si la herramienta disponible admite ese modo.

No hace falta para revisar lógica propia, refactorizar sin cambios de APIs o analizar un bug de negocio. No agregar dependencias basándose únicamente en memoria. Si cambian dependencias, regenerar el lock mediante uv; no editar manualmente sus hashes.

## Forma de trabajar y entregar

- Resolver la tarea con cambios acotados. Conservar el estilo existente; separar refactors ajenos y cambios funcionales.
- Avanzar con acciones locales reversibles autorizadas sin pedir confirmación por cada paso. Preguntar cuando falte información que afecte el comportamiento y no pueda deducirse del código o los contratos.
- No instalar tareas de inicio, lanzar captura real, acceder a Smile institucional, publicar ni desplegar por el solo hecho de que existan scripts. Hacerlo cuando la tarea del usuario lo autorice. No pedir una segunda aprobación para una acción ya autorizada.
- Mantener configuración privada y estado fuera del checkout. Nunca versionar archivos `.env` reales, audio o reportes institucionales; los fixtures deben ser sintéticos.
- No modificar el servidor central como efecto lateral de una tarea local. Si un contrato exige cambios de ambos lados, explicar la dependencia y mantener compatibilidad o negociación explícitas.
- En cambios de comportamiento, probar el fallo real o límite relevante: ACK perdido/demorado, duplicados, desconexión, último fragmento, reinicio y disco lleno. No eliminar cobertura para conseguir una suite verde.
- En la entrega, indicar qué cambió, dónde, qué se comprobó y qué queda sin validar. Diferenciar evidencia propia de histórica y simulaciones de hardware real.

## Regresiones de autorización

El envío autónomo y la recuperación comprueban en `CommandJournal` el inicio confirmado de cada sesión. Conservar `tests/integration/test_runtime_uploads.py` (ACK demorado/perdido) y `tests/unit/test_upload_authorization.py` (recuperación por sesión). Los WAV sin ese journal permanecen pendientes; no fabricar confirmaciones para habilitarlos. Consultar [la revisión y pendientes de Windows](docs/REVISION-FUNCIONAMIENTO.md).
