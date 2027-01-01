# Informe de aceptación · 31 de diciembre de 2026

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
