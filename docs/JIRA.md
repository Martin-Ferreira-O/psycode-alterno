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
