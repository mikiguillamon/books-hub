# ADR 0004 · Books Hub MCP y adjuntos privados

## Decisión

El bridge registra un solo servidor `books-hub` en `/mcp`. Todas las operaciones se resuelven bajo la credencial de la conexión y la sesión CWA del perfil configurado. Una credencial personal, compartida o de servicio añade permisos y puede acotar bibliotecas y dispositivos. CWA conserva la escritura de Calibre y el bridge conserva un único trabajador de efectos y de correo. La entrada HTTPS de Coolify admite las credenciales expresamente habilitadas para ese origen. El catálogo conserva su propio origen. En la variante de transición, el relay anterior solo ofrece lectura. Este contrato sustituye la separación de conexiones por alcance descrita originalmente en [ADR 0001](0001-library.md).

El adjunto nativo utiliza el [descriptor de archivos de ChatGPT](https://developers.openai.com/plugins/reference#define-file-inputs). El bridge guarda la referencia firmada en memoria para su descarga dentro de un trabajo persistente. El reinicio recupera el trabajo y exige volver a presentar una referencia al mismo adjunto. La alternativa para clientes con acceso a bytes utiliza un protocolo binario privado con reanudación, tamaño y SHA-256. Las dos entradas pasan por la misma admisión, custodia, comprobación de duplicados e importación.


La autorización MCP decide qué operaciones y destinos puede usar la credencial. La política de salida verifica cada referencia por separado. Public HTTPS es el modo predeterminado de un ledger nuevo. Se conservan los ajustes restrictivos heredados y se ofrecen modos explícitos `allowlist` y `disabled`. El bridge resuelve el nombre una sola vez, comprueba todas las respuestas y conecta a una IP pública fijada con TLS verificado. Se rechazan redirecciones. Las redes privadas siguen fuera del alcance de esta descarga. [Política de salida](../mcp.md#política-de-orígenes).

## Intervención del gateway

La herramienta de adjuntos descubierta en otro conector describe un argumento de archivo. La ruta Smart Routing auditada publica ejecutores genéricos con `toolName` y `arguments`. Un esquema descubierto durante la conversación llega después de que ChatGPT haya recibido las definiciones de herramientas. Mantener `openai/fileParams` solo en el texto de `describe_tool` no permite que el host inyecte el archivo.

MCPHub 1.4.3 proyecta los descriptores de las herramientas fijadas de cada grupo en `/mcp/$smart/{grupo}`. Se fijan `library_import_file`, `library_import_batch` y `library_update_cover` dentro de la entrada existente. Sus nombres cualificados y sus esquemas pasan por la proyección nativa del grupo, que conserva `openai/fileParams`. La ejecución directa aplica los controles de grupo y utiliza la credencial upstream ya configurada. La prueba de contrato del gateway comprobó el descriptor y el reenvío del argumento de archivo con un upstream simulado. [Herramientas fijadas en MCPHub 1.4.3](https://github.com/samanhappy/mcphub/blob/v1.4.3/docs/features/smart-routing.mdx#pinned-tools).

Para ofrecer adjuntos desde la ruta global del gateway habría que añadir allí una proyección selectiva que resuelva la pertenencia y permisos del grupo en `tools/list` y vuelva a comprobarlos al invocar la herramienta por su nombre. Esa política debe conservar un nombre inequívoco, el esquema, `openai/fileParams`, las anotaciones, el ejecutor y la credencial del destino. Los ejecutores genéricos pueden continuar para las demás herramientas.

La prueba con ChatGPT debe comprobar el origen de descarga, la inyección de la referencia sin intervención del modelo, el rechazo desde otro grupo o una credencial revocada y la ausencia de referencias o bytes en trazas, cachés y recibos. Los ensayos locales de Books Hub aportan el contrato de destino. La validación del cliente y de una modificación del gateway pertenecen a su proyecto.

## Consecuencias

Una operación larga devuelve un ID persistente. El trabajador coteja permisos efectivos antes de cada efecto y conserva los estados inciertos. El ledger v2 admite los estados y resultados nuevos sin alterar tablas. Una vuelta a un bridge anterior necesita drenar o retener los trabajos nuevos y conservar un respaldo coordinado. El [runbook](../runbook.md) define las comprobaciones.

La aceptación del flujo de adjuntos depende de la transferencia real ChatGPT → Intelligence Layer → Books Hub, con credenciales individual y compartida, y de verificar la entrega solicitada. La migración del perímetro y el descubrimiento ordinario se comprueban por separado en el [informe de aceptación](../acceptance.md).
