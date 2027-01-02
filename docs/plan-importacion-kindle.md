# Plan de cierre de importación y Kindle

## Importación de archivos grandes

- [x] Verificar el límite de configuración, la publicación de esquemas y los desplazamientos de la transferencia binaria. Mantener el límite de correo separado.
- [x] Conservar la descarga en un temporal privado durante la admisión. Compartir la ruta de validación entre adjuntos, URL, lotes y subidas binarias. Probar reanudación, limpieza, deduplicación, interrupciones y cuotas con archivos sintéticos.
- [x] Elevar el máximo configurable del bridge a 100.000.000 bytes. Verificar EPUB y PDF en CWA de desarrollo. Evaluar 200.000.000 bytes como ampliación posterior con un ensayo de carga propio.
- [x] Añadir admisión de un EPUB o PDF dentro de un ZIP por las entradas MCP. Limitar tamaño, número de entradas, profundidad y compresión. Validar todas las rutas y abrir el libro en un temporal independiente. Comprobar el hash del ZIP al recibirlo y deduplicar por el libro interior. Ignorar auxiliares reconocidos. Para un ZIP con varios libros, exigir selección individual hasta validar el contrato de trabajos hijos, reanudación y resultados parciales.
- [ ] Pasar pruebas, CI y controles de operación. Usar una revisión publicable independiente de Amazon. Conservar configuración anterior y una ruta de reversión. Verificar el esquema y el estado terminal desde Intelligence Layer después del despliegue.

## Entrega y conciliación con Amazon.es

El envío HTTP de terceros y los clientes experimentales de inventario se documentan en la [guía de Amazon.es](books-hub-kindle.md). La interfaz de portabilidad de Amazon es de lectura. El canal web de 200 MB se verificó en el piloto asistido. Para automatizar un canal desde producción hace falta verificar que Amazon permite ese uso y cómo autoriza una aplicación.

1. **Inventario.** Cotejar una exportación oficial autorizada con dos documentos sintéticos, una compra de solo lectura y dos dispositivos. Registrar qué IDs son estables y distinguir una retirada local de una ausencia en la nube. Si el origen solo ofrece instantáneas, conservar observaciones idempotentes. Una ausencia remota jamás elimina el ejemplar local.
2. **Entrega desatendida.** Probar únicamente un canal permitido para una aplicación, con EPUB sintético de más del límite efectivo del correo. Exigir identidad del documento archivado, lectura en Kindle e iOS y un resultado verificable tras interrumpir el trabajador. Reutilizar la cola, la autorización y el ledger de envíos. Preservar el estado incierto hasta conciliarlo.
3. **Colecciones y borrado.** Validar cada lectura y escritura por separado. Conciliar cambios comparando ambos estados con la última observación común. Dar prioridad a Calibre ante conflicto. Solo borrar documentos personales de referencia exacta después de una baja local confirmada y verificar la ausencia en la nube. Probar con documentos sintéticos antes de cotejar Off-Campus sin reenviarlo.
4. **Lectura.** Conservar la sincronización Kindle–iOS comprobada. Una integración de progreso y anotaciones requiere asociación inequívoca a la misma edición y pruebas de cambios simultáneos antes de activarse.
5. **Promoción.** Activar cada capacidad probada por separado. Ensayar duplicados, sesiones caducadas, resultados parciales y recuperación. Si Amazon carece de una interfaz autorizada para una capacidad, mantener su estado pendiente en producción.

La búsqueda e importación por Z-Library es opcional. El informe de aceptación distingue el ensayo automatizado, CWA real, producción y la comprobación física en dispositivos.
