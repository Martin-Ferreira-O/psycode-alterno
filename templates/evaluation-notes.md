# Registro común de una evaluación

Copiar a `results/`; no completar este archivo versionado con conversaciones reales.

| Identificación | Valor |
| --- | --- |
| Propuesta / rama / commit | |
| Protocolo / versión y hash del catálogo | |
| Matriz / hash de conversión de niveles | |
| Dataset / origen sintético o autorizado | |
| Autorización local (referencia, sin identidad) | |
| Modelo / revisión / proveedor / región | |
| CPU / núcleos / RAM / GPU / VRAM / sistema operativo | |
| Versiones de entornos / archivo de dependencias | |
| Perfil frío o caliente / concurrencia / orden aleatorio y semilla | |
| Preparación, caché y calentamiento | |
| Muestreador / intervalo / alcance de procesos / herramientas | |
| Fecha y hora con zona | |
| Revisores y adjudicación (identificadores internos) | |

Por caso y repetición registrar en la plantilla JSON: identificador, SHA-256 del medio, exportación y hash, salida observada por dominio, nivel, coincidencia del fragmento/sujeto/contexto, necesidad de revisión, errores, latencia de pared, RSS, CPU y GPU. No reemplazar observaciones con el resultado esperado.

| Resumen por dominio y nivel | Resultado |
| --- | --- |
| Casos previstos / ejecutados / evaluables / ambiguos | |
| TP / TN / FP / FN de salidas concluyentes | |
| Positivos sin detección por error / abstención / no ejecución | |
| Precisión / recall condicional / recall de extremo a extremo | |
| FPR / FNR / exactitud / matriz de gravedad | |
| FN y subestimaciones del nivel 3: casos y repeticiones | |
| Casos ambiguos correctamente derivados a revisión | |
| Latencia mediana / p95 / máxima / RTF | |
| RSS máximo / memoria GPU / CPU media y máxima / GPU media y máxima | |
| Métricas no observables y motivo | |

## Revisión obligatoria de omisiones

Para cada FN, positivo indeterminado o gravedad subestimada: caso/repetición, dominio, nivel esperado, fragmento y hablante correctos, resultado observado, causa candidata (audio, transcripción, atribución, contexto, clasificador, cola/error), adjudicación y prueba de regresión propuesta. Una causa candidata no demuestra causalidad. Revisar antes de comparar velocidad.

## Ambigüedades y limitaciones

Registrar desacuerdos de anotadores antes de ver los modelos, decisión del tercer revisor, casos aún ambiguos y exclusiones con motivo. Anotar representación limitada, errores de transcripción, sesgo de guiones, tamaño del conjunto y variación de proveedores. No inferir desempeño clínico ni prevalencia a partir de casos sintéticos.

## Pendientes

- Violencia doméstica: matriz y niveles pendientes, detectores actuales sin soporte.
- Conversión suicida 1–3: agrupación experimental; no constituye escala Psycode validada.
- Validación con videos autorizados, condiciones del cliente y criterios de aceptación profesional.
