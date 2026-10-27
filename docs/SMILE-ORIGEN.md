# Integración Smile existente

Fuente proporcionada por el usuario: `/Users/martin/Downloads/smile_scraper`.
Se incorporó `smile_scraper.py` sin cambios en la lógica de login, navegación,
consultas POST, extracción JavaScript, validación ni normalización. Su SHA-256
queda registrado en `SMILE-PROVENANCE.json`.

El contrato real es un array JSON de ocho campos: `smile_cita_id`, `box`,
`smile_box_id`, `fecha`, `hora_inicio`, `duracion_minutos`, `estado`, `codigo_estado`.
IDs internos de los boxes 3–7: 8–12. No devuelve pacientes, psicólogos ni
supervisores; el HTML contiene otras columnas pero el componente original las
excluye. No se inventaron esas relaciones ni un segundo scraper.

El colector llama la CLI existente en un proceso separado, con fecha/boxes
asignados, salida privada JSON y sin imprimir registros. El servidor conserva
los bytes JSON completos y deriva ocupación mediante AgendaService. Excel
sigue admitido como formato separado para compatibilidad.

Instalar en el colector designado: `uv sync --locked --no-editable --extra smile`
y `uv run --no-sync python -m playwright install chromium`. Puede usar Chrome ya
instalado con `SMILE_BROWSER=chrome`; no se descarga ni abre el navegador por
importar el paquete o correr la suite ordinaria.

Copiar SMILE_USER, SMILE_PASSWORD, SMILE_URL y opciones del ejemplo original al
.env privado del agente; `PSYCODE_ENV_FILE` selecciona ese archivo. La validación
TLS sigue activa por defecto. No se activó una excepción para la IP institucional.
No se ejecutó login ni consulta real; la red institucional y sus credenciales no
se usaron. El documento original ya declaraba esa validación pendiente.
