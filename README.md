# Psycode alterno · laboratorio experimental

**Rama actual: `propuesta-api`.** [Instalar y ejecutar Speechmatics + JEV](docs/INSTALACION.md).

Repositorio independiente para centralizar propuestas del equipo y comparar su ejecución con los mismos videos y contrato de salida. No integra modelos, dependencias de IA ni procesamiento en el repositorio principal de Psycode.

| Rama | Propuesta |
| --- | --- |
| `main` | Estructura común, contrato, ejemplos, normalización, comparación y guía para nuevas propuestas. |
| [`propuesta-modelos-locales`](https://github.com/Martin-Ferreira-O/psycode-alterno/tree/propuesta-modelos-locales) | Whisper Large v3, mDeBERTa NLI, Community-1, emotion2vec+ y RoBERTuito. Inferencia local CPU. |
| [`propuesta-api`](https://github.com/Martin-Ferreira-O/psycode-alterno/tree/propuesta-api) | Speechmatics Batch para transcripción/voces y JEV para texto, vía Typesafe u OpenRouter. |

Ambas ramas incluyen **la misma página para subir videos**, transcripción y clasificación progresivas por fragmento, revisión, roles, exportación y registro de texto opcional. No hay página de grabación en tiempo real. El WebSocket solo entrega resultados y actividad; no recibe audio. Una sesión activa por servidor, videos seleccionados secuencialmente. No hay soporte verificado para cinco salas, GPU, autenticación institucional ni integración Teams.

## Elegir y ejecutar

```sh
git clone https://github.com/Martin-Ferreira-O/psycode-alterno.git
cd psycode-alterno
git switch propuesta-api
# O: git switch propuesta-modelos-locales
```

Sigue **`docs/INSTALACION.md` de la rama elegida** para crear los entornos y configurar el servidor. Ejecuta `sh run.sh`, abre http://127.0.0.1:8000, selecciona tus videos y pulsa Analizar videos. Prepara los modelos antes de probar la propuesta local.

`main` no contiene motores ni servidor: permite consultar y probar el contrato sin instalar IA. Para ejecutarlo directamente usa Python 3.11 o posterior.

## Estructura compartida

```text
config/             configuración pública, matriz y conversión de niveles
models/             pesos descargados localmente, ignorados por Git
data/               medios y referencias locales, ignorados; ejemplos sintéticos
results/            exportaciones y comparaciones locales, ignoradas
schemas/            contratos JSON de entrada y salida
psycode_lab/        normalización y comparación sin dependencias de modelos
whisper_compare/    API y motores de la propuesta (solo ramas de propuestas)
static/             misma interfaz de videos (solo ramas de propuestas)
tests/              pruebas sintéticas sin cuentas ni pesos
docs/               instalación por rama, contrato y protocolo comparativo
```

## Salida común y comparación

Descarga **JSON comparable** desde cada propuesta. También puedes convertir el JSON original:

```sh
python3 -m psycode_lab normalize results/exportacion-local.json --output results/local.json
python3 -m psycode_lab normalize results/exportacion-api.json --output results/api.json
python3 -m psycode_lab compare results/local.json results/api.json --output results/comparacion.json
```

La comparación comprueba mismo SHA-256 de video, misma duración, ejecución completa y misma conversión de niveles. No mezcla reclasificación de texto con procesamiento de video. La salida conserva tipo de riesgo, nivel 1–3 cuando hay señal, fragmento relacionado, hablante/rol/contexto y tiempos. Sin candidatos tras análisis válido se emite `sin_riesgo_detectado`, con nivel `null`; fallos y silencio sin texto son indeterminados.

Los niveles 1–3 son una agrupación **experimental configurable**, no una escala clínica validada. Se conservan las categorías originales 1–7. Ausencia de señales no descarta riesgo. Emoción e ironía son auxiliares locales y no alteran los candidatos textuales. No se calculan probabilidades de suicidio.

## Documentación y verificación

- [Contrato de entrada/salida](docs/CONTRATO.md).
- [Pruebas y comparaciones](docs/PRUEBAS.md).
- [Protocolo de evaluación objetiva, casos y métricas](docs/PROTOCOLO-COMPARACION.md).
- [Catálogo sintético de 32 casos](protocol/cases.synthetic.json) y [plantilla común](templates/evaluation-notes.md).
- [Agregar una propuesta del equipo](docs/PROPUESTAS.md).
- [Cobertura de la tarea Jira](docs/JIRA.md).
- [Verificación de la entrega y límites](docs/VERIFICACION.md).

Las pruebas verifican software y contratos, no precisión clínica. No se versionan pesos, grabaciones, informes de conversaciones, documentos ajenos a ejecución ni credenciales. La propuesta API requiere habilitación explícita de envíos externos y claves de servidor. El repositorio conserva su visibilidad privada.

El protocolo de evaluación registra precisión, recall, FP/FN, latencia, RSS y CPU/GPU observables, conservando fallos y dando prioridad a omisiones y subestimaciones. **Violencia doméstica y sus niveles quedan pendientes** hasta disponer de matriz y detector; sus casos se reservan sin gravedad asignada. Las referencias sintéticas propuestas requieren revisión antes de medir rendimiento. No hay resultados reales de ese benchmark incluidos.
