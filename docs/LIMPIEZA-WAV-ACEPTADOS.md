# Limpieza de WAV aceptados

El recibo central se valida contra identidad, tamaño y SHA-256 del WAV antes de
persistir `status=accepted`. Solo entonces se elimina el audio. El manifiesto y el
recibo permanecen: mantienen la secuencia y evitan reenvíos tras reiniciar.

El subidor reconcilia aceptados en cada pasada, aun sin autorización de un nuevo
inicio. Un archivo bloqueado, un fallo de disco al borrarlo o un checksum que ya
no coincide no pone la sesión en cuarentena ni la devuelve a pendientes de envío.
Hasta la próxima fecha no se vuelve a abrir el WAV: una lectura bloqueada no
consume otro intento. `cleanup` persiste estado, intentos, código técnico y
próxima fecha (epoch UTC); reintentos exponenciales de 2 segundos a una hora.
Desde diez fallos requiere intervención para revisar permisos, bloqueo o disco;
los reintentos continúan. No se vence ni elimina un WAV sin confirmación central.
La conservación mínima de 24 horas corresponde a la copia central desde
`accepted_at`, no a la copia redundante local ya aceptada.

`status` y `diagnose` incluyen `accepted_cleanup`: eliminados, fallidos, pendientes
e intervención de la pasada. Si falla la escritura de ese diagnóstico, el recibo
original sigue siendo la fuente durable y se vuelve a reconciliar. Un fallo al
persistir la aceptación conserva los bytes sin borrarlos.

Los archivos nuevos, manifiestos inválidos y WAV sin recibo conservan las
protecciones y recuperación existentes. Esta limpieza no recorre grabaciones completas de instalaciones anteriores,
archivos ajenos ni estado fuera de la raíz de fragmentos gestionada.

Pruebas con audio sintético: bloqueo de borrado, reinicio sin reenvío, disco lleno
antes de guardar ACK y después de borrar, checksum, y otra secuencia pendiente en
la misma sesión. Las pruebas simulan errores del sistema; no acreditan hardware
Windows ni cifrado del disco instalado.

El volumen de `AGENT_STATE_ROOT` debe usar BitLocker (Windows) o LUKS2 (Linux),
incluyendo temporales PCM y cuarentena. Mantener la clave de recuperación fuera
del equipo y del checkout, bajo custodia institucional; usar TPM/PIN o desbloqueo
institucional. Verificar en instalación con `Get-BitLockerVolume` (ProtectionStatus
On, EncryptionPercentage 100) o `lsblk -o NAME,TYPE,MOUNTPOINTS` y
`cryptsetup status <mapper>` como administrador. ACL/permisos privados no
constituyen cifrado. No está autorizado por esta tarea modificar discos ni claves
reales. Copias y respaldos deben aplicar la misma protección y plazos.
