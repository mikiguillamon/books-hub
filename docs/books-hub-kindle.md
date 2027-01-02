# Books Hub con un propietario y Amazon.es

## Alcance verificado

| Componente | Decisión |
|---|---|
| CWA y Calibre | Conservar el catálogo, sus IDs, versiones y estantes. Editar y exportar mediante la API de CWA 5.0.0. |
| Identidad | Vincular el perfil privado existente a la biblioteca canónica. La sesión CWA y cada credencial MCP tienen revocación independiente. El administrador de CWA queda reservado para mantenimiento. |
| MCP | Mantener el servidor, permisos por credencial, validación de adjuntos y worker. La autorización del origen HTTPS dedicado usa los permisos de la credencial en modo propietario. El relay de transición conserva el límite de lectura. |
| Kindle | Conservar el envío SMTP registrado por cuenta. El archivo, los dispositivos, el progreso y las anotaciones se comprueban en Amazon. |
| Copias | Conservar restic, la aplicación de copias independiente y la restauración aislada. |
| Descubrimiento | Shelfmark se conserva. Z-Library sigue siendo opcional y sin integración aprobada. |

## Activar el modo propietario

1. Identifica el SHA desplegado, confirma que la cola está estable y restaura una copia coherente de CWA, Calibre y el ledger en un entorno aislado. Conserva el SHA y los permisos anteriores.
2. Desde el administrador de CWA, abre el perfil privado que ya usa el puente. Habilita los roles explícitos de lectura, descarga, subida, edición, borrado y gestión de estantes. Mantén el perfil sin rol de administrador. No cambies su ID ni reasignes el catálogo. Comprueba que la biblioteca propia sigue privada y admite cargas.
3. En el bridge deja un único perfil activo en `LIBRARY_USERS` y establece `BOOKS_OWNER_LIBRARY_ID` al ID de su biblioteca propia, que es distinto del ID de usuario. Conserva el ledger, los registros históricos, los archivos y los demás volúmenes de CWA. Si existían perfiles adicionales, comprueba los trabajos pendientes antes de retirarlos de la configuración activa.
4. Conserva una credencial MCP de lectura para el relay de transición. Para gestión usa una credencial explícita con los permisos funcionales del propietario y sin límites de biblioteca o dispositivo. Usa el origen MCP HTTPS dedicado, que sigue separado del catálogo. La lista de herramientas anunciada refleja el permiso de la credencial. No se admite identidad en los argumentos.
5. Ejecuta `library_admin_health` con `admin:manage`. Verifica `owner_preflight` y comprueba la gestión desde la sesión web del propietario. Los códigos `cwa_role_edit_required` y `cwa_role_delete_books_required` indican qué permiso revisar. Mantén el autoenvío y el servidor de correo de CWA desactivados.
6. Activa en CWA la incrustación de metadatos al descargar y verifica en staging el EPUB exportado con título, autor, serie, posición y portada. La exportación de CWA puede preparar una copia con los metadatos actuales para envíos nuevos. Conserva la configuración anterior para revertirla.

El proxy del catálogo bloquea los endpoints nativos de borrado completo, acciones masivas y fusión que podrían borrar fichas fuera del ledger. Para borrar un libro abre **Actividad → Eliminar un libro** o usa `library_delete_book` y examina el trabajo. Usa las operaciones individuales de CWA o Books Hub para estantes y otros cambios que ofrecía la ruta masiva. Comprueba esta frontera antes de habilitar los roles de borrado.

## Normalización local

En **Títulos y series** o `library_preview_metadata`, revisa de uno a diez IDs. El bridge puede proponer una serie a partir de OPF de EPUB 2 o 3 si la ficha carece de ella y el archivo ofrece una sola referencia inequívoca. Solo propone retirar prefijos o sufijos si coinciden con la serie y la posición conocidas. Si el catálogo tiene una serie, el EPUB puede aportarla como evidencia para una revisión humana cuando corresponda, pero no la reemplaza automáticamente. Las nuevas subidas revisan los metadatos del EPUB admitido y los trabajos con una propuesta quedan listos en el catálogo, con el envío automático retenido.

El editor web permite revisar título, serie y posición. El editor nativo de CWA y `library_update_metadata` conservan la edición de autor, idiomas, etiquetas, editorial, fecha, ISBN y descripción. El lote MCP `library_update_metadata_batch` exige la versión revisada de cada ficha, registra cada resultado y no modifica fichas sin cambios. Mantén una colección por saga cuando proceda y usa su ID para añadir o retirar miembros. En modo propietario, una solicitud de crear un estante reutiliza la coincidencia única por nombre canónico, incluidas variantes de guion o mayúsculas.

Para Off-Campus, revisa las cinco fichas en su estante existente, corrobora autor y título y prepara una edición local para cada índice del 1 al 5. Comprueba los mismos IDs, idioma, formatos y membresía tras aplicar el lote. Antes de plantear un envío, localiza las copias anteriores en la nube y comprueba su edición. Un recibo SMTP no identifica una copia de Amazon.

## Capacidades de Amazon.es

Usa `kindle_sync_status` para consultar la disponibilidad de cada operación desde Books Hub.

| Capacidad | Evidencia y alcance |
|---|---|
| Envío | El trabajador envía por correo y registra la aceptación SMTP. La vía web oficial admite hasta 200 MB por archivo. En el piloto de la web se confirmó el archivado de dos EPUB y la lectura en Kindle e iOS. Books Hub prepara la descarga y el propietario realiza la carga web. |
| Compras, documentos y dispositivos | La interfaz oficial permite consultarlos. En Documentos se comprobaron la paginación, la búsqueda y la referencia de los documentos sintéticos. Falta una vía programática autorizada. Data Portability ofrece históricos y telemetría con autorización y alta previa. |
| Crear y renombrar colecciones, añadir y retirar miembros | Se verificaron las cuatro operaciones con la colección y los documentos sintéticos mediante la web oficial. La bidireccionalidad desde Books Hub sigue pendiente de una interfaz autorizada. |
| Renombrar documentos archivados y sustituir copias | El menú de los documentos archivados comprobados ofrece marcar la lectura y gestionar colecciones. El título corregido llega con un nuevo envío y Amazon le asigna otra referencia, con progreso y anotaciones propios. Verifica primero el título, el archivado y las colecciones del documento nuevo. El borrado de la copia anterior es independiente. |
| Retirar descarga, borrar documento en la nube, borrar compra | Se verificó el borrado en la nube de dos documentos sintéticos desde Kindle y desde la web de Amazon. En una prueba separada, el propietario retiró solo la descarga en iOS y la copia siguió archivada en Documentos. Las compras requieren comprobar el derecho afectado y confirmar expresamente la posible pérdida de acceso. |
| Progreso, notas y subrayados | El propietario comprobó en iOS la posición de lectura, la nota y el subrayado de un EPUB sintético tras sincronizarlo desde Kindle. La sincronización nativa opera sobre el mismo documento archivado. Books Hub registra observaciones de inventario. |

Documentación oficial de [correo y límites](https://digprjsurvey.amazon.co.uk/csad/help/node/G7NECT4B4ZWHQ8WV), [colecciones y etiquetas](https://digprjsurvey.amazon.co.uk/csad/help/node/T4KX4ALDBNr9flMGqC), [retirada de descargas en móvil](https://digprjsurvey.amazon.co.uk/csad/help/node/GTJVXWTHLYEA8UUE), [sincronización de posición y anotaciones](https://digprjsurvey.amazon.co.uk/csad/help/node/GGFEXXS8Z7DPJSTN), [Data Portability](https://developer.amazon.com/docs/amazon-data-portability/overview), [pedidos digitales](https://developer.amazon.com/docs/amazon-data-portability/available-scopes-category-2.html) y [alcances de dispositivos](https://developer.amazon.com/docs/amazon-data-portability/available-scopes-category-3.html).

Books Hub incorpora `stkclient` para el envío HTTP desde el trabajador. El plugin usa el mismo cliente en Calibre Desktop. Las herramientas de catálogo de terceros describen interfaces privadas o experimentales. Falta una vía verificada para automatizar el inventario y los cambios de biblioteca de esta cuenta. La exportación oficial de datos queda como candidata para cotejar el inventario de partida. [stkclient](https://github.com/maxdjohnson/stkclient), [plugin de Calibre](https://github.com/havsalazar/send-to-kindle-calibre-plugin), [CLI experimental](https://github.com/zaydiscold/amazon-kindle-cli-mcp-api), [acceso y portabilidad de datos](https://digprjsurvey.amazon.co.uk/csad/help/node/GX7NJQ4ZB8MHFRNJ).

Si el archivo excede el límite de correo, descárgalo desde la ficha de CWA y usa el enlace **Abrir Send to Kindle** del panel. En MCP, `library_download_book` con `kindle_web=true` prepara ese mismo paso. Selecciona **Añadir a mi biblioteca** en Amazon y coteja el documento en **Gestionar contenido y dispositivos** antes de vincularlo a su ficha. Send to Kindle admite EPUB, PDF y otros formatos de documento e imagen. [Formatos y límite web de Amazon](https://digprjsurvey.amazon.co.uk/csad/help/node/G5WYD9SAF7PGXRNA).

En Amazon.es, abre [Gestionar contenido y dispositivos](https://www.amazon.es/mycd) para comprobar las pestañas **Libros**, **Documentos** y **Dispositivos**. En un Kindle compatible sincroniza, abre **Documentos** y usa el menú del documento para añadirlo o retirarlo de una colección. Quitar una descarga libera espacio en ese dispositivo. Para una baja manual desde Books Hub, verifica por separado que la copia personal exacta desaparece de **Documentos** tras el borrado en la nube. La retirada de una colección o de una descarga jamás origina una baja local. No uses compras reales como prueba de borrado.

## Envío directo HTTP

El envío directo usa `stkclient` 0.3.0 como transporte del trabajador de Books Hub. El plugin de Calibre Desktop comparte esa tecnología y puede aportar una sesión existente. Habilita `KINDLE_DIRECT_ENABLED=true` y el modo propietario. En Coolify, Compose solicita el secreto `SERVICE_PASSWORD_64_KINDLEDIRECT` y el bridge deriva de él una clave dedicada. En otras instalaciones puedes usar un secreto alfanumérico aleatorio de 64 caracteres con el mismo nombre o la clave privada `PROVIDER_KEY`. Hace falta una cuenta local en **Kindle**.

En el panel privado, pulsa **Preparar conexión con Amazon** y después **Abrir inicio de sesión de Amazon**. Completa el inicio de sesión en la nueva pestaña. Copia la dirección final de la barra y pégala únicamente en **Dirección final de Amazon**, dentro del panel, antes de pulsar **Completar conexión**. El enlace caduca diez minutos después de generarse. Cada enlace nuevo sustituye al anterior. Los avisos distinguen el intercambio del código, el registro del cliente y la carga de la sesión.

También puedes cargar el archivo de sesión que genera el plugin de Calibre en **Conectar una sesión existente de Calibre**. Books Hub cifra la sesión antes de guardarla. El cliente de alta de `stkclient` usa un número de serie compartido entre instalaciones. Si se revoca el registro, vuelve a vincular tu sesión. Desconectar del panel retira la sesión local.

Una vez vinculada, selecciona **Enviar directamente** para un EPUB o PDF, o usa el [contrato MCP](mcp.md#envío-directo-a-kindle). El trabajador aplica el límite local de 100 MB antes de enviar. Consulta **Actividad** y confirma el archivado en Documentos en Amazon. Un resultado incierto requiere comprobar la biblioteca antes de plantear otro envío.

Para revertir, desactiva `KINDLE_DIRECT_ENABLED`, deja terminar un envío en curso y revisa las entregas inciertas. El ledger conserva el historial y la cuenta usada para deduplicar.

## Borrados, interrupciones y reversión

En **Inventario observado en Amazon.es**, registra la referencia exacta, el tipo y el estado que comprobaste en la biblioteca oficial. Solo vincula una ficha cuando hayas comprobado la edición y la identidad de la copia. Un elemento sin ficha queda como referencia de inventario. En MCP usa `kindle_record_observation` y `kindle_list_inventory`. Para comunicar una ausencia usa el mismo tipo y referencia de un registro previo.

El trabajo de baja guarda el libro, la versión, la cuenta local cuando es inequívoca, el aviso, la confirmación y un ID de correlación. El trabajador comprueba versión y permisos antes de solicitar el borrado a CWA. Tras una respuesta de borrado válida exige que CWA deje de devolver la ficha. Solo entonces registra la baja local y la acción manual pendiente en Amazon.es. Si el proceso cae con el trabajo en mutación o el resultado es incierto, el ledger lo conserva para conciliación. No repite el borrado.

La confirmación incluye solo los documentos personales vinculados y observados en la nube. El trabajo falla de forma segura si las observaciones relevantes cambian antes de aplicarlo. Para cerrar la retirada manual, verifica cada referencia exacta en Amazon y registra su ausencia. La herramienta conserva la compra como observación y deja fuera cualquier pérdida de acceso permanente.

En MCP llama a `library_manage_job` con `action=approve`, el `job_id` de la propuesta y `confirm_kindle=true` únicamente tras la confirmación informada. La misma validación se aplica en el panel. Las propuestas caducan a los quince minutos. Evita interpretar una ausencia remota, una identificación dudosa o un título parecido como autorización de borrado. Aún no hay importador remoto ni sincronización cloud de tres vías habilitados.

Para revertir la activación del propietario, pausa nuevos trabajos, revisa los estados inciertos, restaura los roles anteriores y retira `BOOKS_OWNER_LIBRARY_ID`. Conserva las credenciales anteriores mientras dure el piloto. Si necesitas revertir el código o restaurar datos, sigue el [runbook](runbook.md) y conserva la traza de efectos externos. Una restauración local no recupera documentos eliminados de Amazon.

## Plan para completar la sincronización

| Candidato revisado | Qué demuestra | Decisión |
|---|---|---|
| `stkclient` 0.3.0 y el plugin Send to Kindle para Calibre | El cliente solicita el envío y archivado mediante la interfaz privada de Amazon. [Cliente y referencia](https://stkclient.readthedocs.io/en/latest/reference.html), [plugin y sus credenciales](https://github.com/havsalazar/send-to-kindle-calibre-plugin). | Usar el cliente fijado en el trabajador y comprobar el archivado en la cuenta vinculada. |
| CLI y MCP de Kindle de terceros | Proyectos experimentales describen operaciones de catálogo. Cada operación necesita un contrato y autorización verificables antes de introducir credenciales de una cuenta real. [Proyecto y alcance](https://github.com/zaydiscold/amazon-kindle-cli-mcp-api). | Excluir del despliegue. |
| Amazon Data Portability | API de lectura por consentimiento, sujeta a alta de la aplicación, elegibilidad y alcances. El pedido digital y la actividad de Kindle pueden ayudar a cruzar registros. [Alta y permisos](https://developer.amazon.com/docs/amazon-data-portability/overview.html), [alcances de dispositivos](https://developer.amazon.com/docs/amazon-data-portability/available-scopes-category-3.html). | Revisar primero una exportación oficial saneada y comprobar si identifica de modo estable compras y documentos personales. |
| KOReader Sync Server | Sincroniza posición entre clientes KOReader bajo AGPLv3. [Servidor y licencia](https://github.com/koreader/koreader-sync-server). | La prueba requerida usa la aplicación Kindle de iOS y la biblioteca de Amazon.es. |

1. **Inventario inicial.** Obtener autorización para una exportación oficial. Probar con dos documentos sintéticos, una compra de solo lectura y dos dispositivos. Medir cobertura e IDs persistentes tras archivar, cambiar una colección y quitar una descarga. Si el origen solo ofrece instantáneas, importar observaciones idempotentes con diferencias y revisión. Una ausencia nunca genera un borrado en Books Hub.
2. **Flujo asistido.** Añadir una cola de discrepancias sobre el inventario existente. Las propuestas de título, serie y colección parten de la versión de Calibre. Para sustituir un documento, enlazar la nueva referencia solo después de comprobar el archivo en la nube y la lectura en dispositivos. Mantener el borrado previo como operación aparte, confirmada por referencia exacta. Usar Off-Campus como comprobación del catálogo y dos documentos sintéticos para ensayar escrituras.
3. **Automatización por capacidad.** Si aparece un contrato autorizado, probar cada permiso por separado. Empezar por inventario. Habilitar después colecciones y, por último, borrados de documentos personales si existe lectura posterior por ID que confirme el resultado. Una caída tras un efecto remoto exige conciliación con el mismo ledger. Un borrado remoto nunca se propaga al catálogo. Las compras conservan su tratamiento específico.
4. **Lectura.** Conservar la sincronización nativa Kindle e iOS verificada. Un conector de lectura se habilita solo si permite asociar posiciones y anotaciones a la misma edición sin escribir sobre un estado más reciente. Verificar los conflictos y la vida de las anotaciones con dos documentos de prueba antes del uso real.
5. **Publicación.** Promover cada capacidad por CI, con una bandera por operación y una prueba en Amazon.es. Comprobar aislamiento de la credencial, ausencia de envíos duplicados, recuperación y efectos pendientes al desactivar la bandera. Mantener el flujo asistido disponible durante la reversión. [Runbook](runbook.md).
