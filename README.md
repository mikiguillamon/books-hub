# Biblioteca personal

Catálogo privado en Calibre-Web Automated, solicitudes en Shelfmark y un servicio de integración para importar, aprobar y enviar libros a Kindle. El catálogo sigue siendo utilizable si un proveedor externo deja de responder.

**Estado** · Probado en Linux ARM64 con datos sintéticos. El bridge incorpora [Books Hub MCP](docs/mcp.md) con permisos por credencial, importación por referencia HTTPS pública y subida binaria privada. Las instalaciones nuevas permiten orígenes HTTPS públicos seguros de forma predeterminada. La transferencia de un adjunto real de ChatGPT a través de Intelligence Layer sigue pendiente de aceptación. Consulta los [resultados y límites](docs/acceptance.md), el [análisis de vulnerabilidades](docs/risk.md) y el [despliegue con Coolify](docs/infra.md).

## Añadir un libro

Con un cliente habilitado para la [API MCP privada](docs/mcp.md#adjuntos-de-chatgpt), puedes importar un archivo por referencia autorizada o por transferencia binaria. El trabajo indica cuándo aparece el libro en la biblioteca, si requiere revisión y qué entregas han quedado en cola.

Con el [acceso integrado](docs/infra.md#una-sola-sesión-de-lector), inicia sesión en la biblioteca, entra en **Añadir libros y Kindle**, elige los archivos y pulsa **Añadir a mi biblioteca**. Cuando aparezca **En biblioteca** puedes abrir el libro directamente. El envío automático requiere una regla activa y un dispositivo verificado.

Puedes [buscar ediciones y traducciones](docs/federation.md), guardar deseos e importar EPUB autorizados sin salir de tu cuenta de lector. La administración de fuentes se mantiene en el panel privado. Consulta el [inventario de catálogos](docs/provider-inventory.md) para saber cuáles ofrecen solo metadatos. Para las próximas importaciones, [activa el envío automático a tu Kindle](docs/kindle-onboarding.md#activar-todos-los-envíos-a-un-kindle) con el código del documento de prueba.

## Arranque local

Necesitas Docker Engine con BuildKit, Compose v2 o posterior, Git, Make, Node.js 22 para probar el formulario y [uv](https://docs.astral.sh/uv/). Python 3.14 se selecciona desde el proyecto. Reserva unos 6 GiB de RAM y espacio para las imágenes y el corpus. Las pruebas usan libros sintéticos y mantienen desactivada la salida SMTP.

```sh
make init
make dev
make lint test live
node --test tests/upload.test.mjs tests/discovery.test.mjs
```

- Ejecuta `make init` una sola vez por entorno limpio. Crea un `.env` privado con contraseñas y claves aleatorias y prepara `.data`. Nunca sustituyas ese archivo si los datos ya existen. En Linux con UID distinto de 1000, asigna al UID y GID 1000 los ocho directorios de montaje indicados en [arquitectura](docs/architecture.md) antes de arrancar. La CI incluye el ejemplo.
- `make dev` construye las cuatro imágenes y recrea los contenedores de desarrollo conservando los montajes. Espera a que estén sanos y prepara dos usuarios de prueba. Termina primero las conversiones activas. La recreación evita que Compose conserve un contenedor cuyo identificador anterior ya no pueda exportarse para análisis. La primera compilación descarga dependencias y compila ImageMagick desde las fuentes firmadas de Debian. La variante local de CWA prescinde de Google Drive. Consulta las [decisiones de seguridad](docs/adr/0002-images.md). La primera conexión rota la contraseña de fábrica de CWA. El bootstrap comprueba el identificador de desarrollo y usa exclusivamente loopback. Mantén el equipo restringido durante el primer arranque.
- `make live` añade el corpus, ensaya la compartición y revocación, prueba el MCP sobre HTTP y usa un transporte de correo en memoria. La primera ejecución importa además un libro sintético por la carpeta aprobada y prueba una regla automática. Las siguientes comprueban que se conserva. Se valida el proxy y se prueban Shelfmark y el [reinicio durante una conversión](docs/recovery-test.md) en contenedores efímeros sin red. Para detener conservando los datos, usa `make stop`.
- `make backup-check` requiere restic. Usa un repositorio temporal cifrado y una simulación de Docker. En el host Linux del motor, `scripts/scan.sh` analiza un stack activo y guarda los SBOM y hallazgos en `.audit/reports/`. No monta el socket en el escáner.

| Interfaz en desarrollo | Acceso |
| --- | --- |
| [Catálogo](http://127.0.0.1:18083) | Usuarios `reader1` y `reader2`, campos `name` y `password` del secreto `LIBRARY_USERS`. Administrador local con `CWA_DEV_PASSWORD`. |
| [Panel privado](http://127.0.0.1:18080/control) | Campo `panel` de cada lector. Importaciones, cuentas, dispositivos, reglas, aprobaciones e incidencias. |
| [Shelfmark](http://127.0.0.1:18084) | Requiere el [alta de administrador](docs/providers.md). No se activa ningún catálogo comercial. |
| MCP | `http://127.0.0.1:18080/mcp` mediante el SDK y una clave individual de lectura o escritura. |

### Alternativa local con Lima

Si Docker Desktop no tiene espacio y ya dispones de Lima en macOS, usa `scripts/lima-dev.sh start` desde la raíz en lugar de los dos primeros comandos. Después, `scripts/lima-dev.sh test`, `scripts/lima-dev.sh scan`, `scripts/lima-dev.sh status` y `scripts/lima-dev.sh stop`. La máquina Linux se guarda en `.audit/lima`, sin directorios compartidos. Usa el motor de esa máquina solo durante esos comandos. Sus datos están en la ruta equivalente de `.data` **dentro de la máquina virtual**. Evita mezclar motores con el mismo archivo de credenciales.

## Para lectores y administradores

1. [Crear perfiles, importar y configurar Kindle](docs/kindle-onboarding.md).
2. [Configurar solicitudes y proveedores](docs/providers.md).
3. [Conectar Intelligence Layer y comprobar permisos](docs/mcp.md).
4. [Preparar Coolify y Cloudflare](docs/infra.md). Revisa [seguridad](docs/security.md) antes de habilitar tráfico.
5. [Monitorizar, respaldar, restaurar y volver atrás](docs/runbook.md).

## Para mantenimiento

Consulta el [diagrama y matriz](docs/architecture.md), los [acuerdos técnicos](docs/adr/0001-library.md), la [evidencia de CWA](docs/upstream-cwa.md), el [informe de pruebas](docs/acceptance.md) y [AGENTS.md](AGENTS.md). `uv.lock` fija dependencias. Las acciones de GitHub se fijan por commit y las imágenes externas por digest. La promoción automática se activa con la variable de repositorio `DEPLOY_TARGET` después de configurar Coolify. No se guardan secretos del servidor en GitHub.
