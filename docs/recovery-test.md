# Reiniciar CWA durante una conversión

El [ensayo](../tests/live_recovery.py) usa la imagen Docker del servicio `cwa` en ejecución en el proyecto `personal-library-dev`. Exige un único contenedor de referencia y obtiene su identificador de imagen. El servicio de desarrollo continúa funcionando. La prueba crea otra instancia con un núcleo, 2 GiB de memoria, red `none`, sin puertos publicados y sin montar datos del host. El volumen de cada ruta declarada por la imagen es anónimo y nuevo.

## Ejecución

Desde la raíz, con el proyecto de desarrollo ya arrancado y su motor Docker seleccionado, ejecuta `uv run --frozen python -m tests.live_recovery`. En macOS, si utilizas la VM específica de este proyecto, puedes seleccionar el motor para una única ejecución en una subshell.

```sh
(
  export LIMA_HOME="$PWD/.audit/lima"
  export DOCKER_HOST="unix://$LIMA_HOME/lib/sock/docker.sock"
  export UV_CACHE_DIR="$PWD/.audit/uv"
  unset DOCKER_CONTEXT
  test "$(docker info --format '{{.Name}}')" = lima-lib || exit 1
  uv run --frozen python -m tests.live_recovery
)
```

El ensayo añade 160 secciones identificables al FB2 sintético del repositorio. Cada sección contiene 200 párrafos de relleno para ampliar el intervalo de observación del proceso en ARM64. Con 80 párrafos la sonda no siempre lo alcanzaba antes de que terminase. Usa las credenciales de fábrica solo en la red de bucle local de la nueva instancia. Envía el libro una sola vez por HTTP y espera a que el proceso real `ebook-convert` haya consumido al menos 0,7 segundos de CPU. Suspende el conversor para que no termine entre la observación y el corte. Comprueba los bytes de entrada y el estado `importing`, interrumpe exclusivamente la instancia de prueba con SIGKILL y verifica el código de salida 137.

Después arranca la misma instancia, espera a que CWA recupere el identificador de subida original y comprueba el estado `done`. Descarga el EPUB, valida el ZIP, busca los 160 marcadores y verifica que hay un único libro con el título esperado. Después comprueba la política activa de ImageMagick, el rechazo de FITS, MVG, PS y XPS, el renderizado de la primera página del PDF sintético y la transformación de una portada JPEG de 800 × 1200 en una miniatura WebP de 170 × 255 mediante la API de CWA. La prueba elimina su contenedor y sus volúmenes anónimos al terminar. No lee ni modifica SQLite directamente.

El tiempo mostrado empieza justo antes del segundo arranque e incluye las comprobaciones y tres segundos de espera adicional. La huella SHA-256 corresponde al EPUB descargado en esa ejecución. Puede variar al convertir otra vez el mismo contenido. El ensayo comprueba la recuperación de una conversión interrumpida en CWA. El fallo del trabajador de envíos y la restauración de una copia de seguridad se verifican por separado.
