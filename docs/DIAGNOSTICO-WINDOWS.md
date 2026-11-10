# Diagnóstico de una PC Windows limpia

## BitLocker en el volumen de datos

«No verificable con esta cuenta» significa que Windows PowerShell devolvió un
error o no completó la consulta dentro de 25 segundos. Puede ocurrir por
permisos de la cuenta operadora, disponibilidad del cmdlet o políticas de
Windows. El aviso no indica si el volumen está cifrado. DPAPI protege el
perfil privado, mientras que el cifrado de volumen protege los archivos de
captura y recuperación.

Usa la letra que indica el diagnóstico. Por defecto, los datos están en el
volumen que contiene `%LOCALAPPDATA%\Psycode\state` de la cuenta operadora; una
instalación importada puede usar otro volumen. En **Windows PowerShell como
administrador**, sustituye `C:` por la unidad de datos:

```powershell
Get-BitLockerVolume -MountPoint 'C:' |
    Select-Object MountPoint, VolumeStatus, ProtectionStatus, EncryptionPercentage
```

También se puede consultar con `manage-bde -status C:`. Se espera
`FullyEncrypted`, `On` y 100 %. Si la protección está desactivada en un
volumen ya cifrado, TI debe determinar si se suspendió o quedó pendiente de
activación. Si el volumen está descifrado o el cifrado sigue en curso, TI debe
configurar o completar la protección y custodiar la recuperación según la
política institucional antes de usar audio real. Si la consulta elevada falla,
revisa la edición de Windows, el punto de montaje y las políticas del equipo.
Windows Home puede ofrecer **Cifrado de dispositivo** en hardware compatible.
Mantén el agente bajo la cuenta operadora sin elevar.

[Comandos y estados de BitLocker](https://learn.microsoft.com/en-us/windows/security/operating-system-security/data-protection/bitlocker/operations-guide)
· [Cifrado de dispositivo en Windows](https://support.microsoft.com/en-us/windows/security/encryption/device-encryption-in-windows)

## Otros bloqueos

| Síntoma | Qué comprobar |
| --- | --- |
| RTSP no responde | Para RTSP local, comprueba MediaMTX en el diagnóstico y repara con el instalador si falta. Para un servidor externo, verifica la URL, la red y el listener remoto. |
| RTSP responde pero no llega audio | Abre OBS bajo la cuenta operadora, verifica que el medidor del micrófono se mueva y que la publicación SRT apunte al destino del box. La prueba final necesita una sesión sintética autorizada en Psycode. [OBS](https://obsproject.com/kb/quick-start-guide/) |
| El PC se vincula pero aparece desconectado | Verifica la hora de Windows, DNS, certificados y salida WSS. Un proxy que admite el alta por HTTPS puede impedir la conexión directa de control. |
| Falla el arranque o faltan permisos | Inicia sesión con la misma cuenta que configuró el agente y opera OBS. Revisa la tarea de inicio, las instalaciones antiguas y el espacio disponible. Conserva los WAV pendientes. |
| Smile indica que falta el perfil | Es normal en los demás boxes. En el colector asignado, importa el perfil privado en **Soporte**, comprueba red y certificado institucional y usa **Probar colector** en **Gestión de PCs**. El extractor integrado no requiere navegador. |

OBS, FFmpeg/ffprobe y MediaMTX son las dependencias ejecutables conocidas para
la captura local. El dispositivo, su controlador y la red dependen de cada
sala. Si OBS indica específicamente que falta el runtime de Visual C++, usa
la [reparación oficial de OBS](https://obsproject.com/visual-studio-2022-runtimes).
