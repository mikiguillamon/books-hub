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

## Adjuntos de ChatGPT

`library_import_file` y `library_update_cover` anuncian `_meta["openai/fileParams"]` para el campo `file`. `library_import_batch` lo anuncia para un máximo de cuatro `files`. El cliente proporciona `file_id` y `download_url` y puede incluir `mime_type` y `file_name`. Si el cliente dispone de tamaño o SHA-256 por un canal de confianza, pásalos a `library_import_file`. Books Hub calcula SHA-256 con los bytes recibidos y compara los campos declarados cuando están presentes. Un EPUB válido conserva sus bytes originales, pasa la admisión estructural y CWA lo recibe como EPUB. Una portada de catálogo admite PNG de hasta 5 MiB. Cambiarla en el catálogo no edita la portada embebida de un EPUB ya existente. [Contrato oficial de adjuntos](https://developers.openai.com/plugins/reference#define-file-inputs).

El operador configura `MCP_ATTACHMENT_HOSTS` con nombres DNS **exactos**, separados por comas. Deben corresponder a orígenes autorizados observados durante la prueba del cliente. El valor vacío deshabilita la importación por referencia. El bridge hace un GET HTTPS con DNS fijado a una dirección pública, sin encabezados de autenticación reenviados, sin redirecciones y con límites de tiempo y tamaño. La URL se mantiene en memoria hasta que el trabajador la toma. Un reinicio o un enlace caducado requiere una referencia fresca al mismo archivo y la misma `idempotency_key`. `library_import_from_url` utiliza la misma lista y exige tamaño y SHA-256 declarados. Los resultados incluyen hashes y estados, nunca la URL de origen.

En ChatGPT, la instrucción de aceptación es **«Incorpora este adjunto a mi biblioteca, conserva el original y envíalo al Kindle verificado [etiqueta]»**. El agente debe usar la referencia entregada por el cliente, buscar posibles coincidencias, resolver el ID de la biblioteca y el dispositivo y consultar el trabajo y las entregas. `delivery=rules` aplica reglas autorizadas. `delivery=device` selecciona un destino y sustituye las reglas para esa importación. `delivery=none` solo incorpora a la biblioteca. `review=true` detiene el trabajo después de la admisión. La aceptación SMTP significa que el servidor de correo aceptó el mensaje. La confirmación de recepción es un estado independiente.

### Estado de la integración con Intelligence Layer

La auditoría verificó `search_tools → describe_tool → call_read_tool` para `books-personal-read`. El catálogo genérico devolvió siete operaciones y se ejecutó `library_list`. También descubrió una herramienta de otro conector que declara aceptar un adjunto. El esquema de ejecución genérico de JFF tiene `toolName` y `arguments` y su descripción de esa operación no transmite `openai/fileParams`. El éxito de una llamada con una referencia sintética no acredita inyección nativa desde ChatGPT. La conexión unificada requiere una prueba con el consumidor efectivo del descriptor y un adjunto real.

La intervención en el proyecto del gateway debe conservar metadata de entrada, validar argumentos del destino elegido y pasar la referencia desde el host MCP sin hacerla visible al modelo ni persistirla en logs, cachés, trazas o solicitudes de aprobación. Una ruta nativa que publique exactamente el descriptor al cliente es una opción si mantiene los mismos controles de grupo, credenciales y Smart Routing. La alternativa genérica requiere una capacidad equivalente para adjuntos con validación en el gateway. Hay que verificar también que el dominio real de descarga y su comportamiento HTTPS coincidan con lo que admite Books Hub.

Para migrar, registra `books-hub` en un grupo privado con la credencial compartida o individual prevista y usa el endpoint HTTPS de Books Hub. El relay anterior conserva su límite de lectura durante la migración. Comprueba el ejecutor devuelto por `describe_tool`, permisos efectivos y denegación desde otro grupo. Ejecuta las pruebas con dos credenciales y archivos sintéticos antes de retirar la ficha de lectura anterior. Las conexiones adicionales, si se necesitan, deben apuntar al mismo servidor `/mcp` con diferentes credenciales. Sigue el [despliegue](infra.md) y el [registro de aceptación](acceptance.md).

## Transporte binario privado

Un cliente con acceso autorizado a los bytes del archivo, como un proceso de Codex con un archivo local disponible, puede usar este protocolo sin pedir al modelo que codifique datos.

1. Llama a `library_upload_begin` con `library_id`, `filename`, `size`, `sha256` y `idempotency_key`. Recibirás `transfer_path`, `max_chunk_bytes`, `expires` y `job_id`. El límite total es `MAX_BYTES`.
2. Desde el proceso cliente, usa `GET` en la ruta relativa del mismo bridge HTTPS para recuperar el `offset` confirmado. Usa `PATCH` con la misma cabecera `Authorization: Bearer …`, `Content-Type: application/octet-stream`, `Content-Length` exacto y `Upload-Offset` igual al desplazamiento en bytes. El límite por fragmento es 4 MiB. Si se pierde una respuesta, vuelve a leer el desplazamiento. Un fragmento repetido solo se acepta si los bytes coinciden con los almacenados.
3. El último fragmento verifica el tamaño y el hash y encola el archivo. Si se perdió el proceso después de escribir todos los bytes, un `PATCH` vacío en el desplazamiento final intenta completar la admisión de nuevo. Si hay `checksum_mismatch`, la parte temporal se elimina y puedes reiniciar por el desplazamiento cero con la misma reserva aún vigente. Cada reserva expira a los 15 minutos. El puente conserva hasta cuatro transferencias abiertas por perfil y aplica una cuota por 24 horas.
4. Consulta `library_job_status`. `ready` incluye `book_id` y las entregas asociadas. `review`, `quarantined`, `uncertain` y `failed` incluyen el motivo. Si un efecto remoto es incierto, consulta primero el estado y concilia desde el canal de operación. La descarga mediante `library_download_book` devuelve otra ruta relativa, que exige la misma autorización al abrirla.

Las rutas para bytes están disponibles en el origen HTTPS MCP con la misma credencial que hizo la reserva o tiene permiso de descarga. La prueba ChatGPT → Intelligence Layer debe utilizar las referencias del host u otro mecanismo de transporte autorizado a través de ese gateway. El transporte binario prueba la vía de clientes con acceso a bytes y no sustituye esa aceptación.
