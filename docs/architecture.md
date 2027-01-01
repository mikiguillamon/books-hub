# Arquitectura y versiones

```mermaid
flowchart LR
  CF[Cloudflare] -. HTTPS .-> T[Coolify / Traefik]
  T -. Catálogo HTTPS .-> N[edge :8080]
  N --> C[CWA :8083]
  N -. /control con sesión CWA .-> B
  C --> D[(Catálogo, config, ingest y originales CWA)]
  P[Panel privado /control] --> B[bridge :8000]
  G[Conector privado en Intelligence Layer] -. Bearer y referencia .-> M[/mcp/]
  M --> B
  I[Cliente HTTP autorizado] -. Transferencia binaria .-> B
  B -->|Sesión y CSRF del lector| C
  B -. Búsqueda y lectura HTTPS .-> F[Catálogos y archivos autorizados]
  B --> L[(Ledger, originales, versiones, cuarentena)]
  B -->|API privada| S[Shelfmark Lite :8084]
  S --> R[Pendientes del operador]
  R -. Validación de derechos .-> A[Carpeta aprobada]
  A -->|Solo lectura| B
  B -. SMTP autenticado con TLS .-> K[Send to Kindle]
  K -. Cuenta Amazon .-> E[Kindle y apps]
```

Las líneas discontinuas describen conexiones pendientes o acciones humanas. Las redes `catalog` y `sources` son internas por defecto. Solo `edge` y `bridge` tienen redes adicionales de ingreso y salida, respectivamente. El override de desarrollo permite alcanzar los servicios con puertos locales. En desarrollo Docker solo enlaza a loopback. El panel admite la [sesión del lector](infra.md#una-sola-sesión-de-lector) en la ruta exacta del catálogo y conserva una entrada independiente en el origen privado. En producción, el único destino previsto del proxy público es `edge`. La configuración de red de Coolify y del gateway se valida tras el alta. Ningún contenedor administra Docker.

## Matriz de capacidades

| Función | Componente disponible | Decisión aplicada |
| --- | --- | --- |
| Usuarios, catálogo, búsqueda, lectura y ACL | [CWA 5.0.0](upstream-cwa.md) | Sesión independiente y comprobación del ID en cada operación. El alcance compartido depende de los perfiles de CWA. |
| Ingestión y conversión | CWA, Calibre, reparación, tareas y revisión | Validación previa, SHA-256, conservación por contenido y cuarentena. Entrega por la API multipart con destino explícito. CWA genera el manifiesto y mueve el archivo. |
| Duplicados y ediciones | Hash local y candidatos de CWA | Dedupe por lector y biblioteca, separado de los permisos. Revisar ISBN, título, autor, edición e idioma antes de fusionar en la interfaz. |
| Cuentas, dispositivos y reglas | CWA admite direcciones y autoenvío básico | Panel independiente, verificación de posesión, filtro por usuario, biblioteca, origen, idioma y estante. Un único emisor, con estados y reintentos. |
| Solicitudes y catálogo externo | [Shelfmark Lite 1.9.1](providers.md) | Solicitud revisada en Shelfmark, clave de servicio privada. Adaptador de carpeta para material previamente aprobado. No hay indexadores activos. |
| Gestión conversacional | [SDK MCP 2.4.1](https://github.com/modelcontextprotocol/python-sdk/releases/tag/v2.4.1) | Un catálogo tipado en `/mcp` con credenciales individuales, compartidas y de servicio, y aprobación en el panel para borrados. |
| Transferencia de archivos | [Contrato de adjuntos y API binaria](mcp.md) | Referencias temporales y URLs públicas seguras por defecto en nuevas instalaciones. Los fragmentos binarios comparten ledger, admisión y entrega con las descargas por referencia. |
| Operación | Coolify y Sentinel, Docker, restic, GitHub Actions | Healthchecks, alertas, copias coordinadas, restauración offline, análisis y promoción protegida. |

## Imágenes base fijadas por digest

| Componente | Referencia y digest del índice |
| --- | --- |
| CWA | `crocodilestick/calibre-web-automated:v5.0.0@sha256:96b653d693a644ef3d6daae5705b363df7db859ba0cc9c486467ee0c96262dec` |
| Shelfmark | `ghcr.io/calibrain/shelfmark-lite:1.9.1@sha256:3c48526d7db3e028130854b0d77fb16102e64afd873a90ce308c0319312c0701` |
| Proxy | `ghcr.io/nginx/nginx-unprivileged:1.30.9-alpine@sha256:b9d79d7aac95e04034fa9db151ec63d82bf3f9dd5fdeca24407901e1e9ff8509` |
| Python | `python:3.14-alpine@sha256:9d944bbbe74e157fd2489f44c5217fdf29c5edde90a11f1a99626570ae0ce193` |
| Instalador de compilación | `ghcr.io/astral-sh/uv:0.12.0@sha256:606e70c71c852d03f611b1e56a195d08648507018a7057fab82c4974c4eae105` |
| Trivy | `aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36` |

Las cuatro imágenes finales se construyen localmente. Los Dockerfile aplican mínimos a paquetes Alpine y [capas de seguridad para CWA y Shelfmark](adr/0002-images.md). Pueden resolverse parches posteriores. Para reproducir un binario concreto, guardar además los digests y SBOM del resultado de cada build aprobado. Volver a escanear al cambiar arquitectura. El motor de conversión se obtiene dentro de la imagen de CWA.

## Propiedad y persistencia

| Directorio bajo DATA_ROOT | Contenedor y ruta | Autoridad |
| --- | --- | --- |
| `cwa-config` | cwa /config | Cuentas, tareas y configuración de CWA |
| `library` | cwa /calibre-library | Archivos, metadatos y SQLite de Calibre |
| `ingest` | cwa /cwa-book-ingest | Cola de consumo exclusivo |
| `cwa-originals` | cwa /cwa-originals | Carpeta que CWA inspecciona |
| `shelfmark-config` | shelfmark /config | Usuarios, solicitudes y ajustes propios |
| `providers/pending` | shelfmark /books | Pendientes de revisión |
| `providers/approved` | bridge /approved | Solo lectura para el servicio |
| `state` | bridge /state | library.db, staging, originals, quarantine, versions y fragmentos temporales en transfers |

La [federación](federation.md) añade un grupo acotado de consultas y dos hilos de lectura para descargas y deseos. El [ADR 0003](adr/0003-federation.md) define los permisos y el modelo operativo. Un proceso de Uvicorn, un trabajador de efectos y un bloqueo de archivo local evitan dos emisores simultáneos. El mutex serializa transacciones cortas. Las llamadas de red se hacen fuera de las transacciones. El estado `submitting`, `mutating` o `sending` se confirma antes del efecto remoto. Un cierre inesperado deja estos trabajos en `uncertain`. Una conversión con identificador conocido se vuelve a consultar. Nunca se reenvía el archivo si el historial de CWA se ha perdido.

La misma clave con argumentos diferentes se rechaza. Los reintentos SMTP mantienen Message-ID y hash. La deduplicación de envío usa lector, cuenta y hash del contenido, incluso si varias reglas seleccionan dispositivos diferentes. Regla y destinatario quedan en el trabajo. Solo se puede repetir expresamente desde el panel con motivo. Los sondeos y los reenvíos explícitos quedan fuera del mecanismo de supresión habitual.

Los originales validados se crean con permisos 0400 y publicación atómica mediante enlace duro, sin reemplazo. Esta protección de aplicación no constituye almacenamiento WORM. Los archivos inválidos quedan aislados. El espacio de originales, derivados y cuarentena debe presupuestarse por separado. El propietario decide su política de purga.
