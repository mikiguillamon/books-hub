# Informe de aceptación · 2 de enero de 2027

## Envío directo a Kindle

El adaptador del trabajador admite envío HTTP de EPUB y PDF con `stkclient` 0.3.0. Las pruebas sintéticas cubren custodia cifrada, vinculación de la cuenta, credenciales acotadas, reanudación, deduplicación, preflight y efectos inciertos. El alta y la lectura en dispositivos requieren una prueba con la cuenta del propietario. [Guía del propietario](books-hub-kindle.md#envío-directo-http).

La regresión del alta comprueba que el panel autenticado genera un enlace externo sin redirigir el formulario, y que una dirección de retorno válida llega al proceso que conserva la solicitud de inicio de sesión. Distingue la caducidad, los rechazos HTTP, las respuestas incompletas de intercambio y registro y un fallo del proceso local. Usa valores sintéticos y comprueba la custodia tras una conexión simulada.

## Importación MCP de archivos grandes y ZIP de un libro

En Lima, con CWA real y una credencial sintética, una subida binaria de un EPUB ilustrado de 95.609.017 bytes y otra de un PDF de 100.000.000 bytes llegaron a `ready`. Ambos libros aparecieron en el catálogo, con `delivery=none` y la misma referencia al repetir la clave. En la primera prueba, CWA recomprimió un EPUB sintético de píxeles uniformes y la copia superó el umbral de expansión del validador. Se mantuvo ese control y se repitió el ensayo con imágenes sintéticas de baja compresibilidad.

Pasaron la pila `make live`, las pruebas del formulario y la comprobación cifrada con restic real y Docker simulado. Las pruebas del puente cubren importación del libro directo y dentro de un ZIP, deduplicación, múltiples miembros, límites y reanudación a 100 MB. El límite del cliente ChatGPT se verifica por separado. [Plan y criterios pendientes](plan-importacion-kindle.md).

## Recuperación de EPUB y envío web asistido

La regresión usa un EPUB sintético en el que falta `container.xml` y hay entidades XHTML estándar sin declaración. Verifica una copia reparada, el original intacto, la preservación de texto y recursos ajenos a la reparación, y el rechazo de paquetes ambiguos o firmados. Otra prueba reproduce un trabajo de cuarentena histórico, vuelve a validar tras reabrir el ledger y comprueba una sola importación en CWA sin envío. La preparación web de Kindle usa la descarga privada existente y devuelve un paso manual a la página oficial de Amazon. [Contrato y recuperación](mcp.md#reparar-o-recuperar-un-epub) · [Opción web](mcp.md#preparar-el-envío-web-a-kindle).

## Diagnóstico MCP y compatibilidad EPUB

Las pruebas nuevas reproducen la recepción de un EPUB con declaraciones XHTML 1.1 y NCX, una copia de lectura que retira un callback vacío aislado, fuentes IDPF con descriptor válido, entidades desconocidas, contenido activo y límites de descompresión. Las pruebas de contrato consultan el resultado final, verifican los bytes custodiados y aplican etiquetas tras la importación sin entrega. También comparan el límite anunciado con el efectivo para adjunto, lote, URL y subida binaria. La prueba mediante ChatGPT conserva como criterio que el adjunto se acepte en el cliente, el trabajo llegue a `ready` y el libro esté disponible en el catálogo. [Contrato y recuperación](mcp.md#diagnóstico-y-recuperación).

## Subida desde Calibre-Web Automated

| Control | Evidencia y alcance |
| --- | --- |
| Formulario y permisos | En Docker sobre Lima, la API del formulario nativo aceptó un FB2 sintético, lo pasó al mismo trabajador y mostró el estado de importación mediante el ledger. CWA convirtió el libro a EPUB y lo sirvió al lector autorizado. Las pruebas rechazaron CSRF inválido, sesiones ajenas y bibliotecas ajenas. |
| Recuperación y envío | La prueba del ledger conservó la subida al reabrirlo y detectó una repetición. El flujo existente conservó admisión, custodia, comprobación de duplicados, reglas y envío al buzón simulado. La recepción física requiere una prueba con el Kindle. |
| Fuentes externas | `DISCOVERY_PROVIDER` vacío deshabilita la búsqueda externa y las adquisiciones nuevas tanto en el panel como en MCP. La configuración de desarrollo conserva la carpeta sintética para comprobar el contrato. Z-Library sigue pendiente de acceso automatizado autorizado. [Inventario](provider-inventory.md#z-library). |
| Controles | Pasaron 395 pruebas de Python, ocho de Node, Ruff, las variantes de Compose, `make dev live` con origen reservado, la prueba de restic y los umbrales de siete SBOM. La copia cifrada se ensayó con restic real y Docker simulado. [Resumen del análisis](scan-summary.json). |

## Búsqueda nativa en CWA

La imagen de CWA 5.0.0 de desarrollo se probó en un contenedor desechable aislado, con una única fuente Library API v1 simulada en loopback. La ruta `/search/sources` respondió con la aplicación de CWA. La API nativa mostró una sola fuente, devolvió un resultado EPUB y aceptó la solicitud con CSRF de un lector autorizado. La fuente recibió el nombre del lector y el identificador de la petición. Una cuenta sin permiso de subida no pudo buscar en la fuente.

El ensayo termina en la solicitud. Quedan pendientes el conector de Z-Library, la admisión de un EPUB por la ruta nativa, el aislamiento de la importación y el envío real. La sincronización con el dispositivo se verificará por separado. [Contrato y límites de la búsqueda nativa](upstream-cwa.md#búsqueda-nativa-de-fuentes) · [Sincronización de lectura](kindle-onboarding.md#sincronización-de-lectura-y-colecciones).

## Búsqueda directa e importación con destino Kindle

| Control | Evidencia y alcance |
| --- | --- |
| Panel de lector | La búsqueda conserva la sesión del catálogo y muestra los resultados en el mismo panel. Si la única fuente activa admite descargas, ofrece EPUB importables por defecto. Las pruebas cubren ausencia de fuentes, arranque de búsqueda, resultados escapados, cancelación, paginación, acceso entre lectores y selección sin ISBN. |
| Contrato MCP | Las pruebas con catálogos sintéticos comprueban que una consulta acotada contacta solo con la fuente solicitada. La selección de un EPUB se prueba con importación sola o con destino verificado, credencial de lectura, permisos insuficientes, biblioteca y dispositivo fuera de alcance, revocación y reutilización de la clave tras una solicitud repetida. El reinicio con un trabajo en descarga conserva una sola importación y una sola entrega. |
| Controles locales | Pasaron `make lint test` con 394 pruebas de Python, ocho pruebas de Node y la restauración de `make backup-check` con restic real y Docker simulado. Las pruebas de Compose incluyeron las variantes con túnel. |
| Docker en Lima | `make dev live` pasó con `BOOKS_ORIGIN=https://books.example.invalid`. Se verificaron CWA, la sesión del catálogo, el proxy MCP de lectura, el contrato HTTP, los libros sintéticos, la recuperación y el correo en memoria. El análisis ARM64 produjo siete SBOM y respetó los umbrales de bloqueo. [Resumen del análisis](scan-summary.json). |

Quedan pendientes la validación del contrato y de la cobertura real de Z-Library, la conexión con esa fuente, el despliegue y la recepción física. [Inventario de fuentes](provider-inventory.md#z-library) · [Contrato MCP](mcp.md#buscar-e-importar-desde-una-fuente).

## Descarga de archivos MCP por HTTPS público

El fallo anterior `attachment_source_denied` se reproduce con un EPUB sintético enviado por la herramienta nativa de Intelligence Layer a la revisión `1113304`. Se produce al validar el origen y la forma de la URL antes de reservar un trabajo. Los registros de esa revisión no conservan la condición concreta ni el nombre de la referencia. La consulta del catálogo y los trabajos visibles se hace por la credencial de la conexión.

| Control | Evidencia y alcance |
| --- | --- |
| Política y migración | Pruebas de HTTPS público sin lista, allowlist exacta, desactivación, alta de ledger nuevo, reapertura de un ledger heredado y subida binaria con la descarga desactivada. La configuración previa queda disponible para revertir. |
| Seguridad de salida | Pruebas con DNS y transporte simulados de respuesta mixta IPv4/IPv6, direcciones privadas, reservadas y de metadatos de infraestructura, fijación de IP, `Host`, SNI, redirecciones, certificados, límites y limpieza. Se comprueba que la firma no se escribe en registros. |
| Admisión y recuperación | Pruebas de lote, URL HTTPS, EPUB y PDF sintéticos, tamaño, SHA-256, Unicode, caducidad, rotación de referencias, aislamiento y revocación. En Lima se verificó la admisión en CWA y la entrega al buzón simulado. |
| Controles de la revisión | Pasaron 391 pruebas de Python, ocho de Node, `make lint`, `make live` en Lima y `make backup-check` con restic y Docker simulado. El análisis en Lima produjo siete SBOM y respetó los umbrales de bloqueo. Se ensayó la reapertura del ledger sintético en la revisión anterior y tras volver al candidato. |
| Aceptación desde cliente real | Una llamada que devuelve `job_id` solo acredita la reserva. Consulta el trabajo hasta verificar SHA-256 y admisión. Para una entrega, conserva el identificador de envío y su estado por separado. La recepción física requiere comprobar el dispositivo. |

Consulta la [política y recuperación MCP](mcp.md#política-de-orígenes), los [controles de salida](security.md#archivos-y-persistencia) y el [procedimiento de reversión](runbook.md#revertir-la-política-de-orígenes).

## Books Hub MCP

**Estado de esta actualización** · MCP unificado en producción con HTTPS de Coolify. El flujo ChatGPT → Intelligence Layer → Books Hub → Kindle sigue pendiente de aceptación con un adjunto real del cliente.

| Control | Evidencia y alcance |
| --- | --- |
| Producción auditada | Coolify desplegó la revisión `1113304` con `compose.https.yaml` y alcanzó el estado sano. Las sondas externas comprobaron TLS, 200 en el catálogo, 401 sin credencial en MCP, 404 en el panel y métricas del origen MCP y 403 en el panel anónimo del catálogo. Se retiraron el túnel dedicado, sus dos CNAME, su aplicación de Access y las variables de token correspondientes. |
| Intelligence Layer | La sesión habitual descubrió las 30 herramientas iniciales y ejecutó `library_list`. Tras habilitar el origen exacto de adjuntos y recargar la conexión, conservó las 30 y descubrió otras cuatro. `describe_tool` confirmó las cuatro como escrituras. La invocación por referencia rechazó un origen sintético no permitido con `attachment_source_denied`. El grupo privado conserva las herramientas de adjuntos fijadas y el conector previo ya no está activo. El esquema genérico de Smart Routing sigue sin declarar campos nativos de archivo. [Configuración del grupo](mcp.md#configurar-intelligence-layer-para-adjuntos). |
| Contrato de la ruta de grupo | Pasaron 36 pruebas del código MCPHub 1.4.3. La prueba de adjunto añadió un descriptor sintético con `openai/fileParams` y comprobó que la ruta de grupo devuelve el esquema y los metadatos completos y reenvía intacto el argumento de archivo al servidor simulado. Las pruebas también comprobaron que la ruta global no muestra herramientas fijadas y que una selección de grupo denegada impide la llamada. |
| Contrato y permisos | Un servidor `books-hub`, una ruta `/mcp`, 36 herramientas según permisos y configuración. Las claves antiguas conservan los contratos de lectura y escritura. Las pruebas ejercitan cuentas distintas, permisos por recurso, credenciales individual y compartida, alta administrativa explícita, revocación, borrados que requieren aprobación, pausa y reactivación de proveedores y reenvíos explícitos sujetos al estado SMTP. |
| Adjuntos en la pila de pruebas | CWA real en Lima. Un EPUB sintético de más de 4 MB se importó por referencia de un origen simulado con una credencial individual y se envió a un buzón de memoria. Una credencial compartida transmitió el mismo EPUB en dos fragmentos y el ledger detectó el duplicado. EPUBCheck 5.4.0 validó el archivo de ensayo con cero errores y avisos. |
| Archivos y recuperación | La prueba de contrato reanuda un PDF sintético de más de 4 MB tras reabrir el ledger y verifica SHA-256, desplazamiento repetido, aislamiento y caducidad. También cubre origen no permitido, redirección, renovación de URL e interrupción tras guardar todos los fragmentos. CWA en Lima comprobó el corpus EPUB, PDF, DOCX, FB2 y MOBI. El ensayo aislado interrumpió una conversión real y comprobó una sola ficha al recuperarla. |
| Edición y conversión | Pruebas de contrato para PNG de catálogo, metadatos, estantes, descarga, reglas y borrados. El adaptador de conversión usa la ruta de CWA y su estado numérico. Un contrato simulado verificó la reapertura del trabajo durante una conversión sin reenviarla. La validación comprueba contenedor, recursos, orden, portada y presencia de texto en PDF convertido. Todavía se necesita un corpus de OCR, columnas, tablas y cobertura de texto de origen. |
| Perímetro, copias y reversión | La pila Lima comprobó cookies y sesiones de CWA, bloqueo de rutas privadas en el catálogo, relay MCP de lectura y preservación de la sesión por persona. Compose validó las dos variantes con valores sintéticos. Restic real comprobó la restauración cifrada con Docker simulado. El ledger v2 con trabajos terminales y un original sobrevivió a la reapertura con el código anterior y a la vuelta al candidato. Quedan el ensayo de túnel y el rollback completo en staging. |
| Controles de la versión | `make lint test backup-check` pasó Ruff, Compose, 333 pruebas de Python y la copia cifrada. Pasaron ocho pruebas de Node y `make dev live` en Lima. El análisis ARM64 generó siete SBOM. Trivy halló cero bloqueos, cero vulnerabilidades críticas y cero altas con corrección indicada, con las coincidencias altas previas en CWA, Shelfmark y el túnel. [Resumen del análisis](scan-summary.json). |

### Criterios pendientes de cierre

- Conectar una sesión de ChatGPT a la ruta Smart Routing del grupo privado, comprobar que el cliente inyecta la referencia y que la recuperación de los bytes respeta la política de origen. Consultar el resultado de importación y entrega usando una credencial compartida y otra individual. Comprobar la ausencia de referencias firmadas en los registros de esa ejecución.
- Completar la edición de ediciones complejas y la administración operativa. Quedan fuera de este candidato la adición o sustitución segura de formatos en una ficha existente, la fusión de ediciones, la gestión de usuarios y secretos por MCP, el OCR y la validación de cobertura comparada con el original de PDF complejos. Siguen disponibles la selección de fuentes autorizadas, la aceptación técnica de EPUB y el enriquecimiento de ediciones del pipeline existente.
- Ensayar una restauración coordinada en destino. La confirmación física de recepción exige evidencia del dispositivo y autorización de prueba.

Consulta el [contrato MCP](mcp.md), la [decisión de arquitectura](adr/0004-books-hub-mcp.md) y el [procedimiento de reversión](runbook.md#revertir-la-actualización-del-mcp).

### Entrada HTTPS de Coolify

La revisión `8b1107c` pasó CI y se desplegó en Coolify. La variante HTTPS posterior añade un origen para credenciales expresamente habilitadas. En el ensayo sintético pasaron 336 pruebas de Python, ocho pruebas de Node, la pila Lima, la restauración de restic y los controles de siete SBOM. La prueba sobre Nginx denegó claves antiguas y rutas administrativas en el origen MCP y verificó que el relay anterior descarta la cabecera de acceso público enviada por clientes. Consulta la [secuencia de migración](infra.md#mcp-público-por-https).

## Evidencia de federación anterior a esta actualización

**Estado de la federación** · Versión para promoción por CI. Este informe reúne pruebas reproducibles, sin datos de instalaciones privadas. Falta confirmar recepción en equipos físicos. El historial de diciembre se conserva separado para distinguir las pruebas anteriores.

| Control | Evidencia actual y alcance |
| --- | --- |
| Base y regresión | Las 150 pruebas previas pasaron antes del cambio. Con la federación, `make lint test` con restic en PATH pasó Ruff, Compose y 324 pruebas de Python. Ocho pruebas de Node cubren subida, progreso, filtros, paginación, fallos y cancelación. También pasó actionlint. No se usó un navegador ni dispositivos físicos. |
| Selección sin ISBN | El panel importó y entregó una sola copia en memoria al repetir la selección. Se probaron la regla activa, la cuenta única, la exclusión de entrega, las traducciones ambiguas y la conversión simulada de FB2, MOBI y DOCX a EPUB. |
| Gutenberg | Consultas humanas de ejemplo en OPDS y EPUB 3 sin ISBN del espejo de PGLAF. Se validaron *Don Quijote* en castellano y *Alice’s Adventures in Wonderland* en inglés antes y después de importarlos en CWA desechable y sin red. Ambas copias conservaron título, autor, idioma, portada, índice y huella de lectura. Sin correo externo. |
| Aislamiento y saturación | Datos sintéticos en `tests/test_federation.py`. Dieciséis solicitudes concurrentes del mismo resultado crearon una sola reserva de importación. Dos peticiones retenidas en un origen permitieron responder a otro. Se comprobaron revocación, expiración, correos en memoria, tres destinos de dos cuentas, denegación de una tercera cuenta ajena y recuperación desde descarga interrumpida. Es un ensayo de concurrencia acotado, sin medir la capacidad de producción. |
| Admisión y fuentes | Fixtures de OPDS 1 y 2, REST, Gutendex, WebDAV, OAI-PMH, S3 y SigV4, respuestas defectuosas, reintentos, cuota, redirecciones, DNS mixto, cifrado de credenciales, ZIP, XML y CSS. Revisión de portada local, índice y conflictos de idioma e ISBN. EPUBCheck 5.4.0 validó un EPUB sintético enriquecido sin errores ni avisos. Falta validar la interoperabilidad con las instancias privadas que se autoricen. |
| Red pública | [Ensayo manual](provider-inventory.md#ensayo-controlado) con la consulta de ejemplo en Open Library e Internet Archive. Diez resultados de cada fuente. Descarga HTTPS autorizada de la muestra de *Alice’s Adventures in Wonderland*, SHA-256 del original y copia de trabajo, inglés, 13 capítulos, índice y portada sin avisos. Se simuló el permiso de CWA y se detuvo antes de subir. Gutendex agotó 20 y 30 segundos en pruebas separadas. Queda optativo y fuera de CI. |
| Pila real de desarrollo | Lima con origen de pruebas reservado. Se verificaron CWA, lector, aislamiento, conversión, proxy, MCP, Shelfmark y envío en memoria. Una fuente OPDS 2 simulada pasó por el panel privado hasta CWA real y un único adjunto al buzón simulado. Se verificó la misma ficha tras el reempaquetado y se repitió la importación con otra obra sintética para comprobar la huella de lectura antes del envío. Once pruebas de transporte SMTP pasaron al habilitar TCP en loopback. Falta comprobar la recepción por Amazon. |
| Interrupción de Calibre | En dos ejecuciones con el FB2 anterior la sonda no alcanzó a observar el proceso activo. Se amplió el libro sintético de 80 a 200 párrafos por sección manteniendo el umbral de 0,7 s de CPU. Pasaron `make live` y una segunda [interrupción aislada](recovery-test.md). Las dos recuperaron 160 capítulos en una única ficha tras SIGKILL. Los tiempos de recuperación fueron 71,3 y 11,0 s. |
| Estado y recuperación | Migración aditiva v1 → v2, reapertura, copia offline compatible con v1 y regreso a v2 sobre ledger sintético. Rechazo de ledger activo y trabajos sin terminar. Una instantánea de configuración de CWA admitió una escritura posterior en su WAL y excluyó esa escritura de la restauración. Se rechazaron cambios concurrentes durante la instantánea, en el catálogo o en el ledger. `make backup-check` pasó con restic real y Docker simulado. El conjunto Python verificó la recuperación de una credencial sintética del ledger restaurado con la clave correcta y el rechazo con otra clave. No se restauró un bucket real ni se hizo rollback en Coolify. |
| Dependencias | `uv lock --offline` conservó las 68 distribuciones resueltas. `cryptography` pasó a declararse directamente, sin cambiar la versión ya instalada en ejecución. `pip-audit` sobre exportación con hashes no encontró avisos conocidos en las dependencias de ejecución del puente. |
| Imágenes | `scripts/lima-dev.sh scan` generó siete SBOM CycloneDX en ARM64. [Trivy 0.77.0](scan-summary.json) no comunicó vulnerabilidades del puente, críticas ni altas corregibles en el conjunto. Permanecen 94 coincidencias altas en CWA, 52 en Shelfmark y una en el túnel. Sin identificadores altos nuevos. El túnel incluye un [aviso medio de OpenTelemetry](https://github.com/advisories/GHSA-49pp-h3pg-v763) con corrección en 1.48.0. Revisar la próxima imagen estable. El escáner no disponía de fecha de fin de vida para Alpine 3.25 y usó severidades de otros proveedores en algunos avisos. |

**Controles operativos pendientes** · Además de los [controles de entorno](#condiciones-para-publicar), validar iPhone y Mac, las cuotas y permisos de las fuentes elegidas, restauración con custodia separada de `PROVIDER_KEY` y el comportamiento en la arquitectura de destino. Mantener Shelfmark privado con autenticación interna y revisar el [aviso de SSO de la versión siguiente](provider-references.md#alternativas-recientes). Ver [límites funcionales](federation.md#entrega-y-próximos-pasos) y [cambios](../CHANGELOG.md).

## Evidencia histórica del 31 de diciembre de 2026

**Resultado** · Las imágenes ARM64 superan el control de vulnerabilidades. Esta evidencia procede de una instalación aislada con lectores ficticios y no acredita una instalación concreta de producción.

## Evidencia por criterio

| Criterio | Resultado observado | Límite o prueba pendiente |
| --- | --- | --- |
| Ingestión | CWA estable real con seis archivos sintéticos. Seis EPUB de salida y un PDF complejo conservado en la misma ficha. Conservación de originales, título, autor, español, orden, índice, tildes y signos comprobados. El archivo malicioso sintético se aisló sin invocar CWA. | Miniatura WebP comprobada a partir de una portada JPEG y previsualización PDF verificada. Pendiente revisar fidelidad visual y un corpus representativo del propietario. |
| Reparación | EPUBCheck 5.4.0 verificó el EPUB válido y detectó PKG-006 en el defectuoso. El archivo reparado por el servicio pasó con cero errores y avisos. | Reparación propia acotada al empaquetado del mimetype. Otras reparaciones corresponden a CWA o a revisión humana. |
| Privacidad | Dos perfiles reales en CWA con bibliotecas privadas distintas y una compartida. Denegación por ID, búsqueda y descarga, acceso compartido concedido y revocado y estante privado aislado. | Repetir con la política de perfiles elegida en destino. |
| Activación desde el panel | Pruebas con buzón simulado de verificación y alta de regla en una transacción, denegación con código o biblioteca erróneos, bloqueo de PDF sin conversión, portadas ausentes o truncadas, títulos genéricos y EPUB reempaquetados, revocación y una sola copia por cuenta. | EPUBCheck 5.4.0 validó el documento de prueba sin errores ni avisos. La recepción real requiere confirmarlo en el dispositivo. |
| Destinos y reglas | Pruebas simuladas de dos usuarios, varias cuentas para un mismo usuario, varios destinos por cuenta, desafío dentro de EPUB, permisos y supresión de duplicados. Dos descargas consecutivas del EPUB de prueba dieron los mismos bytes. | Hacen falta dos Kindle y cuentas reales para comprobar la entrega, el archivado y el progreso. |
| Fallos | Validación MIME del título con tildes, sustitución de identificadores y conservación del contenido PDF y EPUB. Nueve pruebas SMTP con TLS implícito y STARTTLS, autenticación, certificados no confiables, respuestas 451 y 550, desconexión y timeout tras DATA. Repetidas por TCP en loopback. Reinicio del proceso en pleno envío simulado sin repetición automática. [SIGKILL durante conversión real](recovery-test.md) con recuperación de los 160 capítulos y una sola ficha en 11,1 s y 11,2 s en dos ejecuciones, incluida la prueba de portada. | Falta comprobar las respuestas del proveedor SMTP autorizado y el resultado en los dispositivos físicos. |
| Búsqueda desde la web | Consulta HTTPS con un autor de ejemplo en Open Library y Project Gutenberg. Pruebas de límites, DNS, aislamiento de fallos, enlaces codificados, consulta de carpeta autorizada, idempotencia y rechazo entre lectores. | Los enlaces abren el catálogo elegido en otra pestaña. La integración con un proveedor remoto requiere alta propia. |
| Fuentes | Shelfmark Lite real sin salida a Internet. Administrador efímero, política, solicitud 201, duplicado 409, listado, cancelación y metadatos desactivados. En un flujo separado se buscó y adquirió un EPUB sintético por carpeta aprobada, con MCP, CWA real, regla automática, un único envío a memoria y rechazo de reutilización de la fuente desactivada. El catálogo siguió accesible. | Sin proveedor externo de obras autorizado. Una solicitud en Shelfmark requiere revisión y paso a la carpeta aprobada. |
| MCP | Cliente oficial sobre HTTP, descubrimiento de 13 herramientas y 7 en lectura, denegación de escritura e identidad inyectada, subida por enlace, rechazo de reutilización, estado, búsqueda y denegación cruzada. Segunda prueba de panel y envío MCP con descarga CWA real y buzón en memoria. | Proxy de lectura verificado sin puertos, con la clave correcta y con claves de panel y escritura rechazadas. Repetir el [ensayo privado](mcp.md) en el grupo personal dedicado. |
| Acceso integrado | Sesión del lector real de pruebas a través de edge, cierre de sesión, rechazo de origen y CSRF incorrectos. Redirección de /upload al panel y ocultación de la subida nativa en la sesión pública. Pruebas automatizadas de lote mayor que el límite por petición, aislamiento de consultas, resultados, duplicados e interrupciones. | Verificar el enlace lateral y las cookies en el origen HTTPS de destino. |
| Perímetro | Cuatro servicios sanos. Compose de producción sin puertos publicados. Proxy local con raíz 200, libros anónimos 401, MCP, control anónimo, métricas y subida directa 403, caché privada deshabilitada y cookie Secure, HttpOnly, SameSite=Lax. | En el destino hay que validar DNS, HTTPS, certificado de origen, límites efectivos y comprobación de exposición desde otra red. |
| Recuperación | Restic 0.20.0 real con parada y arranque de los tres escritores, comparación de hashes y verificación SQLite offline. Copia previa con siete libros verificada. Tras actualizar, se recuperaron un catálogo con ocho libros y 6,5 MiB desde un repositorio de 1,4 MiB. Copia en 5 s y restauración en 1 s. Tras reanudar, cuatro servicios sanos y cola, fallos e inciertos a cero. | Repositorio cifrado temporal dentro de una VM aislada. Faltan custodia externa, alertas al operador y ensayo en destino. No extrapolar tiempos a una biblioteca grande. |
| Rollback local | Se iniciaron los digests originales de CWA y Shelfmark anteriores a los parches sobre copias de la restauración anterior a la actualización. Ambas instancias pasaron sus comprobaciones de salud sin red ni puertos publicados. Los dos lectores autenticados vieron cuatro y tres libros, respectivamente. | Ensayo con datos sintéticos. Falta validar la reversión completa con Coolify y una copia externa, manteniendo el correo desactivado. |
| Mantenimiento | Ruff, validación de variantes Compose, 150 pruebas pytest y cinco pruebas de JavaScript, shell con comprobación sintáctica, prueba de restic con Docker simulado, actionlint 1.7.12 y pip-audit con hashes sin vulnerabilidades conocidas en los paquetes Python directos y transitivos del servicio propio en ejecución. | Revisar el resultado de GitHub Actions y de cada webhook en el entorno de destino. |

Los ocho libros corresponden a los seis del corpus y los dos EPUB de las pruebas de MCP y de carpeta aprobada. Se ensayaron tanto un catálogo nuevo como la actualización de la instalación existente. El séptimo archivo original del directorio de fixtures contiene una ruta no admisible y queda fuera de CWA. Consulta las [instrucciones de instalación](../README.md).

## Análisis de imágenes Linux ARM64

Se analizaron exportaciones de Docker mediante Trivy 0.77.0 con su base actualizada y se generaron siete SBOM CycloneDX 1.7. La tabla cuenta coincidencias por paquete y aviso. No son necesariamente vulnerabilidades únicas ni demuestran por sí mismas explotabilidad.

| Imagen final | Críticas | Altas | Altas con corrección | Bloqueos antes → después |
| --- | ---: | ---: | ---: | ---: |
| bridge | 0 | 0 | 0 | 0 → 0 |
| edge | 0 | 0 | 0 | 0 → 0 |
| mcp-relay | 0 | 0 | 0 | 0 → 0 |
| panel-tunnel | 0 | 1 | 0 | 0 → 0 |
| backup | 0 | 0 | 0 | 6 → 0 |
| CWA 5.0.0 con capa de seguridad | 0 | 94 | 0 | 49 → 0 |
| Shelfmark Lite 1.9.1 con capa de seguridad | 0 | 52 | 0 | 2 → 0 |

El conector de túnel suma una coincidencia en libc6 (CVE-2026-146838) sin corrección indicada por el escáner. El auxiliar de copias superó dos verificaciones consecutivas de recuperación con datos sintéticos y restic recompilado. El ensayo local no cubre el transporte S3 de Coolify.

En las bases iniciales aparecieron una crítica y 159 altas en CWA, de ellas 48 con corrección disponible. Shelfmark tenía 74 altas y dos con corrección. La primera actualización eliminó los 51 bloqueos. La segunda redujo las coincidencias altas de 171 a 146, con 40 identificadores únicos en Trivy. La [evaluación de los 41 avisos originales](risk.md) conserva los dos de curl que el fabricante considera corregidos en la versión instalada. No se ocultó ningún aviso.

En una segunda instalación aislada con el Compose de producción, los cuatro servicios quedaron sanos. Se comprobó la ausencia de ruta por defecto en CWA y Shelfmark y el acceso HTTP desde el servicio de integración a los tres componentes. No se publicó ningún puerto. La [CI](../.github/workflows/ci.yml) comprueba el historial con Gitleaks y el flujo de promoción se ha probado con una simulación local de la API de referencias, incluidos rechazo de PR, rama incorrecta y SHA desactualizado. Validar el evento real en cada instalación.

Los [digests de las bases](architecture.md) y el [resumen de análisis](scan-summary.json) permiten comparar actualizaciones. Los SBOM y detalles de esta sesión se encuentran en `.audit/reports/`, excluidos del repositorio. La CI vuelve a emitirlos en el artefacto `image-security`. El resumen conserva el identificador de configuración de cada imagen de la exportación Docker, que puede diferir del digest del índice multiarquitectura.

## Entorno, recursos y coste

Las pruebas se ejecutaron con un motor Docker Linux ARM64 aislado en Lima, 4 vCPU, 6 GiB de RAM y disco dinámico de 25 GiB. La máquina de desarrollo se configura sin directorios compartidos. Los datos se guardan en la VM y sus credenciales en el archivo local privado `.env`. Ver [instrucciones de Lima](../README.md).

Una muestra en reposo tras restaurar arrojó 399,3 MiB para CWA, 109,6 MiB para Shelfmark, 70,0 MiB para el servicio y 5,0 MiB para el proxy, unos 584 MiB en total. Antes se observaron unos 609 MiB solo en CWA. No se midió el máximo bajo carga concurrente. El dimensionamiento final requiere la [prueba del servidor real](infra.md). No se contrataron servicios ni se utilizó SMTP externo. El coste futuro de almacenamiento, transferencia, correo y CI depende del plan y del volumen.

## Condiciones para publicar

1. Revisar el riesgo residual de los componentes sin corrección disponible. Repetir todos los controles en las imágenes exactas del destino y exigir cero bloqueos.
2. Configurar entornos, protección de ramas y secretos de ejecución. Verificar capacidad, permisos y el SHA de staging.
3. Probar el canal privado de Intelligence Layer, el SMTP autorizado, la apertura sin conexión, la sincronización dentro de cada cuenta y, si se habilitan, fuentes con derechos verificados.
4. Restablecer el sistema desde copia externa en aislamiento, medir RPO y RTO, verificar alertas y ensayar [rollback](runbook.md). Conservar la versión previa y sus datos compatibles.
5. Con autorización, preparar DNS, HTTPS y proxy restringido. Habilitar solo las rutas verificadas del catálogo, el panel privado y, si procede, el MCP de lectura.

## Evolución a un propietario y Kindle

Se cotejó el SHA de Coolify con el checkout en modo lectura. La saga piloto conserva las cinco fichas en el estante esperado. Se cotejaron títulos y autor y se detectaron cinco series vacías y tres títulos con sufijo editorial. El historial de edición mostró rechazos de CWA. El contrato de v5.0.0 confirma comprobaciones distintas para editar la ficha, actualizar portadas y eliminar libros. El diagnóstico nuevo comprueba los permisos efectivos del perfil vinculado mediante `/api/v1/auth/me`.

- **Pila Linux ARM64 en Lima.** `BOOKS_ORIGIN=https://books.example.invalid make dev live` pasó con archivos sintéticos. Se verificaron permisos efectivos, edición, exportación EPUB de serie y posición, aislamiento entre lectores, membresías, borrado local, barrera del proxy, ambos ingresos MCP, subida integrada, reanudación tras interrumpir CWA y pruebas de formatos. La prueba de SMTP en el bridge usa un receptor de prueba.
- **Pruebas automatizadas.** `make lint test` pasó con 398 pruebas aprobadas y una omitida. `node --test tests/upload.test.mjs` pasó con cinco pruebas aprobadas. Los tests del borrado web y MCP usan un CWA simulado y verifican la confirmación, el registro de la baja y la repetición idempotente.
- **Restauración.** `make backup-check` pasó con restic y datos de prueba. Se verificaron el repositorio cifrado, la restauración aislada, los reinicios simulados y el rechazo de una copia parcial.
- **Seguridad de imágenes.** El escaneo final de las siete imágenes en Lima regeneró los SBOM y pasó los umbrales de CI con cero bloqueos. Los avisos residuales se mantienen. [Resumen ARM64](scan-summary.json).

- **Piloto real en Amazon.es.** Dos EPUB sintéticos enviados mediante la web aparecieron en Documentos. El propietario comprobó la lectura en Kindle e iOS. Se creó y renombró una colección sintética, se añadieron los dos documentos y se retiró uno de la colección. El documento retirado seguía archivado. El inventario oficial mostró documentos paginados y las cinco copias candidatas de Off-Campus por título y autor. Esas coincidencias conservan el estado de candidatas a vínculo exacto.
- **Borrado asimétrico.** El propietario borró definitivamente uno de los documentos sintéticos desde el Kindle. Se constató su ausencia en la biblioteca de Amazon y se comprobó que la ficha y el EPUB seguían en el catálogo local de prueba. El worker borró la otra ficha de la instalación de prueba, mantuvo su vínculo exacto y marcó la retirada en Amazon como pendiente. Con confirmación explícita, se eliminó ese documento en Amazon.es, se verificó la ausencia tras recargar y se registró la observación. Queda pendiente ensayar por separado la retirada de una descarga. Las compras quedaron fuera del ensayo.
- **Copia de producción.** La ejecución nueva de la tarea de copia pasó la lectura completa y la verificación de bases en el volumen cifrado. Un ensayo independiente desde la copia externa de Coolify se omitió por decisión del propietario.

- **Producción.** Coolify desplegó el commit promovido tras CI y declaró sana la aplicación. Se verificaron la biblioteca privada única, los permisos del perfil propietario y el bloqueo del borrado directo en el proxy. Los trabajos de metadatos de Off-Campus terminaron correctamente. Una lectura posterior confirmó los títulos, la serie y las posiciones previstas con los mismos registros, formatos, idiomas y estante. El historial de entregas confirmó que la corrección no generó envíos.
- **Seguimiento de Off-Campus en Amazon.es.** Se cotejaron las copias anteriores con el título de la entrega, el autor, la fecha de archivado y los trabajos SMTP del propietario, con una sola coincidencia por ficha. Se guardaron los vínculos por referencia y se agruparon las cinco copias en la colección Off-Campus. Amazon muestra las colecciones como etiquetas en el Kindle comprobado. El menú de los documentos archivados con sufijo ofrece marcar la lectura y gestionar la colección. Se verificó que los EPUB exportados por Books Hub llevan los títulos limpios.
- **Sustitución autorizada.** En una operación posterior a la corrección del catálogo, el propietario autorizó sustituir las tres copias con sufijo. Se enviaron los EPUB mediante el trabajador SMTP. Amazon mostró las copias nuevas con sus títulos limpios y conservó las colecciones de las versiones anteriores. Tras la confirmación específica del propietario se retiraron únicamente los tres documentos antiguos. La vista de Amazon.es muestra los cinco títulos limpios y la colección conserva sus cinco miembros. Las referencias nuevas siguen vinculadas y el ledger acredita la ausencia observada de las anteriores.
- **Descarga y sincronización.** El propietario comprobó en iOS la posición, la nota y el subrayado que había guardado en un EPUB sintético en el Kindle. Tras retirar la descarga en iOS, se verificó que el documento seguía archivado en la biblioteca de Amazon.es.

Amazon se verificó mediante su interfaz oficial y los dispositivos. Para automatizar un inventario completo, el delta bidireccional o los borrados en la nube sigue pendiente una interfaz programática autorizada. La [guía del propietario](books-hub-kindle.md) recoge el flujo de observaciones y los pasos de reversión.
