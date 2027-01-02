# Operación y recuperación

El objetivo inicial es perder como máximo 24 horas de datos y recuperar el servicio en 4 horas. Medir los dos tiempos con el volumen real antes de comprometerlos. La copia detiene temporalmente CWA, Shelfmark y el bridge. Reservar una ventana que cubra lectura, cálculo de hashes, transferencia y vuelta a servicio. En bibliotecas grandes, evaluar una instantánea del sistema de archivos durante la pausa y transferirla después.

## Preparar el host

Usar un operador autorizado del servidor Docker, una copia de estos scripts validada y protegida de escritura, Python 3.11 o posterior con SQLite y [restic](https://restic.readthedocs.io/en/stable/040_backup.html) verificado. La prueba local usó restic 0.20.0. El acceso a Docker equivale a privilegios altos. Ejecutar mediante temporizador del host con entorno mínimo y rutas absolutas. No montar el socket ni las claves en servicios de la biblioteca.

Configurar una raíz privada local, sin enlaces simbólicos, dedicada a este proyecto. El operador necesita acceso a todos sus archivos y a los procesos Docker. Los contenedores solo reciben los subdirectorios que especifica [Compose](../compose.yaml).

| Variable del operador | Valor que debe comprobarse |
| --- | --- |
| `DATA_ROOT` | Ruta absoluta canónica de la raíz usada por los ocho montajes de datos. |
| `COMPOSE_PROJECT_NAME` | Valor real de la etiqueta `com.docker.compose.project`. Verificarlo en producción, donde Coolify puede generarlo. |
| `RESTIC_REPOSITORY` | Repositorio dedicado y externo por entorno. Por ejemplo `s3:https://s3.example.org/bucket/library-prod`. Reservar rutas locales fuera de los datos para ensayos. |
| `RESTIC_PASSWORD_FILE` | Fichero absoluto privado fuera de los datos, modo 0600 o 0400. Custodiar otra copia en el gestor de secretos de recuperación. |
| Variables de acceso del proveedor | Inyectar desde el gestor de secretos del sistema para la identidad de backup. Evitar credenciales en URL, argumentos o Git. |
| `BACKUP_TIMEOUT` | Límite por invocación de restic en segundos, 7200 inicialmente. Ajustar tras medir. |
| `DISK_LIMIT` y `QUEUE_LIMIT` | Umbrales de uso de disco en porcentaje y espera en cola en segundos, 80 y 1800 de inicio. |

Confirmar ubicación, retención, coste y acceso de recuperación con el propietario. Inicializar solo un repositorio nuevo autorizado mediante `restic init`. Conservar fuera del servidor el inventario de versiones, configuración de despliegue, claves necesarias para descifrado y credenciales de recuperación. Los secretos de ejecución de Coolify no forman parte del respaldo. Las configuraciones persistentes pueden contener claves y datos personales, por lo que toda extracción requiere control de acceso.

## Copia y retención

1. Bloquear temporalmente despliegues y nuevas escrituras externas. Esperar a que terminen las conversiones y los intentos SMTP. Anotar SHA, digests, recuento por biblioteca y hora de corte. Verificar que no hay otro escritor, réplica ni proceso externo sobre los montajes.
2. Ejecutar `scripts/backup.sh` al menos una vez al día y antes de cada actualización. El script valida el repositorio, la unicidad de contenedores por proyecto y servicio, y los montajes. Adquiere un bloqueo exclusivo sobre la raíz y detiene solo los escritores activos, con 90 s de gracia por contenedor. Verifica que están detenidos.
3. La copia incluye `library`, `cwa-config`, `cwa-originals`, `ingest`, `state`, `shelfmark-config` y `providers`. El resumen SHA-256 cubre los nombres relativos, los contenidos regulares y los destinos de enlaces. Se incluyen los ficheros auxiliares de SQLite. La [copia en línea de SQLite](https://www.sqlite.org/backup.html) sería otra opción para una base individual. Aquí el corte coordinado mantiene juntas las bases, los libros y la cola.
4. El script intenta arrancar en orden inverso los servicios antes activos, incluso ante fallos de restic. Si falla el proceso o se apaga el servidor, comprobar los estados manualmente antes de volver a abrir tráfico. Tras `restic check` se actualiza `.library-backup-ok` y se imprime el ID. Guardar ese ID junto al SHA en el inventario externo. Comprobar la vuelta a `healthy`. Ante error, descartar cualquier instantánea parcial y repetir con otro ID.
5. Conservar inicialmente 7 diarias, 4 semanales y 3 mensuales. Ensayar antes `restic forget --tag personal-library-v1 --keep-daily 7 --keep-weekly 4 --keep-monthly 3 --dry-run`. Solo tras acordar la política, usar `scripts/backup.sh --retain`. Este modo ejecuta [forget y prune](https://restic.readthedocs.io/en/stable/060_forget.html) y puede eliminar copias. Evitarlo en repositorios compartidos. Para almacenamiento inmutable, separar la tarea de poda y sus permisos.
6. Programar `restic check --read-data` periódicamente fuera de la ventana de copia y medir coste de transferencia. El chequeo habitual valida la estructura del repositorio. La prueba decisiva es restaurar en aislamiento y abrir con éxito el catálogo.

## Restauración aislada

Usar un host aislado o un directorio dedicado con espacio suficiente para la copia completa y una réplica temporal de la base mayor. La restauración necesita las variables de restic y `DATA_ROOT` apuntando a la ruta de datos activa que debe protegerse. No necesita Docker, claves SMTP ni arranca procesos de envío. Conceder acceso solo al operador. Seleccionar explícitamente un ID verificado del entorno correcto.

```sh
restic snapshots --tag personal-library-v1
scripts/restore.sh "$SNAPSHOT_ID" /srv/recovery/library-drill-001
```

La ruta padre debe existir y el destino debe ser nuevo y ajeno a `DATA_ROOT`. El script ejecuta [restore con verificación](https://restic.readthedocs.io/en/stable/050_restore.html), compara el resumen de los siete directorios y comprueba el ledger y los catálogos `metadata.db` sobre copias temporales mediante `PRAGMA quick_check`. Devuelve el número de catálogos y libros. Si falla, mantener el árbol incompleto aislado para inspección, subsanar y repetir en una ruta nueva.

Comparar los recuentos con la hoja de corte. En un ensayo posterior, arrancar una copia de trabajo en proyecto separado, sin rutas públicas, sin salida de red a Internet, sin acceso de MCP y con `DELIVERY_ENABLED=false`, sin credenciales de correo y con autoenvío de CWA apagado. CWA puede conservar ajustes previos de correo en su configuración restaurada. Revisar ACL con dos identidades y abrir libros de muestra. Medir tiempo hasta servicio y pérdida potencial de datos. Repetir trimestralmente y antes de migraciones.

## Vigilancia y alertas

Configurar `scripts/monitor.sh` cada cinco minutos fuera de la ventana de copia con `DATA_ROOT` y `COMPOSE_PROJECT_NAME`. No requiere la contraseña de restic. Verifica salud de los cuatro servicios, consulta las métricas internamente y emite recuentos, espera más antigua, uso del disco más ocupado y edad del último respaldo local satisfactorio. Una salida distinta de cero requiere atención. Conectar esa salida a una alerta privada ya aprobada y comprobar su recepción con una incidencia simulada. Añadir una alerta independiente de ausencia de ejecuciones desde fuera del host y comprobar regularmente las copias externas. La marca local por sí sola no prueba que el repositorio siga accesible.

| Síntoma | Intervención |
| --- | --- |
| SMTP 4xx | Comprobar cuota, TLS y disponibilidad. Respetar los reintentos limitados del emisor. Reconciliar la cola antes de forzar otra entrega. |
| SMTP 5xx o rechazo de Amazon | Verificar remitente autorizado, destinatario, tamaño del MIME y formato. Corregir la causa y usar un reenvío explícito con motivo. |
| Estado incierto o caída durante el envío | Bloquear reenvío automático, buscar el Message-ID en el proveedor y pedir evidencia del usuario. Aceptación SMTP y entrega final se verifican por separado. |
| Ingesta detenida o fallo de conversión | Comprobar salud, permisos, espacio y estado en CWA. Revisar cuarentena y original con el identificador de correlación. Evitar reinsertar a ciegas un archivo ya registrado. |
| Disco al límite | Suspender nuevas adquisiciones y conversiones, mantener intactos originales y ledger. Comprobar inodos y cuota. Ampliar el volumen o retirar únicamente temporales revisados y propios del proyecto. |
| Catálogo dañado | Parar los escritores, preservar el conjunto dañado y restaurar el último respaldo verificado en otra raíz. Evitar editar la SQLite de CWA. |
| Proveedor caído | Desactivar esa fuente, conservar el catálogo disponible y probar conexión y autorización antes de reactivarla. |
| Copia ausente, antigua o acceso perdido | Pausar actualizaciones. Revisar almacenamiento, clave, bloqueo y última ejecución en entorno privado. Repetir y verificar restauración. |

Registrar solo identificadores de correlación, códigos saneados, tiempos y contadores. Investigar detalles sensibles únicamente en canales privados de administración.

## Actualización y vuelta atrás

1. Revisar PR con cambios de digest, dependencias, licencias, permisos, contratos y migraciones. Repetir CI y las pruebas de restauración con datos sintéticos en staging. Verificar compatibilidad de las versiones previas con el nuevo esquema.
2. Anotar SHA anterior y siguiente, imágenes exactas, variables por referencia e ID de la copia previa. Suspender entradas y envíos. No solapar despliegues con backups. Autorizar la promoción del SHA probado. Validar salud, autenticación, ACL negativa, consulta, importación controlada y entrega simulada.
3. Si falla y se conoce la compatibilidad hacia atrás, redesplegar el commit anterior con sus imágenes y variables originales. Si hubo cambios de datos incompatibles o se desconoce la compatibilidad, mantener los escritores detenidos, preservar los datos recientes y recuperar el conjunto previo en una raíz nueva. Verificar los montajes de Coolify antes de arrancar la versión anterior con esa raíz y envíos deshabilitados.
4. Reconciliar altas posteriores al corte, trabajos pendientes, inciertos y mensajes ya aceptados con el proveedor. Una cola restaurada puede volver a contener envíos completados después de la copia. No reactivar el emisor hasta resolverlos. Confirmar recuentos, permisos, salud, copia reciente y pruebas de usuario antes de reabrir el acceso.

Para comprobar el procedimiento localmente, ejecutar `tests/ops.sh` con restic en PATH. La prueba genera datos sintéticos y un repositorio cifrado desechable bajo `.audit`. Simula Docker y fallos de servicio sin manipular contenedores existentes.


### Ensayo local de reversión de las imágenes

Para validar una actualización, registrar los digests en uso y tomar una copia antes de cambiar el entorno de pruebas. Restaurar ese snapshot con `scripts/restore.sh` en una raíz nueva, verificar su manifiesto y duplicar el árbol restaurado en un directorio temporal privado. Mantener el original de la restauración intacto.

Iniciar los digests anteriores de CWA y Shelfmark con `--network=none --pull=never`, sin puertos, sobre los subdirectorios duplicados según la [tabla de montajes](architecture.md). Conservar UID y GID de las imágenes y el envío apagado. Comprobar por loopback dentro de cada contenedor `/api/v1/health` y `/api/health`, respectivamente. En CWA autenticar cada lector sintético, comprobar su recuento en `/api/v1/books` y cotejarlo con la referencia previa a la actualización. Descartar solo los contenedores de ensayo. Verificar de nuevo el entorno actualizado, incluidos sus trabajos pendientes. Consultar el [resultado local](acceptance.md) y repetir la operación en staging con su propio snapshot antes de promover.

## Actualizar y revertir la federación

1. Detén nuevas importaciones, deshabilita entregas y comprueba la cola, los estados inciertos y los efectos remotos. Haz una copia cifrada coordinada de todos los volúmenes y conserva imagen previa, configuración, clave maestra y secretos en custodia separada. Ensaya la restauración en aislamiento. Mantén el proxy y el correo externos desactivados.
2. En la copia de pruebas, arranca un único puente. El [ledger](../src/library/ledger.py) admite versiones 0, 1 y 2 y crea las cuatro tablas adicionales dentro de una transacción. Rechaza versiones desconocidas. La versión 2 se aplica antes de recuperar trabajos. Solo se puede repetir la obtención de archivos. Se sondea un identificador remoto conocido y un efecto interrumpido sin confirmación pasa a conciliación.
3. Comprueba estado de salud, lecturas con dos identidades, bloqueo de administración desde el catálogo, acceso privado, búsquedas, adquisición sintética, unicidad de entrega y deseos. Prueba que una fuente desactivada rechaza su oferta anterior. Revisa las métricas internas, la cola y la copia posterior. Verifica los [criterios de publicación](acceptance.md) y pide autorización antes de promover.
4. Si necesitas volver atrás antes de admitir operaciones, recupera el conjunto completo de la copia previa. Si ya hay nuevos trabajos, concilia los efectos primero. Con el puente parado y **sobre una restauración aislada**, crea una copia compatible con el siguiente comando. El destino debe ser nuevo y privado.

   ```sh
   uv run --frozen python scripts/ledger_rollback.py /ruta/aislada/state /ruta/aislada/compatible/library.db
   ```

5. El script exige bloqueo exclusivo, integridad SQLite y ausencia de trabajos activos o inciertos. Conserva el historial y las tablas aditivas, retira las ofertas de la **copia**, pausa deseos y desactiva instancias persistidas. Comprueba la copia, conserva el ledger original intacto y usa la copia bajo el nombre `state/library.db` de la restauración de prueba. Retira `provider_admin` del JSON para el lector de configuración anterior. Mantén vacíos los orígenes iniciales, la carpeta y el envío apagados. Arranca la imagen anterior en aislamiento y comprueba identidad, historial y catálogo antes de cualquier reactivación. Al volver a v2 revisa las autorizaciones y crea nuevamente los seguimientos.

## Revertir la actualización del MCP

1. Pausa la promoción y bloquea escrituras desde el grupo nuevo. Conserva el conector anterior de lectura. Guarda la versión desplegada y confirma el respaldo de CWA y del bridge con los mismos montajes y secretos custodiados.
2. Deja terminar las admisiones, conversiones y envíos en curso con el bridge que los creó. Abandona las reservas de subida incompletas mediante cancelación o caducidad. Revisa las aprobaciones pendientes. Para `submitting`, `mutating`, `sending` o `uncertain`, comprueba CWA y el transporte antes de decidir. La versión anterior desconoce algunos tipos de trabajo y sus permisos persistidos. Retrocede la imagen cuando estén terminales o usa un punto coordinado de restauración verificado en aislamiento.
3. Usa el digest anterior en el entorno de ensayo. Retira temporalmente los campos `mcp_credentials` de `LIBRARY_USERS` para una versión que aún pueda rechazarlos. Conserva el secreto previo en custodia, las claves antiguas, los montajes y el ledger v2. Mantén apagado el correo en la restauración y verifica que búsquedas, catálogo, lectores, reglas, trabajos y recibos históricos coinciden.
4. Comprueba HTTPS, salud y el recorrido de lectura del gateway. Si la prueba de rollback pasa, repite el procedimiento autorizado en el entorno de destino. Al volver a activar el flujo nuevo, las referencias efímeras requieren renovar el adjunto. A una subida binaria que conserve su reserva y su credencial se le puede consultar su desplazamiento de reanudación.

### Revertir la política de orígenes

Si solo necesitas restringir la salida, configura `MCP_ATTACHMENT_POLICY=allowlist` con la lista previa o `MCP_ATTACHMENT_POLICY=disabled` y vuelve a desplegar. Los perfiles, los trabajos, las entregas y la biblioteca se conservan. El cambio no altera las transferencias binarias. Para volver a la revisión anterior sigue el procedimiento de arriba. Conserva `MCP_ATTACHMENT_HOSTS` y los montajes existentes. La tabla aditiva `bridge_settings` guarda el valor predeterminado del ledger y el código anterior la ignora. Tras volver a la versión nueva, renueva las referencias pendientes y consulta cualquier entrega incierta antes de actuar.

### Revertir la ampliación del límite de importación

Pausa nuevas reservas y deja terminar las admisiones y efectos ya iniciados. Devuelve `MAX_BYTES` a su valor anterior **antes** de volver a la imagen anterior, que admite como máximo 50.000.000 bytes. Cancela o deja caducar las reservas grandes que sigan pendientes. El ledger conserva el esquema anterior y los libros de CWA. El código previo puede seguir consultando fichas, aunque sus descargas vuelven a aplicar el límite anterior. Verifica salud, lectura y contratos MCP y actualiza la conexión en el gateway.
