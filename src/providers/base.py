"""Private provider contract. No caller-supplied paths, hosts or plugin code."""

from typing import NotRequired, TypedDict

PAGE_SIZE = 10
FORMATS = frozenset({"epub", "pdf", "docx", "mobi", "fb2", "cbz"})


class ProviderError(Exception):
    """Only propagate public codes. Never forward provider payloads or file paths."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class Item(TypedDict):
    result_id: str
    title: str
    author: str
    language: str | None
    format: str | None
    action: str
    url: NotRequired[str]
    isbn: NotRequired[str]
    external_id: NotRequired[str]
    work_id: NotRequired[str]
    translator: NotRequired[str]
    edition: NotRequired[str]
    publisher: NotRequired[str]
    year: NotRequired[str]
    license: NotRequired[str]


class Provider:
    capabilities: tuple[str, ...] = ("search", "resolve")

    def health(self) -> bool:
        raise NotImplementedError

    def search(
        self, query: str, language: str | None, formats: set[str], cursor: int
    ) -> tuple[list[Item], bool]:
        raise NotImplementedError

    def resolve(self, result_id: str) -> Item:
        raise NotImplementedError

    def acquire(self, result_id: str) -> tuple[str, bytes]:
        raise ProviderError("unsupported_operation")

    def request(self, result_id: str) -> dict[str, str]:
        raise ProviderError("unsupported_operation")

    def status(self, job_id: str) -> dict[str, str]:
        raise ProviderError("unsupported_operation")

    def cancel(self, job_id: str) -> dict[str, str]:
        raise ProviderError("unsupported_operation")
