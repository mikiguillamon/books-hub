# Inventario técnico de proveedores de libros

Revisión documental del 1 de enero de 2027. El estado describe el adaptador de la biblioteca. La cobertura, los formatos y la calidad estimada corresponden al catálogo de origen. La estimación se apoya en su proceso editorial y en los campos publicados. No se ha medido la fidelidad de todos sus archivos ni se ha contratado un servicio. Las pruebas realizadas figuran en [aceptación](acceptance.md).

Antes de activar una fuente, documenta en privado quién permite qué acceso, el territorio, el uso de cada traducción, la transformación del archivo, los lectores y los destinos autorizados. Revisa las condiciones cuando cambie el servicio. Una ficha pública, una licencia de metadatos o una URL accesible son insuficientes para conceder estos derechos. Si falta una cuota documentada, pide las condiciones de automatización al operador antes de programar consultas periódicas.

## Fuentes de consulta prioritarias

### [Open Library](https://openlibrary.org/)

- [Search API](https://openlibrary.org/dev/docs/api/search), REST JSON en `/search.json`. Búsqueda pública gratuita sin clave. [Uso y límites](https://openlibrary.org/developers/api) de una petición por segundo sin identificar y tres con aplicación y contacto identificados. Usar caché y consultas humanas puntuales. Los volcados mensuales sirven para usos masivos.
- Catálogo bibliográfico mundial, multilingüe, con identificadores de obra y edición. Metadatos comunitarios útiles para ISBN y autoría, con posibles duplicados. Los campos agregados de obra pueden mezclar idiomas e ISBN. Solicitar `editions` para identificar una edición concreta. Las vistas previas y préstamos tienen condiciones propias. No se evalúan archivos en esta integración.
- **Integrado para consulta.** Buena viabilidad, mantenimiento bajo si se limita la selección de campos. [Advertencia sobre derechos de las contribuciones](https://openlibrary.org/developers/licensing). Evitar inferir permisos sobre portadas y archivos.

### [Internet Archive](https://archive.org/)

- [Búsqueda avanzada](https://archive.org/advancedsearch.php) y [metadatos por identificador](https://archive.org/developers/md-read.html). Lectura pública gratuita, sin clave para consultas abiertas. [Directrices de acceso automático](https://archive.org/developers/bots.html) con User-Agent descriptivo, caché y espera según 429 y Retry-After. Cuota numérica sin confirmar. [Préstamos](https://help.archive.org/help/borrowing-from-the-lending-library/) sujetos a cuenta y plazos, excluidos.
- Fondos multilingües, facsímiles PDF, EPUB y textos derivados de OCR. Calidad de OCR, estructura, derechos y [metadatos](https://archive.org/developers/metadata-schema/index.html) variables por colección. Revisar [condiciones](https://archive.org/about/terms) y licencia de cada ítem. Falta comprobar el texto completo de las condiciones en la interfaz que requiere JavaScript.
- **Integrado para metadatos.** Configura el tipo `archive` con `https://archive.org/advancedsearch.php`. Búsquedas humanas de textos con ISBN o hasta 20 palabras literales y diez fichas por página. Mantenimiento bajo para consulta, alto para archivos por restricciones y redirecciones a nodos de almacenamiento.

### [Project Gutenberg](https://www.gutenberg.org/)

- [Catálogo y fuentes para uso local](https://www.gutenberg.org/ebooks/offline_catalogs.html), OPDS, RDF y otros volcados. Gratis y sin cuenta. Las [condiciones de acceso](https://www.gutenberg.org/policy/terms_of_use.html) exigen un User-Agent con contacto, una página por acción del lector y tráfico comparable al humano. Sin cuota numérica garantizada. Enlazar la ficha. Para automatización consultar las [excepciones de recolección](https://www.gutenberg.org/policy/robot_access.html) y los espejos admitidos.
- Clásicos multilingües con predominio del inglés. HTML, texto y derivados EPUB y Kindle de calidad variable según la transcripción e imágenes. Identificadores estables, ISBN y créditos de traducción desiguales. Metadatos en dominio público. Revisar la [licencia](https://www.gutenberg.org/policy/license.html), marcas, excepciones por obra y territorio fuera de EE. UU.
- **Integrado para consulta OPDS interactiva y adquisición con el espejo.** Con la opción habilitada, el identificador numérico se transforma en la ruta EPUB 3 con imágenes de PGLAF, incluido en la [lista oficial de espejos](https://www.gutenberg.org/MIRRORS.ALL). Se comprueba el identificador del OPF y la declaración de dominio público en EE. UU. La disponibilidad del archivo se confirma al solicitarlo. Consultar las condiciones aplicables en el lugar de uso. Viabilidad alta si se configura contacto válido y se mantiene el control de frecuencia. Excluir las descargas directas del sitio principal y el sondeo periódico. El mantenimiento depende de su perfil Atom.

### [Gutendex](https://gutendex.com/)

- [Contrato JSON](https://gutendex.com/) en `/books/` con `search`, `languages`, `ids` y `page`. Hasta 32 títulos por página. Acceso de prueba público sin clave ni tarifa o cuota garantizada. El autor recomienda [operar una instancia propia](https://github.com/garethbjohnson/gutendex) para uso continuado. Eso implicaría otro servicio con coste operativo.
- Indexa el catálogo multilingüe de Gutenberg. Campos útiles de autores, traductores, idiomas, materias y formatos. Los EPUB y otros derivados conservan las limitaciones de calidad y derechos de su fuente. El campo `copyright=false` se refiere a EE. UU.
- **Adaptador de metadatos.** Viabilidad alta para pruebas y para instancias autorizadas. Mantenimiento medio por dependencia del índice y su actualización. Se descartan los enlaces de archivos.

### [Standard Ebooks](https://standardebooks.org/)

- [OPDS 1 y 2, RSS y Atom](https://standardebooks.org/feeds). OPDS 2 por negociación de contenido. Los avisos RSS y Atom de novedades son abiertos. Para el catálogo completo se necesita acceso concedido, por ejemplo por contribución, patrocinio o [membresía](https://standardebooks.org/donate). Los miembros usan el correo con contraseña vacía. Sin cuota pública verificada. Las descargas individuales en la web son gratuitas.
- Clásicos en inglés. EPUB, Kepub y AZW3 con [edición y control tipográfico](https://standardebooks.org/about) y créditos detallados. [Dominio público en EE. UU. y dedicación del trabajo editorial](https://standardebooks.org/about/standard-ebooks-and-the-public-domain). Verificar traducciones y territorio.
- **Candidato OPDS condicionado.** Mantenimiento bajo para el protocolo. Falta validar alta, autenticación, enlaces de adquisición y autorización para el uso multiusuario. No se ha activado una membresía.

## Fuentes que requieren trabajo adicional

### [Wikisource](https://wikisource.org/)

- [MediaWiki Action API](https://www.mediawiki.org/wiki/API:Search) por dominio de idioma, lectura pública gratuita. [Límites de Wikimedia](https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits) compartidos entre proyectos, 200 solicitudes por minuto para un bot con User-Agent conforme y 10 sin identificar. Usar contacto válido y respetar las respuestas 429. [WS Export](https://wikisource.org/wiki/Wikisource:WSexport) genera EPUB y PDF con capacidad independiente y cuota sin verificar.
- Textos históricos y transcripciones por comunidad, incluidas castellano, catalán e inglés. La corrección, la completitud de capítulos y los microformatos de autor y fecha varían. Revisar [derechos](https://en.wikisource.org/wiki/Wikisource:Copyright_policy) de cada página, edición, imagen y traducción, incluida la atribución de aportaciones bajo licencia libre.
- **Pendiente.** Búsqueda viable. Coste de mantenimiento medio-alto por desambiguaciones, páginas parciales y tiempos de exportación. Exigir una obra completa antes de adquirir.

### [Biblioteca Virtual Miguel de Cervantes](https://www.cervantesvirtual.com/)

- [Catálogo RDF y consultas SPARQL](https://data.cervantesvirtual.com/datos-enlazados), públicos sin tarifa ni clave indicada, cuota sin confirmar. [Datos CC0](https://data.cervantesvirtual.com/condiciones-de-uso/) con petición de citar procedencia. Descripciones procedentes de MARC21 con autoridades enlazadas.
- Patrimonio hispánico, especialmente castellano, también catalán y otras lenguas. HTML y PDF con ediciones críticas y facsímiles de estructura desigual. El [marco legal](https://www.cervantesvirtual.com/marco-legal/) restringe modificaciones y difusión de contenidos. Verificar los derechos antes de copiar o transformar.
- **Pendiente.** Viabilidad media para metadatos con consultas SPARQL cerradas y acotadas. Mantenimiento alto si se intenta reconstruir libros a partir del visor. Sin adaptador de archivos.

### [Elejandría](https://www.elejandria.com/)

- Web gratuita sin registro para descargas individuales. No se encontró una API pública documentada de adquisición, cuota de máquinas ni autorización general para automatizar.
- Clásicos en castellano y traducciones, PDF, EPUB y MOBI. Fichas descriptivas y variedad de formatos. Comprobar el crédito de traducción y la maquetación de cada edición. [Aviso legal](https://www.elejandria.com/aviso-legal) con referencia a España y a los derechos aplicables en otros países. Revisar la licencia específica de obras de libre distribución.
- **Solo importación manual autorizada.** Baja viabilidad automatizada y mantenimiento alto sin contrato de API.

### [ManyBooks](https://manybooks.net/)

- [Ayuda y flujo de descarga](https://manybooks.net/help). Cuenta para elegir formato y acceder a descargas, con títulos gratuitos y promociones de pago. La ausencia de límite de descargas individuales anunciado en la ayuda no establece una cuota para clientes automáticos. Sin API oficial verificada.
- Principalmente inglés y también [otras lenguas](https://manybooks.net/titles/stormthe2421324213-8.html). Clásicos y obras independientes en EPUB, PDF, MOBI y AZW según título. Metadatos comerciales y calidad variables según origen. Comprobar licencias incluidas y condiciones del vendedor.
- **Solo importación manual autorizada.** Baja viabilidad automatizada y alto mantenimiento. Excluir sesiones automatizadas de tienda.

### [Directory of Open Access Books](https://www.doabooks.org/)

- [OAI-PMH, JSON, CSV, MARCXML y otros formatos](https://doabooks.org/en/librarians/doab-metadata) gratuitos para recopilación, sin clave ni cuota numérica indicada. PRISM consulta la revisión por pares. Los metadatos se ofrecen bajo CC0.
- Monografías y capítulos académicos multilingües. Metadatos editoriales estructurados con editor, identificadores y licencia. El directorio remite a distintos alojamientos. Formatos, calidad del PDF o EPUB y permisos dependen del editor. Comprobar cada licencia.
- **Pendiente.** Viable con un índice incremental para OAI-PMH. Mantenimiento medio para metadatos, alto para el control de orígenes diferentes.

### [OAPEN Library](https://library.oapen.org/)

- [Metadatos y cosecha OAI-PMH](https://oapen.org/librarians/metadata), JSON, ONIX, MARCXML y otros formatos bajo CC0. Consulta pública gratuita sin clave ni cuota numérica indicada.
- [Libros y capítulos académicos](https://oapen.org/publishers/why-publishers-choose-oapen) multilingües con PDF y EPUB de editoriales. Metadatos curados y [pautas de publicación](https://oapen.org/publishers/file-submission-guidelines). Conservar la maquetación compleja del PDF. Verificar la licencia de cada archivo y distinguir capítulos.
- **Pendiente.** Viabilidad media-alta con índice incremental y verificación de licencias. Coste medio por sincronización y coincidencias con DOAB. Cruzar DOI de la edición y tipo documental antes de agrupar.

### [Google Books](https://books.google.com/)

- [API Books v1](https://developers.google.com/books/docs/v1/using), REST JSON. Identificar con clave de proyecto u OAuth 2.0. OAuth obligatorio para datos privados. Confirmar cuota y condiciones de coste en el proyecto antes de activarlo. No se contrató capacidad.
- Catálogo internacional comercial y digitalizado. ISBN, idioma, portadas y fechas útiles, cobertura desigual. [Disponibilidad de PDF y EPUB](https://developers.google.com/books/docs/v1/reference/volumes) dependiente de volumen y país. Las vistas parciales no autorizan extracción. Calidad de digitalización variable.
- **Pendiente para metadatos.** API mantenible, integración condicionada a [atribución, enlaces y conservación de resultados](https://developers.google.com/books/branding) y [condiciones del servicio](https://developers.google.com/books/terms). Revisar compatibilidad de la presentación agrupada, persistencia y caché antes de integrar. Sin adquisición automatizada.

## Perfiles de intercambio

### OPDS

Consultar [OPDS 1.2](https://specs.opds.io/opds-1.2) y [OPDS 2.0](https://specs.opds.io/opds-2.0). El perfil de la biblioteca consume páginas de publicaciones Atom o JSON. Para una adquisición candidata exige una relación directa `http://opds-spec.org/acquisition/open-access` de tipo `application/epub+zip`. Excluye adquisición indirecta, compra, préstamo, muestra y suscripción. Un enlace `next` solo indica que hay más resultados. La biblioteca controla el origen y la paginación.

Como alternativa para pruebas, [Unglue.it](https://unglue.it/api/help) documenta OPDS sin clave, páginas numeradas y filtros por formato o licencia. Verifica los dominios de descarga, la relación declarada y los permisos de cada título antes de plantear su alta.

### REST JSON propio

En modo búsqueda el servicio envía los parámetros `q` y `page`, desde la página 1. El endpoint devuelve un objeto UTF-8 de hasta 1.000.000 bytes. Cada elemento de `results` identifica una edición. Se procesan hasta 100 por página. Usa un `external_id` estable por edición y un `work_id` común para las traducciones de la misma obra. Incluye la traducción, idioma y edición aunque otra fuente comunique el mismo ISBN. Ejemplo sintético con una edición disponible y otra solo de consulta.

```json
{
  "results": [
    {
      "title": "El faro de invierno",
      "author": "A. Ejemplo",
      "language": "es",
      "translator": "B. Ejemplo",
      "edition": "2",
      "publisher": "Editorial de prueba",
      "year": 2026,
      "isbn": "9780000000002",
      "external_id": "faro-es-2",
      "work_id": "faro",
      "license": "CC0-1.0",
      "authorized": true,
      "format": "epub",
      "href": "https://catalog.example.invalid/books/faro-es-2.epub"
    },
    {
      "title": "El far d’hivern",
      "author": "A. Ejemplo",
      "language": "ca",
      "external_id": "faro-ca-1",
      "work_id": "faro"
    }
  ],
  "next": false
}
```

El permiso `authorized` debe ser el booleano verdadero y el formato debe ser `epub` para considerar el enlace. Cualquier clave adicional en una edición la restringe a consulta. El servidor aplica además las políticas de la instancia y valida el archivo. Nunca incluyas credenciales, firmas de acceso o datos personales en los campos. El lector no introduce la URL.

## Z-Library

Los clientes externos han usado la API de la aplicación para buscar y descargar. Un mantenedor informó de un bloqueo temporal de búsqueda en noviembre de 2026 y de su posterior restablecimiento. La sonda HTTPS sin sesión contra el dominio facilitado devolvió HTTP 517 desde el entorno de revisión. Sigue pendiente verificar el acceso para esta integración y cómo identificar ediciones con permiso de descarga, almacenamiento y envío para sus lectores. [Incidencia del cliente](https://lib-talk.me/viewtopic.php?p=995#p995) · [Documentación de terceros](https://github.com/ozcancagri/Z-Library/blob/main/docs/eapi.md).

Shelfmark 1.9.1 admite Z-Library como espejo de descarga de resultados obtenidos de otro índice. El registro de esa versión no permite buscar usando únicamente Z-Library. CWA 5.0 sí puede presentar una única fuente propia mediante Library API v1 una vez que su conector esté verificado. [Registro de Shelfmark 1.9.1](https://github.com/calibrain/shelfmark/blob/v1.9.1/shelfmark/release_sources/direct_download/registry.py) · [Búsqueda nativa de CWA](upstream-cwa.md#búsqueda-nativa-de-fuentes).

Z-Access reúne los accesos para personas, incluidas las aplicaciones publicadas por el servicio. Las condiciones consultadas excluyen el acceso automatizado por scripts. La integración necesita permiso del proveedor para ese acceso. [Z-Access en la ayuda del proyecto](https://z-lib.pub/faq) · [Condiciones publicadas](https://z-lib.pub/terms).

## Ensayo controlado

Las pruebas `uv run --frozen pytest -q tests/test_feeds.py tests/test_archive.py` usan respuestas sintéticas. Para una consulta real puntual, comprueba los derechos aplicables y ejecuta `uv run --frozen python -m tests.live_providers --online`. Si lo ejecuta un agente de IA, añade `--agent` seguido del nombre de su modelo para identificarlo ante Internet Archive. La opción `--gutendex` incorpora el servicio público de demostración. Mantén esta prueba fuera de la CI.

La prueba busca en Open Library e Internet Archive y descarga [una muestra de epub.js fijada por commit](https://github.com/futurepress/epub.js/blob/eee359d0790002115a1156a9833c54f4bcd44c1d/test/fixtures/alice.epub) por el adaptador de archivo directo. El OPF de *Alice’s Adventures in Wonderland* indica dominio público en EE. UU. Se verifican el SHA-256 del original, la copia de trabajo, el idioma, los capítulos y el índice en un directorio temporal. El cliente de permisos de CWA está simulado. La ejecución termina antes de entregar archivos a CWA o enviar correo.
