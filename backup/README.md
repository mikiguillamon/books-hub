# Copia en caliente con restic

El servicio de [Compose](../compose.backup.yaml) monta los datos en modo de solo lectura y un directorio dedicado para las copias. Corre de forma independiente, sin puertos, sin acceso al socket Docker y con una red interna aislada de los servicios del catálogo. La única capacidad adicional es `DAC_OVERRIDE` para leer directorios privados con distintos propietarios. Mantener el montaje de origen en solo lectura y alojar el almacén cifrado en un disco con permisos privados.

## Configuración en Coolify

1. Crear otra aplicación de Compose con `/compose.backup.yaml` en modo directo, sin dominio ni previews, y definir `DATA_ROOT` como la ruta del catálogo existente. Mantener el volumen Docker exclusivo `vault` montado en `/vault`. La primera ejecución inicializa únicamente `/vault/repository`. No incluir la clave de recuperación en el volumen.
2. Introducir `BACKUP_PASSPHRASE` como secreto literal de ejecución con al menos 32 caracteres aleatorios. Guardar la clave fuera del servidor en un gestor seguro. Asegurar la custodia separada del resto de variables privadas de despliegue. Una pérdida de la contraseña impide recuperar los datos.
3. En **Scheduled Tasks**, elegir el contenedor `backup` del proyecto y la orden `python /app/backup.py`. Reservar una ventana tranquila cada doce horas, con un límite de dos horas. Ejecutar manualmente tras el primer despliegue y confirmar el identificador de la instantánea verificada. El indicador de salud considera vencida la última copia correcta después de 26 horas. Cuando todavía no se ha creado ninguna, concede ese margen desde el arranque para programar la tarea. Comprobar también los fallos de la tarea y la fecha de la última ejecución tras cada actualización.
4. En **Backups → Storage backups**, seleccionar exclusivamente el volumen `vault`, programar el archivo después de la ventana local y activar el destino S3 ya validado en Coolify. No detener el catálogo. Las credenciales S3 permanecen en Coolify y la red del auxiliar se mantiene aislada. Revisar la confirmación de subida de cada ejecución. El campo `remote` de la tarea de restic solo informa sobre su propia réplica opcional. Para recuperar desde Coolify, descargar el archivo del volumen, extraerlo en un directorio privado nuevo y seleccionar su subdirectorio `repository` para restic.
5. Para instalaciones sin copia de volúmenes de Coolify se admite una réplica directa opcional a S3. En ese caso usar un prefijo privado de proyecto en un repositorio restic previamente inicializado con la misma contraseña. Limitar los permisos al prefijo. Configurar `BACKUP_S3_REPOSITORY` con un valor como `s3:https://storage.example.org/bucket/library`, `BACKUP_S3_KEY_ID`, `BACKUP_S3_ACCESS_KEY`, la región opcional `BACKUP_S3_REGION` y `BACKUP_OFFLINE=false` para habilitar la salida del auxiliar. Recrear la red del auxiliar y verificar su salida. El trabajo ejecuta `restic copy` y `restic check` en la réplica. El ID remoto puede cambiar. Registrar también la última instantánea remota y ensayar la restauración desde ese destino antes de depender de él.

La copia incluye configuración, libros, originales, ingestión, proveedores y estado. Cada base SQLite se vuelca con la API de copia y se verifica en un directorio temporal nuevo en memoria. El resto del contenido se transmite como `library.tar` directamente a restic. El trabajo compara las huellas de los archivos, comprueba los datos restaurados mediante lectura completa y ejecuta `PRAGMA quick_check` para cada base. Si cambia un archivo durante la captura, la tarea falla y hay que programar otra en reposo. Para las bases de configuración de CWA en modo WAL se verifica que el registro de transacciones existente permanezca estable durante la instantánea SQLite. Las escrituras posteriores sobre el mismo WAL pertenecen a la siguiente copia. Un cambio de inodo, la retirada del archivo o cualquier cambio del catálogo o del ledger invalida la captura. Se permite que los registros `.log` de configuración crezcan conservando su prefijo original. La copia no es una transacción distribuida. Para cambios de versión que requieran una parada coordinada, seguir el [procedimiento del host](../docs/runbook.md).

El espacio temporal de 512 MiB se comparte entre restic y la base SQLite individual de mayor tamaño. Si una base supera el presupuesto, ampliar el límite de memoria y tmpfs antes del siguiente ensayo. Se reserva espacio libre para una copia completa más el mayor de 256 MiB o un 10 % del volumen. La tarea no elimina instantáneas. Acordar la retención antes de programar una poda en cada repositorio.

## Restauración aislada

En un host de recuperación con Python y restic, cargar desde el gestor de secretos las variables `RESTIC_REPOSITORY` y `RESTIC_PASSWORD_FILE`. Si se utiliza S3, proporcionar las credenciales de lectura y la región mediante el entorno seguro del operador. Preparar una ruta nueva y privada en almacenamiento cifrado, fuera de los datos activos. Activar la detección de fallos de tuberías en Bash.

```bash
set -euo pipefail
umask 077
restic check
restic snapshots --tag personal-library-online-v1
test -n "$SNAPSHOT_ID"
mkdir -m 700 "$RECOVERY_DIR"
restic dump "$SNAPSHOT_ID" /library.tar | tar -xf - -C "$RECOVERY_DIR"
python3 - "$RECOVERY_DIR" <<'PY'
from pathlib import Path
import sys
from scripts import ops
root = Path(sys.argv[1]).resolve()
ops.require(ops.inventory(root) == (root / ops.MANIFEST).read_text(), "Invalid manifest")
ops.verify_sqlite(root, root / "state/library.db")
catalogs = list((root / "library").rglob("metadata.db"))
ops.require(catalogs, "Missing catalog")
for catalog in catalogs:
    ops.verify_sqlite(root, catalog)
print("Restore verified")
PY
```

Ejecutar el bloque de verificación desde la raíz del proyecto. Usar el ID completo de una copia verificada y dejar el árbol de recuperación separado de la instancia activa. Comprobar permisos y propietarios antes de arrancar la restauración. Mantener desactivados el correo y las integraciones con efectos externos durante el ensayo.

## Mantenimiento

La [versión estable de restic](https://github.com/restic/restic/releases/tag/v0.20.0) se compila sin cambios de código en una etapa aislada con Go 1.27.5. Se usan el módulo original y las sumas del registro público de Go. La actualización a `golang.org/x/net` 0.64.0 requiere cuatro dependencias transitivas fijadas también por suma. El binario de distribución anterior usaba una versión de Go y de `x/net` con seis hallazgos altos corregibles. Al actualizar, comprobar de nuevo versiones y sumas, analizar ambas arquitecturas y repetir copia y restauración en aislamiento. El comando `pytest -q tests/test_online_backup.py` requiere restic en PATH para incluir la prueba cifrada.


## Proveedores y deseos

La captura de `state` incluye el ledger v2, ofertas de archivo, credenciales cifradas, historial, deseos, originales y derivados. Mantén `PROVIDER_KEY` en custodia independiente. La caché de búsquedas y las estadísticas de proceso son efímeras. Ningún almacenamiento de catálogo debe reutilizar el bucket, credencial o volumen de las copias. Para el ensayo de restauración bloquea la salida de red, detén envíos y revisa los deseos antes de permitir contactos externos. Ver [migración y reversión](../docs/runbook.md#actualizar-y-revertir-la-federación).

El estado de Books Hub puede contener transferencias binarias parciales. Se protegen como libros durante el respaldo, caducan en el bridge y requieren la misma credencial para reanudarse. Las referencias firmadas de adjuntos no forman parte del respaldo. Conserva la configuración de credenciales MCP en el gestor de secretos y verifica que la restauración está aislada antes de reactivar operaciones. Consulta [reversión del MCP](../docs/runbook.md#revertir-la-actualización-del-mcp).
