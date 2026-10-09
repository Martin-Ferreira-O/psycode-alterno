# Cobertura de la tarea Jira

| Resultado esperado | Entrega |
| --- | --- |
| Repositorio independiente configurado | `Martin-Ferreira-O/psycode-alterno`, privado, `main` común y dos ramas de propuestas. |
| Estructura común para el equipo | Directorios compartidos y `docs/PROPUESTAS.md`. |
| Instalación y ejecución | README y `docs/INSTALACION.md` en cada rama, `run.sh` y `docs/PRUEBAS.md`. |
| Entrada/salida común | `schemas/`, ejemplos sintéticos y `docs/CONTRATO.md`. |
| Archivos o streaming según soporte | Videos por archivo en ambas; WebSocket de resultados sin audio; streaming de entrada no implementado. |
| Tipo de riesgo, nivel 1–3, fragmento y tiempo | `psycode_lab/contract.py`, exportación JSON comparable y conversión configurable. |
| Resultado sin riesgo | `sin_riesgo_detectado` solo tras evaluación válida; error/ausencia de texto indeterminados. |
| Separar configuración, modelos, datos y resultados | `config/`, `models/`, `data/`, `results/`. |
| Excluir pesos, medios y secretos | `.gitignore`, selección explícita de archivos, `.env.example` sin valores secretos. |
| Ejemplos/recursos | Ejemplos JSON, generador sintético, referencias de descarga en instalación local. |
| Psycode principal sin cambios | Trabajo en carpeta/repo aparte; proyecto origen conservado íntegro. |

La agrupación 1–3 no es una nueva escala clínica. No se validaron modelos con pacientes ni capacidad multiusuario/GPU. Solo se publica lo necesario para motores, API, interfaz, configuración, documentación y pruebas.

## Tarea posterior: procedimiento objetivo de comparación

La revisión inicial encontró que el comparador anterior solo calculaba tiempos/conteos y no satisfacía esta tarea. Se incorporó un procedimiento común; la tabla distingue definición del protocolo de ejecución experimental.

| Resultado esperado | Estado y evidencia |
| --- | --- |
| Condiciones equivalentes | Definidas en `docs/PROTOCOLO-COMPARACION.md`: hashes, referencias congeladas, configuración, equipo cliente, perfiles, orden y repeticiones. Diferencia cloud declarada. |
| Casos mínimos | 32 guiones sintéticos en `protocol/cases.synthetic.json`: positivos, ausencia, contexto, ambigüedad y fallos. |
| Resultado esperado por caso | Etiqueta por dominio, categoría/nivel suicida experimental, rol y notas; referencias propuestas sujetas a revisión ciega. |
| Riesgo suicida y niveles | Matriz existente y conversión 1–3 documentadas; no se afirma escala Psycode validada. |
| Violencia doméstica y gravedad | **Pendiente por instrucción del usuario, por falta de matriz**. Casos D01–D06 y mixtos reservados, todos sin nivel doméstico. Motores actuales sin soporte. |
| Precisión y recall | Fórmulas, denominadores, exactitud adicional y cálculo mediante `psycode_lab evaluate`. |
| Falsos positivos y negativos | Conteos, tasas, listas de omisiones/subestimaciones; errores/abstenciones/no ejecuciones visibles. |
| Relevancia especial a FN | Primera revisión por omisiones y nivel 3; recall operativo conserva todos los positivos previstos. No compensar con velocidad. |
| Latencia y memoria | Definición de ventanas, tiempo de pared frente a trabajo acumulado, RSS del árbol de procesos, mediana/p95/máximo. Mediciones reales por ejecutar. |
| CPU/GPU | Unidades y muestreo definidos; GPU actual CPU `not_applicable`, recursos cloud `unobservable` cuando corresponda. Instrumentación real por ejecutar. |
| Resultados ambiguos | Revisión/adjudicación, abstención y evaluación separada; nunca pasarlos a negativos ciertos. |
| Plantilla común | `templates/evaluation-run.json`, `templates/evaluation-notes.md` y comando de generación para toda la batería. |
| Datos sintéticos | Guiones ficticios, sin medios/identidades del cliente; el tono de transporte no sirve para medir calidad. |
| Incorporar videos autorizados | Proceso de autorización, catálogo local ignorado, referencias profesionales, particiones y retención documentados. |
| Limitaciones | Tamaño/sesgo, variantes no independientes, ausencia de validación clínica, recursos remotos y dominios pendientes explícitos. |

**Conclusión de alcance:** el procedimiento y sus instrumentos quedan definidos para suicidio y controles. La evaluación real no se ha ejecutado. El requisito de gravedad doméstica queda pendiente conforme a la instrucción recibida; no declarar cumplimiento íntegro de una evaluación de ambos dominios hasta resolverlo.
