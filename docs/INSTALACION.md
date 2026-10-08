# Propuesta API · Speechmatics + JEV

Esta rama utiliza exclusivamente `speechmatics-jev`. La página es la misma que en `propuesta-modelos-locales`; solo cambia el procesamiento y las capacidades visibles. No contiene pesos locales, Whisper, PyTorch, transformers, pyannote ni Teams. PyAV y NumPy sirven para extraer el audio de los videos en el servidor.

## Instalar y arrancar

Requisitos: macOS o Linux, Python 3.14, acceso a Internet para instalar, cuenta de Speechmatics Batch y cuenta Typesafe **o** OpenRouter con acceso a JEV. `uv` permite crear el entorno; también puedes usar `python3.14 -m venv .venv` y `.venv/bin/python -m pip install -r requirements.txt`.

```sh
uv venv --python 3.14 .venv
uv pip install --python .venv/bin/python -r requirements.txt
cp .env.example .env
```

Edita `.env` localmente, sin compartir sus valores. Configura `SPEECHMATICS_API_KEY`, región (`eu1`, `us1` o `au1`) y modelo (`standard` o `enhanced`). Para JEV configura una de estas opciones:

| Selección | Clave | Modelo por defecto |
| --- | --- | --- |
| `JEV_PROVIDER=typesafe` | `TYPESAFE_API_KEY` | `JEV_MODEL=jev-1.13.0` |
| `JEV_PROVIDER=openrouter` | `OPENROUTER_API_KEY` | `OPENROUTER_JEV_MODEL=typesafe/jev-1.13` |
| `JEV_PROVIDER=auto` | Una clave disponible | Prefiere Typesafe si ambas están configuradas. |

No cambia automáticamente de cuenta ante errores. Cada clave se envía exclusivamente al endpoint del proveedor seleccionado. `HABLA_EXTERNAL_PROCESSING_ENABLED=1` habilita envíos externos autorizados; el valor inicial 0 los impide. Región elegida no demuestra cumplimiento normativo. La redacción local de identificadores es parcial, configurable con `HABLA_REDACT_TERMS='["Identificador sintético"]'`.

```sh
sh run.sh
```

Abre http://127.0.0.1:8000, selecciona tus videos y pulsa Analizar videos. La preparación valida configuración sin llamadas externas; saldo/credenciales/disponibilidad se comprueban cuando analices. Se procesa una sesión y la cola de videos del navegador avanza secuencialmente. Durante la carga se muestra progreso; la extracción comienza al terminar la subida. Cada fragmento pasa por Batch y después JEV. Voces Batch son propias de cada trabajo; no identifican al paciente ni se unifican entre fragmentos. Asigna roles y revisa el contexto.

Emoción e ironía están desactivadas. Guardados permite recuperar texto/tiempos/voces/roles y clasificar texto con JEV sin reenviar audio; esa modalidad se exporta como `text_replay` y no es comparable con una ejecución completa sobre video. `HABLA_VIDEO_HISTORY_ENABLED=0` desactiva el SQLite local sin cifrar.

## Errores y borrado remoto

Peticiones tienen plazos y reintentos limitados. Batch incierto no se reenvía automáticamente para evitar cobros/trabajos duplicados. La transcripción intenta eliminar el trabajo remoto incluso ante fallos. Si no confirma borrado, la API muestra resultado parcial y conserva solo metadatos técnicos en `.runtime/provider-jobs/`.

Para recuperar borrados pendientes con las mismas credenciales/región, carga el entorno y ejecuta explícitamente:

```sh
set -a
. ./.env
set +a
.venv/bin/python -m whisper_compare.providers.cleanup
```

Este comando consulta/elimina trabajos correlacionados, no sube audio. Una ausencia en listado no prueba que un envío incierto no se aceptó. Revisa con el proveedor si permanece incierto; no elimines sus metadatos antes de resolverlo. El borrado del trabajo no demuestra eliminación de logs/retención propios del proveedor.

## Pruebas

```sh
.venv/bin/python -m pytest -q
node --check static/app.js
```

Ver [protocolo](PRUEBAS.md) y [contrato](CONTRATO.md). Las pruebas no consumen créditos ni usan pacientes. No se han medido aquí APIs reales, precisión, costos operativos ni cinco sesiones simultáneas.

Documentación oficial consultada: [Speechmatics Batch](https://docs.speechmatics.com/speech-to-text/batch/quickstart), [creación de trabajos](https://docs.speechmatics.com/api-ref/batch/create-a-new-job), [JEV por Decisions API de OpenRouter](https://openrouter.ai/blog/tutorials/how-to-use-jev/). Se conserva el adaptador Typesafe del prototipo, con contrato HTTP verificado mediante dobles; su disponibilidad real requiere prueba autorizada con tu cuenta.
