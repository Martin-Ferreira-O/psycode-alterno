# Validación TLS del canal WSS y diagnóstico de PC-MOKITO

## Causa raíz comprobada

El 12 de noviembre de 2026, Psycode Agent 2.0.3 en PC-MOKITO (Windows 11,
compilación 26300) permanecía en `connecting / CONTROL_INVALID_HANDSHAKE`.
El mismo ejecutable funcionaba en otros equipos. La reproducción desde el
proyecto Python reveló la excepción original:

```text
ssl.SSLCertVerificationError:
[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed:
certificate has expired (_ssl.c:1010)
verify_code = 10
```

El fallo ocurría durante el handshake TLS de `ControlTransport.open`, dentro
del `await websockets.asyncio.client.connect(...)`. Todavía no se había
completado el upgrade HTTP a WebSocket ni se había enviado `hello`.

`SSLCertVerificationError` hereda tanto de `OSError` como de `ValueError`.
El manejador genérico de `control.py` capturaba `ValueError` y emitía
`CONTROL_INVALID_HANDSHAKE` con `from None`, ocultando la causa original.
El Future de `control_transport.py` propagaba correctamente la excepción;
la pérdida de diagnóstico ocurría después, en `WebSocketControl.open`.

Python importaba de `Cert:\CurrentUser\CA` una copia vencida del certificado
**ISRG Root X2**, firmada por ISRG Root X1. Esta copia venció el
**15 de septiembre de 2025 a las 16:00 UTC** y tiene huella pública SHA-1:

```text
151682F5218C0A511C28F4060A73B9CA78CE9A53
```

OpenSSL seleccionaba esa copia local al construir la cadena, aunque el VPS
entregaba una copia vigente. Windows/Schannel construía otra cadena válida;
por eso validar HTTPS en Windows no descartaba este fallo de Python.

Referencias de comportamiento: [almacenes CA/ROOT de Python](https://docs.python.org/3.12/library/ssl.html#ssl.SSLContext.load_default_certs)
y [prioridad trusted_first de OpenSSL](https://docs.openssl.org/3.0/man1/openssl-verification-options/#verification-options).

## Evidencia de la investigación local

Se exportaron a una copia temporal los 121 certificados públicos cargados por
Python. La copia completa reprodujo el vencimiento. Entre 25 pruebas adicionales,
cada una omitiendo un único certificado vencido, solo omitir la huella anterior
permitió completar TLS y obtener el HTTP 401 esperado sin credencial.
OpenSSL 3.0.16 confirmó el error 10 en profundidad 3, ISRG Root X2.
El certificado final del VPS estaba vigente. El almacén real no se modificó.

La ejecución del proyecto usó Python 3.12.14, OpenSSL 3.5.8 y websockets 16.1.1.
El ejecutable PyInstaller cargó Python 3.12.10 y OpenSSL 3.0.16 desde `_internal`,
con websockets 16.1.1. Los dos clientes fallaban con la política original.

También se compararon secuencialmente los dos arranques del ejecutable 2.0.3:

| Inicio | Política CA original | CA explícita válida |
|---|---|---|
| PowerShell elevado | `CONTROL_INVALID_HANDSHAKE` | `ready` |
| Tarea programada existente | `CONTROL_INVALID_HANDSHAKE` | `ready` |

Cuenta, elevación, variables CA/proxy inspeccionadas y hashes/rutas de las DLL
coincidían. El directorio de trabajo era distinto y no cambió el resultado.
El antecedente de éxito manual de 2.0.2 no demuestra que el método de inicio
resuelva 2.0.3; esta comparación se hizo directamente con 2.0.3.

## Solución operativa aplicada previamente en PC-MOKITO

Durante una parada cooperativa, con captura inactiva y locks verificados, se
guardó exclusivamente `CONTROL_CA_FILE` en el DPAPI existente, con la ruta
absoluta al bundle incluido en `_internal/certifi/cacert.pem`. Su SHA-256 era:

```text
2EF52AD56B4803E264045C915E55C236CBFA045B84B81EFEFC218A19EB44BD2B
```

El bundle coincidía con certifi 2026.10.23 probado desde Python. Se preservaron
la credencial, los demás parámetros y los datos; se conservó un respaldo cifrado.
El ejecutable instalado alcanzó `ready` con ambos métodos y se dejó ejecutando
su tarea programada, con una única instancia. TLS y autenticación siguieron
activados. No se reemplazó el ejecutable ni se modificó el VPS.

Ese procedimiento pertenece a la investigación previa. El desarrollo de esta
corrección y sus pruebas no vuelve a modificar esa instalación funcional.

## Comportamiento de la corrección integrable

`control.py` distingue los errores antes de capturar `ValueError` y conserva
la excepción original mediante `raise ... from exc`:

| Código local | Significado |
|---|---|
| `CONTROL_TLS_CERTIFICATE_INVALID` | Cadena, vigencia o nombre del certificado rechazados por TLS. |
| `CONTROL_TLS_ERROR` | Otro `ssl.SSLError`, incluidos cierre TLS prematuro y fallo de negociación. |
| `CONTROL_CA_INVALID` | Bundle CA ausente, ilegible o inválido al crear el contexto. |
| `CONTROL_INVALID_HANDSHAKE` | Error de handshake/protocolo que no pertenece a los anteriores. |

Se conservan los códigos HTTP, rechazo de identidad, reintentos y cierre de
conexiones. El runtime publica el código técnico; no necesita registrar
cabeceras, credenciales, mensajes libres o el traceback completo. Se retira la
instrumentación temporal de la investigación, que no forma parte del producto.

Para WSS se crea siempre un contexto TLS explícito, con esta prioridad:

1. `CONTROL_CA_FILE`: bundle PEM exclusivo elegido por el operador; conserva
   la compatibilidad con CA privadas o institucionales. No se mezcla con el
   almacén Windows, certifi ni las variables CA de OpenSSL.
2. Si no existe ese ajuste, `SSL_CERT_FILE` no vacío selecciona el archivo CA.
3. Si ambos están vacíos, se usa `certifi.where()`.
4. Sin `CONTROL_CA_FILE`, `SSL_CERT_DIR` no vacío se pasa como `capath`
   adicional. Debe usar el formato de directorio de CA indexado de OpenSSL.

El archivo explícito evita que `create_default_context()` importe
automáticamente intermediarios de CA/ROOT de Windows. Se mantienen
`CERT_REQUIRED` y la comprobación del nombre. Una CA inválida produce un error;
no hay reintento automático con otra fuente ni desactivación de TLS.
WS de loopback conserva su comportamiento de desarrollo, sin contexto SSL.

`certifi` pasa a ser dependencia directa del agente. `trustme` es exclusivamente
dependencia de desarrollo para generar CA y certificados sintéticos efímeros.
No se distribuyen claves de prueba ni se altera ningún almacén del equipo.

## Pruebas y límites

`tests/integration/test_control_tls.py` verifica la propagación por el transporte
asíncrono/Future, la conservación de causas, la clasificación de TLS y de errores
de protocolo, la prioridad de CA y los archivos CA ausentes o malformados.
También crea servidores WSS en loopback y certificados efímeros para comprobar
`ready`, rechazo por vencimiento (error 10), nombre incorrecto y emisor no
confiable. Los rechazos suceden antes de `hello`.

La prueba de política predeterminada bloquea cualquier llamada implícita a
`load_default_certs`, para evitar volver a importar CA/ROOT. Estas pruebas no
recrean el algoritmo completo de selección de la cadena concreta del VPS;
esa evidencia procede de la investigación local descrita anteriormente.

Las pruebas usan identidad sintética, estado temporal y loopback. No usan
DPAPI, credenciales reales, VPS, audio ni fuentes institucionales.

```powershell
uv sync --locked --no-editable --extra smile --reinstall-package psycode-agent
uv run --no-sync pytest -q tests/integration/test_control_tls.py tests/integration/test_control.py
uv run --no-sync pytest -q
git diff --check
```

## Recomendaciones para próximas versiones

- Actualizar y revisar certifi durante cada preparación de versión, regenerando
  el lock con `uv lock --upgrade-package certifi`; no editar hashes manualmente.
- Verificar en CI y en el artefacto PyInstaller que el PEM está incluido y que
  `certifi.where()` devuelve un archivo legible. El empaquetado actual ya
  incluye certifi, sus datos CA y sus avisos de licencia. La validación de un
  nuevo ejecutable corresponde a la preparación de esa versión.
- Probar la cuenta real de la tarea y el arranque manual con la misma identidad,
  sin simultanear agentes ni interrumpir capturas. Comparar CA, entorno,
  directorio, cuenta, elevación y DLL si vuelven a diferir.
- Usar `CONTROL_CA_FILE` con un bundle administrado para redes con CA privada;
  si se necesitan CA públicas y privadas, el operador debe proporcionar el
  bundle combinado. No modificar el PEM instalado por certifi.
- Mantener separados los errores de certificado, configuración CA, protocolo
  y autenticación. Un alta HTTPS correcta no sustituye una comprobación WSS.

La entrega para revisión contiene solo código, lock, pruebas sintéticas y este
resumen técnico. Los registros originales, archivos DPAPI, respaldos privados,
tokens, estado y capturas permanecen fuera del repositorio y del parche.

## Resultado de validación de esta corrección

En Windows 11, Python 3.12.14 y websockets 16.1.1:

- Las cuatro pruebas de propagación TLS fallaron antes del fix; después pasan.
- Grupo final TLS y control: **37 aprobadas** (23 nuevas de TLS y 14 existentes).
- Suite completa final: **411 aprobadas, 2 omitidas, 1 advertencia**.
- `git diff --check`, CLI `--help` y `uv build`: correctos.
- Wheel comprobado: contiene el `control.py` final y declara certifi directamente;
  trustme no forma parte de sus dependencias de ejecución.

La advertencia es `PytestUnhandledThreadExceptionWarning`, con
`RuntimeError: Event loop stopped before Future completed`, en el cierre de
`control_transport.py:25`. Se reprodujo también al ejecutar las 14 pruebas de
control con el `control.py` original del commit base `1483ce0` (14 aprobadas y
la misma advertencia). Ese archivo de transporte no fue modificado. Corresponde
investigar esa carrera de cierre por separado; no se ocultó la advertencia.

No se ejecutó un nuevo artefacto PyInstaller ni se volvió a conectar el agente
de desarrollo al VPS durante esta validación. La instalación funcional quedó
fuera de estas operaciones.
