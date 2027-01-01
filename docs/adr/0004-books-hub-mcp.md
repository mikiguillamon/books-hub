# ADR 0004 · Books Hub MCP y adjuntos privados

## Decisión

El bridge registra un solo servidor `books-hub` en `/mcp`. Todas las operaciones se resuelven bajo la credencial de la conexión y la sesión CWA del perfil configurado. Una credencial personal, compartida o de servicio añade permisos y puede acotar bibliotecas y dispositivos. CWA conserva la escritura de Calibre y el bridge conserva un único trabajador de efectos y de correo. El relay externo sigue siendo de lectura y el catálogo sigue siendo un origen separado. Este contrato sustituye la separación de conexiones por alcance descrita originalmente en [ADR 0001](0001-library.md) para el futuro conector privado general.

El adjunto nativo utiliza el [descriptor de archivos de ChatGPT](https://developers.openai.com/plugins/reference#define-file-inputs). El bridge guarda la referencia firmada en memoria para su descarga dentro de un trabajo persistente. El reinicio recupera el trabajo y exige volver a presentar una referencia al mismo adjunto. La alternativa para clientes con acceso a bytes utiliza un protocolo binario privado con reanudación, tamaño y SHA-256. Las dos entradas pasan por la misma admisión, custodia, comprobación de duplicados e importación.

## Intervención del gateway

La herramienta de adjuntos descubierta en otro conector describe un argumento de archivo. La ruta Smart Routing auditada publica ejecutores genéricos con `toolName` y `arguments`. Un esquema descubierto durante la conversación llega después de que ChatGPT haya recibido las definiciones de herramientas. Mantener `openai/fileParams` solo en el texto de `describe_tool` no permite que el host inyecte el archivo.

La intervención acotada para staging es proyectar al host únicamente las herramientas de adjuntos autorizadas de la ficha `books-hub`, con su esquema y `_meta["openai/fileParams"]`. Los alias seguirán el patrón de nombres del gateway. Su ejecución debe pasar por la misma resolución de grupo, credencial, autorización y clasificación del catálogo nativo. `search_tools` y `describe_tool` deben seguir encontrando el mismo nombre y devolver la ruta aplicable. La alternativa, si la ficha nativa ya conserva esa metadata en el modo elegido y aplica los mismos controles, es habilitarla en un grupo aislado y comprobarlo sin alterar el runtime del gateway.

Los nombres y rutas reales de descarga se obtienen mediante una prueba privada con un archivo sintético. Se verifica la inyección de la referencia sin intervención del modelo, la falta de acceso desde otros grupos, el rechazo de una credencial revocada y la ausencia de referencias o bytes en trazas, cachés y recibos. Los ensayos locales de Books Hub aportan el contrato de destino. La modificación y la validación del cliente y el gateway pertenecen a su proyecto, con staging separado.

## Consecuencias

Una operación larga devuelve un ID persistente. El trabajador coteja permisos efectivos antes de cada efecto y conserva los estados inciertos. El ledger v2 admite los estados y resultados nuevos sin alterar tablas. Una vuelta a un bridge anterior necesita drenar o retener los trabajos nuevos y conservar un respaldo coordinado. El [runbook](../runbook.md) define las comprobaciones.

La aceptación de producción depende de la transferencia real ChatGPT → Intelligence Layer → Books Hub, con credenciales individual y compartida. Durante la comprobación sigue activo el conector de lectura anterior.
