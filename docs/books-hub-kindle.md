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

Usa `kindle_sync_status` para consultar la disponibilidad de cada operación desde Books Hub. El cambio usa las dependencias y aplicaciones existentes. El ensayo local no generó costes adicionales.

| Capacidad | Evidencia y alcance |
|---|---|
| Envío | Send to Kindle por correo es el canal oficial que usa Books Hub. El ledger distingue aceptación SMTP de recepción confirmada. En el piloto de la web oficial se confirmó el archivado de dos EPUB y la lectura en Kindle e iOS. |
| Compras, documentos y dispositivos | La interfaz oficial permite consultarlos. En Documentos se comprobaron la paginación, la búsqueda y la referencia de los documentos sintéticos. Falta una vía programática autorizada. Data Portability ofrece históricos y telemetría con autorización y alta previa. |
| Crear y renombrar colecciones, añadir y retirar miembros | Se verificaron las cuatro operaciones con la colección y los documentos sintéticos mediante la web oficial. La bidireccionalidad desde Books Hub sigue pendiente de una interfaz autorizada. |
| Renombrar documentos in situ, conservar notas tras sustitución | Pendiente. Verifica primero el documento nuevo en Amazon y conserva el anterior. El borrado de la copia anterior es independiente. |
| Retirar descarga, borrar documento cloud, borrar compra | Se verificó el borrado en la nube de los dos documentos sintéticos desde Kindle y desde la web de Amazon. Queda una prueba específica de retirar solo la descarga. Las compras requieren comprobar el derecho afectado y confirmar expresamente la posible pérdida de acceso. |
| Progreso, notas y subrayados | Usa la sincronización nativa de Amazon en dispositivos compatibles. La aplicación no expone progreso ni ubicación aproximados. |

Fuentes oficiales: [correo y límites](https://digprjsurvey.amazon.co.uk/csad/help/node/G7NECT4B4ZWHQ8WV), [colecciones de documentos](https://digprjsurvey.amazon.co.uk/csad/help/node/TgmjLZNVFjByHNDkMd), [retirar frente a eliminar](https://digprjsurvey.amazon.co.uk/csad/help/node/TIEM9w0fUmk2jXEknD), [Data Portability](https://developer.amazon.com/docs/amazon-data-portability/overview), [pedidos digitales](https://developer.amazon.com/docs/amazon-data-portability/available-scopes-category-2.html), [alcances de dispositivos](https://developer.amazon.com/docs/amazon-data-portability/available-scopes-category-3.html).

Se revisaron las alternativas sin incorporarlas. `stkclient` se orienta al envío HTTP y el plugin de Calibre depende de la interfaz de escritorio. Las herramientas de catálogo de terceros describen interfaces privadas o experimentales. Falta un contrato autorizado que cubra el inventario y los cambios de biblioteca de esta cuenta. La exportación oficial de datos queda como candidata para cotejar el inventario de partida cuando se pueda revisar el esquema de Kindle con datos saneados. [stkclient](https://github.com/maxdjohnson/stkclient), [plugin de Calibre](https://github.com/havsalazar/send-to-kindle-calibre-plugin), [CLI experimental](https://github.com/zaydiscold/amazon-kindle-cli-mcp-api), [acceso y portabilidad de datos](https://digprjsurvey.amazon.co.uk/csad/help/node/GX7NJQ4ZB8MHFRNJ).

En Amazon.es, abre [Gestionar contenido y dispositivos](https://www.amazon.es/mycd) para comprobar las pestañas **Libros**, **Documentos** y **Dispositivos**. En un Kindle compatible sincroniza, abre **Documentos** y usa el menú del documento para añadirlo o retirarlo de una colección. Quitar una descarga libera espacio en ese dispositivo. Para una baja manual desde Books Hub, verifica por separado que la copia personal exacta desaparece de **Documentos** tras el borrado en la nube. La retirada de una colección o de una descarga jamás origina una baja local. No uses compras reales como prueba de borrado.

## Borrados, interrupciones y reversión

En **Inventario observado en Amazon.es**, registra la referencia exacta, el tipo y el estado que comprobaste en la biblioteca oficial. Solo vincula una ficha cuando hayas comprobado la edición y la identidad de la copia. Un elemento sin ficha queda como referencia de inventario. En MCP usa `kindle_record_observation` y `kindle_list_inventory`. Para comunicar una ausencia usa el mismo tipo y referencia de un registro previo.

El trabajo de baja guarda el libro, la versión, la cuenta local cuando es inequívoca, el aviso, la confirmación y un ID de correlación. El trabajador comprueba versión y permisos antes de solicitar el borrado a CWA. Tras una respuesta de borrado válida exige que CWA deje de devolver la ficha. Solo entonces registra la baja local y la acción manual pendiente en Amazon.es. Si el proceso cae con el trabajo en mutación o el resultado es incierto, el ledger lo conserva para conciliación. No repite el borrado.

La confirmación incluye solo los documentos personales vinculados y observados en la nube. El trabajo falla de forma segura si las observaciones relevantes cambian antes de aplicarlo. Para cerrar la retirada manual, verifica cada referencia exacta en Amazon y registra su ausencia. La herramienta conserva la compra como observación y deja fuera cualquier pérdida de acceso permanente.

En MCP llama a `library_manage_job` con `action=approve`, el `job_id` de la propuesta y `confirm_kindle=true` únicamente tras la confirmación informada. La misma validación se aplica en el panel. Las propuestas caducan a los quince minutos. Evita interpretar una ausencia remota, una identificación dudosa o un título parecido como autorización de borrado. Aún no hay importador remoto ni sincronización cloud de tres vías habilitados.

Para revertir la activación del propietario, pausa nuevos trabajos, revisa los estados inciertos, restaura los roles anteriores y retira `BOOKS_OWNER_LIBRARY_ID`. Conserva las credenciales anteriores mientras dure el piloto. Si necesitas revertir el código o restaurar datos, sigue el [runbook](runbook.md) y conserva la traza de efectos externos. Una restauración local no recupera documentos eliminados de Amazon.
