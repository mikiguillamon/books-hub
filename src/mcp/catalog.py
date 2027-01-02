"""Tool descriptions, strict argument schemas, and required grants."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Id = Annotated[int, Field(gt=0, le=2147483647)]
Token = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Text = Annotated[str, Field(min_length=1, max_length=160)]
ProviderName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{1,31}$")]
DeliveryMode = Literal["rules", "none", "device"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Page(Input):
    page: Id = 1
    per_page: int = Field(20, ge=1, le=50)


class Search(Page):
    query: str = Field(default="", max_length=160)
    library_id: Id | None = None


class Book(Input):
    book_id: Id


class Status(Input):
    job_id: Token


class External(Input):
    query: Text
    provider: ProviderName | None = None
    availability: Literal["acquire", "metadata", "request", "visit"] | None = None
    language: str | None = Field(default=None, pattern="^[a-z]{2,3}$")
    formats: list[Literal["epub", "mobi", "pdf", "docx", "cbz", "fb2"]] = Field(
        default_factory=list, max_length=6
    )
    cursor: int = Field(default=0, ge=0, le=499)


class Write(Input):
    idempotency_key: str = Field(pattern=r"^[a-zA-Z0-9_.-]{8,100}$")


class Import(Write):
    library_id: Id


class Request(Import):
    result_id: str = Field(
        pattern=r"^(?:[a-z][a-z0-9_-]{1,31}:[a-f0-9]{64}|shelfmark:[A-Za-z0-9_-]{1,96}:[a-f0-9]{32})$"
    )
    delivery: DeliveryMode = "rules"
    device_id: Token | None = None


FileName = Annotated[str, Field(max_length=255)]
Mime = Annotated[str, Field(max_length=128)]
Hash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Size = Annotated[int, Field(gt=0, description="Exact file size in bytes")]


class Attachment(Input):
    download_url: str = Field(min_length=12, max_length=8192, repr=False)
    file_id: str = Field(min_length=1, max_length=256)
    mime_type: Mime = ""
    file_name: FileName = ""
    size: Size | None = None
    sha256: Hash | None = None


class ImportOptions(Import):
    delivery: DeliveryMode = "rules"
    device_id: Token | None = None
    review: bool = False


class ImportFile(ImportOptions):
    file: Attachment
    sha256: Hash | None = None
    size: Size | None = None


class ImportURL(ImportOptions):
    download_url: str = Field(min_length=12, max_length=8192, repr=False)
    reference_id: Text
    filename: FileName = Field(min_length=1)
    mime_type: Mime = ""
    size: Size
    sha256: Hash


class ImportBatch(ImportOptions):
    files: list[Attachment] = Field(min_length=1, max_length=4)


class UploadBegin(ImportOptions):
    filename: FileName = Field(min_length=1)
    mime_type: Mime = ""
    size: Size
    sha256: Hash


class Cover(Write, Book):
    file: Attachment


class Delivery(Write, Book):
    device_id: Token | None = None
    delivery_method: Literal["smtp", "direct"] = "smtp"
    format: Literal["epub", "pdf"] = "epub"


class BatchDelivery(Write):
    book_ids: list[Id] = Field(min_length=1, max_length=10)
    device_id: Token


class Resend(Write):
    delivery_id: Token
    reason: str = Field(min_length=4, max_length=200)


class ProviderSwitch(Write):
    provider: ProviderName
    enabled: bool


class Device(Input):
    device_id: Token


class LibrarySelector(Input):
    library_id: Id | None = None


class InspectFormat(Book):
    format: Literal["epub", "pdf"] = "epub"


class DownloadFormat(InspectFormat):
    kindle_web: bool = False


class Convert(Write, Book):
    source_format: Literal["pdf", "docx", "mobi", "fb2", "cbz"]


class FormatRemoval(Write, Book):
    format: Literal["epub", "pdf", "docx", "mobi", "fb2", "cbz"]


class SourceResult(Input):
    result_id: str = Field(pattern=r"^[a-zA-Z0-9_:-]{4,145}$")


class JobPage(Page):
    kind: (
        Literal[
            "import",
            "request",
            "send",
            "shelf",
            "metadata",
            "delete",
            "convert",
            "remove_format",
            "rule",
            "cover",
            "provider_change",
        ]
        | None
    ) = None
    errors_only: bool = False


class JobAction(Write, Status):
    action: Literal["approve", "cancel", "continue_import", "retry", "revalidate_import"]
    reason: str | None = Field(default=None, min_length=4, max_length=200)
    confirm_kindle: bool | None = None


class Shelf(Write):
    action: Literal["create", "add", "remove", "rename"]
    shelf_id: Id | None = None
    book_id: Id | None = None
    name: Text | None = None


class ShelfDeletion(Write):
    shelf_id: Id


class Rule(Write):
    action: Literal["create", "enable", "disable"]
    rule_id: Token | None = None
    library_id: Id | None = None
    device_id: Token | None = None
    language: str = Field(default="", pattern=r"^(?:[a-z]{3})?$")
    source: Literal["", "upload", "folder"] = ""
    shelf_id: Id | None = None
    priority: int = Field(default=100, ge=0, le=999)


class Changes(Input):
    title: Text | None = None
    authors: list[Text] | None = Field(default=None, min_length=1, max_length=20)
    languages: list[Text] | None = Field(default=None, max_length=10)
    tags: list[Text] | None = Field(default=None, max_length=30)
    publisher: Text | None = None
    pubdate: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    isbn: str | None = Field(default=None, min_length=10, max_length=24)
    series: Text | None = None
    series_index: float | None = Field(default=None, ge=0, le=99999, allow_inf_nan=False)
    description: str | None = Field(default=None, max_length=4000)


class Delete(Write, Book):
    pass


class Metadata(Delete):
    changes: Changes


class MetadataPreview(Input):
    book_ids: list[Id] = Field(min_length=1, max_length=10)
    read_epub: bool = False


class VersionedMetadata(Book):
    expected_version: str = Field(min_length=1, max_length=64)
    changes: Changes


class MetadataBatch(Write):
    items: list[VersionedMetadata] = Field(min_length=1, max_length=10)


class KindleObservation(Write):
    remote_id: str = Field(pattern=r"^[a-zA-Z0-9._-]{6,120}$")
    remote_type: Literal["personal_document", "purchase", "loan", "sample", "other"]
    presence: Literal["present", "absent"]
    title: Text | None = None
    book_id: Id | None = None
    confirmed: Literal[True]


TOOLS = {
    "library_list": (Input, "Bibliotecas visibles y estanterías privadas del lector."),
    "library_search": (Search, "Buscar en el catálogo visible. Deja query vacía para navegar."),
    "library_get_book": (Book, "Ficha y formatos de un libro visible."),
    "library_find_external": (
        External,
        "Busca en fuentes autorizadas. Para encontrar EPUB que se pueden importar, usa "
        "formats=['epub'] y availability='acquire'. Usa provider para consultar una sola fuente.",
    ),
    "library_job_status": (Status, "Consultar una operación propia. SMTP no acredita recepción."),
    "library_list_devices": (Input, "Destinos propios sin direcciones de correo."),
    "library_find_duplicates": (Page, "Consultar candidatos de CWA sin fusionar ediciones."),
    "library_request_book": (
        Request,
        "Importa un resultado autorizado. Usa delivery='device' con device_id para enviar al "
        "Kindle verificado, 'rules' para aplicar las reglas activas o 'none' para solo guardar. "
        "Los resultados de Shelfmark se solicitan para revisión.",
    ),
    "library_import": (Import, "Crear enlace privado de un solo uso, válido durante 15 minutos."),
    "library_send_to_kindle": (
        Delivery,
        "Encola el envío a Kindle. Por correo requiere device_id. Con delivery_method='direct' "
        "usa la cuenta vinculada por el propietario y archiva una sola copia en Amazon.",
    ),
    "library_manage_shelves": (
        Shelf,
        "Crea, renombra u organiza estantes privados.",
    ),
    "library_update_metadata": (
        Metadata,
        "Encola cambios de título, autores, idioma, etiquetas, editorial, fecha, ISBN, "
        "serie y descripción en un libro privado.",
    ),
    "library_delete_book": (
        Delete,
        "Devuelve una propuesta de borrado y sus efectos. Lee el aviso antes de aprobar el trabajo.",
    ),
}
LEGACY_TOOLS = frozenset(TOOLS)
TOOLS.update(
    {
        "library_preview_metadata": (
            MetadataPreview,
            "Devuelve metadatos actuales, versión y propuestas conservadoras sin editar el catálogo.",
        ),
        "kindle_sync_status": (
            Input,
            "Consulta el estado de la cuenta Amazon.es y qué operaciones se pueden ejecutar desde Books Hub.",
        ),
        "kindle_list_inventory": (
            Page,
            "Lista los elementos exactos observados por el propietario en la interfaz de Amazon.es.",
        ),
        "kindle_record_observation": (
            KindleObservation,
            "Registra una presencia o ausencia observada y, con el ID exacto revisado, vincula una ficha.",
        ),
        "library_update_metadata_batch": (
            MetadataBatch,
            "Encola hasta diez ediciones de metadatos con las versiones revisadas.",
        ),
        "library_import_file": (
            ImportFile,
            "Importa un adjunto de un cliente MCP por referencia temporal HTTPS. "
            "Admite un ZIP con un único EPUB o PDF. Devuelve job_id. "
            "Si se solicita renovar el adjunto, repite con la misma clave.",
        ),
        "library_import_batch": (
            ImportBatch,
            "Importa hasta cuatro adjuntos. Devuelve un resultado y job_id por archivo.",
        ),
        "library_import_from_url": (
            ImportURL,
            "Importa un archivo autorizado de un origen HTTPS permitido por la política. "
            "Admite un ZIP con un único EPUB o PDF. Requiere la referencia estable, el tamaño y SHA-256.",
        ),
        "library_upload_begin": (
            UploadBegin,
            "Reserva una subida binaria privada y reanudable con tamaño y SHA-256. "
            "Admite un ZIP con un único EPUB o PDF. "
            "Devuelve la ruta relativa para GET/PATCH y el límite de fragmento.",
        ),
        "library_get_stats": (
            LibrarySelector,
            "Cuenta los libros visibles en la biblioteca seleccionada.",
        ),
        "library_list_formats": (Book, "Consulta los formatos de un libro visible."),
        "library_update_cover": (
            Cover,
            "Sustituye la portada del catálogo de un libro privado "
            "con una imagen PNG adjunta. Devuelve un trabajo.",
        ),
        "library_delete_shelf": (
            ShelfDeletion,
            "Propone eliminar un estante privado. Requiere aprobación explícita en el panel.",
        ),
        "library_download_book": (
            DownloadFormat,
            "Indica la ruta privada de descarga de un PDF o EPUB "
            "para clientes HTTP con la misma credencial. Con kindle_web, prepara la carga "
            "manual en la web oficial de Send to Kindle.",
        ),
        "library_convert_book": (
            Convert,
            "Encola en CWA la conversión de un formato existente a EPUB "
            "sin sustituir otro EPUB. Consulta el trabajo y sus comprobaciones.",
        ),
        "library_remove_format": (
            FormatRemoval,
            "Propone borrar un formato de un libro privado. "
            "Exige otro formato y aprobación explícita en el panel.",
        ),
        "library_validate_book": (
            InspectFormat,
            "Comprueba la integridad del formato y devuelve controles EPUB de "
            "portada, índice y metadatos cuando corresponda.",
        ),
        "library_list_providers": (
            Input,
            "Enumera las capacidades habilitadas de fuentes autorizadas.",
        ),
        "library_get_external_result": (
            SourceResult,
            "Recupera una oferta de la búsqueda autorizada.",
        ),
        "library_set_provider_enabled": (
            ProviderSwitch,
            "Activa o pausa una instancia existente dentro de su configuración autorizada. "
            "Requiere permisos administrativos y de proveedores.",
        ),
        "library_get_device": (
            Device,
            "Consulta el estado de un destino Kindle propio sin mostrar su correo.",
        ),
        "library_send_batch_to_kindle": (
            BatchDelivery,
            "Encola hasta diez libros para un destino Kindle verificado. "
            "Devuelve un resultado por libro. SMTP no acredita recepción.",
        ),
        "library_resend_to_kindle": (
            Resend,
            "Reenvía expresamente una entrega ordinaria aceptada por SMTP al mismo Kindle "
            "verificado. Indica el motivo. Se rechazan reenvíos con efectos aún inciertos.",
        ),
        "library_list_delivery_rules": (
            Input,
            "Consulta las reglas de entrega visibles, sus filtros y destinos.",
        ),
        "library_manage_delivery_rules": (
            Rule,
            "Crea una regla inactiva para un destino verificado "
            "o activa/desactiva una regla existente.",
        ),
        "library_list_jobs": (
            JobPage,
            "Consulta trabajos propios, incluidos errores y entregas SMTP.",
        ),
        "library_manage_job": (
            JobAction,
            "Aprueba, cancela o continúa trabajos. Con revalidate_import vuelve a admitir un EPUB "
            "propio guardado en cuarentena y prepara su importación sin envío. "
            "Con retry reintenta con motivo un envío rechazado de forma transitoria. "
            "Los efectos inciertos requieren conciliación.",
        ),
        "library_admin_health": (
            Input,
            "Consulta la salud del ledger y el estado resumido de las colas.",
        ),
    }
)
PERMISSIONS = {
    "library_list": "library:read",
    "library_search": "library:read",
    "library_get_book": "library:read",
    "library_find_duplicates": "library:read",
    "library_get_stats": "library:read",
    "library_list_formats": "library:read",
    "library_job_status": None,
    "library_list_jobs": None,
    "library_manage_job": None,
    "library_validate_book": "library:download",
    "library_download_book": "library:download",
    "library_convert_book": "library:convert",
    "library_remove_format": "library:delete",
    "library_find_external": "providers:read",
    "library_list_providers": "providers:read",
    "library_get_external_result": "providers:read",
    "library_set_provider_enabled": "providers:manage",
    "library_request_book": "library:import",
    "library_list_devices": "kindle:read",
    "kindle_sync_status": "kindle:read",
    "kindle_list_inventory": "kindle:read",
    "kindle_record_observation": "kindle:manage",
    "library_get_device": "kindle:read",
    "library_list_delivery_rules": "kindle:read",
    "library_manage_delivery_rules": "kindle:manage",
    "library_import": "library:import",
    "library_import_file": "library:import",
    "library_import_batch": "library:import",
    "library_import_from_url": "library:import",
    "library_upload_begin": "library:import",
    "library_send_to_kindle": "kindle:send",
    "library_send_batch_to_kindle": "kindle:send",
    "library_resend_to_kindle": "kindle:send",
    "library_update_metadata": "library:edit",
    "library_preview_metadata": "library:edit",
    "library_update_metadata_batch": "library:edit",
    "library_update_cover": "library:edit",
    "library_manage_shelves": "library:organize",
    "library_delete_shelf": "library:organize",
    "library_delete_book": "library:delete",
    "library_admin_health": "admin:manage",
}
