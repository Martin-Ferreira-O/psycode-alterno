# Recursos de modelos

No hay pesos en Git. La propuesta local descarga Whisper a `models/whisper/` y los clasificadores a `models/analysis/` durante preparación explícita. Esas carpetas están ignoradas. Consulta `docs/INSTALACION.md` en la rama local para repositorios, revisiones y acceso a Community-1.

La propuesta API usa servicios externos y no descarga pesos. No copia los modelos locales.
