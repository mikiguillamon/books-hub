# ADR 0002 · Capas de seguridad de las imágenes

Decisión adoptada en desarrollo el 31 de diciembre de 2026. El objetivo es retirar estas capas cuando las imágenes oficiales resuelvan los avisos. Los cuatro servicios se construyen desde Compose con BuildKit. Se conservan las bases estables por digest, el código de las aplicaciones, sus inicializadores, los UID de ejecución y los volúmenes. Hay cambios en dependencias, un manifiesto de requisitos y la política local de ImageMagick.

## Motivo y alcance

- [CWA v5.0.0](https://github.com/crocodilestick/Calibre-Web-Automated/releases/tag/v5.0.0) incluye libxml2 de Debian 13 basada en 2.9.14. [CVE-2026-6653](https://security-tracker.debian.org/tracker/CVE-2026-6653) sigue afectando a esa rama. La nueva ABI de libxml2 no se puede sustituir con un enlace simbólico. Desinstalarla directamente también quita ImageMagick, necesario para portadas y miniaturas.
- [Shelfmark Lite 1.9.1](https://github.com/calibrain/shelfmark/releases/tag/v1.9.1) dispone de la corrección de [shadow en Debian](https://security-tracker.debian.org/tracker/source-package/shadow). El [Dockerfile](../../images/shelfmark/Dockerfile) actualiza `passwd` y `login.defs` con mínimo `1:4.17.5-0+deb13u1` y vuelve al usuario 1000. Se retiran curl, Kerberos y las herramientas opcionales de túneles y administración de red. El healthcheck usa Python en loopback.
- El criterio de promoción permanece intacto. Se detiene ante cualquier crítica o alta con versión corregida disponible. No se utilizan excepciones de CVE. El [resumen](../scan-summary.json) conserva también todos los identificadores de gravedad alta.

## CWA y procesamiento de documentos

El [Dockerfile](../../images/cwa/Dockerfile) construye [ImageMagick de Debian](https://security-tracker.debian.org/tracker/source-package/imagemagick) en una etapa separada desde los repositorios firmados de trixie. El [script](../../images/cwa/build-wand.sh) usa el código fuente con los parches de la distribución, mínimo `8:7.1.1.43+dfsg1-1+deb13u16`, compilación endurecida y `--without-xml`. La imagen final incorpora las bibliotecas compartidas Q16 y la licencia en el paquete local `library-magickwand`. Declara la fuente y versión originales para conservar la trazabilidad de los avisos. La configuración común de Debian tiene que coincidir con esa versión exacta.

Se retiran libxml2 y libxslt del sistema y los binarios y bibliotecas anteriores de ImageMagick. El proyecto consume Wand, no invoca la CLI de ImageMagick. Permanecen dos implementaciones de XML independientes en la imagen analizada, lxml con 2.14.6 y Calibre con 2.15.4. Revisar también estas copias al cambiar la base, pues un inventario de paquetes del sistema puede omitir bibliotecas incorporadas.

El inicializador de CWA enlaza la [política por defecto](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/root/defaults/policy.xml). Se mantienen sus límites y se añade una [lista de formatos permitidos](https://imagemagick.org/security-policy/) para JPEG, PNG, WebP, BMP, GIF, TIFF y lectura de PDF. Quedan fuera SVG por ImageMagick, los formatos científicos y vectoriales no necesarios y las escrituras PDF. Esto restringe la superficie de [FITS](https://security-tracker.debian.org/tracker/CVE-2026-151153) y [MVG](https://security-tracker.debian.org/tracker/CVE-2026-151767). Los avisos siguen contabilizados. El [ensayo en ejecución](../recovery-test.md) exige rechazos de política explícitos y comprueba PDF, JPEG y WebP.

## Aislamiento y dependencias del sistema

El supervisor de CWA requiere curl. Se actualizan exclusivamente curl y libcurl desde [trixie-backports](https://backports.debian.org/Instructions/) con mínimo 8.21.0 y se retira esa fuente APT al terminar. No se mezclan repositorios de otras distribuciones. Se retiran xdg-utils y mount de CWA y se mantiene el locale C.UTF-8. Solo se conservan seis capacidades para la inicialización de volúmenes y procesos. Shelfmark, el proxy y el servicio propio se ejecutan sin capacidades. La aplicación no recibe el socket de Docker.

La configuración de producción no da salida directa a Internet a CWA ni a Shelfmark. Habilitar `CWA_OFFLINE=false` o `SHELFMARK_OFFLINE=false` de forma individual solo para integraciones autorizadas. Recrear la red correspondiente y comprobar rutas, DNS y que el proxy de despliegue no haya adjuntado redes adicionales. En desarrollo se conserva la publicación local en loopback. Los [avisos restantes](../risk.md) se evalúan sin excluir incidencias.

## Compatibilidad de Python

El [delta](../../images/cwa/security.in) se instala sobre el intérprete de la imagen con [ruedas fijadas por hash](../../images/cwa/security.txt). `pip check` comprueba las dependencias entre distribuciones instaladas. Algunas versiones exceden los máximos del [manifiesto de CWA](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/requirements.txt), entre ellas cryptography, requests y py7zr. Se conservan los avisos de versión del programa. Los instaladores pip y ensurepip del sistema se retiran de la imagen de ejecución.

El conector de Google Drive queda fuera de esta instalación local. [PyDrive2 1.21.3](https://pypi.org/pypi/PyDrive2/1.21.3/json) impide las versiones corregidas de cryptography y pyOpenSSL. Se elimina el paquete y su declaración obligatoria exacta en la imagen. Si el manifiesto cambia, falla la construcción para forzar revisión. [CWA maneja la ausencia del conector](https://github.com/crocodilestick/Calibre-Web-Automated/blob/v5.0.0/cps/gdriveutils.py). No migrar configuraciones que dependan de Google Drive a esta variante. No se han certificado los complementos opcionales ni la lectura de CB7 con la nueva API de py7zr.

## Operación

En [backup](../../backup/Dockerfile) se construye restic 0.20.0 con Go 1.27.5, hashes de módulo y actualización de las dependencias de x/net. Los seis bloqueos del binario inicial desaparecieron en ARM64. Mantener el chequeo de módulos, la licencia, Trivy y el ensayo de restauración. El túnel usa la imagen oficial por digest. La variante MCP reutiliza la base sin privilegios del proxy y un archivo de configuración independiente.

## Actualizar y retirar la capa

1. Revisar las publicaciones estables, digests, restricciones y avisos. Dependabot vigila los contextos Docker. Para cada nueva base probar primero la oficial en aislamiento y comparar el inventario.
2. Actualizar solo las entradas necesarias de `images/cwa/security.in`. Regenerar el archivo de hashes desde la raíz con el comando siguiente y revisar el cambio de paquetes y procedencia.

   ```sh
   uv pip compile --no-deps --generate-hashes --universal --python-version 3.13 --only-binary=:all: images/cwa/security.in -o images/cwa/security.txt
   ```

3. En desarrollo o staging aislado ejecutar `docker compose build --no-cache --pull cwa shelfmark` para renovar APT. Regenerar las dos etapas juntas al cambiar el paquete fuente. Verificar `make dev`, `make lint test live`, la restauración y `scripts/scan.sh` en la arquitectura objetivo. En Lima usar el [flujo local](../../README.md). Almacenar el SBOM y la imagen exacta aprobada. APT resuelve versiones durante la construcción y un segundo build puede ser diferente.
4. Si la base resuelve un grupo de avisos, retirar su ajuste y la comprobación específica correspondiente en el mismo PR. Conservar controles de gravedad, SBOM y funcionalidad. Rehabilitar Drive solo cuando el conector sea compatible y exista una necesidad explícita.
5. Ante regresión detener la promoción y seguir el [procedimiento de rollback](../runbook.md). Evitar exponer al público el digest inicial con la vulnerabilidad crítica.
