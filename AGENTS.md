# Repositorio experimental independiente

Este repositorio contiene propuestas para comparar señales textuales, no diagnósticos ni probabilidades clínicas. Nunca modificar Psycode principal desde esta tarea.

- Mantener la misma página de carga de videos en las dos propuestas. No reincorporar captura por micrófono ni streaming de audio.
- Mantener `psycode_lab/`, `schemas/` y la conversión experimental común sincronizados entre propuestas.
- Añadir una propuesta en su propia rama desde `main` siguiendo `docs/PROPUESTAS.md`.
- No versionar pesos, medios, resultados de conversaciones, SQLite, `.env`, tokens ni credenciales.
- Solo pruebas sintéticas o autorizadas. Los tests automáticos no llaman proveedores ni descargan modelos.
- No enviar mensajes a Teams ni a terceros. No añadir dependencias de Teams.
- Documentar fallos como indisponibilidad o resultado parcial, nunca como «sin riesgo».
- Respetar incertidumbre de hablante/rol, negaciones, preguntas, citas y antecedentes.
- Ejecutar `python -m pytest -q` y `node --check static/app.js` cuando corresponda.
- Consultar documentación oficial vigente al cambiar contratos de proveedores o bibliotecas; preferir Context7 cuando esté disponible.
