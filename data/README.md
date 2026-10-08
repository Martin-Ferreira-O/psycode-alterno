# Datos de prueba

Guarda tus videos sintéticos o autorizados en `data/`, fuera de `examples/`. Git ignora todo salvo estas instrucciones y ejemplos JSON sintéticos. La web solo procesa archivos seleccionados explícitamente; no recorre este directorio.

Formatos de ambas propuestas: MP4, MOV, M4V, MKV, WebM y AVI con primera pista de audio decodificable, hasta 2 GB y 90 minutos. Se completa la carga antes de extraer audio. No hay streaming de entrada.

Para generar un video pequeño sin pacientes, sigue `docs/PRUEBAS.md`. Un tono comprueba transporte y extracción, no transcripción ni clasificación. Para evaluar calidad, graba un diálogo ficticio leído por personas autorizadas y crea una transcripción humana fiel. Incluye negaciones, preguntas, citas y referencias a terceros. No reutilices archivos clínicos sin autorización institucional y condiciones de procesamiento externo resueltas.
