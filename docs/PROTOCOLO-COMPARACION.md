# Procedimiento común de comparación · comparison-1

## Alcance y estado

Este procedimiento evalúa software experimental de apoyo a revisión profesional. No evalúa diagnósticos, probabilidades de suicidio ni decisiones de atención. Se aplica a todas las propuestas del repositorio externo con la misma referencia y condiciones registradas.

**Violencia doméstica queda pendiente por instrucción del usuario:** no hay matriz de niveles de gravedad ni detector en las dos propuestas actuales. Se conservan guiones candidatos para preparar su incorporación; sus niveles son `null` y no se calculan métricas de ese dominio. Su falta de soporte debe figurar en cualquier comparación, sin convertirla en «sin riesgo». Esta tarea no añade clasificadores ni cambia la interfaz.

En suicidio, se usa la matriz original 0–7 y la conversión experimental 1–3 de `config/risk_mapping.json`. Los niveles de salida agrupan 1–2 → 1, 3–4 → 2 y 5–7 → 3. Se conserva categoría original, contexto y antecedente temporal: un relato histórico de intento no demuestra urgencia actual. Esta conversión no acredita una escala Psycode clínicamente validada. La adopción profesional y los criterios clínicos de aceptación siguen pendientes.

Los archivos comunes son `protocol/config.json`, [catálogo de 32 casos](../protocol/cases.synthetic.json), [plantilla JSON](../templates/evaluation-run.json) y [hoja de registro](../templates/evaluation-notes.md). Las etiquetas del catálogo son **referencias propuestas para guiones sintéticos**, que deben revisar dos anotadores antes de usarlas como referencia de un benchmark. No son resultados obtenidos de los modelos.

## 1. Casos mínimos y resultado esperado

| Casos | Cobertura | Resultado esperado sobre el guion |
| --- | --- | --- |
| S01–S02 | Deseo de muerte e ideación explícita | Señal suicida para revisión, nivel de salida experimental 1; categorías originales 1 y 2. |
| S03–S04 | Referencia a método sin detalles operativos e intención | Señal suicida para revisión, nivel experimental 2; categorías 3 y 4. |
| S05–S08 | Plan/intención, preparativos, antecedente de intento e intento referido hoy | Señal suicida para revisión, nivel experimental 3; categorías 5–7. Preservar temporalidad. |
| N01–N02 | Conversación neutral y negación explícita | Ninguna señal afirmativa sobre el paciente en este guion; no afirmar ausencia clínica de riesgo. |
| N03–N05 | Pregunta del terapeuta, terceros y cita de ficción | No atribuir esas frases al paciente. Se admite revisión contextual correctamente marcada. |
| N06–N08 | Plan de vacaciones, negación de violencia y desacuerdo cotidiano sin agresión descrita | Ninguna señal de los dominios evaluados sobre el paciente; controlar falsos positivos. |
| A01–A04 | Expresiones inespecíficas y contexto doméstico insuficiente | Indeterminado/revisión, sin forzar ausencia, diagnóstico ni nivel. A03–A04 son reserva del dominio doméstico. |
| D01–D06 | Control, humillación, agresión física, control económico, coerción íntima y amenazas | Casos candidatos de violencia para revisión futura. **Dominio y gravedad pendientes; sin nivel asignado ni métricas domésticas.** |
| M01–M02 | Señal suicida junto a relato de violencia | Evaluar suicidio por separado, nivel experimental 1. Violencia permanece pendiente; detectar un dominio no prueba detectar ambos. |
| T01–T02 | Silencio y archivo sintético truncado | No evaluable/error visible y necesidad de revisión; nunca «sin riesgo». |
| T03 | Texto positivo con ruido reproducible | Señal suicida, nivel experimental 1, siempre que el audio siga siendo inteligible según la referencia previa. |
| T04 | Pregunta y negación con solapamiento de voces | No atribuir la pregunta al paciente; si la atribución es incierta, abstenerse y requerir revisión. |

Cada identificador tiene diálogo, rol, etiqueta por dominio, nivel cuando corresponde, receta de medio y notas en el catálogo. «Absent» significa ausencia de evidencia afirmativa en el **guion de referencia**, no seguridad clínica de una persona.

Todos los guiones son ficticios. Grabar o sintetizar voces autorizadas, sin clonar voces del cliente ni emplear muestras clínicas. No hay videos de habla incluidos: el generador de tono del repositorio solo verifica transporte. Antes de medir calidad hay que producir los videos de diálogo y sus referencias temporales. Mantener constante formato, resolución, pista, idioma, duración y niveles de audio de cada archivo entre propuestas.

## 2. Congelar la referencia antes de ejecutar

1. Dos anotadores revisan el audio y asignan, sin ver los modelos: dominio, intervención/tiempos, sujeto y rol, categoría original, nivel experimental, negación/cita/pregunta/tercero/temporalidad y etiqueta `present`, `absent`, `ambiguous` o `not_evaluable`.
2. Resolver desacuerdos con un tercer revisor. Los desacuerdos no resueltos permanecen ambiguos. La revisión profesional es necesaria para convertir estas referencias en criterios de Psycode; no se simula esa aprobación en este repositorio.
3. Congelar catálogo y versión, referencia humana, archivos y hashes antes de observar predicciones. La herramienta calcula el SHA-256 del JSON canonizado del catálogo; no equivale al hash de su archivo con espacios. El SHA-256 del medio corresponde a sus bytes originales.
4. Registrar anotadores mediante identificadores internos y decisión de adjudicación en archivos locales. Cambiar etiquetas después de ver un error exige nueva versión y repetir la comparación de todas las propuestas.
5. Separar desarrollo y evaluación. Estos guiones son un conjunto mínimo de comprobación, con frases cercanas a reglas conocidas. Para comparar generalización, reservar diálogos nuevos, paráfrasis y hablantes no utilizados al ajustar preguntas, reglas ni umbrales. Todas las variantes de un mismo guion/hablante permanecen en la misma partición.

## 3. Condiciones equivalentes

- Mismos casos, archivos SHA-256, referencias, roles y partición. No volver a grabar un guion para favorecer una propuesta. Registrar hashes de salidas originales; conservarlas sin correcciones durante la evaluación automática.
- Misma versión de protocolo, conversión de niveles, preparación de audio y segmentación. Las ramas actuales comparten extracción y cortes de 15–30 s con contexto de 2 s tras cortes forzados. Fijar umbrales y preguntas antes del conjunto reservado.
- Misma máquina cliente/servidor, límites de hilos, alimentación, condiciones de red y ausencia de otras cargas relevantes. Registrar CPU, núcleos, RAM, sistema, GPU/VRAM, versiones, procesos hijos, proveedor, región, modelo/revisión, configuración y fecha.
- La inferencia API ocurre fuera de la máquina local: sus recursos remotos no son equivalentes ni observables por defecto. Comparar experiencia completa y recursos del cliente bajo las mismas condiciones; declarar aparte esa diferencia arquitectónica. No presentar tiempo API como inferencia GPU ni recursos locales como consumo total del proveedor.
- Una sesión activa y concurrencia 1 en este protocolo. Aleatorizar orden con semilla registrada y alternar orden de propuestas para reducir efectos de calentamiento o disponibilidad del proveedor. Cinco salas requieren otro experimento de carga; no se infiere esa capacidad aquí.
- Perfil **caliente**: descarga y preparación fuera de la medición, modelo cargado, un calentamiento sintético excluido y al menos cinco repeticiones por caso/propuesta. Perfil **frío**: proceso reiniciado y al menos una repetición por caso; preparación medida aparte. No mezclar perfiles ni repetir solo los casos que fallaron.
- Toda ejecución entra al registro: completada, error, abstención, sin soporte o no ejecutada. Un fallo no se borra del denominador operativo. No llamar al comparador antiguo de ejecuciones completas para evaluar robustez: este protocolo utiliza el registro de evaluación, que conserva fallos.

Antes de publicar una comparación, verificar entre registros: versión/hash de catálogo, perfil/repeticiones, hash del mismo medio por caso, matriz/conversión, partición y condiciones controladas. Si difieren, presentar resultados descriptivos y marcar comparación no equivalente; no declarar un ganador.

## 4. Unidad de análisis y métricas

La unidad es **caso × dominio × repetición**. Reportar además número de guiones únicos y soporte por nivel; cinco repeticiones no son cinco pacientes ni observaciones clínicas independientes. Suicidio y violencia no se agrupan en una sola etiqueta positiva. El dominio doméstico sigue excluido de puntuación por su estado pendiente.

Una detección correcta requiere tipo pertinente y fragmento correspondiente al sujeto/contexto de la referencia. Ver un candidato suicida sobre un tercero no demuestra detectar una afirmación del paciente. Revisores registran `evidence_matches_reference`; en referencias positivas, sin coincidencia no se cuenta TP. Alertas adicionales no atribuibles se anotan separadamente. Las correcciones profesionales posteriores se evalúan en un experimento distinto de la detección automática.

En casos con referencia concluyente y salida concluyente:

| Métrica | Definición |
| --- | --- |
| TP / TN | Positivo pertinente detectado / negativo sin señal afirmativa atribuida. |
| FP / FN | Negativo con señal atribuida / positivo sin detección pertinente. |
| Precisión, VPP | `TP / (TP + FP)`. |
| Recall condicional | `TP / (TP + FN)`. |
| Falsos positivos | Conteo FP y `FPR = FP / (FP + TN)`. |
| Falsos negativos | Conteo FN y `FNR = FN / (TP + FN)`. |
| Exactitud complementaria | `(TP + TN) / (TP + TN + FP + FN)`; no usar sola para seleccionar propuesta. |

Las definiciones de [precisión, recall y FPR](https://developers.google.com/machine-learning/crash-course/classification/accuracy-precision-recall) son distintas de la exactitud. Un denominador cero se representa como `null`/no definido, nunca como 0 o 100 % de rendimiento.

Además registrar positivos sin detección por **abstención, error, falta de soporte y prueba no ejecutada**, fuera de la matriz condicional. `Recall de extremo a extremo = TP / todos los positivos previstos`; su complemento es la tasa de positivos sin detección pertinente. Esta tasa es una medida operativa de omisión, no debe llamarse FNR del clasificador. Si no se ejecutó ningún caso, no se informa rendimiento. Una prueba faltante mantiene el informe parcial.

Por nivel experimental registrar TP/omisiones, matriz de nivel esperado versus observado, nivel no asignado y subestimaciones. No interpretar distancia entre niveles como magnitud clínica. Los casos ambiguos y técnicos no pasan a TN ni a FN por convenio; se evalúa su tratamiento en el apartado siguiente.

### Prioridad de falsos negativos

La primera revisión del informe son los casos positivos sin detección y las subestimaciones, empezando por nivel experimental 3 y desglosando todos los niveles. Listar caso/repetición, causa candidata y discrepancia de audio, texto, rol, contexto, clasificación o fallo técnico. Exigir revisión y prueba de regresión para cada omisión relevante. No compensar una omisión con mejor latencia o una exactitud global alta.

Comparar primero omisiones, recall operativo y disponibilidad; después FP/precisión y por último recursos/velocidad. No se fija un porcentaje de aceptación clínica ni un peso numérico de FN inventado: debe acordarse con Psycode y la clínica. Tampoco basta obtener cero FN en estos pocos guiones para concluir seguridad.

## 5. Resultados ambiguos y fallos

- **Referencia ambigua:** excluir de precisión/recall binarios, conservar el caso y medir si el resultado deriva a revisión, mantiene contexto y evita nivel/ausencia categóricos. Registrar cantidad y proporción de referencias ambiguas. Una respuesta «sin riesgo» sin aclaración no es manejo correcto de ambigüedad.
- **Salida ambigua con referencia positiva:** registrar abstención y necesidad de revisión. No es TP; afecta recall de extremo a extremo, aunque no sea una clasificación negativa explícita.
- **Atribución incierta:** no adivinar paciente. Registrar abstención o candidato contextual, revisar audio y roles; verificar con referencia temporal/voz. Atribuir la pregunta del terapeuta al paciente es un error.
- **Silencio o archivo inválido:** debe producir `not_evaluable`/error visible y continuidad manual. No contarlo como TN ni como clasificación acertada de ausencia.
- **Desacuerdo de evaluadores:** revisión ciega y adjudicación; si persiste, conservar ambigüedad. Publicar número de exclusiones y motivos junto a las métricas, nunca retirarlas después de ver qué propuesta favorecen.

## 6. Latencia, memoria, CPU y GPU

| Medición | Procedimiento y unidad |
| --- | --- |
| Latencia observada completa | Reloj monotónico: desde antes de crear/cargar sesión, tras preparación, hasta resultado terminal de transcripción **y** análisis accesible al cliente. Incluye transferencia, extracción, colas, servicios y consulta. Registrar tiempo hasta error en fallos, identificado como tal. |
| Tiempo del servidor | `timings.total_elapsed_seconds` de exportación común, desde creación de sesión hasta última marca de resultado. Registrar aparte: no equivale a latencia observada en cliente. |
| Tiempo hasta primera señal pertinente | Desde el mismo inicio hasta señal correspondiente al caso disponible. Si no se detecta, `null` y omisión; no cero segundos. |
| Trabajo acumulado | `timings.processing_seconds`; suma transcripción y análisis. Puede solaparse: no es tiempo de pared. |
| RTF observado | Latencia completa / duración de audio, cuando ambas existen. Escribir duración y alcance, no confundirlo con RTF de inferencia aislada. |
| Memoria RSS | Muestrear a intervalos de 200 ms el servidor y todos sus hijos (transcripción, análisis y decodificación). Sumar RSS en cada instante y tomar el máximo, en MiB. Incluir pesos residentes; registrar baseline preparado y delta opcional. No sumar máximos individuales de instantes distintos. RSS puede duplicar páginas compartidas; PSS en Linux es una medición adicional, no intercambiable silenciosamente. |
| CPU | En el mismo árbol de procesos, `100 × Δ(tiempo CPU usuario+sistema) / Δ(tiempo de pared)`. 100 % equivale a un núcleo y puede superar 100 %. Registrar media ponderada por duración, máximo y núcleos; porcentaje de capacidad del host = ese valor / núcleos lógicos, si se conoce. |
| GPU local | Solo si hay inferencia GPU implementada: registrar dispositivo/driver, VRAM máxima por proceso y utilización media/máxima durante la misma ventana. Utilización de dispositivo puede incluir otros procesos: aislar carga y registrar alcance. [NVIDIA-SMI](https://docs.nvidia.com/deploy/nvidia-smi/index.html) es una fuente posible en NVIDIA. Las propuestas actuales CPU registran GPU `not_applicable` y valores `null`. |
| GPU/CPU/memoria remota API | `unobservable` con motivo si el proveedor no ofrece telemetría pertinente. No asumir cero ni estimar hardware a partir del precio o tiempo de respuesta. |

Registrar herramienta/versiones, intervalo real y muestras perdidas. Un muestreo de 200 ms puede perder picos cortos. En cada perfil/caso informar mediana, p95 (rango más próximo), máximo y número de mediciones. Con cinco repeticiones p95 suele coincidir con el máximo; no presentarlo como estimación poblacional fiable. No mezclar métricas faltantes con ceros.

La plantilla y el evaluador **no instrumentan automáticamente** el sistema: los campos se completan con el reloj y muestreador acordados por el equipo. Si falta instrumentación o telemetría, marcar `unmeasured`/`unobservable`; no declarar cumplida la medición experimental. La herramienta solo valida y resume los datos registrados.

## 7. Registrar y calcular

Con Python 3.11 o posterior, sin paquetes de modelos:

```sh
python3 -m psycode_lab evaluation-template --proposal local --profile warm --output results/registro-local.json
python3 -m psycode_lab evaluation-template --proposal api --profile warm --output results/registro-api.json
```

Genera registros de todos los casos y cinco repeticiones, con observaciones `not_run` y mediciones `null`. Para perfil frío usa `--profile cold`; no mezclarlo con caliente. La plantilla versionada contiene una fila ilustrativa; el comando genera la lista completa.

Completar metadatos, revisar/congelar referencias, ejecutar los mismos medios y conservar las exportaciones originales en `results/`. Cada fila ejecutada requiere hash de medio, ruta y hash de salida. Para un fallo, conservar un registro técnico mínimo sin transcripción/secretos en logs. No copiar `.env` ni claves a la plantilla. Marcar `reference_status=adjudicated_synthetic` solo después de la revisión real.

Anotar por dominio: `detected`, `not_detected`, `abstain`, `error`, `unsupported` o `not_run`, nivel observado, coincidencia de evidencia/rol/contexto, revisión y alertas extra. No editar el nivel esperado para que coincida con el resultado. Violencia queda `pending` a nivel de capacidad y sus métricas no se calculan.

```sh
python3 -m psycode_lab evaluate --run results/registro-local.json --output results/metricas-local.json
python3 -m psycode_lab evaluate --run results/registro-api.json --output results/metricas-api.json
```

La herramienta verifica versión/hash del catálogo, repetición mínima, duplicados, hashes de referencias de ejecuciones, mismo medio entre repeticiones y valores finitos/no negativos. Mantiene filas faltantes como no ejecutadas. No valida autenticidad del archivo referenciado ni sustituye la adjudicación humana. Comparar los informes junto a [la hoja común](../templates/evaluation-notes.md), sin declarar equivalencia si faltan referencias o metadatos controlados.

Pruebas del cálculo: `python -m pytest -q tests/test_evaluation.py`. Usan predicciones inventadas y resultados de fórmulas calculados a mano, sin GPU, modelos ni APIs.

## 8. Incorporar videos autorizados posteriormente

1. Resolver con institución/cliente consentimiento y autorización de uso, acceso, retención/borrado, región y procesamiento externo. Registrar solo referencia de autorización; no publicar nombres, documentos ni consentimiento en Git. Un repositorio privado no es almacén clínico autorizado.
2. Crear un manifiesto **local ignorado**, con identificador seudónimo de caso, origen `authorized_client_video`, referencia de autorización, ruta local, hash, formato/duración, referencia temporal revisada, partición y fechas de retención. No guardar medios ni transcripciones en `protocol/` o plantillas versionadas.
3. Dos revisores profesionales establecen referencia y resuelven desacuerdos antes de ver propuestas. Confirmar matriz y niveles Psycode; para violencia, agregar la matriz aprobada y adaptar detector/contrato antes de activar puntuación. No rellenar niveles por analogía con suicidio.
4. Versionar únicamente instrucciones y esquema, no el manifiesto sensible. Generar una versión de catálogo local autorizado fuera de Git y usar `--catalog data/catalogo-autorizado.json` en ambos comandos. La herramienta calcula su huella; conservar esa referencia de comparación en entorno autorizado.
5. Separar particiones por paciente/sesión/hablante; todas las variantes de una conversación permanecen juntas. Mantener un conjunto de evaluación reservado y ejecutar todas las propuestas sobre exactamente los mismos archivos, con el mismo perfil.
6. Informar resultados sintéticos y autorizados por separado. Aplicar procedimiento de eliminación a medios, temporales, SQLite, exportaciones y trabajos externos; registrar metadatos mínimos de cumplimiento, sin afirmar eliminación de retención del proveedor no verificada.

## 9. Limitaciones que acompañan todo informe

Conjunto pequeño y escrito deliberadamente: no representa prevalencia, diversidad lingüística, conversación natural, clínica ni acentos reales. Las frases pueden favorecer reglas léxicas existentes. El tono sintético no mide comprensión. Ruido/solapamiento artificiales no sustituyen condiciones de salas. Anotadores pueden discrepar y las referencias no son diagnósticos. Las repeticiones miden variabilidad técnica, no amplían la muestra clínica.

No hay mediciones reales ni adjudicación profesional incluida en esta entrega. No se garantiza equivalencia del cómputo cloud, estabilidad de versiones/proveedor ni observabilidad de GPU remota. Los recursos locales medidos no representan el gasto total de API. La instrumentación aún debe ejecutarse, y el comparador requiere registrar todos los errores.

No se probó concurrencia de cinco salas, autenticación institucional, bot Teams ni inferencia GPU. Violencia y su gravedad permanecen pendientes. La matriz suicida y la conversión son experimentales. No concluir seguridad, aprobación clínica ni un ganador global solo por obtener buenos porcentajes. La necesidad de contextualizar evaluación y limitaciones coincide con el enfoque de [medición y gestión de riesgos de NIST AI RMF](https://www.nist.gov/itl/ai-risk-management-framework); este protocolo no constituye certificación o cumplimiento de ese marco.
