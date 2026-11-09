# Instalador de Psycode Agent para Windows

El asistente instala el programa por usuario. Usa la cuenta de Windows que
opera OBS y que tiene acceso al audio. El agente se inicia al entrar en esa
sesión, sigue activo si se cierra el asistente y recupera su proceso mediante
el supervisor existente. El Programador de tareas y el lock de la raíz de
estado limitan la ejecución a una instancia.

| Componente | Ruta inicial |
| --- | --- |
| Programa y avisos | `%LOCALAPPDATA%\Programs\Psycode Agent` |
| Configuración y progreso de vinculación | `%LOCALAPPDATA%\Psycode\config` |
| Journal, confirmaciones, WAV pendientes y copias completas gestionadas | `%LOCALAPPDATA%\Psycode\state` |

DPAPI cifra la configuración, la intención de canje y la configuración
candidata con alcance del usuario actual. Las ACL limitan el acceso a la
cuenta propietaria, SYSTEM y administradores. Los datos de captura requieren
cifrado del volumen conforme a la política institucional. Diagnóstico indica
si pudo comprobar BitLocker. Si no dispone de acceso para comprobarlo, un
administrador debe verificarlo antes de usar datos reales.

## Instalar y vincular

1. Ejecuta `PsycodeAgent-Setup-1.2.1-x64.exe` con la cuenta operadora. El
   instalador detecta OBS Studio, FFmpeg y ffprobe. Si faltan, descarga
   versiones fijadas y verifica su SHA-256. Windows puede pedir permiso de
   administrador para instalar OBS.
2. En **Gestión de PCs**, genera el código temporal para ese box. En
   **Vinculación**, introduce el servidor HTTPS y el código. Pulsa
   **Vincular e iniciar**. El servidor asigna el box y la clave individual,
   que el asistente guarda con DPAPI antes de confirmar su activación.
   [Contrato de vinculación](../contracts/pc-installation-v2.schema.json).
3. El asistente conserva la fuente RTSP configurada en instalaciones
   anteriores. En un alta nueva, prepara automáticamente
   `rtsp://127.0.0.1:8554/salaN` con el número del box confirmado por el
   servidor. OBS se conecta por su WebSocket local autenticado. Si necesita
   habilitarlo, el asistente pide cerrar OBS durante el ajuste.
4. Confirma la conexión del equipo en **Gestión de PCs**. En **Soporte**,
   el diagnóstico distingue la conexión TCP con MediaMTX de la presencia
   de audio. Comprueba la pista y la entrega de WAV con una sesión sintética
   autorizada en el servidor.

**Recuperar vinculación** continúa un canje interrumpido con la intención
original. Si cambia la IP del VPS, conserva el nombre HTTPS mediante DNS.
Un cambio de dominio para un box vinculado requiere una migración técnica
de la identidad y sus pendientes. El diagnóstico evita una segunda conexión
de control para conservar la sesión vigente.

## Ajustar audio o Smile desde Soporte

- Si el MediaMTX del box está en otro equipo o publica en una ruta diferente,
  abre **Cambiar fuente de audio** después de vincular e indica la URL
  RTSP real. El asistente aplica el ajuste con una parada coordinada. La escena,
  el dispositivo de audio y la publicación SRT/RTSP forman parte de la
  infraestructura de cada sala. [Topología de captura](CAPTURA-LOCAL.md).
- Solo en el colector designado, abre **Importar perfil Smile**, selecciona
  el archivo privado e indica la fuente asignada por el servidor. El archivo
  aporta `SMILE_USER`, `SMILE_PASSWORD`, `SMILE_URL` y, si corresponde,
  `SMILE_CA_FILE`. El agente guarda estos datos con DPAPI. Smile usa HTTPS
  y cookies en memoria. [Integración de Smile](SMILE-ORIGEN.md).

## Reparación, actualización y desinstalación

- Reabre **Psycode Agent** desde Inicio. Para sincronizar los ajustes de OBS,
  deja vacío el código y pulsa **Guardar e iniciar**. El
  asistente detiene el proceso de forma coordinada antes de aplicar los cambios. La pausa local deshabilita
  el inicio automático hasta **Guardar e iniciar**. Esta operación no exige
  SCRUM-97. Cualquier control futuro debe compartir esta parada y el registro
  central existentes.
- En una PC que ya usa la CLI, elige **Importar instalación anterior** en
  **Soporte** antes de completar la vinculación. El archivo debe indicar
  `AGENT_STATE_ROOT` absoluto. Se detiene el agente previo, se deshabilita la
  tarea estándar `PsycodeAgent` de la misma cuenta y se conservan la identidad
  y la carpeta de estado. Si el equipo usa un lanzador personalizado,
  desactívalo antes de importar. Pulsa **Guardar e iniciar**. Protege el
  archivo legado y gestiona su retiro según la política local.
- Para actualizar o reparar con el mismo instalador, cierra el asistente y
  ejecuta el paquete. El instalador espera la detención y restaura el inicio
  automático cuando estaba habilitado. Si falla el cierre, conserva los
  archivos y pide reintentar. Si la actualización se interrumpió después de
  pausar, abre el asistente y usa **Guardar e iniciar** al terminar la reparación.
- Desinstala desde Aplicaciones instaladas. Primero se comprueba el cierre y
  se retira la tarea. La desinstalación conserva configuración, confirmaciones
  y audio pendiente. Retira el FFmpeg administrado por el instalador y conserva
  OBS como programa independiente. La siguiente instalación con la misma cuenta
  puede reanudar el agente. Para retirar un PC definitivamente, coordina la
  revocación en Gestión de PCs y resuelve los pendientes según la política de
  retención.

## Construir el .exe

Solo la máquina de construcción requiere Windows x64, CPython 3.12 o 3.13
x64 con Tcl/Tk, uv e Inno Setup 6.4 o posterior. Desde la raíz del repositorio:

```powershell
.\scripts\build-windows.ps1 -Python 'C:\Ruta\Python312\python.exe' -Iscc 'C:\Program Files (x86)\Inno Setup 6\ISCC.exe'
```

El script reinstala el paquete con el lock, prueba el agente, reúne los avisos
de los componentes, empaqueta el ejecutable y comprueba Tcl, husos horarios,
Smile y el supervisor empaquetados. Luego genera
`dist\PsycodeAgent-Setup-1.2.1-x64.exe` e imprime su SHA-256. Si la distribución
de Python no trae los avisos Tcl/Tk, pasa `-TclTkNotices` con una carpeta que
contenga `tcl-license.terms` y `tk-license.terms` de las versiones incluidas.

Antes de distribuir, revisar los avisos y licencias de ese build, aprobar la
identidad visual y aplicar la firma Authenticode institucional. El icono y los
avisos del repositorio son provisionales.

## Validación de aceptación en Windows

La compilación 1.2.1 verificó instalación limpia, apertura y cierre del
asistente, reparación, desinstalación y actualización desde 1.2.0. El perfil
cifrado y los bytes del WAV sintético pendiente se conservaron.
[Ejecución de GitHub Actions](https://github.com/Martin-Ferreira-O/psycode-alterno/actions/runs/42557055963).

Ejecutar con una VM limpia para el instalador y un PC de prueba para OBS,
audio y suspensión. Registrar versión de Windows y del instalador, SHA-256,
duración y evidencia sintética.

| Prueba | Resultado esperado |
| --- | --- |
| Instalación limpia sin Python ni uv, con cuenta operadora | Ejecutable y accesos instalados, asistente abre, configuración separada. |
| Alta sin perfil previo y respuesta perdida de activación | El asistente deriva el RTSP del box asignado y recupera el mismo canje. Un perfil anterior solo se usa para el box al que pertenece. |
| Dependencias ausentes | El instalador verifica las descargas, instala OBS y copia FFmpeg y ffprobe. Reutiliza dependencias existentes en una reparación. |
| Descarga o TLS inválidos | Se cancela antes de detener una instalación activa. Se rechazan el certificado y el hash inválidos. |
| Diagnóstico de seguridad | La cuenta operadora lee su configuración cifrada, otra cuenta carece de acceso y se comprueba BitLocker del volumen. |
| Cierre y reapertura del asistente, varias horas de operación y caída del proceso | El agente sigue activo al cerrar la ventana, se recupera al fallar y conserva una sola instancia. |
| Pausa local durante una sesión sintética | Cierra OBS de forma coordinada y el inicio automático queda en pausa. |
| Suspensión, reanudación y reinicio de Windows | Reconecta tras la reanudación y arranca al entrar la cuenta operadora. Una autorización vencida durante la suspensión no revive. |
| Actualización y reparación con WAV y ACK pendientes | Conserva identidad, configuración, journal y bytes. Respeta el estado previo del inicio automático. |
| Desinstalación, reinstalación y recuperación | Retira programa, accesos y tarea. Conserva el estado para la reinstalación. |

Referencias de construcción y operación. [PyInstaller](https://pyinstaller.org/en/stable/),
[Inno Setup](https://jrsoftware.org/ishelp/), [DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata),
[BitLocker](https://learn.microsoft.com/en-us/powershell/module/bitlocker/get-bitlockervolume).

Fuentes de las descargas. [OBS Studio 32.2.2](https://github.com/obsproject/obs-studio/releases/tag/32.2.2),
[FFmpeg 9.0.2 Essentials para Windows](https://github.com/GyanD/codexffmpeg/releases/tag/9.0.2).
