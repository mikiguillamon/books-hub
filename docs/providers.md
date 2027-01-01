# Fuentes y solicitudes de libros

En producción las fuentes empiezan desactivadas. Antes de habilitar una, el administrador debe confirmar que puede consultar el catálogo y distribuir los archivos a todos los lectores a quienes vaya a dar acceso. Una licencia para consultar metadatos puede excluir la redistribución de una obra. Anota en el inventario privado la fuente, fecha, referencia de los derechos, destinatarios admitidos y caducidad.

Consulta la [guía de federación](federation.md) para configurar instancias desde el panel, administrar credenciales y consultar deseos. Esta página conserva las instrucciones para los orígenes iniciales, la carpeta y Shelfmark.

## Buscar desde la biblioteca

En **Añadir libros y Kindle → Buscar libros**, escribe un título, autor o ISBN. **Buscar** consulta los catálogos configurados. **Abrir en la web** genera enlaces de búsqueda para consultar un único sitio en otra pestaña. La consulta en esta segunda modalidad se comparte solo al abrir el enlace. Si ya tienes un archivo autorizado, usa **Añadir a mi biblioteca**.

### Catálogos públicos de consulta

En Coolify activa `providers` únicamente en la identidad del lector autorizado y define la variable de ejecución `PUBLIC_CATALOGS=openlibrary,gutenberg` en la aplicación. Admite cualquiera de los dos nombres por separado. El valor vacío omite esas dos altas iniciales. Para Gutenberg configura también `PROVIDER_CONTACT` con un contacto público autorizado para el User-Agent. Una instancia guardada en el panel prevalece sobre esta selección inicial. No requiere abrir la red de Shelfmark, entregar claves a terceros ni configurar descargas. Tras desplegar, prueba una consulta de ejemplo en el panel o en `library_find_external`. Para desactivarlos usa el panel privado y comprueba la lista efectiva tras reiniciar.

- La [API de Open Library](https://openlibrary.org/dev/docs/api/search) devuelve fichas y ediciones. El enlace se construye a partir del identificador de obra.
- [Project Gutenberg](https://www.gutenberg.org/ebooks/offline_catalogs.html) se consulta mediante el catálogo OPDS. Con `GUTENBERG_EPUB=true` la selección obtiene la edición EPUB desde el [espejo de PGLAF](provider-inventory.md#project-gutenberg), valida su identidad y comprueba la declaración de dominio público en EE. UU. Con la opción desactivada muestra la ficha. Revisa los derechos aplicables a tu ubicación.
- La búsqueda directa envía el texto al catálogo indicado desde el servicio de integración. Los dos adaptadores originales utilizan destinos HTTPS fijos. Se valida y fija la dirección pública resuelta y se conserva la identidad TLS. No se siguen redirecciones ni se envían cookies de sesión. Cada proveedor admite una consulta por segundo y una respuesta de hasta 1 MB. El estado se basa en la última consulta satisfactoria de los últimos 15 minutos. Si falla un proveedor se conservan los resultados del otro.

### Solicitudes y archivos aprobados

El operador puede conectar también Shelfmark o una carpeta de archivos. El panel usa los mismos adaptadores que el MCP. Selecciona **Solicitar para revisión** en una ficha de Shelfmark o **Añadir y enviar a Kindle** para un archivo aprobado con destino verificado. Consulta el trabajo en **Actividad**. Se exige sesión, origen válido y token CSRF. Si revocas un proveedor, los resultados antiguos dejan de ser válidos.

## Qué llega a la biblioteca

| Origen | Qué puede hacer el lector | Qué requiere el administrador |
| --- | --- | --- |
| Carpeta aprobada | Buscar y elegir un archivo para una biblioteca en la que pueda subir libros | Publicar allí únicamente material apto para **todos** los lectores autorizados a usar proveedores |
| Shelfmark | Buscar fichas y solicitar una obra para revisión | Habilitar un catálogo de metadatos, revisar derechos y escoger la edición y la fuente de adquisición |
| Archivo privado | Generar una subida individual con `library_import` y completar la carga en el panel | Asignar la biblioteca y los permisos de CWA. Evitar la carpeta compartida |

El servicio de biblioteca aplica su propia identidad y los permisos de CWA. El interruptor `providers` de cada identidad permite consultar las fuentes habilitadas. Desactívalo para los lectores sin autorización. El acceso a proveedores no concede permiso de envío a otras personas.

Para consultar un proveedor externo desde Shelfmark, cambiar `SHELFMARK_OFFLINE=false` en la interfaz de Coolify y volver a desplegar. La integración con la carpeta aprobada funciona sin abrir esa red. Esta imagen Lite prescinde de Tor, WireGuard y las utilidades de administración de red.

## Primera configuración privada

1. Crea una clave aleatoria de al menos 32 bytes para `SHELFMARK_API_KEY` en los secretos de Coolify. Solo la reciben Shelfmark y el servicio `bridge`. Deja `METADATA_PROVIDER` vacío y `APPROVED_FOLDER=false` durante la puesta en marcha. Usa el Compose de desarrollo únicamente en local.
2. Mantén `AUTH_METHOD=builtin`. La imagen bloquea la interfaz hasta que exista un administrador local. Desde la raíz de la instalación, con el proyecto Compose correcto, ejecuta una vez el siguiente comando. En Coolify puedes ejecutar la parte que empieza por `python -c` desde la terminal privada del contenedor Shelfmark. El comando usa la clave ya inyectada y pide la contraseña local por terminal, sin incluirla en los argumentos.

   ```bash
   docker compose exec shelfmark python -c '
   import getpass, os, requests
   url = "http://127.0.0.1:8084/api/admin/users"
   headers = {"X-Api-Key": os.environ["SHELFMARK_API_KEY"]}
   session = requests.Session()
   session.trust_env = False
   r = session.get(url, headers=headers, timeout=5, allow_redirects=False)
   if r.status_code != 200:
       raise SystemExit("No se pudo consultar la lista de usuarios.")
   if r.json() != []:
       raise SystemExit("Ya hay usuarios. Revisa la administración existente.")
   user = input("Nombre del administrador de Shelfmark > ").strip()
   password = getpass.getpass("Contraseña local > ")
   if not user or len(password) < 16 or password != getpass.getpass("Repite la contraseña > "):
       raise SystemExit("Revisa el nombre y la contraseña de al menos 16 caracteres.")
   body = {"username": user, "password": password, "role": "admin"}
   r = session.post(url, headers=headers, json=body, timeout=10, allow_redirects=False)
   if r.status_code != 201:
       raise SystemExit("Revisa la creación del administrador en Shelfmark.")
   print("Administrador creado.")
   '
   ```
3. En desarrollo, abre [Shelfmark local](http://127.0.0.1:18084). Para producción, usa una ruta administrativa HTTPS privada con control de acceso, sesiones seguras y soporte WebSocket. La configuración principal no publica el puerto 8084. Mantén un administrador dedicado como primer administrador de Shelfmark.
4. En **Settings → Users & Requests**, activa **Enable Requests**, fija **Default Ebook Mode** en **Request Book** y limita **Max Pending Requests Per User**. El cupo se comparte entre las solicitudes de esta integración. Desactiva las descargas automáticas y la sincronización de listas. En **Settings → Downloads**, elige carpeta y conserva `/books`. Deja desactivados correo, scripts, clientes externos y fuentes de descarga sin autorización expresa.
5. Tras autorizar un catálogo, configúralo en **Settings → Metadata Providers**, prueba la conexión y verifica una búsqueda en modo Universal. Fija su identificador interno en `METADATA_PROVIDER` desde Coolify y recrea el servicio `bridge`. El adaptador solo consulta el catálogo elegido. El término de búsqueda llega al proveedor autorizado. Prueba la consulta con una referencia sintética antes de entregar acceso.
6. Si necesitas revocar el catálogo, desactívalo en la interfaz, vacía `METADATA_PROVIDER` y vuelve a crear `bridge`. Revisa las solicitudes ya aceptadas en Shelfmark. Para rotar la clave actualiza ambos servicios y reinícialos juntos. La rotación invalida los identificadores firmados emitidos antes de ella. Concilia las solicitudes abiertas en la interfaz.

## Desde la búsqueda hasta la entrega

- Usa `library_find_external` con `query` y, si conviene, `language`, `formats` o `cursor`. La primera página usa el cursor 0. Carpeta, Shelfmark y Gutenberg devuelven hasta diez fichas por página. El resto sigue los [límites de su contrato](provider-inventory.md). Una ficha de metadatos carece de formato de archivo y queda fuera de búsquedas con filtro de formato. El filtro de idioma normaliza códigos de dos o tres letras y las equivalencias habituales.
- Para carpeta o Shelfmark, envía el `result_id` elegido a `library_request_book` con el `library_id` de destino y una clave de idempotencia nueva. Si la solicitud anterior quedó sin respuesta, reutiliza la misma clave. Consulta el `job_id` local recibido mediante `library_job_status`.
- Con `action=acquire`, el servicio obtiene los bytes de la carpeta controlada y ejecuta la misma validación, conservación, cuarentena e importación que para una subida. Solo una importación preparada puede activar reglas del propio lector.
- Con `action=request`, Shelfmark recibe una solicitud de libro pendiente de revisión. Su estado remoto es `pending`, `fulfilled`, `rejected` o `cancelled`. Una solicitud satisfecha no acredita una importación en CWA ni una entrega. Tras revisar los derechos, el administrador puede obtener una copia autorizada en la interfaz. El volumen `providers/pending` está separado. Para una obra de circulación limitada, utiliza la subida individual del lector. Para circulación compartida, publica una copia revisada en `providers/approved`. Haz una nueva búsqueda de archivos y selecciona esa edición para importar.
- Si una fuente falla, `unavailable` identifica el origen afectado y se conservan los resultados de las demás. Con todas las fuentes apagadas se devuelve `provider_disabled`. Si un POST termina sin confirmación, revisa la cola de Shelfmark antes de repetirlo. La API nativa puede rechazar duplicados por título y autor de la misma cuenta administrativa.

### Probar el circuito local sin acceso externo

El inicializador de desarrollo permite la carpeta aprobada y deja vacía la selección remota. Con las carpetas locales creadas, copia una muestra sintética sin sobrescribir material previo.

```bash
cp -n tests/fixtures/valid.epub ".data/providers/approved/Taller - Brújula.es.epub"
```

Busca `Taller` con idioma `es` y formato `epub`. Importa el resultado en una biblioteca de prueba. Verifica el título interno **El viaje de la brújula**. Cambia de usuario y comprueba que el mismo identificador de resultado no funciona y que la biblioteca privada continúa oculta.

El catálogo de carpeta acepta nombres planos como `Autor - Obra.es.epub`. El idioma y el autor en el nombre son opcionales. Se admiten EPUB, PDF, MOBI, FB2, DOCX y CBZ hasta `MAX_BYTES`, con un máximo de 5.000 entradas. Usa archivos regulares completos, sin enlaces y con permisos de lectura para UID 1000. Para publicar de forma atómica prepara el archivo con nombre oculto en la misma carpeta y renómbralo al terminar. No montes subcarpetas privadas dentro del catálogo aprobado.

## Contrato y seguridad

La [versión estable v1.9.1](https://github.com/calibrain/shelfmark/releases/tag/v1.9.1), del 24 de diciembre de 2026, corresponde al [commit 56a553b](https://github.com/calibrain/shelfmark/tree/56a553b8eca7df81037214946cfd41bc1eb71eef) con [licencia MIT](https://github.com/calibrain/shelfmark/blob/v1.9.1/LICENSE). El 31 de diciembre [main tenía 15 commits adicionales](https://github.com/calibrain/shelfmark/compare/v1.9.1...39cf530f68da4f1d19b3c20794ac61eb9f4983c5), entre ellos cambios de OIDC y de búsqueda de ediciones. La configuración no depende de esos cambios. [El proyecto](https://github.com/calibrain/shelfmark/blob/v1.9.1/readme.md) mantiene el producto según la disponibilidad de sus responsables.

Se eligió la [variante Lite](https://github.com/calibrain/shelfmark/blob/v1.9.1/Dockerfile) sin Chromium. Con `docker buildx imagetools inspect ghcr.io/calibrain/shelfmark-lite:1.9.1` se verificaron los siguientes digests SHA-256. El índice sirve para ambas arquitecturas. Es la base del [Dockerfile local](../images/shelfmark/Dockerfile), que actualiza dos paquetes del sistema operativo y conserva el código de Shelfmark.

| Índice o plataforma | Digest |
| --- | --- |
| Índice Lite | `3c48526d7db3e028130854b0d77fb16102e64afd873a90ce308c0319312c0701` |
| Linux amd64 | `1b155d23bcbc1ff445fd6a9d069f2dd55db0c06b68be6c3c456946d9404fcf47` |
| Linux arm64 | `ee0161494221f02ced011656263819056b107fe70678563c82ecb6dd45f179ff` |

La [integración nativa de CWA](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/services/download_sources/shelfmark.py) admite esta versión y escoge una edición mediante `/api/releases` y `/api/releases/download`. Reconoce la copia por título y autor en la carpeta de ingesta. Se mantiene desconectada para evitar que un archivo eluda la revisión de derechos, el aislamiento de usuarios y la validación. Consulta el [contrato separado Library API v1](upstream-cwa.md).

| Función del adaptador | Contrato comprobado en v1.9.1 |
| --- | --- |
| Estado y autenticación | [GET /api/health](https://github.com/calibrain/shelfmark/blob/v1.9.1/shelfmark/core/system_routes.py#L249), GET /api/request-policy, GET /api/metadata/config |
| Buscar y resolver | [GET /api/metadata/search y GET /api/metadata/book/{provider}/{book_id}](https://github.com/calibrain/shelfmark/blob/v1.9.1/shelfmark/core/metadata_routes.py#L278) |
| Solicitar, consultar y cancelar | [POST y GET /api/requests, DELETE /api/requests/{id}](https://github.com/calibrain/shelfmark/blob/v1.9.1/shelfmark/core/request_routes.py#L669) |

La [clave completa](https://github.com/calibrain/shelfmark/blob/v1.9.1/docs/api-access.md) equivale al primer administrador y podría habilitar ejecución de scripts. La clave limitada solo sirve para `GET /api/stats`. No entregar ninguna clave a lectores, al modelo ni a CWA. El cliente usa la red privada `sources` en el mismo host por HTTP. Mantén la red exclusiva para estos dos contenedores. Si cambia el límite de confianza, establece TLS autenticado antes de transportar esa clave. Mantén desactivado el modo de depuración. Evita registrar cabeceras, URLs con consultas o respuestas de adquisición.

El adaptador usa un único origen Docker permitido sin redirecciones ni proxies heredados, respuestas de hasta 2 MiB sin compresión y espera de 10 s por operación HTTP. No admite URL, ruta, edición remota o identificador de usuario elegido por el lector. Los identificadores de Shelfmark están vinculados mediante firma al usuario, catálogo y tipo de operación. La consulta de estado comprueba además la marca de propietario en la solicitud y solo busca entre las 500 últimas. Las solicitudes antiguas, purgadas o de una clave anterior requieren revisión en Shelfmark. Solo se exponen campos de lectura autorizados, sin información sobre la biblioteca del administrador. La cancelación remota existe en el adaptador y queda reservada al flujo administrativo en la interfaz.

En la [revisión de avisos publicados](https://github.com/calibrain/shelfmark/security/advisories) constaban, entre otros, un [aviso de sesiones en 1.7.0](https://github.com/calibrain/shelfmark/security/advisories/GHSA-9gqw-mmp2-pjm8) y un [análisis de otra imagen de octubre](https://github.com/calibrain/shelfmark/security/advisories/GHSA-5p9r-9763-j3vc). Para evaluar Lite se necesita el escaneo del digest utilizado. Mantén los volúmenes separados, usuario 1000, sistema de archivos de solo lectura y directorios temporales en `/tmp` y `/home/shelfmark`. Este último es necesario para que arranque el contenedor. Evita [montar la configuración de CWA para autenticación](https://github.com/calibrain/shelfmark/blob/v1.9.1/docs/users-and-requests.md).

## Pruebas y extensiones

```bash
uv run --frozen pytest -q tests/test_providers.py
uv run --frozen python -m tests.live_shelfmark
```

La primera prueba utiliza respuestas sintéticas. La segunda obtiene el ID exacto de la imagen de Shelfmark del proyecto de desarrollo en marcha y crea un contenedor efímero sin red, sin datos del host ni puertos públicos. Comprueba autenticación, creación del primer administrador, políticas, solicitud, duplicado, consulta, cancelación y catálogo desactivado contra la imagen real. Una solicitud en Shelfmark sigue separada de una adquisición de archivo. Consulta el [ensayo de Gutenberg](acceptance.md) para el flujo de descarga directa.

El [generador de muestras](../tests/fixtures/generate.py) crea los originales con `uv run --no-project tests/fixtures/generate.py`. El propio generador documenta el comando adicional de Calibre para MOBI. El marcador de ruta insegura de `malicious.epub` es inerte. Nunca extraigas ese archivo. Comprobación opcional de calidad con [EPUBCheck v5.4.0](https://github.com/w3c/epubcheck/releases/tag/v5.4.0), cuyo ZIP oficial tiene SHA-256 `33350c61038e71dfb3d45a76aed04bf5481e6d5500cb780f6e98db8bbd15a28c`. Con `EPUBCHECK_JAR` apuntando al JAR de la distribución verificada, ejecuta desde la raíz del proyecto los siguientes comandos.

```bash
mkdir -p .audit
uv run --frozen python -c '
from pathlib import Path
from src.library.ingest import validate
source = Path("tests/fixtures/repair.epub").read_bytes()
Path(".audit/repaired.epub").write_bytes(validate(source, "epub", 30000000))
'
java -jar "$EPUBCHECK_JAR" tests/fixtures/valid.epub
java -jar "$EPUBCHECK_JAR" .audit/repaired.epub
```

En las pruebas del 31 de diciembre de 2026 ambas comprobaciones terminaron sin errores ni advertencias. El original `repair.epub` provocó el error previsto `PKG-006` antes de la reparación. Este control sobre las muestras no sustituye a la revisión editorial de cada título.

Para ampliar el sistema, consulta el [contrato del SDK, las capacidades y el ejemplo de adaptador](federation.md#contrato-de-desarrollo-y-modelo-de-datos). Mantén todos los archivos dentro del circuito de admisión verificada.
