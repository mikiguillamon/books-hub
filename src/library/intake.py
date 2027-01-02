"""Byte limits and safe diagnostics shared by the attachment entry points."""

from .ledger import Problem

DEFAULT_IMPORT_BYTES = 30_000_000
MAX_IMPORT_BYTES = 50_000_000
CHUNK_LIMIT = 4 * 1024 * 1024
COVER_LIMIT = 5 * 1024 * 1024

ATTACHMENT_ERRORS = {
    "attachment_expired": "refresh_attachment_and_retry_same_key",
    "attachment_refresh_required": "refresh_attachment_and_retry_same_key",
    "download_failed": "refresh_attachment_and_retry_same_key",
    "download_truncated": "refresh_attachment_and_retry_same_key",
    "file_too_large": "use_a_file_within_the_limit",
    "file_size_mismatch": "verify_exact_size_and_retry_with_new_key",
    "checksum_mismatch": "verify_sha256_and_retry_with_new_key",
    "storage_quota_exceeded": "free_disk_space_and_retry",
    "invalid_epub": "validate_the_original_epub",
    "active_epub_content": "use_an_epub_without_active_content",
    "decompression_limit_exceeded": "use_a_book_within_archive_limits",
}


class IntakeProblem(Problem):
    def __init__(self, code, *, retryable=False, component="books_hub_transfer", **details):
        super().__init__(code)
        self.diagnostic = {
            "component": component,
            "retryable": retryable,
            "action": ATTACHMENT_ERRORS[code],
            **{k: v for k, v in details.items() if v is not None},
        }
