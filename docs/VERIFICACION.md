# Verificación de la entrega · 8 de octubre de 2026

| Rama | Pruebas Python |
| --- | --- |
| `main` | 29 aprobadas: contrato, normalización y comparación. |
| `propuesta-modelos-locales` | 75 aprobadas: contrato, video, historial, reglas locales y proceso separado con clasificador simulado. |
| `propuesta-api` | 120 aprobadas: contrato, video, historial, proveedores y recorrido video → Speechmatics → JEV → salida común con HTTP simulado. |

Las dos propuestas se instalaron en entornos nuevos desde los requisitos incluidos. Se comprobó el entorno de análisis local con Python 3.11.16 y el servidor con Python 3.14.0 en macOS Apple Silicon. `node --check static/app.js` aprobó en ambas ramas. La interfaz y el contrato compartidos son idénticos byte a byte. La página y la API arrancaron sin credenciales de proveedor; no se dispuso de navegador conectado para una comprobación visual interactiva.

Las pruebas usan videos/PCM sintéticos, clasificadores simulados y dobles HTTP; no descargan pesos, consumen créditos ni envían datos clínicos. El script de generación de medios y la comparación CLI se ejecutaron con ejemplos sintéticos. Los esquemas son documentos de contrato; las pruebas verifican invariantes de salida, no constituyen validación clínica.

Se comprobó exclusión de archivos de medios, pesos, documentos ajenos a ejecución, SQLite, entornos y secretos del conjunto versionado. El proyecto de origen permaneció en su rama y con sus cambios existentes intactos. No se copió su historial Git.

Queda por medir con recursos autorizados: precisión de transcripción/clasificación, errores por contexto y acento, desempeño real de todos los pesos locales, credenciales/saldo/API remota, costos, condiciones de retención del proveedor y latencia real. No se verificaron GPU, cinco salas simultáneas, streaming de audio, aislamiento multiusuario ni uso clínico.

La suite muestra avisos de deprecación de FastAPI/Starlette con HTTPX; no afectaron los resultados. Se conservaron versiones compatibles con el prototipo y las dependencias están fijadas. No se presenta la instalación ni estos tests como garantía de capacidad o validez clínica.

## Ampliación: protocolo objetivo de comparación

Después de incorporar `comparison-1`, las suites completas aprobaron **42 pruebas en `main`, 88 en la propuesta local y 133 en la propuesta API**, en copias aisladas y con los requisitos de servidor de cada propuesta. El entorno separado local conserva la comprobación del proceso de análisis con clasificador simulado. Se añadieron 13 comprobaciones del evaluador: métricas calculadas a mano, omisiones por error/abstención/prueba faltante, evidencia atribuida, prioridad de nivel 3, ambigüedad, datos no medidos, repetición mínima y validación de catálogo/valores.

Se verificaron generación de plantilla completa y cálculo CLI de un registro sin ejecutar: conserva estado `not_run`, tasas de rendimiento no definidas y dominio doméstico pendiente. Se comprobaron JSON y enlaces locales de documentación. Las observaciones y mediciones permanecen vacías: no se fabricó un benchmark.

Se documentaron 32 guiones sintéticos y resultados de referencia propuestos, procedimiento de condiciones equivalentes, plantillas y futura incorporación de videos autorizados. Las etiquetas requieren revisión ciega antes de medir calidad; memoria/CPU/GPU y latencia deben instrumentarse en ejecuciones reales. Violencia doméstica y su gravedad permanecen pendientes por falta de matriz, conforme a la instrucción del usuario. Este cambio no modifica motores, dependencias ni interfaz.
