# Instalación de pruebas y protocolo comparable

Para evaluar detección objetivamente, usar el [protocolo de evaluación](PROTOCOLO-COMPARACION.md): contiene 32 casos con referencias sintéticas propuestas, tratamiento de ambigüedad, plantilla y métricas FP/FN/precisión/recall/recursos. El procedimiento de esta página compara ejecuciones completas de un video; sus conteos no sustituyen las métricas del protocolo nuevo. Violencia doméstica permanece pendiente de matriz y detector, sin niveles asignados.

## Pruebas sin modelos ni cuentas

Para `main`, con Python 3.11 o posterior:

```sh
python3 -m venv .venv-test
.venv-test/bin/python -m pip install -r requirements-dev.txt
.venv-test/bin/python -m pytest -q
```

En cada rama de propuesta, instala `requirements.txt` según `INSTALACION.md` y ejecuta:

```sh
.venv/bin/python -m pytest -q
node --check static/app.js
```

Los tests usan medios generados, PCM sintético y dobles de modelo/HTTP. Comprueban extracción real, carga incompleta, progreso por fragmento, atribución, descarte, historial, contrato común y estados de fallo. Los de API comprueban además endpoint/clave del proveedor elegido, respuesta JEV, secuencias, reintentos acotados, no reenviar Batch incierto y borrado remoto. No hacen llamadas reales ni descargan pesos. Node solo se necesita para comprobar sintaxis de la interfaz.

## Generar un video de transporte

Con dependencias de una propuesta instaladas:

```sh
.venv/bin/python scripts/generate_test_video.py --output data/tono-sintetico.mkv
```

Genera un video de 3 segundos con tono, sin voces ni pacientes. No permite evaluar precisión textual. Para ello crea un diálogo ficticio con consentimiento de sus participantes y su referencia humana; no hay dataset clínico incorporado ni etiquetas clínicas validadas.

## Ejecutar la comparación

Usa clones separados para evitar confundir entornos y cachés. Puedes ejecutar uno tras otro en el mismo puerto:

```sh
git clone --branch propuesta-modelos-locales https://github.com/Martin-Ferreira-O/psycode-alterno.git psycode-local
git clone --branch propuesta-api https://github.com/Martin-Ferreira-O/psycode-alterno.git psycode-api
```

1. Instala y prepara cada propuesta con su guía. Completa descargas antes de medir; conserva configuración, versiones, hardware y estado de calentamiento. No incluyas preparación dentro de tiempos de procesamiento.
2. En la página selecciona exactamente el mismo archivo en cada propuesta. Habilita clasificación, espera finalización y revisa errores. Si necesitas solo comparar detección automática, conserva revisiones pendientes en ambas.
3. Descarga **JSON comparable** de cada ejecución a `results/local.json` y `results/api.json`. Puedes guardar además JSON original para auditar categorías y señales auxiliares.
4. Ejecuta desde cualquiera de los clones: `python3 -m psycode_lab compare results/local.json results/api.json --output results/comparacion.json`. Usa rutas absolutas si los resultados están en clones distintos.
5. Repite con varios diálogos y guarda cada ejecución con nombre nuevo. Reporta mediana y dispersión de tiempos, omisiones de transcripción y acuerdo con revisión humana. No selecciones solo la mejor ejecución de una propuesta.

El comparador exige hash, duración y agrupación idénticos; rechaza resultados parciales y reclasificación de texto. Resume tiempos y conteos de candidatos por nivel, no calcula sensibilidad/especificidad sin etiquetas expertas ni establece cuál es mejor. Para WER/CER, la API `/api/sessions/{id}/evaluate` acepta `{"text":"referencia humana fiel"}` al completar transcripción; las exportaciones conservan las métricas calculadas. La normalización conserva tildes/repeticiones y WER puede superar 100 %.

## Privacidad de pruebas

La web procesa solo los videos seleccionados. API envía audio a Speechmatics y texto a JEV; su reemplazo local de identificadores es parcial. Configura región y proveedor explícitamente. No se prueban cuentas de producción ni se envían mensajes a terceros.

El historial SQLite conserva hash, transcripción, voces, tiempos y roles, sin cifrar ni audio/video. Está habilitado por compatibilidad con el flujo de pruebas actual y puede deshabilitarse con `HABLA_VIDEO_HISTORY_ENABLED=0`. Bórralo desde Guardados; las exportaciones descargadas se borran aparte. Temporales en `.runtime/` y pesos en `models/` están excluidos de Git. Un fallo abrupto puede dejar temporales hasta el siguiente arranque. Los metadatos de trabajos Batch con borrado pendiente se conservan para recuperación; ver guía API.

## Salida mínima de la propuesta API

Instala también `requirements-dev.txt` para validar JSON Schema. `tests/test_benchmark_api.py` verifica con videos sintéticos y proveedores simulados: identidad explícita o generada, riesgos de niveles 1–3, fragmento original, ausencia de señales, fallos de video/transcripción/análisis, conservación de mensajes y tiempos, y estabilidad del informe después del término. No llama proveedores externos.

Para repetir un caso del catálogo, pasa su `case_id` al crear cada sesión. Consulta `/api/sessions/{id}/benchmark` para obtener el formato común completo. La compatibilidad de exportaciones antiguas se comprueba en `tests/test_contract.py`.
