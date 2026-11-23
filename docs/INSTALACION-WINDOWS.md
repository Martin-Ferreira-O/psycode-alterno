# Instalador de Psycode Agent para Windows

El asistente instala el programa por usuario. Usa la cuenta de Windows que
tiene acceso al micrófono. El agente se inicia al entrar en esa
sesión, sigue activo si se cierra el asistente y recupera su proceso mediante
el supervisor existente. El Programador de tareas y el lock de la raíz de
estado limitan la ejecución a una instancia.

Pulsa **X** para ocultar el asistente en el área de notificación de Windows.
El icono está verde cuando se reciben muestras y el servidor confirmó el
inicio. El ámbar indica inicio o cierre en curso, el gris indica espera de
sesión y el rojo muestra un fallo de captura, de almacenamiento o un estado
del agente que dejó de actualizarse. Pasa el puntero sobre el icono para ver
el motivo. Puedes volver a abrir la ventana desde el icono o desde Inicio.
Para cerrar el asistente por completo usa **Salir del asistente** en el menú
del icono. Windows puede mostrarlo bajo la flecha de iconos ocultos.

La tarea de inicio se registra con **Ejecutar con los privilegios más altos**
para la cuenta operadora, que debe poder autorizar la elevación como
administradora. La tarea se ejecuta al iniciar sesión con la cuenta que vinculó
el equipo.

| Componente | Ruta inicial |
| --- | --- |
| Programa y avisos | `%LOCALAPPDATA%\Programs\Psycode Agent` |
| Configuración y progreso de vinculación | `%LOCALAPPDATA%\Psycode\config` |
| Journal, confirmaciones, WAV pendientes | `%LOCALAPPDATA%\Psycode\state` |

DPAPI cifra la configuración, la intención de canje y la configuración
candidata con alcance del usuario actual. Las ACL limitan el acceso a la
cuenta propietaria, SYSTEM y administradores. Los datos de captura requieren
cifrado del volumen conforme a la política institucional. Diagnóstico indica
si pudo comprobar BitLocker. Si no dispone de acceso para comprobarlo, un
administrador debe verificarlo antes de usar datos reales. Consulta
[cómo verificar BitLocker y otros bloqueos de una PC limpia](DIAGNOSTICO-WINDOWS.md).

## Instalar y vincular

1. Ejecuta `PsycodeAgent-Setup-<versión>-x64.exe` con la cuenta operadora.
   Deja marcada la opción **Abrir el asistente de Psycode Agent** al finalizar.
   Windows solicita permisos de administrador al abrir el asistente desde el
   instalador, desde Inicio o con doble clic si el proceso aún no está elevado.
   Autoriza con la misma cuenta operadora. Si cancelas la solicitud, el asistente
   queda cerrado. Puedes volver a abrirlo desde Inicio.
2. En **Gestión de PCs**, genera el código temporal para ese box. En
   **Vinculación**, introduce el servidor HTTPS y el código. Pulsa
   **Vincular e iniciar**. El servidor asigna el box y la clave individual,
   que el asistente guarda con DPAPI antes de confirmar su activación. Una vez
   vinculado, el asistente muestra el box y el servidor configurado. Puedes
   cerrar la ventana cuando termine el inicio en segundo plano o pulsar
   **Abrir Soporte** para administrar el equipo.
   [Contrato de vinculación](../contracts/pc-installation-v2.schema.json).
3. Abre **Soporte → Cambiar micrófono**, selecciona el micrófono de la cámara
   del box y confirma. Usa **Predeterminado de Windows** si quieres seguir
   la selección del sistema.
4. Confirma la conexión del equipo en **Gestión de PCs** y ejecuta el diagnóstico
   local. Comprueba muestras y entrega de WAV con una sesión sintética autorizada.
   [Captura local](CAPTURA-LOCAL.md).

**Recuperar vinculación** aparece si se interrumpe el canje y lo continúa
con la intención original. **Vinculado localmente** indica que el PC tiene
una credencial guardada. Comprueba la conexión efectiva en **Gestión de PCs**.
El diagnóstico evita una segunda conexión de control para conservar la sesión
vigente.

Para renovar la vinculación desde el asistente, abre **Soporte → Desvincular**. El agente
se detiene de forma coordinada, se desactiva el inicio automático y se retira
la credencial de este PC. Los datos pendientes se conservan. Usa un código
nuevo para el mismo box y servidor. El administrador gestiona la revocación
de credenciales en **Gestión de PCs**. Si el equipo debe cambiar de box o
servidor, coordina con soporte la migración de la identidad y sus pendientes.
Si cambia la IP del VPS, conserva el nombre HTTPS mediante DNS.

En **Soporte → Ejecutar diagnóstico**, el informe se organiza en tarjetas de
equipo e inicio automático, micrófono, protección y almacenamiento,
y conexión y actividad. Las acciones de administración aparecen al completar
la vinculación. Antes de vincular, puedes ejecutar el diagnóstico o importar
una instalación anterior si todavía no hay un perfil local.

## Ajustar el audio desde Soporte

- Usa **Cambiar micrófono** después de vincular para elegir una de las
  entradas detectadas. El asistente aplica el ajuste con una parada coordinada
  y guarda el identificador de la entrada por box en SQLite local. La selección
  se conserva tras reiniciar Windows y al actualizar el agente. Si Windows
  vuelve a registrar la cámara con otro identificador, selecciónala de nuevo.
- En **Grabación de sesiones → Seleccionar carpeta**, elige dónde guardar el
  audio local. El agente crea la subcarpeta privada **Psycode Audio** y guarda
  un WAV al terminar cada sesión autorizada, incluido el último tramo parcial.
  El archivo se llama `AAAA-MM-DD_HH-mm-ss_<ID de sesión>.wav` y usa la hora
  local del PC cuando se capturaron las primeras muestras. Usa las muestras del
  micrófono elegido en Soporte que se publican para el análisis, sin duplicar el
  solapamiento. El ajuste se aplica desde la próxima sesión.
  **Desactivar grabación** conserva los WAV existentes. **Ejecutar diagnóstico**
  muestra el resultado del último guardado.

## Comprobar el colector Smile desde la web

Designa el PC y configura la URL de Smile en **Configuración operativa**.
El VPS entrega la cuenta solo al colector vinculado; el PC la guarda con DPAPI.
El instalador no incluye secretos. [Configuración y rotación](CREDENCIALES-SMILE.md).
En **Gestión de PCs**, pulsa **Probar colector**. El PC inicia sesión
y lee el selector de salas. La web muestra el resultado de la prueba.
[Integración de Smile](SMILE-ORIGEN.md).

## Reparación, actualización y desinstalación

- Reabre **Psycode Agent** desde Inicio. Pulsa **Guardar e iniciar** para aplicar la configuración. El asistente detiene el proceso de forma
  coordinada, aplica los cambios e inicia el agente en segundo plano.
  Windows lo volverá a iniciar al entrar en la misma cuenta. La pausa local
  deshabilita el inicio automático hasta **Guardar e iniciar**. Esta operación no exige
  SCRUM-97. Cualquier control futuro debe compartir esta parada y el registro
  central existentes.
- En una PC que ya usa la CLI, elige **Importar instalación anterior** en
  **Soporte** antes de completar la vinculación. El archivo debe indicar
  `AGENT_STATE_ROOT` absoluto. Se detiene el agente previo, se deshabilita la
  tarea estándar `PsycodeAgent` de la misma cuenta y se conservan la identidad
  y la carpeta de estado. Si el equipo usa un lanzador personalizado,
  desactívalo antes de importar. Pulsa **Guardar e iniciar**. Protege el
  archivo legado y gestiona su retiro según la política local.
- Para actualizar manualmente o reparar con el mismo instalador, cierra el asistente y
  ejecuta el paquete. El instalador espera la detención y restaura el inicio
  automático cuando estaba habilitado. Si falla el cierre, conserva los
  archivos y pide reintentar. Si la actualización se interrumpió después de
  pausar, abre el asistente y usa **Guardar e iniciar** al terminar la reparación.
- Desinstala desde Aplicaciones instaladas. Después de confirmar, el desinstalador
  pide cerrar el asistente, espera la parada del agente y retira la tarea.
  La desinstalación conserva configuración, confirmaciones
  y audio pendiente. La siguiente instalación con la misma cuenta
  puede reanudar el agente. Para retirar un PC definitivamente, coordina la
  revocación en Gestión de PCs y resuelve los pendientes según la política de
  retención.

## Actualizaciones desde Psycode

Instala manualmente la versión vigente desde **Gestión de PCs** una vez en cada equipo con
1.2.1. Con la misma cuenta operadora se conserva la vinculación existente. Tras
esa instalación, el asistente usa la dirección HTTPS y la credencial individual
del perfil protegido para consultar a Psycode. El administrador puede revocar
esa credencial desde Gestión de PCs.

Al abrir el asistente se busca una versión posterior en segundo plano. Si
aparece **Nueva actualización**, elige **Actualizar** para descargar y verificar el
tamaño y SHA-256 antes de ejecutar el instalador. El instalador vuelve a abrir
el asistente y conserva el perfil, los journals, los ACK y los WAV pendientes.
Para instalar manualmente, cierra el asistente desde la bandeja con **Salir del asistente**.
Usa la misma opción antes de desinstalar una versión anterior o si el asistente
está ocupado y el desinstalador te pide cerrarlo.
Si hay una captura en curso o se está atendiendo una orden, aplaza el reemplazo.
Vuelve a abrir el asistente o usa **Buscar actualización** para reintentar.
La actualización automática reanuda el inicio automático si estaba habilitado.
Para migrar desde OBS, sigue [los pasos de actualización](CAPTURA-LOCAL.md#actualizar-desde-una-instalación-con-obs).

La consulta de actualización usa `GET /api/v2/internal/agent-updates/windows-x64`
con `Authorization: Agent <credencial-individual>`. Devuelve `version`,
`size` y `sha256`. El mismo endpoint seguido de `/<version>` sirve los bytes
de la versión activa. Si la versión cambió entre consulta y descarga,
comprueba de nuevo. El asistente solo contacta el origen HTTPS configurado.

## Consultar fragmentos de una sesión real

En un equipo vinculado, abre **Captura**. **Fragmentos enviados** cuenta los
WAV que el servidor aceptó. **Fragmentos analizados** cuenta aquellos cuyo
análisis terminó. La pestaña actualiza los contadores mientras está abierta y
sigue mostrando la sesión más reciente desde que arrancó el agente, incluso
tras cerrar la captura. Un guion indica que el conteo no está disponible.

## Probar conexión con audio

1. Abre **Soporte → Probar conexión con audio** desde un equipo vinculado.
2. Elige **Sin alerta esperada** o **Con alerta esperada**. Se abre el
   reproductor y comienza el audio incluido. Usa **Parar**, la barra de
   tiempo o los botones de momentos destacados. **Reproducir** continúa
   desde la posición seleccionada.
3. Comprueba que el servidor autoriza la prueba y que el contador de fragmentos
   aceptados avanza mientras se envía el audio.
4. Espera a que termine el análisis y comprueba la cantidad de alertas de prueba.
   Un resultado indeterminado indica que el servidor se abstuvo de clasificar
   uno o más fragmentos.

El asistente decodifica con PyAV el audio del escenario elegido y reproduce
el ritmo del agente con la duración operativa confirmada por el servidor.
Solicita `fragment_profile_version=2`: el servidor devuelve versión 2 y
`audio_chunk_overlap: 0`. Un clip de diez minutos produce 1 WAV con duración
600 s o 10 WAV con duración 60 s. Cada envío espera a que ese audio esté
disponible; el último parcial contiene audio nuevo. La versión 1 conserva
solapamiento de 1 s y produce 11 WAV de 60 s; el perfil legado de 10 s/1 s
produce 67 WAV. Un servidor que rechaza v2 necesita actualizarse; si responde
con un perfil anterior, el asistente lo conserva durante toda la prueba.
Saltar a otra posición cierra la recepción del tramo previo y abre una prueba
desde la posición elegida. Las alertas del nuevo tramo muestran la posición
dentro del clip. La prueba requiere el servidor con soporte para pruebas de
diez minutos y su worker de fragmentos activo. Los resultados aparecen en el
reproductor y las alertas de prueba quedan fuera de las notificaciones clínicas.

El instalador incluye estos tramos de diez minutos en Ogg Opus. La prueba
usa los archivos instalados y requiere conexión con Psycode
para analizarlos.

- **Sin alerta esperada.** Easy Spanish, *Slow Spanish Conversation about
  Coffee*, 00:00–10:00. [Video de origen](https://www.youtube.com/watch?v=odycH7zxsok)
- **Con alerta esperada.** Psycast, *Caso 16 | Valeria – Depresión con
  ideación suicida (Primera parte)*, 00:36–10:36. El botón de ideación
  salta a 07:00 del clip para incluir la intervención de la paciente y el
  diálogo que la precede. [Video de origen](https://www.youtube.com/watch?v=dq63EFOlp14&t=36s)

## Construir y publicar el .exe

En GitHub, ejecuta **Actions → Windows installer → Run workflow** en `main`.
El runner Windows x64 construye sin credenciales de publicación y comprueba
que el ejecutable carece del módulo antiguo que contenía el token de GitHub.
Descarga el par del artefacto `PsycodeAgent-Windows-x64` del run.

Antes de distribuir, revisa los avisos y licencias del build y aprueba la
identidad visual. Puedes publicar el instalador tal como sale del build.
Si modificas el `.exe`, vuelve a generar su manifiesto SHA-256.

```powershell
$Setup = Get-Item -LiteralPath 'PsycodeAgent-Setup-2.0.0-x64.exe'
$Hash = (Get-FileHash -LiteralPath $Setup.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
"$Hash  $($Setup.Name)" | Set-Content -LiteralPath "$($Setup.FullName).sha256" -Encoding ascii
```

Crea una publicación en GitHub Releases con una etiqueta que coincida con la
versión, por ejemplo `v2.0.0`. Adjunta el `.exe` y su `.exe.sha256`
antes de publicar como estable. El workflow **Publish stable Windows installer
to Psycode** valida la versión interna y los hashes, y entrega el par al VPS.
Para reintentar, ejecuta ese workflow en `main` con la etiqueta estable.
El workflow requiere los secretos SSH de publicación descritos en la guía de
operación del VPS. Si el proceso de Release usa el `GITHUB_TOKEN` de Actions,
ejecuta el workflow de publicación explícitamente con `workflow_dispatch`.

Para un parche, actualiza `pyproject.toml` y sincroniza `uv.lock` con `uv lock`
antes de repetir el proceso. Retira cualquier paquete previo con la credencial
incorporada y revoca ese token en GitHub si sigue vigente.

### Compilación local

Se requiere Windows x64, CPython 3.12 o 3.13 x64, uv e Inno Setup
6.5 o posterior. Ejecuta desde la raíz del repositorio.

```powershell
.\scripts\build-windows.ps1 -Python 'C:\Ruta\Python312\python.exe' -Iscc 'C:\Program Files (x86)\Inno Setup 6\ISCC.exe'
```

El script instala el extra `desktop` con PySide6 Essentials, prueba el agente,
reúne los avisos y empaqueta el ejecutable. Verifica que Qt abra el asistente,
además de comprobar los husos horarios, Smile, la detección de micrófonos y
la decodificación de los clips. Escribe el instalador y su SHA-256 en `dist`.

## Validación de aceptación en Windows

La compilación 1.2.1 verificó instalación limpia, apertura y cierre del
asistente, reparación, desinstalación y actualización desde 1.2.0. El perfil
cifrado y los bytes del WAV sintético pendiente se conservaron.
[Ejecución de GitHub Actions](https://github.com/Martin-Ferreira-O/psycode-alterno/actions/runs/42557055963).

Ejecutar con una VM limpia para el instalador y un PC de prueba con micrófono para captura y suspensión. Registrar versión de Windows y del instalador, SHA-256,
duración y evidencia sintética.

| Prueba | Resultado esperado |
| --- | --- |
| Instalación limpia sin Python ni uv, con cuenta operadora | Ejecutable y accesos instalados. Al finalizar, la apertura del asistente solicita permisos de administrador. |
| Cancelación y aceptación de la solicitud de administrador | Al cancelar, el asistente queda cerrado. Al reabrir desde Inicio y autorizar con la misma cuenta, se abre con permisos de administrador. |
| Alta sin perfil previo y respuesta perdida de activación | El asistente recupera el mismo canje y usa la entrada predeterminada. Un perfil anterior solo se usa para el box al que pertenece. |
| Instalación en un equipo sin programas de captura | El instalador incluye los componentes de audio y el diagnóstico enumera las entradas del sistema. |
| Selección de un micrófono USB | La entrada elegida se conserva al reiniciar. Si se desconecta, el inicio se rechaza hasta reconectarla o cambiar el ajuste. |
| Descarga o TLS inválidos | Se cancela antes de detener una instalación activa. Se rechazan el certificado y el hash inválidos. |
| Diagnóstico de seguridad | La cuenta operadora lee su configuración cifrada, otra cuenta carece de acceso y se comprueba BitLocker del volumen. |
| Cierre y reapertura del asistente, varias horas de operación y caída del proceso | El agente sigue activo al cerrar la ventana, se recupera al fallar y conserva una sola instancia. |
| Pausa local durante una sesión sintética | Cierra el micrófono de forma coordinada y el inicio automático queda en pausa. |
| Suspensión, reanudación y reinicio de Windows | Reconecta tras la reanudación y arranca al entrar la cuenta operadora. Una autorización vencida durante la suspensión no revive. |
| Actualización y reparación con WAV y ACK pendientes | Conserva identidad, configuración, journal y bytes. Respeta el estado previo del inicio automático. |
| Instalación manual de 1.4.0 desde 1.2.1 | Conserva la identidad, el perfil y los pendientes. La búsqueda usa la credencial individual que ya estaba guardada. |
| Actualización automática entre dos versiones de prueba en Psycode de ensayo | Avisa al abrir sin configurar credenciales en la PC, ofrece Sí y No, descarga al aceptar, conserva el estado y reabre el asistente con la nueva versión. Una descarga interrumpida se puede reintentar. |
| Actualización automática durante una sesión sintética autorizada | El instalador aplaza el reemplazo y la captura sigue. Un segundo intento tras finalizar instala la actualización. |
| Desinstalación, reinstalación y recuperación | Retira programa, accesos y tarea. Conserva el estado para la reinstalación. |

Referencias de construcción y operación. [PyInstaller](https://pyinstaller.org/en/stable/),
[Inno Setup](https://jrsoftware.org/ishelp/), [DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata),
[BitLocker](https://learn.microsoft.com/en-us/powershell/module/bitlocker/get-bitlockervolume).

### Diagnóstico del canal de control

El diagnóstico muestra el último paso que alcanzó la cuenta de la tarea:
conexión, negociación, sincronización o control listo. La tarea puede estar
ejecutándose mientras espera red. Un HTTP 403 genérico se reintenta; un 429
respeta la espera indicada. Solo un rechazo de credencial identificado suspende
los intentos hasta que se actualice la configuración de esa instalación.

El control WSS sigue usando conexión directa de forma predeterminada. En una
red con proxy, configura `CONTROL_PROXY=system` para usar el proxy de la cuenta
operadora. Para TLS del servidor WSS se usa un bundle explícito: `CONTROL_CA_FILE`
tiene prioridad; si está vacío, se respeta `SSL_CERT_FILE` y, en su ausencia, se
usa certifi. Sin `CONTROL_CA_FILE`, `SSL_CERT_DIR` puede aportar CA adicionales
en el formato indexado de OpenSSL. No se importan implícitamente los almacenes
CA/ROOT de Windows.

Si la red requiere una CA institucional, configura `CONTROL_CA_FILE` con un
bundle PEM legible por esa cuenta. Ese bundle sustituye las otras fuentes;
incluye las CA públicas necesarias si se requieren ambas. Se verifican cadena
y nombre del servidor, y una CA ausente o malformada falla sin fallback.
Confirma el estado «ready» en esa misma cuenta: una vinculación HTTPS por sí
sola no comprueba el acceso WSS. Los códigos `CONTROL_TLS_CERTIFICATE_INVALID`,
`CONTROL_TLS_ERROR` y `CONTROL_CA_INVALID` distinguen esos fallos del protocolo.
Consulta [causa raíz, evidencias y pruebas](WSS-TLS-CA.md).
