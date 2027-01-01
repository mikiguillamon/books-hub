# ADR 0001 · Límites entre catálogo, solicitudes y entregas

Decisión adoptada para el entorno de pruebas el 31 de diciembre de 2026.

**Conservar las versiones estables sin forks.** CWA administra Calibre, usuarios, bibliotecas y conversiones. La integración usa sus sesiones y API v1. El coste es custodiar una credencial por lector mientras la versión instalada requiera sesiones. No se monta la configuración de CWA en ningún otro servicio. No se edita ninguna base de terceros.

**Separar adquisición y distribución.** La clave de escritura de Shelfmark tiene privilegios elevados. Solo se usa en red privada con rutas fijas. Las solicitudes se revisan. Un operador publica material autorizado en una carpeta de solo lectura para el adaptador. Esta frontera conserva la trazabilidad y evita que una descarga de procedencia incierta active una regla.

**Usar una sola cola de envío.** El autoenvío de CWA carece de controles suficientes ante entrega ambigua y varias cuentas. El servicio propio procesa únicamente importaciones que puede relacionar con una identidad fiable. Una alta directa en CWA queda fuera de las reglas. SMTP queda sin configurar en CWA. Las reglas se evalúan al completar la ingestión y se vuelven a comprobar al enviar.

**Aislar la interfaz de gestión.** La UI de CWA gestiona el catálogo y la de Shelfmark las solicitudes. El panel adicional solo maneja las funciones que faltan. Se conserva un ingreso público único con cookies seguras y se exige un canal privado para administración y MCP. El panel acepta la sesión CWA del lector en el origen HTTPS configurado. El acceso de mantenimiento conserva una clave propia y el MCP remoto solo recibe la clave de lectura.

**Usar el enlace configurable de CWA.** Se reutiliza la barra lateral sin modificar la aplicación upstream. Al abrir el formulario y en cada petición se vuelve a consultar la identidad mediante la API de CWA. El coste es una consulta adicional por petición y la necesidad de coordinar cambios de contraseña con el cliente de servicio. Una sesión de lector permite gestionar sus envíos y aprobaciones. Las cuentas administradoras se mantienen separadas.

**Escalar cuando se mida la necesidad.** No se necesitan Redis ni un servidor SQL en esta fase. Si la espera de la cola, el tamaño del historial o la necesidad de varios escritores supera el objetivo operativo, migrar el ledger propio a PostgreSQL con reservas transaccionales y probar de nuevo las interrupciones. CWA seguirá siendo propietario de su propia base.
