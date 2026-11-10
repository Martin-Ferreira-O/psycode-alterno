# Integración Smile por HTTP

## Procedencia y alcance

La implementación actual adapta el material entregado por el usuario en
`/Users/martin/Downloads/smile_codigo_y_documentacion` el 3 de noviembre de 2026:
`descargar_agenda_smile.py`, `LEEME.md`, `GUIA_DESARROLLO.md`,
`referencia_smile.json` y `test_smile_offline.py`. Sus hashes, los de los módulos
integrados y la procedencia anterior están en `SMILE-PROVENANCE.json`.
No es una copia sin cambios: el transporte se adapta a HTTPX, ya declarado en
el agente, y se conserva la sincronización JSON existente. Se retiró Playwright.

La documentación del laboratorio describe un login y descargas XLSX reales
mediante una sesión HTTP nueva. Esa es evidencia del laboratorio, no una
validación institucional ejecutada desde este repositorio. Aquí las pruebas
usan únicamente formularios, citas y respuestas sintéticos.

## Proceso

1. GET a `autentificacion/login/`: obtiene formulario, campos ocultos y cookie.
2. POST al `action` del formulario: conserva campos ocultos y convierte usuario
   y contraseña a mayúsculas, como verificó el laboratorio en esta instalación.
3. GET a `agenda/citasxclinicafisica/admin`: obtiene el formulario `buscar` y
   comprueba las opciones de los boxes asignados por el servidor central.
4. POST por box al `action` de agenda con `clinicafisica`, `fecha1`, `fecha2`,
   `recargar=1`, `imprimir=0` y `excel=0` (JSON nativo) o `excel=1` (XLSX).

No ejecuta JavaScript ni abre un navegador. Usa el User-Agent compatible
observado por el laboratorio y cookies exclusivamente en memoria. Los campos
ocultos de los formularios se conservan. El login no se reintenta; las consultas
reintentan hasta tres veces fallos de red y HTTP 429/500/502/503/504, con esperas
acotadas. Una sesión vencida o un permiso rechazado detienen la consulta.

El selector es la fuente de verdad del catálogo: se leen las opciones físicas
`BOX DE ATENCIÓN N` (también `BOX N`), su etiqueta y su ID real. No se aplica la
antigua relación numérica 3→8, 4→9, etc. Se excluyen opciones telemáticas/espejo;
IDs o números de sala duplicados invalidan el catálogo completo.

El colector solicita una recolección al servidor. Si anuncia
`catalogue_supported`, ejecuta primero `--catalogo`, publica el snapshot en
`/api/v1/internal/smile-room-catalogues` y usa la correspondencia autorizada de
esa respuesta. Las salas nuevas se descubren sin consultar sus citas; el
administrador habilita su PC desde Gestión de PCs. Un archivo privado temporal
`--room-map` fija IDs por sala durante la descarga: si el selector cambia entre
catálogo y citas se rechaza el envío. Una falla no publica un catálogo vacío.

La consulta directa admite `--boxes N ...` sin límite 3–7; sin ese argumento
consulta todas las salas físicas descubiertas. La operación automática siempre
pasa el ámbito autorizado por el servidor. `--catalogo` solo lee salas y requiere
formato JSON; no descarga citas. `SMILE_COMMAND` externo conserva su interfaz y
no participa en el descubrimiento automático: para ese flujo usar el extractor
incluido. Un servidor anterior sin la capacidad anunciada conserva su protocolo
previo. Los pendientes ya descargados se reenvían antes de descubrir otro catálogo.

## Compatibilidad con el servidor

La sincronización predeterminada sigue usando `SMILE_FORMAT=smile.json.v1`:
array de ocho campos `smile_cita_id`, `box`, `smile_box_id`, `fecha`,
`hora_inicio`, `duracion_minutos`, `estado`, `codigo_estado`. La consulta HTML por
HTTP conserva las comprobaciones del extractor anterior: box seleccionado,
columnas, IDs, duplicados, fecha, hora y duración. No extrae identidades clínicas.
Una agenda vacía solo es válida si conserva el formulario y el box correctos.

El descargador del laboratorio entrega un XLSX independiente por espacio. No
trae un mapeo verificado de sus columnas al contrato JSON de ocho campos. Por
eso no se transforman esos Excel en JSON ni se inventan IDs para las citas:
la sincronización conjunta usa el HTML que ya sustentaba el contrato nativo,
ahora recibido directamente por HTTP.

Para descargar el XLSX original de un box, sin transformarlo:

```sh
uv run --no-sync python -m psycode_agent.smile_scraper --env-file /ruta/privada/agent.env --boxes 3 --formato xlsx --salida /ruta/privada/agenda.xlsx
```

Sin `--fecha`, usa el día de `SMILE_TIMEZONE` (por defecto `America/Santiago`).
Admite `--fecha AAAA-MM-DD` y `--hasta AAAA-MM-DD`. El comando necesita acceso
institucional y realiza login y consulta reales; `--help` solo muestra ayuda.
No se pasan contraseñas por argumentos.

`SMILE_FORMAT=smile.excel.v1` con `SMILE_COMMAND` vacío usa esta misma descarga,
si la recolección central contiene exactamente un box. Rechaza múltiples boxes
antes de invocar el descargador: el contrato actual transporta un archivo por
recolección. No se combinan XLSX ni se envía un ZIP bajo otro formato. Para el
alcance de varias salas se mantiene `smile.json.v1`. Un comando externo
configurado mediante `SMILE_COMMAND` conserva su interfaz y formato explícito.

Antes de publicar un XLSX se comprueban ZIP, CRC, XML de libro y hojas y límites
de descompresión, y la sala de la cabecera A2 debe coincidir con la solicitada. El nombre del archivo no determina la sala. No se guardan páginas HTML como Excel aunque respondan HTTP
200. La salida JSON o XLSX se publica de forma atómica con permisos privados
solo tras completar la consulta. Un fallo parcial no se envía como agenda vacía.
El colector conserva `collection_id`, metadata, checksum y bytes del reporte
pendiente cuando se pierde la respuesta del servidor; no vuelve a descargarlo.
Los pendientes anteriores, incluidos XLSX, siguen usando su formato persistido.

## Instalación y configuración

En el colector designado:

```sh
uv sync --locked --no-editable --extra smile --reinstall-package psycode-agent
uv run --no-sync python -m psycode_agent.smile_scraper --help
```

No se instala Chromium ni se necesita Chrome. El extra `smile` conserva `tzdata`
para la zona horaria en Windows. Configurar en el archivo privado seleccionado
por `PSYCODE_ENV_FILE`: `SMILE_SOURCE`, `SMILE_USER`, `SMILE_PASSWORD`, `SMILE_URL`,
`SMILE_FORMAT`, `SMILE_TIMEZONE` y `SMILE_TIMEOUT_SECONDS` (1–300 s por operación de
red). `SMILE_TIMEOUT` limita el proceso completo, incluidos los reintentos; debe
ser suficiente para los boxes asignados. El proceso de Smile sigue separado de
la captura y su detención.

Se mantiene `interpolate=False` al leer el archivo privado. El entorno exportado
prevalece sobre ese archivo. Las cookies no se persisten; no se registran claves,
HTML, XLSX ni respuestas libres del servidor. Los fallos de la CLI activan el
bloqueo de revisión existente: corregir la causa antes de `psycode-agent retry-smile`.

En **Gestión de PCs**, **Probar colector** verifica desde el equipo designado
que el perfil integrado permite iniciar sesión y leer el selector de salas.
La prueba no ejecuta `SMILE_COMMAND`, no consulta citas ni publica el catálogo
y no retira un bloqueo de revisión. El servidor recibe solo un código de
resultado. La función se anuncia como `agenda.smile-check.v1` y requiere una
versión compatible del servidor y del agente; las versiones anteriores
mantienen su sincronización normal.

## Certificado institucional y migración

HTTPS y la verificación del certificado son obligatorios. Se bloquean acciones
de formulario y redirecciones hacia otro origen, URLs con credenciales y cambios
a HTTP antes de enviar cookies o claves. Opcionalmente `SMILE_CA_FILE` (o
`--ca-file`) indica una CA institucional PEM para esta sesión Smile.

El laboratorio documentó que el certificado no coincide con la IP usada en su
prueba y empleó `--sin-verificar-tls`. Esa excepción no se incorpora al agente.
Hay que usar un hostname incluido en el certificado, resoluble desde la red
institucional, y una cadena de confianza válida; cargar una CA por sí solo no
corrige la discrepancia de nombre. Si se debe conservar la IP, el certificado
necesita incluirla en sus SAN. Esto requiere configuración institucional.

`SMILE_BROWSER` y `SMILE_VISIBLE` ya no se usan. `--headless` se acepta por
compatibilidad y no tiene efecto. `SMILE_IGNORE_HTTPS_ERRORS=true` se rechaza
con un error explícito: retirar esa excepción y corregir URL/certificado antes
de actualizar. No se desactiva la verificación global ni la del servidor central.

## Verificación local y pendiente institucional

Las pruebas en `tests/unit/test_smile_http.py` simulan HTTPX y comprueban login,
mayúsculas, campos ocultos, cookies, redirecciones, ámbito central, contrato JSON,
XLSX original, sesión vencida, fallos temporales, respuestas corruptas y salida
incompleta. `tests/unit/test_smile.py` conserva la regresión de bytes e identidad
ante una confirmación perdida y verifica los hashes de la implementación actual.

Desde el laboratorio queda por verificar con esta versión: URL/certificado
válidos, login, HTML de agenda y descarga XLSX de los boxes autorizados, y
recepción por el servidor central. No se dispone aquí de red institucional ni
se han usado sus credenciales. Las pruebas locales no acreditan ese circuito.

Comprobación de esta integración el 3 de noviembre de 2026, en macOS con Python
3.12: suite ordinaria con 226 aprobadas y dos fallos por bloqueo de sockets del
sandbox; el archivo `tests/integration/test_control.py` pasó después sus 9 pruebas
con sockets locales permitidos. Build `uv build --wheel`, ambas ayudas CLI y
`git diff --check` correctos. Se comprobó que el wheel y la instalación contienen
los mismos bytes que los módulos HTTP de `src/`, sin dependencia Playwright.
