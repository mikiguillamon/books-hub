# Del primer libro al Kindle

## Cada vez que añadas libros

1. Entra en el catálogo con tu usuario de lector y abre **Subir libros**.
2. Elige EPUB, PDF, MOBI, DOCX, FB2 o CBZ y, si hace falta, selecciona una sola biblioteca. El límite habitual es 30 MB por archivo y unos 60 MB por petición en el formulario nativo.
3. Pulsa **Subir** una vez. CWA muestra el progreso de cada importación y abre el libro cuando termina la comprobación. Las reglas activas de Kindle se aplican al final del proceso.
4. Si se corta la conexión, consulta las subidas recientes antes de repetir. La importación puede continuar en el servidor. Un aviso de duplicado permite comprobar si ya tienes esa edición.

Para un lote mayor, usa **Subir un lote grande de archivos** en **Kindle y actividad**. Ese formulario envía hasta 50 archivos por separado y aplica el mismo límite a cada archivo. El tamaño máximo del correo incluye la codificación y puede ser menor. Si Apple Books muestra un EPUB como ZIP, selecciona el EPUB original o una copia empaquetada y verificada. Los enlaces temporales de MCP admiten un único archivo por referencia.

## Preparación inicial por el administrador

1. El administrador crea la cuenta en CWA y marca la biblioteca personal como privada. Concede lectura, descarga y subida según necesidad. Revisa las [diferencias entre adultos y cuentas limitadas](upstream-cwa.md). No uses el administrador como lector del servicio.
2. En la configuración privada de Coolify se vinculan el ID, nombre y credencial de CWA del lector. Activa el [acceso integrado](infra.md#una-sola-sesión-de-lector). Solo la entrada privada de respaldo requiere una clave propia. Para la aplicación Kindle solo se usa el correo de entrega. La biblioteca nunca necesita la contraseña Amazon.
3. En **Settings → Import** de CWA, comprueba los formatos y los duplicados. Activa la conversión a EPUB para PDF, CBZ, FB2, MOBI y DOCX. Conserva PDF y CBZ en la misma ficha. Activa la reparación de EPUB, las copias de seguridad y la revisión. Mantén desactivados el autoenvío y el servidor de correo de CWA.
4. Prueba el flujo anterior con un archivo sintético. También puedes abrir el enlace temporal recibido por MCP. En **Actividad** pulsa **Actualizar**. Cuando figure **En biblioteca** (`ready`), localiza el libro en CWA y comprueba título, autor, idioma, portada, índice y legibilidad. Para un PDF revisa además columnas, gráficos y orientación.

Una importación en `review` exige comprobar el historial y las coincidencias en CWA. Una entrada en `quarantined` no llega al catálogo. No cambies la extensión para forzar su paso. Usa una nueva copia válida. Si una edición comparte título, autor o ISBN con otra, decide después de comparar idioma y edición. Compartir una biblioteca nunca activa una regla del otro lector.

## Activar todos los envíos a un Kindle

1. En [Preferencias de Amazon](https://digprjsurvey.amazon.com/csad/help/node/GX9XLEVV8G4DB28H), añade el remitente del servicio a la lista de correos autorizados para documentos personales. Elige la cuenta Amazon del Kindle.
2. En **Kindle y envíos** elige el dispositivo físico y pulsa **Enviar prueba**. Espera al documento *Verificación de biblioteca*. Si el correo aparece aceptado pero aún no ves el documento, comprueba los avisos de Amazon y sincroniza el Kindle antes de reintentar.
3. En **Actividad** pulsa **Actualizar**. Comprueba el nombre del dispositivo junto al campo. Escribe ahí los 12 caracteres del documento y pulsa **Verificar y enviar los nuevos EPUB verificados a este Kindle**. La opción aparece con una única biblioteca de destino personal privada y sin reglas previas. **Solo verificar** deja el envío automático desactivado.
4. Comprueba que la regla figure como **Activo**. Puedes pausarla desde **Kindle y envíos**. Importa después desde **Subir libros**. La regla se aplica a nuevas importaciones completadas y válidas. Las que ya terminaron necesitan un envío manual.

El servicio solicita la conversión a EPUB y conserva el PDF original. Tanto para envío manual como automático exige una edición EPUB con título identificable que coincida con la ficha, autor y portada declarada con datos de imagen dentro del archivo. Si falla, consulta **Actividad**. Comprueba el EPUB y corrige la edición antes de enviar. Para un libro ya importado, usa **Enviar libro** tras corregirlo. La conversión de escaneos o columnas puede perder legibilidad. Las comprobaciones técnicas no evalúan la fidelidad del texto ni el contenido visual de la portada.

El título completo se conserva en el EPUB. El adjunto usa el mismo nombre en las dos cabeceras MIME, sin tildes cuando se puede representar en ASCII. Esto no renombra entregas anteriores. La aceptación SMTP solo acredita que el servidor de correo aceptó el mensaje.

Los EPUB con los mismos recursos y capítulos se detectan aunque cambien la compresión, la fecha o los metadatos OPF. Se comprueba por biblioteca antes de subir y por cuenta antes del envío. Una edición con distinto contenido puede requerir comparación manual. No hace falta duplicar la regla para la app móvil de una misma cuenta.

## Configurar una cuenta y varios dispositivos

1. En Amazon abre **Gestionar contenido y dispositivos → Preferencias → Configuración de documentos personales**. Comprueba la dirección Send to Kindle y añade el remitente autorizado del servicio en cada cuenta. Revisa la opción de archivado y las preferencias de sincronización.
2. En **Kindle y envíos → Cuentas y Kindle**, crea una etiqueta por cuenta Amazon. Añade cada dispositivo a la cuenta correcta, con un nombre distinto y su dirección. Esta versión admite direcciones `@kindle.com`. Los cambios de dirección se hacen desactivando el destino anterior y verificando uno nuevo.
3. Pide **Enviar prueba** cuando el administrador haya activado el canal. El servicio crea un EPUB de verificación sin contenido de tu biblioteca. Introduce en **Actividad** el código de doce caracteres que contiene. Caduca a las 24 horas. El intervalo mínimo entre nuevas pruebas de ese destino es cinco minutos.
4. Una vez verificado, usa **Enviar libro** con el ID que muestra CWA o solicita el envío por MCP. Si el mismo archivo ya se envió a la misma cuenta, el servicio evita otra copia. Usa **Reenviar expresamente** con motivo cuando sea necesario. Al desactivar y volver a activar un Kindle, vuelve a verificarlo y revisa sus reglas.
5. Crea una regla por destino. Escoge biblioteca, origen y, si conviene, un estante o idioma de tres letras como `spa`. Una prioridad 10 gana a una 20. Si dos dispositivos comparten cuenta, solo se selecciona uno por importación. Para dos cuentas distintas crea dos reglas. Pulsa **Activar envío automático** de forma expresa. Todas las reglas, incluidas las antiguas, requieren EPUB verificado.

Las reglas evalúan el estado del libro al terminar su importación por el servicio. Añadirlo después a un estante o editar el idioma no dispara otro envío. Una regla de estante solo coincide si el libro ya pertenece al estante en ese momento. Un perfil sin idioma no cumple una regla que lo exija. Para bibliotecas compartidas hace falta una autorización adicional del operador en `shared_delivery`.

## Sincronización de lectura y colecciones

Con el lector de Amazon, **Send to Kindle** lleva el EPUB a la biblioteca Amazon como documento personal. Amazon sincroniza la posición y las anotaciones compatibles entre dispositivos y aplicaciones de la misma cuenta. Las colecciones de esa biblioteca se administran en Amazon. CWA recibe el estado del envío por correo y mantiene sus propios estantes, etiquetas y progreso de lectura. [Sincronización Kindle](https://digprjsurvey.amazon.com/csad/help/node/GDCAMDFMC2LZP6BR) · [Colecciones de documentos personales](https://digprjsurvey.amazon.com/csad/help/node/TgmjLZNVFjByHNDkMd).

Con KOReader en un dispositivo compatible, **Progress sync** intercambia la posición con CWA. El complemento oficial de CWA también sincroniza subrayados, notas y estado de lectura en ambos sentidos para los libros gestionados. Los estantes de CWA se pueden mostrar como colecciones de KOReader en sentido CWA → dispositivo. Bookshelf puede agrupar los libros usando series, autores y etiquetas de CWA. Las colecciones creadas en KOReader son locales. En Kindle, instalar KOReader depende del modelo y del firmware y requiere modificar el dispositivo. [CWA con KOReader](https://calibre-web-automated.org/docs/devices/koreader/) · [Compatibilidad de Kindle](https://github.com/koreader/koreader/wiki/Installation-on-Kindle-devices).

## Distinguir resultados

| Estado | Qué comprobar |
| --- | --- |
| `awaiting_upload`, `queued`, `receiving`, `submitting`, `processing` | Falta subir el archivo o completar el trabajo. Comprueba el estado antes de repetir. |
| `ready` | Trabajo de catálogo terminado o solicitud registrada. Consulta también el estado del proveedor y los identificadores de entregas. |
| `approval`, `mutating` | Una propuesta requiere revisión o está aplicándose en CWA. La aprobación caduca a los 15 minutos. |
| `sending`, `smtp_accepted` | Transmisión en curso o aceptada por el proveedor. Falta confirmar que aparece en el dispositivo. |
| `uncertain` | La respuesta fue ambigua. Contrasta los registros con el operador. Cierra la incidencia sin repetir o solicita un reintento motivado. |
| `failed`, `cancelled`, `reconciled` | Fallo confirmado, cancelación o incidencia cerrada. La actividad conserva la trazabilidad. |

## Validación física pendiente

Usar dos cuentas propias con remitente aprobado y dos lectores reales. Enviar una prueba por cuenta y anotar hora, identificador y resultado. Enviar después un EPUB original con capítulos y tildes. Abrirlo, descargarlo para leer sin conexión y activar el modo avión. Cambiar de página, añadir una nota, reconectar y comparar el progreso y la nota con la app de la misma cuenta. Verificar que la otra cuenta no recibió el documento. Si hay un segundo dispositivo bajo la misma cuenta, comprobar si basta el archivado antes de autorizar un reenvío. Repetir con PDF. Registrar resultados y diferencias según modelo, firmware, región y formato, sin guardar direcciones en el informe.

[Amazon documenta los formatos compatibles y las anotaciones](https://digprjsurvey.amazon.com/csad/help/node/TNtSm13k3txFI4EvDV). La [ayuda de transferencia](https://digprjsurvey.amazon.com/csad/help/node/TCUBEdEkbIhK07ysFu) menciona 200 MB para Send to Kindle. Ese dato no establece el límite del correo. La página regional de correo no pudo comprobarse en esta auditoría. Antes del primer uso, verificarlo en la ayuda de la cuenta y en el proveedor. El límite local inicial es 20 000 000 bytes para todo el MIME ya codificado y un documento por mensaje. No se garantiza recepción, sincronización entre cuentas, devolución de notas a CWA ni borrado remoto.
