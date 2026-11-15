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
formato JSON y solo consulta salas. Los reportes pendientes se reintentan con
sus bytes originales mientras el servidor acepte su revisión.

## Compatibilidad con el servidor

La sincronización predeterminada usa `smile.json.v1`:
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

El formato `smile.excel.v1` se elige en la web para un alcance de un solo box.
Cada recolección transporta un XLSX por reporte. Usa `smile.json.v1` para
sincronizar varias salas.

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

El extra `smile` incluye `tzdata` para la zona horaria en Windows.
**Configuración operativa** de Psycode administra la designación del colector,
la URL, el alcance, el intervalo, el formato y los plazos. El agente obtiene
el perfil mediante `agenda.smile-config.v1`. El huso horario viene en el perfil.

El ejecutable del instalador Windows incluye el usuario y la contraseña.
Para instalaciones con el paquete Python, guarda las credenciales en el
archivo seleccionado por `PSYCODE_ENV_FILE` (por defecto, `.env`) y restringe
el acceso a la cuenta operadora.

```dotenv
USUARIO=RUT_DE_LA_CUENTA
PASSWORD='CONTRASEÑA_DE_LA_CUENTA'
```

El colector pasa las credenciales al proceso hijo del extractor mediante su
entorno. En instalaciones con el paquete Python, la lectura conserva literales
como `${...}` y toma los cambios del archivo en el siguiente intento. Si un fallo
del extractor dejó un bloqueo de revisión, corrige su causa antes de ejecutar
`psycode-agent retry-smile`.

En **Gestión de PCs**, **Probar colector** inicia sesión y consulta el selector
de salas desde el PC designado. El servidor recibe el código de resultado.
La prueba usa `agenda.smile-check.v1` y el
[contrato de prueba](../contracts/smile-collector-check-v1.schema.json).

## Certificado institucional

Por el problema con el certificado de Smile, el colector y la prueba de
conexión ejecutan el extractor con `--sin-tls`, alias de
`--sin-verificar-tls`. Esa opción conserva HTTPS y omite la validación del
certificado y del nombre del servidor únicamente en el cliente de Smile.
La comunicación HTTPS/WSS con Psycode mantiene su política de validación.
El extractor sigue bloqueando redirecciones y acciones de formulario a otro
origen, cambios a HTTP y URLs que incluyan credenciales.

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
