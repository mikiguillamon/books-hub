"""Small, flat collection of files explicitly approved by the operator."""

import hashlib
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path
from time import monotonic
from unicodedata import normalize

from .base import FORMATS, PAGE_SIZE, Item, Provider, ProviderError
from .normalize import normalize_language


class Folder(Provider):
    capabilities = (*Provider.capabilities, "acquire")

    def __init__(self, path: Path, scope: str, max_bytes: int, timeout: float):
        self.path, self.scope = path, scope
        self.max_bytes, self.timeout = max_bytes, timeout

    @contextmanager
    def _root(self):
        try:
            root = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                yield root
            finally:
                os.close(root)
        except OSError:
            raise ProviderError("provider_unavailable") from None

    def health(self) -> bool:
        with self._root():
            return True

    def _id(self, name: str, info: os.stat_result) -> str:
        # Bind the ticket to this file version, without disclosing any filesystem details.
        fingerprint = (
            self.scope,
            name,
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )
        return "folder:" + hashlib.sha256(repr(fingerprint).encode()).hexdigest()

    def _entries(self, root: int):
        deadline = monotonic() + self.timeout
        with os.scandir(root) as entries:
            for index, entry in enumerate(entries):
                if index >= 5000 or monotonic() > deadline:
                    raise ProviderError("provider_limit")
                name = entry.name
                if name.startswith(".") or not name.isprintable() or "\\" in name:
                    continue
                stem, _, ext = name.rpartition(".")
                if not stem or ext.lower() not in FORMATS:
                    continue
                info = entry.stat(follow_symlinks=False)
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or not 0 < info.st_size <= self.max_bytes
                ):
                    continue
                language = None
                if match := re.fullmatch(r"(.+)\.([a-z]{2,3})", stem):
                    stem, language = match.groups()
                author, _, title = stem.rpartition(" - ")
                item = Item(
                    result_id=self._id(name, info),
                    title=title,
                    author=author,
                    language=language,
                    format=ext.lower(),
                    action="acquire",
                )
                yield name, item

    def search(self, query, language, formats, cursor):
        phrase = normalize("NFC", query).casefold()
        with self._root() as root:
            results = sorted(
                (name, item)
                for name, item in self._entries(root)
                if phrase in normalize("NFC", name).casefold()
                and (
                    not language
                    or normalize_language(item["language"]) == normalize_language(language)
                )
                and (not formats or item["format"] in formats)
            )
        start = cursor * PAGE_SIZE
        end = start + PAGE_SIZE
        return [item for _, item in results[start:end]], len(results) > end

    def _find(self, root: int, result_id: str) -> tuple[str, Item]:
        for name, item in self._entries(root):
            if item["result_id"] == result_id:
                return name, item
        raise ProviderError("result_not_found")

    def resolve(self, result_id: str) -> Item:
        with self._root() as root:
            return self._find(root, result_id)[1]

    def acquire(self, result_id: str) -> tuple[str, bytes]:
        with self._root() as root:
            name, _ = self._find(root, result_id)
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(name, flags, dir_fd=root), "rb") as source:
                info = os.fstat(source.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or self._id(name, info) != result_id
                ):
                    raise ProviderError("result_not_found")
                data = source.read(self.max_bytes + 1)
                if (
                    len(data) != info.st_size
                    or self._id(name, os.fstat(source.fileno())) != result_id
                ):
                    raise ProviderError("result_not_found")
                return name, data
