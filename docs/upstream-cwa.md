# Calibre-Web Automated en esta biblioteca

## Versión y alcance

Auditoría del 31 de diciembre de 2026. La [última versión estable publicada](https://github.com/crocodilestick/Calibre-Web-Automated/releases/tag/v5.0.0) era **v5.0.0**, del 28 de diciembre, commit [d2f5c36](https://github.com/crocodilestick/Calibre-Web-Automated/tree/d2f5c367edb0f29c69f4528a66ba12caa9d4c480). La [imagen oficial de Docker Hub](https://hub.docker.com/v2/repositories/crocodilestick/calibre-web-automated/tags/v5.0.0) publica los siguientes manifiestos.

| Plataforma | Digest SHA-256 |
| --- | --- |
| Índice v5.0.0 de la base | `96b653d693a644ef3d6daae5705b363df7db859ba0cc9c486467ee0c96262dec` |
| Linux amd64 | `66343753797f5eb929fdadfe6c251963c57a25201c2c19cc1d1a6a0246772bec` |
| Linux arm64 | `2fb3e7188957230cfbb420979fa55cc6b022c578d2c42337f589f76ed9704556` |

La [comparación con main en 0bc9169](https://github.com/crocodilestick/Calibre-Web-Automated/compare/v5.0.0...0bc91690e0d7a4ef7710517b63daf2bfc978ba9b) mostraba 34 commits adicionales, entre ellos correcciones para subidas con algunas traducciones, Gmail, clasificación de peticiones y una opción para rechazar EPUB protegidos. Esta versión del proyecto evita depender de esos cambios. Las entradas protegidas por DRM quedan fuera del flujo admitido.

La [imagen de ejecución](../images/cwa/Dockerfile) conserva el código de CWA y cambia las dependencias, el requisito de PyDrive2 y la política de formatos. Requiere almacenamiento local. Consulta [compatibilidad y retirada de la capa](adr/0002-images.md). El repositorio incluye la [GPL v3](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/LICENSE) y sus módulos API indican GPL-3.0-or-later. La [página de avisos del proyecto](https://github.com/crocodilestick/Calibre-Web-Automated/security/advisories) no mostraba avisos publicados durante la consulta. Esto no establece la seguridad de la imagen ni de sus dependencias. Revisar los escaneos del digest antes de publicar o actualizar.

## Qué hace cada parte

| Función | Evidencia en v5.0.0 | Decisión |
| --- | --- | --- |
| Catálogo y permisos | [Filtros por usuario y biblioteca](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/libraries.py) y [manual completo](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/website/src/content/docs/docs/security/libraries.md) | CWA conserva el catálogo y aplica sus permisos en cada petición. Cada lector usa una sesión distinta. |
| Ingesta | [Carga con manifiesto y cambio de nombre atómico](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/editbooks.py#L121-L137), [seguimiento](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/services/uploads.py) y [conversión](https://calibre-web-automated.org/docs/settings/import/) | El servicio propio valida los bytes antes de entregarlos a CWA. El montaje de ingestión y la biblioteca son exclusivos de CWA. |
| Duplicados y revisión | [Configuración inicial](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/scripts/cwa_schema.sql) y [revisión de entradas](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/api/review.py) | Conservar versiones, revisar coincidencias y restaurar desde copia antes que fusionar automáticamente. |
| Envío | [Perfiles y etiquetas](https://calibre-web-automated.org/docs/devices/send-to-ereader/) y [tarea automática](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/tasks/auto_send.py) | CWA elige el primer formato y las direcciones configuradas. Su tarea carece del modelo de cuentas Amazon, reglas e idempotencia por destino y versión exigidos. El emisor propio conserva el estado SMTP. |
| Fuentes | [Integraciones](https://calibre-web-automated.org/docs/settings/integrations/) y [contrato Library API v1](https://calibre-web-automated.org/docs/contribute/library-api/) | El modo nativo comparte la carpeta de ingestión con el proveedor. En este proyecto la entrada pasa antes por validación y autorización. |

**Dos contratos diferentes.** La API de catálogo en `/api/v1` usa la sesión de CWA. La [Library API v1 para proveedores](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/services/download_sources/library_api.py) la implementa una aplicación externa a la que CWA llama con `X-API-Key`. A la URL base configurada se añaden `GET /info`, `POST /search`, `POST /requests` y `GET /requests/{client_ref}`. El protocolo v1 no define cancelación general. La clave de Shelfmark tampoco autentica usuarios en la API de catálogo.

## Búsqueda nativa de fuentes

En CWA 5.0, **Fuentes de descarga** en la barra de búsqueda abre `/search/sources` dentro del catálogo. La aplicación puede mostrar una única fuente registrada por Library API v1. Un ensayo en una instancia desechable y sin red externa comprobó la ruta, la búsqueda de un EPUB sintético, la solicitud con una cuenta lectora y el rechazo con otra cuenta sin permiso de subida. [Guía de integraciones](https://calibre-web-automated.org/docs/settings/integrations/) · [Informe de aceptación](acceptance.md#búsqueda-nativa-en-cwa).

La llamada nativa de búsqueda usa la credencial de la aplicación. La solicitud comunica el nombre del lector y un identificador de petición, pero omite el destino de biblioteca y la intención de envío elegidos en la interfaz. CWA espera que la aplicación deposite un archivo y vincula la importación por nombre de archivo o metadatos. Antes de activar la ruta, la integración debe conservar el vínculo con el lector, la edición, la biblioteca autorizada y el identificador de CWA que confirme la importación. El envío debe salir del trabajador de la biblioteca y registrar una sola entrega. [Adaptador de la versión etiquetada](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/services/download_sources/library_api.py) · [Gestión de solicitudes en CWA 5.0.0](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/api/download_sources.py).

La prueba del cambio de fuente debe verificar con dos lectores que la búsqueda nativa y MCP consultan la misma instancia autorizada, que la ficha abre en la biblioteca correcta y que solo se genera el envío previsto. La retirada de las fuentes anteriores se puede efectuar pausando sus instancias y retirando el enlace lateral de búsqueda anterior tras la prueba. [Estado de Z-Library](provider-inventory.md#z-library).

## Preparación desde la interfaz

1. Abrir la instancia con acceso restringido. Cambiar la contraseña inicial del administrador antes de publicar. Mantener desactivados registro abierto, navegación anónima e identidad por cabecera. Reservar la cuenta administrativa para mantenimiento.
2. En **Settings → Users**, crear cuentas de lector individuales con permisos de lectura, descarga y carga según necesidad. Una edición de metadatos afecta a todos. Restringir los permisos de edición y borrado. Asociar la credencial privada del servicio al nombre exacto y al ID numérico de cada cuenta CWA. Los ID de libros, bibliotecas y usuarios son espacios diferentes.
3. En **Settings → Libraries**, habilitar una biblioteca por persona. Crear los lectores antes de incorporar contenido. CWA puede asignar libros ya presentes a una biblioteca recién inicializada. Desactivar la distribución general de archivos sin carpeta asignada. Desde cada perfil, en **My library**, activar **Private**. Comprobar la visibilidad efectiva con otro lector. Una biblioteca privada oculta los títulos exclusivos de esa biblioteca, salvo para administradores. Todos los adultos acceden a las compartidas. Las cuentas limitadas ven las compartidas asignadas. Revisar reglas automáticas por etiquetas o idioma que podrían incorporar un libro privado a una compartida.
4. En **Settings → Import**, activar **Allow uploads** y la comprobación de contenido. Usar una lista acotada de formatos admitidos, elegir **Keep both copies**, convertir a EPUB y retirar PDF y CBZ de **Never convert** y conservar los originales. Activar **Kindle EPUB fixer**, las copias de originales y de reparaciones. Confirmar que no hay fusión ni resolución automática de duplicados. CWA ofrece **Skip exact repeat uploads** global, desactivado por defecto. Activarlo solo tras comprobar el efecto sobre los permisos de dos usuarios que poseen el mismo archivo. Un hash coincidente no autoriza a compartirlo.
5. Valorar **Hold new books for review** para que cada incorporación espere revisión humana. Vigilar la cola y resolver en el día. Los estados de carga de CWA caducan. Revisar TOC, caracteres, imágenes, idioma, cubierta y edición con el documento abierto. Una conversión correcta no acredita la calidad de lectura.
6. Dejar **Settings → Email server** sin credenciales de envío. En cada perfil desmarcar **Auto-send new books to my e-reader** y retirar direcciones Kindle nativas. Revisar **Tasks** antes de activar el emisor propio, incluidas las tareas diferidas. Usar únicamente el panel del servicio para cuentas, destinos y reglas. El adaptador consulta el [perfil activo](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/api/profile.py#L306-L351) antes de subir o descargar un archivo y rechaza la operación con `cwa_native_delivery` si ese lector ha activado el envío automático de CWA. Esta comprobación solo alcanza su perfil. Mantener el servidor SMTP de CWA sin configurar evita que otro perfil active el envío por su cuenta.
7. Mantener desactivadas las fuentes de descarga directas en **Settings → Integrations**. Evitar cualquier entrada manual en los volúmenes de CWA que eluda los controles de la aplicación. La carpeta `/cwa-originals` también se inspecciona automáticamente. Una copia de custodia debe guardarse aparte.
8. Dejar `CWA_CALIBRE_PLUGIN_UPLOAD=false`. Los complementos colocados manualmente en la configuración pueden ejecutarse aun con esta opción. Limitar el acceso de escritura. Consultar las [variables de entorno de v5.0.0](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/website/src/content/docs/docs/reference/environment.md).

## Contrato del cliente

El [adaptador](../src/library/cwa.py) usa [sesión y CSRF](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/api/auth.py). Solicita `GET /api/v1/auth/csrf`, luego `POST /api/v1/auth/login` con `username`, `password` y `X-CSRFToken`. Revalida `GET /api/v1/auth/me` al operar y renueva CSRF antes de escribir. `/auth/me` incluye las bibliotecas seleccionables y los destinos a los que se podrían ofrecer libros. Solo una biblioteca propia o compartida visible y editable puede recibir una subida del adaptador. La sesión debe ser del propio lector y el inicio de sesión estándar debe estar disponible. Al rotar la contraseña, actualizar el secreto asociado y reiniciar el servicio para descartar sesiones antiguas.

CWA conectado por HTTP en la red privada necesita poder devolver su cookie a ese cliente. El proxy público aplica `Secure`, `HttpOnly` y `SameSite=Lax` al navegador. Si se fuerza HTTPS en CWA o se habilita OAuth, las [cookies de origen pasan a ser seguras](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/__init__.py#L176-L186) y el servicio también deberá conectar por HTTPS con un certificado válido. Esta topología exige proteger el tráfico interno y no publicar el puerto 8083.

| Operación | Petición real y controles |
| --- | --- |
| [Búsqueda](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/api/search.py) | `GET /api/v1/search?q=…&page=1&per_page=20`. Sin texto se usa `GET /api/v1/books`. La cabecera `X-CWA-Library` acepta un ID comprobado o `all` para los libros accesibles. |
| [Detalle](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/api/books.py) y [descarga](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/web.py) | `GET /api/v1/books/{id}` y `GET /download/{id}/{epub\|pdf}` con la misma identidad. Solo se devuelven campos permitidos al consumidor. La descarga tiene tope de bytes y rechaza redirecciones. |
| [Importación](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/api/edit.py#L459-L516) | `POST /api/v1/upload` multipart con `file` y `libraries` devuelve 202 e `ids`. El valor de `ids[0]` es un nombre interno. Nunca devolverlo como ID público. Consultar `GET /api/v1/uploads`. El historial muestra hasta 500 cargas y aproximadamente 24 horas, con excepciones mientras se procesan. Si falta, reconciliar manualmente y evitar otra subida automática. |
| [Estantes](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/api/shelves.py) | `GET` o `POST /api/v1/shelves`, `POST /api/v1/shelves/{id}/books` y `DELETE /api/v1/shelves/{id}/books/{libro}`. Este cliente solo modifica estantes privados propios. |
| [Metadatos y eliminación](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/api/edit.py) | `PATCH` o `DELETE /api/v1/books/{id}`. CWA valida rol y visibilidad. El código que invoca al cliente es responsable de autorización adicional y aprobación humana antes de borrar. La lista `in_libraries` solo refleja las bibliotecas que CWA muestra al lector. No acredita exclusividad de una copia. Evitar permisos de edición global en perfiles de lectura. |
| Portada y formatos | CWA v5.0.0 admite `POST /api/v1/books/{id}/cover` con el campo multipart `cover` y `DELETE /api/v1/books/{id}/formats/{fmt}`. El bridge admite una imagen PNG acotada para la portada y requiere aprobación para quitar formatos. La ficha y el archivo EPUB mantienen portadas independientes. |
| Conversión independiente | `POST /api/v1/books/{id}/convert` acepta `from` y `to` y devuelve `task_id` con 202. `GET /api/v1/tasks` devuelve `stat` numérico y `progress`. El worker consulta el mismo identificador y valida la salida EPUB antes de declararla lista. Si la tarea desaparece o su estado es ambiguo, se conserva para revisión. |
| [Duplicados](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/api/cwa.py#L917-L942) | `GET /api/v1/duplicates` requiere edición o administración. Comprobar `needs_full_scan`. Se excluyen del resultado las rutas internas de copias de seguridad. |

## Validación reproducible

Los [tests de contrato](../tests/test_cwa.py) utilizan respuestas sintéticas. Para el ensayo real usar exclusivamente el Compose de desarrollo levantado en local, con `.env` de pruebas y los archivos sintéticos ya generados.

```sh
uv run --frozen pytest -q tests/test_cwa.py
uv run --frozen --env-file .env python -m tests.live_cwa --corpus
```

El [ensayo](../tests/live_cwa.py) solo apunta a `127.0.0.1:18083`, comprueba el prefijo exclusivo de la cookie de desarrollo y exige entrega inactiva. Cambia la contraseña de fábrica de un catálogo vacío, crea dos lectores sintéticos privados y una biblioteca compartida. Después prueba cargas alternadas, descargas, metadatos y denegación cruzada de acceso. Usar `--bootstrap-only` para preparar cuentas sin cargar archivos. Omitir ambas opciones para probar solo el EPUB válido. El script reutiliza las cargas recientes por nombre en la misma instancia. Emplear volúmenes de desarrollo nuevos al cambiar el corpus. Las pruebas de SMTP, aceptación en Amazon, lectura offline y progreso requieren comprobaciones independientes.

### Resultado del ensayo local del 31 de diciembre de 2026

Se ejecutó el script contra la imagen v5.0.0 en Docker local, con dos adultos sintéticos y una biblioteca compartida. Se repitió el recorrido desde el historial de cargas. El ensayo conserva una copia temporal de cada original para compararla durante la prueba. La persistencia y restauración del servicio se prueban aparte.

| Original sintético | Salida descargada | Comprobación |
| --- | --- | --- |
| `valid.epub` | EPUB | Aceptado |
| `repair.epub` | EPUB | Se reconstruyó el miembro `mimetype` antes de subir el archivo |
| `complex.pdf` | EPUB y PDF | Se valida el EPUB convertido y se verifica el PDF original byte a byte |
| `example.fb2` | EPUB | Conversión correcta |
| `example.docx` | EPUB | Conversión correcta |
| `example.mobi` | EPUB | Conversión correcta |

Las seis salidas superaron la validación del servicio, conservaron título y autor y aparecieron en la búsqueda del propietario. El otro lector no pudo encontrarlas, abrirlas por ID ni descargarlas mientras fueron privadas. Se verificó la concesión y revocación del acceso compartido al EPUB válido y el aislamiento de su estante privado. Los cinco EPUB conservaron español, signos de interrogación y tildes. Se comprobó el orden de lectura, la existencia de navegación EPUB o NCX y la integridad ZIP. No se verificaron portadas, maquetación visual ni lectura en un Kindle físico.
