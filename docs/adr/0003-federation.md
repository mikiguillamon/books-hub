# ADR 0003 · Federación, selección y procedencia

Adoptada el 1 de enero de 2027 para pruebas locales. Ver [auditoría inicial](../provider-audit.md), [referencias](../provider-references.md) y [contratos de las fuentes](../provider-inventory.md).

## Decisión

Mantener el puente, SQLite y las plantillas existentes. El registro contiene adaptadores revisados y manifiestos v1 en código. El panel privado guarda instancias declarativas. Nada en el formulario puede designar un módulo, comando, cabecera arbitraria o ruta del host. El proceso de admisión, los originales y todas las escrituras en CWA conservan los límites de los [ADR 0001](0001-library.md) y [0002](0002-images.md).

La biblioteca necesita una autoridad de administración distinta del acceso a la búsqueda. Exigir tanto el permiso de proveedor como el de administración en la entrada privada. Usar [Fernet](https://cryptography.io/en/latest/fernet/) para los secretos editables. `cryptography` ya formaba parte de la instalación de producción por PyJWT. Se declara como dependencia directa y el lock mantiene versiones y hashes. Guardar la clave fuera del ledger evita incluirla en la misma copia que las credenciales. La autorización se concede por colección a los lectores habilitados. Las fuentes personales con derechos exclusivos deben seguir la subida privada.

El gestor limita búsquedas concurrentes y comprueba la revisión de cada fuente. Reintenta lecturas transitorias en los adaptadores nuevos. Conserva el contrato de un acceso por acción de Gutenberg. Ante cambios de origen o política los resultados y seguimientos antiguos pierden validez. El operador necesita renovar los deseos afectados. Las consultas y las descargas tienen límites independientes de la cola de efectos. Una descarga fallida afecta a esa adquisición. La cola de envío conserva un único escritor y la clave de cuenta y contenido.

## Consecuencias

- Los identificadores y la procedencia se guardan por lector. Cada edición conserva idioma y traductor. Una coincidencia aproximada sirve para comparar. La selección de una edición basta para importarla y entregarla según las preferencias del lector. Un deseo puede solicitarse por título sin ISBN. Se evitan pedidos basados solo en similitud.
- El perfil web prioriza EPUB y permite FB2, DOCX y MOBI sin DRM para conversión en CWA con oferta autorizada. El adaptador de Gutenberg consulta el índice por OPDS y obtiene únicamente el EPUB identificado en un espejo fijo. La entrada de catálogo no controla el destino de red. Evita someter automáticamente PDF externos a conversión. El flujo manual conserva el contrato anterior de CWA. No se ejecutan Calibre ni Java en el puente. EPUBCheck queda como control editorial independiente y reproducible.
- El panel consulta progresivamente por POST con CSRF. Se conserva la ruta exacta del proxy y no se necesita WebSocket, un segundo servidor ni una conexión persistente. El catálogo de CWA sigue disponible ante un fallo externo.
- Una instancia de puente es el límite operativo. La caché, las cuotas y las estadísticas de red reinician con el proceso. Para varias réplicas habría que coordinar cuotas, sesiones, reservas y un único líder de envío. Evitar otras bases, Redis, colas externas y sincronizadores mientras este volumen no lo justifique.
- El adaptador genérico no resuelve todas las variantes de OPDS ni recorre un repositorio OAI completo. Los límites de lectura, la exclusión de enlaces entre dominios y la negativa a seguir redirecciones reducen cobertura. Se exige un contrato documentado y revisado para ampliarla.
