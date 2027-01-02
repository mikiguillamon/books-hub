# Books Hub MCP e Intelligence Layer

El bridge ejecuta **`books-hub`** en un único endpoint **`/mcp`** con Streamable HTTP. El SDK Python 2.4.1 negocia la versión del protocolo y el bridge resuelve la misma cabecera Bearer en cada petición. La clave del panel se comprueba por separado. Las rutas privadas de transporte de bytes `/transfers/…` y `/files/…` son API HTTP del mismo bridge.

## Credenciales y permisos

Añade `mcp_credentials` al perfil correspondiente dentro del secreto existente `LIBRARY_USERS`, conservando `name`, `cwa_id`, `password`, `panel`, `read`, `write` y los demás campos configurados. Cada credencial tiene un `id` estable y único en el bridge, un token aleatorio propio y un `kind` con valor `individual`, `shared` o `service`. Ningún argumento MCP identifica al solicitante. El perfil configurado determina la sesión de CWA. En el caso compartido, la auditoría registra el identificador de la credencial y su clase sin atribuir la acción a un lector individual.

Ejemplo que se integra en un perfil existente, con un token sintético que se debe sustituir por uno generado en el gestor de secretos.

```json
{
  "mcp_credentials": [
    {
      "id": "gateway-owner",
      "kind": "shared",
      "token": "REPLACE_WITH_RANDOM_TOKEN_32_CHARS_OR_MORE",
      "permissions": ["library:read", "library:import", "library:edit", "library:convert",
                      "library:download", "library:organize", "kindle:read", "kindle:send",
                      "kindle:manage", "providers:read"]
    }
  ]
}
```

- Usa `libraries` y `devices` como listas de permitidos cuando necesites restringir un grupo dentro de un perfil CWA. Una lista vacía deniega el conjunto. Omitirla aplica los permisos vigentes del perfil y mantiene el control de propiedad de los dispositivos. Una búsqueda debe indicar `library_id` si el alcance incluye varias bibliotecas. El puente omite las funciones globales de duplicados y estanterías cuando hay un filtro de bibliotecas, ya que el contrato upstream de esas funciones trabaja con el perfil completo.
- Añade `library:delete` para propuestas de borrado y `admin:manage` para el diagnóstico de colas del bridge. La asignación a una identidad de servicio puede usar todos los permisos de la tabla. El alcance administrativo se limita a las herramientas que se ofrecen y sigue sujeto al perfil de CWA. Para activar o pausar proveedores existentes se exige `providers:manage`, `admin:manage` y un perfil con `provider_admin`. La configuración de cuentas, orígenes y secretos continúa en el canal administrativo.
- Comprueba los roles CWA del perfil asociado. La edición de metadatos, la portada y la conversión independiente necesitan edición en CWA. Los borrados requieren su propio rol. El usuario administrativo se reserva para mantenimiento. Las bibliotecas compartidas requieren una revisión específica de los permisos de edición de CWA.
- Para la [entrada HTTPS de Coolify](infra.md#mcp-público-por-https), marca `public_https: true` en las credenciales expresamente autorizadas para esa entrada. Las claves antiguas y las credenciales sin ese atributo quedan fuera de ese origen. El gateway presenta el Bearer de Books Hub y autentica por separado a sus propios clientes.
- Las claves `read` y `write` anteriores siguen admitidas con su catálogo histórico. Una credencial `read` conserva las siete herramientas del relay externo. Los cambios ordinarios de metadatos y estantes solicitados con una nueva credencial se encolan directamente. Los borrados se proponen en el panel para aprobación explícita. Los cambios solicitados con claves antiguas conservan su política de aprobación.
- Rota cada `token` en el gestor y reinicia el bridge en una ventana autorizada. Mantén su `id` y `kind` para conservar la vinculación de trabajos y transferencias. Para revocar una credencial, retírala de la configuración. Las siguientes peticiones con la clave anterior se rechazan y el trabajador comprueba la credencial configurada antes de procesar los trabajos pendientes. Los efectos remotos aceptados se concilian con CWA o SMTP.

## Herramientas

Toda escritura recibe `idempotency_key` de 8–100 letras ASCII, números, puntos, guiones o guiones bajos. Reutiliza el valor al recuperar una respuesta. Cada llamada devuelve `correlation_id` y `result` o `error`. Las operaciones largas devuelven `job_id`.

| Permiso | Herramientas |
| --- | --- |
| `library:read` | `library_list`, `library_search`, `library_get_book`, `library_get_stats`, `library_find_duplicates`, `library_list_formats` |
| `library:import` | `library_import_file`, `library_import_batch`, `library_import_from_url`, `library_upload_begin`, `library_import` (enlace de panel), `library_request_book` (también requiere `providers:read`) |
| `library:download` | `library_validate_book`, `library_download_book` para PDF y EPUB por la API HTTP privada |
| `library:convert` | `library_convert_book` para generar un EPUB nuevo en una ficha privada con un formato origen admitido |
| `library:edit` | `library_update_metadata` admite título, autor, idioma, etiquetas, editorial, fecha, ISBN, serie y descripción. `library_update_cover` acepta PNG cuando hay un origen habilitado |
| `library:organize` | `library_manage_shelves` crea, renombra, añade y quita libros de estantes privados. `library_delete_shelf` propone su borrado |
| `library:delete` | `library_delete_book`, `library_remove_format` proponen borrados. Se exige otro formato al quitar uno |
| `providers:read` | `library_list_providers`, `library_find_external`, `library_get_external_result` |
| `providers:manage` | `library_set_provider_enabled` activa o pausa instancias existentes bajo el perfil administrativo autorizado |
| `kindle:read` | `library_list_devices`, `library_get_device`, `library_list_delivery_rules` |
| `kindle:send` | `library_send_to_kindle`, `library_send_batch_to_kindle`, `library_resend_to_kindle` para un reenvío expresamente solicitado de una entrega aceptada |
| `kindle:manage` | `library_manage_delivery_rules` crea una regla inactiva para un dispositivo verificado, la activa o la desactiva |
| `admin:manage` | `library_admin_health` da el estado del ledger y el resumen de trabajos |
| Permiso del recurso | `library_job_status`, `library_list_jobs`, `library_manage_job`. Esta última cancela trabajos elegibles, libera una importación retenida voluntariamente o reintenta con motivo un envío rechazado de forma transitoria |

## Buscar e importar desde una fuente

1. Usa `library_list_providers` para ver las fuentes habilitadas. `library_find_external` admite el identificador de una fuente en `provider`. Si lo omites, consulta todas las fuentes activas. Pasa `formats: ["epub"]` y `availability: "acquire"` para ver opciones de EPUB que se pueden importar.
2. Pasa el `result_id` elegido, `library_id` e `idempotency_key` a `library_request_book`. Para importar y entregar desde la misma llamada, añade `delivery: "device"` y el `device_id` devuelto por `library_list_devices`. La conexión necesita `providers:read`, `library:import` y `kindle:send`. El destino tiene que estar verificado y dentro del alcance de la credencial.
3. Usa `delivery: "none"` para solo guardar. El valor predeterminado `rules` aplica las reglas activas cuando la credencial permite enviar. Los resultados de Shelfmark pasan a revisión con el valor predeterminado.
4. Consulta `library_job_status` hasta que la importación esté lista. Pasa cada identificador devuelto en `delivery_ids` como `job_id` a la misma herramienta para seguir los envíos. La aceptación del correo y la recepción física se comprueban por separado.

## Adjuntos de ChatGPT

`library_import_file` y `library_update_cover` anuncian `_meta["openai/fileParams"]` para el campo `file`. `library_import_batch` lo anuncia para un máximo de cuatro `files`. El cliente proporciona un `file_id` opaco y un `download_url` HTTPS temporal. Puede añadir `mime_type`, `file_name` con Unicode, `size` en bytes y `sha256` hexadecimal en minúsculas. `library_import_file` acepta además `size` y `sha256` como argumentos de primer nivel. Si se envían en ambos lugares, deben coincidir. Books Hub calcula SHA-256 durante la descarga y comprueba los valores declarados. Los demás campos del objeto se rechazan según el esquema publicado. Una ruta local pertenece al cliente y este debe transformarla en una referencia autorizada. Un EPUB válido conserva sus bytes originales, pasa la admisión estructural y CWA lo recibe como EPUB. Una portada de catálogo admite PNG de hasta 5 MiB. Cambiarla en el catálogo no edita la portada embebida de un EPUB ya existente. [Contrato oficial de adjuntos](https://developers.openai.com/plugins/reference#define-file-inputs).

### Política de orígenes

| `MCP_ATTACHMENT_POLICY` | Comportamiento |
| --- | --- |
| `public_https` | Acepta cualquier destino HTTPS público que supere los controles de red. El operador puede añadir clientes y proveedores sin registrar dominios. |
| `allowlist` | Restringe a los nombres DNS exactos de `MCP_ATTACHMENT_HOSTS`, separados por comas. Normaliza mayúsculas y un punto final. Requiere al menos un nombre y aplica los mismos controles de red pública. |
| `disabled` | Oculta y deniega `library_import_file`, `library_import_batch`, `library_import_from_url` y `library_update_cover`. La subida binaria y las demás operaciones conservan sus permisos. |

Un ledger nuevo usa `public_https` por defecto. Sin un modo explícito, una lista heredada no vacía conserva `allowlist` y una lista heredada explícitamente vacía conserva `disabled`. Un ledger creado por versiones anteriores que carece de ambos ajustes conserva `disabled`. El bridge recuerda ese valor por defecto al reiniciar. En instalaciones existentes, activa `MCP_ATTACHMENT_POLICY=public_https` expresamente. La configuración explícita tiene prioridad y permite conservar la lista anterior para una reversión.

Para otros clientes MCP, usa las herramientas nativas si el cliente crea una referencia temporal. `library_import_from_url` admite una URL HTTPS autorizada y exige un `reference_id` estable, nombre, tamaño y SHA-256. Para clientes con acceso a bytes, usa [la subida binaria](#transporte-binario-privado). En los tres mecanismos, la credencial y sus permisos limitan la operación, la biblioteca y, cuando se solicita entrega, el Kindle. El bridge hace un GET con la IP pública fijada, verificación TLS y límites de tiempo y tamaño. Los [controles de salida](security.md#archivos-y-persistencia) incluyen el rechazo de redirecciones.

### Diagnóstico y recuperación

Las operaciones por referencia devuelven un `correlation_id`. Un rechazo inmediato incluye `error` y `phase`. En un lote, cada error conserva el identificador de la llamada. Para errores posteriores consulta `library_job_status`, que devuelve el identificador de la referencia usada y `error_phase` cuando se registró un fallo de descarga o admisión. Los registros privados incluyen la fase, el modo, el nombre DNS normalizado, el puerto y los resultados de DNS, direcciones y redirección. El enlace temporal solo vive en memoria. Los registros y la respuesta excluyen la URL, sus parámetros, las credenciales y los bytes.

`MAX_BYTES` configura el límite efectivo de importación en bytes decimales. El valor de partida es 30.000.000 y el máximo configurable es 100.000.000. `tools/list` anuncia el valor efectivo en los campos `size` de importación y el menor de ese valor y 5 MiB para portadas. Si se desconoce el tamaño de un adjunto de ChatGPT, omite `size`. El bridge comprueba la longitud HTTP si existe y cuenta los bytes mientras descarga a un temporal privado. Comprueba SHA-256 cuando se declara y valida desde el temporal. El tamaño por correo (`SMTP_MAX_BYTES`, 20.000.000 por defecto) es independiente. Un libro admitido puede quedar en el catálogo con `delivery=none`.

El objeto `diagnostic` de los errores de archivo incluye `component`, `retryable`, `action` y los bytes declarados, anunciados por HTTP, recibidos y permitidos que se hayan podido medir. `received_bytes=0` con una longitud HTTP superior al límite significa que se rechazó antes de leer el cuerpo. El formato anterior `file_size` puede aparecer en trabajos históricos.

| Error | Interpretación y recuperación |
| --- | --- |
| `denied`, `read_only`, `credential_revoked`, `device_not_verified` | Revisa la credencial efectiva, sus permisos, el acceso a la biblioteca y el destino verificado. |
| `attachment_source_disabled`, `attachment_source_denied` | Revisa el modo activo y, si usas `allowlist`, el nombre exacto. |
| `attachment_invalid_url`, `attachment_invalid_hostname`, `attachment_scheme_denied`, `attachment_port_denied` | Usa una referencia HTTPS válida al puerto 443. |
| `attachment_dns_failed`, `attachment_address_denied` | El origen debe resolver y todas sus direcciones deben ser públicas y aptas para la conexión. Se usa una sola resolución; los cambios posteriores de DNS quedan fuera de la conexión actual. |
| `attachment_redirect_denied` | Solicita una referencia al destino final que responda directamente. |
| `attachment_expired`, `attachment_refresh_required` | `410` indica caducidad; `401`, `403` y `404` requieren revisar acceso o renovar la referencia. Un reinicio también puede requerir renovación. |
| `attachment_tls_failed`, `attachment_connection_failed`, `attachment_timeout`, `download_failed`, `attachment_encoding` | Comprueba el origen y renueva la referencia si el trabajo está en `awaiting_file`. Un `206` o un `Content-Range` se rechaza como descarga incompleta. |
| `download_truncated`, `file_too_large`, `file_size_mismatch`, `checksum_mismatch` | Usa los conteos de `diagnostic` para distinguir transferencia interrumpida, límite efectivo y discrepancia de bytes o de SHA-256. |
| `unsupported_mime`, `mime_mismatch`, `unsupported_format` | Comprueba que coincidan el tipo y la extensión. Presenta un libro admitido o un ZIP con un solo EPUB o PDF. |
| `invalid_zip`, `zip_no_supported_book`, `zip_multiple_books` | Comprueba la estructura del ZIP o presenta los EPUB y PDF por separado. `library_import_batch` devuelve un trabajo por archivo. |
| `invalid_epub`, `active_epub_content`, `decompression_limit_exceeded`, `invalid_document` | Consulta la fase de admisión. Se admiten declaraciones estándar de EPUB 2 sin acceder a DTD externas y la ofuscación declarada de fuentes compatible con IDPF. Un callback local vacío con un único propósito reconocible se puede retirar de la copia de trabajo, conservando el original. Los archivos que siguen fuera de la política se aíslan. |
| `storage_quota_exceeded` | Revisa la capacidad del volumen. En `awaiting_file`, renueva la referencia o repite el último paso binario tras liberar espacio. |
| `transfer_quota`, `transfer_busy` | Espera a que se liberen reservas o ventana de cuota. |

Un rechazo anterior a la reserva permite reutilizar la clave. Para un trabajo `awaiting_file`, repite la operación con la misma `idempotency_key`, la misma credencial y las mismas opciones, y presenta una URL nueva para el mismo `file_id`. También puedes cambiar el `file_id` cuando el trabajo ya se reservó con el mismo tamaño y SHA-256 declarados. La reserva dura 15 minutos. Si el trabajo ya alcanzó un efecto externo o un resultado incierto, consulta primero el catálogo y las entregas. Revisa [los estados y la reversión](runbook.md#revertir-la-actualización-del-mcp).

### Reparar o recuperar un EPUB

La admisión aplica las reparaciones conocidas antes de importar. Puede corregir el empaquetado del `mimetype`, reconstruir `container.xml` cuando el ZIP contiene un único OPF válido, normalizar entidades XHTML estándar a referencias numéricas y retirar un callback local vacío. Se vuelve a validar el resultado completo y se conserva el EPUB original. El trabajo devuelve `repairs` con las correcciones que aplicó. La admisión mantiene la cuarentena ante firmas que habría que modificar, contenido activo, archivos cifrados fuera de la ofuscación de fuentes admitida, recursos ambiguos y límites de seguridad superados.

Para un EPUB de una subida propia que quedó guardado en cuarentena, llama a `library_manage_job` con `action=revalidate_import` y el `job_id` original. La misma opción está en **Actividad**. El nuevo trabajo enlaza el anterior en `recovery_of`, comprueba el SHA-256 custodiado y pasa por la admisión y deduplicación normales con `delivery=none`. Consultar o repetir la acción devuelve el mismo trabajo para esa revisión del validador. El resultado histórico queda disponible para identificar qué provocó la cuarentena. Si la nueva validación también lo aísla, consulta el diagnóstico antes de presentar otra edición.

En ChatGPT, la instrucción de aceptación es **«Incorpora este adjunto a mi biblioteca, conserva el original y envíalo al Kindle verificado [etiqueta]»**. El agente debe usar la referencia entregada por el cliente, buscar posibles coincidencias, resolver el ID de la biblioteca y el dispositivo y consultar el trabajo y las entregas. `delivery=rules` aplica reglas autorizadas. `delivery=device` selecciona un destino y sustituye las reglas para esa importación. Con `delivery=none`, el EPUB puede llegar a `ready` con avisos de portada o índice si CWA conserva su edición. Para una transferencia de PDF con `delivery=none`, el estado `ready` exige comprobar el SHA-256 del PDF disponible en CWA. `review=true` detiene el trabajo después de la admisión. La aceptación SMTP significa que el servidor de correo aceptó el mensaje. La confirmación de recepción es un estado independiente.

### Configurar Intelligence Layer para adjuntos

1. Asigna el conector `books-hub` al grupo privado con la credencial prevista. Conserva la política de grupos y habilita `library:import` para importar y `library:edit` para portadas. Recarga la conexión upstream de MCPHub cuando cambie el listado de herramientas de Books Hub.
2. Fija `library_import_file`, `library_import_batch` y `library_update_cover` en la entrada `books-hub` del grupo (`pinnedTools`). Usa la ruta de ese grupo en la conexión de ChatGPT, por ejemplo `https://gateway.example.org/mcp/$smart/biblioteca-privada`. `library_import_from_url` se descubre por el ejecutor ordinario. Las herramientas de archivo fijadas tienen su propio descriptor, sus argumentos de archivo de primer nivel y sus anotaciones de escritura. [Herramientas fijadas en MCPHub 1.4.3](https://github.com/samanhappy/mcphub/blob/v1.4.3/docs/features/smart-routing.mdx#pinned-tools).
3. Mantén `activityLog.storeToolPayload=false` o una regla equivalente de supresión de payloads para esas invocaciones. Comprueba que ni el enlace firmado ni los bytes aparezcan en registros, resultados, trazas o solicitudes de aprobación. La autenticación del cliente ante el gateway y el Bearer de Books Hub permanecen en sus respectivos servicios.
4. Vuelve a conectar el cliente para actualizar su catálogo. Comprueba en `tools/list` que el nombre cualificado de cada herramienta conserva su `inputSchema` y `_meta["openai/fileParams"]`. Adjunta el archivo por el mecanismo normal de ChatGPT e invoca la herramienta de archivo publicada directamente. Comprueba que el cliente inyecta la referencia, que Books Hub descarga los bytes, que el trabajo llega a `ready` y que la entrega llega al estado verificable correspondiente. Usa `library_job_status` para recuperar el trabajo y las entregas asociadas.

La ruta usada por el cliente debe publicar el descriptor nativo en `tools/list`. El ejecutor genérico admite `toolName` y `arguments` cuando el cliente ya dispone de una referencia autorizada. Para un archivo local, invoca directamente la herramienta nativa expuesta por Intelligence Layer para que el cliente prepare la referencia. [Contrato oficial de adjuntos](https://developers.openai.com/plugins/reference#define-file-inputs).

Para migrar, registra `books-hub` en un grupo privado con la credencial compartida o individual prevista y usa el endpoint HTTPS de Books Hub. El relay anterior conserva su límite de lectura durante la migración. Comprueba el ejecutor devuelto por `describe_tool`, permisos efectivos y denegación desde otro grupo. Ejecuta las pruebas con dos credenciales y archivos sintéticos antes de retirar la ficha de lectura anterior. Las conexiones adicionales, si se necesitan, deben apuntar al mismo servidor `/mcp` con diferentes credenciales. Sigue el [despliegue](infra.md) y el [registro de aceptación](acceptance.md).

## Transporte binario privado

Un cliente con acceso autorizado a los bytes del archivo, como un proceso de Codex con un archivo local disponible, puede usar este protocolo sin pedir al modelo que codifique datos.

1. Llama a `library_upload_begin` con `library_id`, `filename`, `size`, `sha256` y `idempotency_key`. Recibirás `transfer_path`, `max_chunk_bytes`, `max_file_bytes`, `expires` y `job_id`.
2. Desde el proceso cliente, usa `GET` en la ruta relativa del mismo bridge HTTPS para recuperar el `offset` confirmado. Usa `PATCH` con la misma cabecera `Authorization: Bearer …`, `Content-Type: application/octet-stream`, `Content-Length` exacto y `Upload-Offset` igual al desplazamiento en bytes. El límite por fragmento es 4 MiB. Si se pierde una respuesta, vuelve a leer el desplazamiento. Un fragmento repetido solo se acepta si los bytes coinciden con los almacenados.
3. El último fragmento verifica el tamaño y el hash y encola el archivo. Si se perdió el proceso después de escribir todos los bytes, un `PATCH` vacío en el desplazamiento final intenta completar la admisión de nuevo. Si hay `checksum_mismatch`, la parte temporal se elimina y puedes reiniciar por el desplazamiento cero con la misma reserva aún vigente. Cada reserva expira a los 15 minutos. El puente conserva hasta cuatro transferencias abiertas por perfil y aplica una cuota por 24 horas.
4. Consulta `library_job_status`. `ready` incluye `book_id` y las entregas asociadas. `review`, `quarantined`, `uncertain` y `failed` incluyen el motivo. Si un efecto remoto es incierto, consulta primero el estado y concilia desde el canal de operación. La descarga mediante `library_download_book` devuelve otra ruta relativa, que exige la misma autorización al abrirla.

Las rutas para bytes están disponibles en el origen HTTPS MCP con la misma credencial que hizo la reserva o tiene permiso de descarga. La prueba ChatGPT → Intelligence Layer debe utilizar las referencias del host u otro mecanismo de transporte autorizado a través de ese gateway. El transporte binario prueba la vía de clientes con acceso a bytes y no sustituye esa aceptación.

## Envío directo a Kindle

Con el modo propietario y una sesión de Send to Kindle vinculada, llama a `library_send_to_kindle` con `book_id`, `idempotency_key` y `delivery_method="direct"`. `format` permite `epub` o `pdf`. La cuenta vinculada recibe una única solicitud de archivado para sus dispositivos Kindle compatibles. El límite local del transporte es 100.000.000 bytes. El servicio de Amazon puede aplicar condiciones adicionales.

Consulta `library_job_status`. `direct_accepted` indica que Amazon devolvió un identificador de aceptación. Verifica el archivo en la biblioteca de Amazon antes de registrar su referencia de inventario. `uncertain` bloquea una segunda entrega automática de la misma edición a la cuenta. Las credenciales con destinos limitados conservan su restricción. [Configuración del propietario](books-hub-kindle.md#envío-directo-http).

## Preparar el envío web a Kindle

Con los permisos `library:download` y `kindle:send`, llama a `library_download_book` con el `book_id` privado, `format=epub` o `format=pdf` y `kindle_web=true`. Books Hub devuelve la ruta autenticada de descarga y la página oficial de Amazon.es. Descarga el archivo, súbelo con la sesión de Amazon y activa **Añadir a mi biblioteca**. El resultado `manual_action` indica que queda pendiente ese paso. Registra una observación de inventario cuando veas el documento archivado. El portal admite hasta 200 MB por archivo. El tamaño admitido al importar a Books Hub y el límite de correo son independientes. [Ayuda oficial de Send to Kindle](https://digprjsurvey.amazon.co.uk/csad/help/node/G5WYD9SAF7PGXRNA).

### Libros ilustrados y archivos ZIP exteriores

Las transferencias MCP y su validación usan archivos temporales privados. Una reparación EPUB puede generar una copia de trabajo adicional. Antes de activar 100 MB, ensaya CWA con archivos sintéticos grandes y comprueba el espacio de temporales, originales, staging y catálogo. El formulario del catálogo tiene su propio límite de transporte de 64 MiB por solicitud en el proxy. ChatGPT también puede rechazar un archivo antes de entregar la referencia. Para estos casos, una referencia HTTPS autorizada o un cliente binario siguen sujetos al límite efectivo de Books Hub. El máximo de 200 MB de Amazon corresponde a Send to Kindle para Web.

En MCP puedes presentar un archivo con nombre terminado en `.zip` que contenga un solo EPUB o PDF. El trabajo devuelve `archive_sha256` para el ZIP recibido y `sha256` para el libro original que conserva. El ZIP admite hasta 64 entradas, cuatro componentes por ruta y un tamaño expandido acumulado de hasta `MAX_BYTES`. Se rechazan rutas ambiguas, enlaces, cifrado, compresión no admitida y ZIP anidados. Los auxiliares reconocidos, como imágenes o metadatos, quedan fuera de CWA. Para conservar un estado verificable por libro, presenta los libros por separado con `library_import_batch` si hay varios en el mismo ZIP.
