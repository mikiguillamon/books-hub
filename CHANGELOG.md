# Historial de cambios

## 2 de enero de 2027 · Importación MCP de archivos grandes

- El máximo configurable sube a 100.000.000 bytes. Las referencias descargadas, las subidas reanudables y las comprobaciones del archivo en staging se validan desde disco.
- Las entradas MCP admiten un ZIP con un único EPUB o PDF, verifican el archivo recibido y deduplican por el libro interior.
- Se documentan el ensayo con CWA, la reversión y las comprobaciones pendientes de integración con Amazon.es. [Plan de cierre](docs/plan-importacion-kindle.md)

## 1 de enero de 2027 · Federación de proveedores

- Se añaden [búsqueda por ediciones](docs/federation.md), resultados progresivos, filtros, selección de destinos, lista de deseos, consulta programada y administración privada de fuentes.
- El puente incorpora OPDS Atom y JSON, REST, Gutendex e Internet Archive, páginas acotadas de WebDAV, S3 y OAI-PMH y archivos EPUB autorizados por URL final. [Cobertura por proveedor](docs/provider-inventory.md).
- La selección importa y envía el EPUB según el destino del lector sin exigir ISBN. Se admite seguimiento por título, conversión con CWA de ofertas autorizadas en FB2, DOCX y MOBI sin DRM y descarga interactiva desde el espejo de Gutenberg.
- La copia en caliente distingue el WAL de configuración de los archivos del catálogo y la cola.
- Se refuerzan la admisión de archivos y el control de procedencia, idioma, ISBN, portada, capítulos e índice. CWA conserva el control de Calibre y del proceso de conversión.
- El ledger pasa a versión 2. Consulta la [secuencia de migración y retorno](docs/runbook.md#actualizar-y-revertir-la-federación). Se añaden `provider_admin`, `PROVIDER_KEY` y `PROVIDER_CONTACT`. Gutenberg requiere contacto. Los permisos, claves y montajes existentes se conservan.
- Las pruebas de red pública son optativas y están separadas de CI. Consulta [resultados y controles pendientes](docs/acceptance.md).
