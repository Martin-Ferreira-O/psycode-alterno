# Contrato común 1.0

## Entrada

`schemas/input.schema.json` describe el manifiesto documental de un caso: `case_id`, `mode=video_file`, ruta del video, idioma `es` y referencia opcional. El manifiesto **no carga archivos automáticamente**: selecciona la misma ruta en la página de ambas propuestas. Su ejemplo está en `data/examples/input.json`; el medio no se versiona. El hash lo calcula la API al recibir el archivo.

La API de carga es idéntica en ambas ramas:

1. `POST /api/models/prepare` y `POST /api/analysis/prepare`. Consulta `GET /api/status` hasta preparación completa. En API esto valida configuración, no saldo ni credenciales remotas.
2. `POST /api/sessions` con `{"case_id":"CASE-001","source":"video","analysis_enabled":true,"video_suffix":".mp4","video_size":12345,"video_name":"caso.mp4"}`. Tamaño debe coincidir con archivo; devuelve `id`.
3. `PUT /api/sessions/{id}/video`, `Content-Type: application/octet-stream`, cuerpo binario del archivo completo. Admite MP4, MOV, M4V, MKV, WebM y AVI, hasta 2 GB y 90 minutos.
4. `GET /api/sessions/{id}` y `GET /api/sessions/{id}/analysis`. Espera estado final de transcripción **y** análisis. `GET /api/sessions/{id}/benchmark` devuelve JSON común; `GET /api/sessions/{id}/export/json` devuelve exportación original.
5. `DELETE /api/sessions/{id}` descarta la sesión y sus medios temporales.

WebSocket `/api/sessions/{id}/live` publica transcripción/estado y acepta solo `ping` textual. No es streaming de audio. La división compartida conserva cortes de 15–30 s y 2 s de contexto tras corte forzado. No se cambia esta división para favorecer una propuesta. Ni Speechmatics Batch ni el modelo local entregan reconocimiento palabra a palabra en vivo en este laboratorio.

## Salida

`schemas/output.schema.json` es el esquema común. `data/examples/output.json` ilustra un resultado **inventado y sintético**, no una medición.

| Campo | Significado |
| --- | --- |
| `case_id` | Identificador del caso, separado de `id` de sesión. Se conserva en consultas y exportaciones. |
| `errors` | Mensajes técnicos con etapa de origen; lista vacía si no hay errores. |
| `proposal` | `local` o `api`. |
| `state` | `complete`, `partial` o `not_evaluable`. |
| `result` | `riesgo_detectado`, `sin_riesgo_detectado` o `indeterminado`. |
| `input` | SHA-256 del archivo, duración de audio y `video_file` o `text_replay`. |
| `signals[].risk_type` | Categoría experimental; sin candidatos: `sin_riesgo_detectado`; fallo: `null`. |
| `signals[].level` | Entero 1–3 para una señal; `null` en sin riesgo detectado o error. Nunca inventar nivel 0. |
| `signals[].transcription_fragment` | Palabras de la intervención original por marcas temporales. |
| `signals[].original_level` | Categoría original de la matriz, sin reemplazarla por la agrupación. |
| `signals[].speaker`, `role`, `context_flags` | Atribución e incertidumbres; preguntas, citas, antecedentes, terceros y negaciones permanecen visibles. |
| `signals[].review`, `correction` | Revisión profesional conservada; no modifica retroactivamente la detección automática usada en comparación. |
| `timings` | Trabajo de transcripción, análisis, suma de procesamiento y demora observada en servidor. Segundos. |
| `configuration`, `usage`, `metrics` | Configuración pública, hash de conversión, tokens y métricas de transcripción si se evaluaron. Nunca claves. |

El resultado global solo es `sin_riesgo_detectado` si hay intervalos evaluados, terminaron ambas etapas y no hay errores. Clasificación fallida/desactivada, transcripción parcial, carga interrumpida o borrado remoto pendiente conservan `indeterminado`. Silencio sin texto es `not_evaluable`. Esto no certifica ausencia de riesgo clínico.

## Niveles 1–3

`config/risk_mapping.json` agrupa 1–2 originales en 1, 3–4 en 2 y 5–7 en 3. Es una convención de comparación provisional; no define urgencia clínica, notificaciones ni umbrales validados. La matriz original contiene 0–7 y sus fuentes; la categoría 0 no es una señal. La agrupación debe acordarse con la clínica antes de cualquier uso asistencial. Cada salida registra versión y SHA-256 de la conversión para impedir comparar escalas distintas inadvertidamente. El comparador también exige la misma huella de matriz si las ejecuciones la incluyen.

## Tiempos

`processing_seconds` de informe = suma de tiempos de trabajo de todos los fragmentos de transcripción + análisis. Como esas etapas pueden solaparse, **no es tiempo de pared**. En API incluye subida al proveedor, espera Batch, recuperación, borrado y JEV; no es inferencia GPU. `signals[].processing_seconds` corresponde al fragmento de transcripción y puede repetirse en varias señales: no sumarlo para medir la ejecución.

`total_elapsed_seconds` es la última marca desde creación de sesión hasta resultado en servidor; incluye carga, extracción, colas y procesamiento. Excluye preparación de modelos, selección del video, exportación, renderizado del navegador y respuesta del supervisor. Un registro histórico conserva marcas de su ejecución original: repetir clasificación de texto produce `text_replay`, que el comparador rechaza. No equivale a latencia clínica de extremo a extremo.

## Identificación y fallos en la propuesta API

Envía `case_id` en `POST /api/sessions` para vincular una ejecución con el catálogo de pruebas. Admite de 1 a 128 caracteres, sin espacios al comienzo o al final. Si se omite, se genera `case-<id de sesión>`; para repetir el mismo caso, envía siempre el identificador del catálogo. No se infiere el caso desde el nombre del video ni su hash. Una reclasificación histórica crea una nueva identidad; el historial de transcripción no representa un caso de evaluación.

Al normalizar exportaciones antiguas se utiliza su `case_id`, luego su `id` de sesión y, si ambos faltan, una identidad `legacy-<sha256 de la exportación>`. Esta identidad de compatibilidad es estable y no sustituye al identificador del catálogo.

`errors` conserva etapa y mensaje, por ejemplo `transcription.large: Transcripción no disponible (TimeoutError). Revisión manual necesaria.` Fallos sin detalle incluyen un mensaje explícito de indisponibilidad. No se exportan excepciones arbitrarias que puedan incluir texto privado o credenciales.

Las sesiones API registran `timings.total_elapsed_seconds` incluso en fallos anteriores a la transcripción. El valor se fija al observar el término de ambas etapas para que las exportaciones posteriores sean reproducibles. El procesamiento suma también la duración de intentos fallidos de transcripción y análisis; la demora total incluye carga y extracción. Exportaciones antiguas sin medición total pueden conservar `null`; sus tiempos faltantes no se inventan.
