# Vinculación y recuperación del agente

El administrador registra el PC y su box en la web. El técnico configura el
agente una sola vez en ese computador. El [asistente Windows](INSTALACION-WINDOWS.md)
y la CLI comparten el mismo canje recuperable. Para operar desde la CLI:

```sh
psycode-agent vincular --server https://servidor.example --env-file /ruta/privada/agent.env
psycode-agent resume-installation --env-file /ruta/privada/agent.env
```

El primer comando solicita el código oculto. El segundo retoma el progreso
privado. No pasar códigos ni claves por argumentos, copiar una configuración
entre salas ni desactivar la verificación de certificados.

Preparar un código en la web conserva el acceso del PC actual. El agente persiste
una intención privada con UUID y prueba aleatoria antes del canje HTTPS. El
servidor genera una credencial ligada a esa instalación y guarda solo su huella.
El agente guarda y sincroniza un archivo candidato antes de confirmar la
activación. Solo entonces se retira la clave anterior y se publica la configuración
local. Las respuestas perdidas se recuperan con la misma intención, incluido un
reinicio después de confirmar y antes de publicar el archivo.

La intención y el archivo candidato contienen material sensible y son privados.
El asistente Windows los cifra con DPAPI bajo la cuenta operadora.
Se retiran al completar la vinculación o ante rechazo definitivo; no imprimirlos
ni incluirlos en soporte. Una preparación vencida/cancelada necesita otro código.
Una confirmación ya activada puede recuperarse aunque haya vencido el código.

El archivo activo conserva la selección de micrófono, Smile y almacenamiento. El box existente se envía
como esperado; una sala distinta se rechaza. La captura requiere una orden central vigente después de vincular.
Los requisitos de captura y el arranque técnico están en [README.md](../README.md).

Una caída normal de red no requiere vincular de nuevo. El arranque `run` retoma
una intención pendiente, cuando existe; `supervise` permite recuperar el proceso
automáticamente. El script de inicio existente utiliza ese supervisor, sin GUI.

Actualizar primero el servidor. Se admite la respuesta de un servidor anterior,
que activa en un solo paso, por compatibilidad; sus garantías de recuperación son
las del protocolo anterior. El contrato nuevo vive en
`contracts/pc-installation-v2.schema.json` y su fuente canónica es el servidor.
