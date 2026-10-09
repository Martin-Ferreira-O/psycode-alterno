# Incorporar propuestas del equipo

Parte de `main` y crea una rama `propuesta-<nombre>`. No importes procesamiento en Psycode principal.

Cada propuesta debe incluir `README.md`, `docs/INSTALACION.md`, `config/proposal.json`, dependencias de su entorno y pruebas sin cuentas ni modelos pesados. Describe procedencia, modelos/revisiones, licencia y requisitos de acceso, modalidad de entrada, límites, preparación, tiempos y recuperación de errores. No copies claves de otro miembro.

Conserva estos directorios y contrato: `config/`, `models/`, `data/`, `results/`, `schemas/`, `psycode_lab/`. Escribe configuración pública en `config/` y variables vacías en `.env.example`. Descarga pesos explícitamente a `models/`; no uses Git LFS para incorporarlos por defecto. Datos y resultados quedan locales.

Para estas dos propuestas, conserva los mismos tres archivos de `static/` y el contrato de carga de videos. La API de cada rama implementa el mismo flujo y salida JSON 1.0. Si otra propuesta soporta streaming, documenta y prueba su contrato de secuencia/tiempo/finalización y amplía el esquema mediante una versión acordada; no anuncies streaming en las propuestas actuales.

`config/proposal.json` identifica propuesta y capacidades. `config/source_manifest.json` registra repositorio origen, commit base y hashes del código copiado. La copia API incluye cambios de trabajo sin confirmar del proyecto de origen: se identifican mediante SHA-256, sin publicar su `.env` ni su historial Git. Solo se reutiliza código necesario para ejecutar videos; no Teams, archivos de Word/Excel/PDF ni resultados previos.

Para cambios comunes, prueba el contrato en `main` y lleva el mismo commit a ambas ramas mediante cherry-pick. No fusiones implementaciones entre ramas solo para sincronizar una página. Documenta cualquier diferencia que afecte comparación. No inventes benchmarks ni validez clínica.

Cada propuesta debe registrar su cobertura de dominios y usar el [protocolo objetivo](PROTOCOLO-COMPARACION.md) y su plantilla común. Los motores actuales solo cubren señales suicidas; violencia doméstica permanece pendiente de matriz y detector. No asignar niveles domésticos por analogía, ni retirar casos fallidos para mejorar métricas. El evaluador resume anotaciones registradas; no mide recursos ni sustituye adjudicación profesional.
