"""Remote read capability. Only operator-defined origins, never browser-supplied URLs."""

import base64
import hashlib
import json
import random
import time
from urllib.parse import unquote, urlencode, urljoin, urlsplit

import httpx

from src.library.ledger import now

from .base import Provider, ProviderError
from .normalize import fold, isbn13, normalize_language
from .public import PublicCatalog, _pin
from .registry import REGISTRY, safe_url

GUTENBERG_MIRROR = "https://gutenberg.pglaf.org/cache/epub/"


class Remote(Provider):
    def __init__(self, manager, owner, cfg, revision):
        self.manager, self.owner, self.cfg, self.revision = manager, owner, cfg, revision
        self.timeout = cfg.timeout
        self.origin = GUTENBERG_MIRROR if cfg.kind == "gutenberg" else cfg.endpoint
        self.capabilities = REGISTRY[cfg.kind].capabilities
        if not cfg.acquire:
            self.capabilities = tuple(x for x in self.capabilities if x != "acquire")

    def health(self):
        return self.manager.healthy(self.cfg.name)

    def verify(self):
        return self.manager.registry.check_revision(self.cfg, self.revision)

    def fetch(self, url, method="GET", headers=None, content=None, *, file=False):
        cfg = self.cfg
        safe_url(url.partition("?")[0], self.origin)
        if httpx.URL(url).host != urlsplit(self.origin).hostname or "#" in url:
            raise ProviderError("invalid_endpoint")
        if (
            file
            and cfg.auth != "none"
            and not url.startswith(cfg.endpoint.rpartition("/")[0] + "/")
        ):
            raise ProviderError("invalid_endpoint")
        if method not in ("GET", "PROPFIND"):
            raise ProviderError("invalid_endpoint")
        # Downloads have a longer total budget but the same idle timeout.
        budget = max(60, cfg.timeout) if file else cfg.timeout
        stop = time.monotonic() + budget
        limit = self.manager.limit if file else 1_000_000
        for attempt in range(3):
            self.manager.throttle(cfg, stop)
            secret = self.verify()
            extra = {
                "Accept-Encoding": "identity",
                "User-Agent": "PersonalLibrary/1.0",
                **(headers or {}),
            }
            if cfg.auth == "basic":
                extra["Authorization"] = "Basic " + base64.b64encode(secret.encode()).decode()
            elif cfg.auth == "bearer":
                extra["Authorization"] = "Bearer " + secret
            elif cfg.auth == "s3":
                from .storage import sign_s3

                extra.update(sign_s3(url, secret))
            transport = self.manager.transport
            try:
                with (
                    httpx.Client(
                        timeout=min(cfg.timeout, max(0.1, stop - time.monotonic())),
                        follow_redirects=False,
                        trust_env=False,
                        transport=transport,
                        event_hooks={} if transport else {"request": [_pin]},
                    ) as client,
                    client.stream(method, url, headers=extra, content=content) as reply,
                ):
                    if reply.status_code == 429:
                        self.manager.pause(cfg, reply.headers.get("retry-after", ""))
                        raise ProviderError("provider_limit")
                    if reply.status_code not in (502, 503, 504):
                        if reply.status_code != (207 if method == "PROPFIND" else 200):
                            raise ProviderError("provider_refused")
                        if (
                            reply.headers.get("content-encoding", "identity").lower() != "identity"
                            or int(reply.headers.get("content-length", 0)) > limit
                        ):
                            raise ProviderError("provider_limit")
                        body = bytearray()
                        for block in reply.iter_bytes():
                            self.manager.check_cancel()
                            if time.monotonic() > stop or len(body) + len(block) > limit:
                                raise ProviderError("provider_limit")
                            body.extend(block)
                        self.verify()
                        return bytes(body)
            except httpx.TimeoutException, httpx.NetworkError, OSError:
                pass
            except ValueError, httpx.HTTPError:
                raise ProviderError("provider_unavailable") from None
            if attempt == 2 or time.monotonic() + cfg.interval >= stop:
                break
            self.manager.record(cfg.name, "retries")
            self.manager.wait(0.25 * 2**attempt + random.uniform(0.05, 0.4))
        raise ProviderError("provider_unavailable")

    def search(self, query, language, formats, cursor):
        from .feeds import WEB_FORMATS, parse_feed

        cfg = self.cfg
        self.verify()
        if cursor and (cfg.kind in ("webdav", "oai", "s3", "direct") or cfg.mode == "feed"):
            return [], False
        if formats and not WEB_FORMATS.intersection(formats):
            return [], False
        if cfg.kind == "gutenberg":
            # Never follow links from the search response. The mirror only accepts numeric IDs.
            index = PublicCatalog(
                "gutenberg",
                cfg.timeout,
                self.manager.transport,
                self.manager.registry.contact,
                pause=lambda value: self.manager.pause(cfg, value),
            )
            hits, more = index.search(query, language, (), cursor)
            rows = []
            for item in hits:
                number = item["result_id"].split(":")[1]
                rows.append(
                    dict(
                        title=item["title"],
                        author=item["author"],
                        language=item["language"],
                        external_id=number,
                        href=f"{number}/pg{number}-images-3.epub",
                        license=cfg.license,
                    )
                )
        elif cfg.kind == "direct":
            rows = [
                dict(
                    title=cfg.title,
                    author=cfg.author,
                    language=cfg.languages.split(",")[0],
                    href=cfg.endpoint,
                )
            ]
            more = False
        elif cfg.kind == "archive":
            from .archive import USER_AGENT, search_archive

            rows, more = search_archive(
                query, cursor, lambda url: self.fetch(url, headers={"User-Agent": USER_AGENT})
            )
        elif cfg.kind in ("webdav", "s3", "oai"):
            from .storage import list_books

            rows, truncated = list_books(cfg.kind, cfg.endpoint, query, self.fetch)
            if truncated:
                self.manager.record(cfg.name, "truncated")
            more = False
        else:
            params = {"search" if cfg.kind == "gutendex" else "q": query, "page": cursor + 1}
            url = cfg.endpoint
            if cfg.mode == "search" or cfg.kind == "gutendex":
                url += "?" + urlencode(params)
            accept = {"opds1": "application/atom+xml", "opds2": "application/opds+json"}.get(
                cfg.kind, "application/json"
            )
            rows, more = parse_feed(cfg.kind, self.fetch(url, headers={"Accept": accept}))
        results = []
        offers = []
        for row in rows:
            if (cfg.mode == "feed" or cfg.kind == "direct") and cfg.kind != "gutendex":
                words = fold(
                    " ".join(
                        str(row.get(k) or "")
                        for k in (
                            "title",
                            "author",
                            "isbn",
                            "external_id",
                            "publisher",
                            "translator",
                        )
                    )
                )
                if not all(token in words for token in fold(query).split()) and not (
                    isbn13(query) and isbn13(row.get("isbn")) == isbn13(query)
                ):
                    continue
            url = ""
            if row.get("href") and cfg.acquire:
                try:
                    href = row["href"]
                    if (
                        not href.isprintable()
                        or ".." in unquote(href).split("/")
                        or href.startswith("//")
                    ):
                        raise ValueError
                    url = safe_url(urljoin(self.origin, href), self.origin)
                    if cfg.auth != "none" and not url.startswith(
                        cfg.endpoint.rpartition("/")[0] + "/"
                    ):
                        raise ValueError
                    if len(url) > 2048:
                        url = ""
                except ProviderError, ValueError:
                    url = ""
            item = {
                k: " ".join(str(row.get(k) or "").split())[:256]
                for k in (
                    "title",
                    "author",
                    "translator",
                    "edition",
                    "publisher",
                    "year",
                    "external_id",
                    "work_id",
                    "license",
                )
            }
            item.update(
                language=normalize_language(row.get("language")) or None,
                isbn=isbn13(row.get("isbn")),
                format=row.get("format", "epub") if url else None,
                action="acquire" if url else "metadata",
            )
            if (
                not cfg.allows(item)
                or (language and item["language"] != language)
                or (formats and item["format"] not in formats)
            ):
                continue
            raw = json.dumps(
                [self.owner, self.revision, item, url, row.get("etag")], sort_keys=True
            )
            ticket = cfg.name + ":" + hashlib.sha256(raw.encode()).hexdigest()
            item["result_id"] = ticket
            if url:
                path = json.dumps([url, row.get("etag")])
                offers.append(
                    (
                        self.owner,
                        ticket,
                        cfg.name,
                        self.revision,
                        json.dumps(item),
                        path,
                        now() + 86400,
                    )
                )
            results.append(item)
        with self.manager.ledger.tx() as db:
            self.verify()
            self.manager.check_cancel()
            db.executemany("INSERT OR REPLACE INTO offers VALUES(?,?,?,?,?,?,?)", offers)
            if offers:
                db.execute(
                    """DELETE FROM offers WHERE rowid IN
                    (SELECT rowid FROM offers WHERE owner=? ORDER BY rowid DESC LIMIT -1 OFFSET 5000)""",
                    (self.owner,),
                )
        return results, more and cfg.mode == "search"

    def offer(self, ticket):
        self.verify()
        with self.manager.ledger.tx() as db:
            row = db.execute(
                """SELECT item,path FROM offers WHERE owner=? AND ticket=? AND provider=?
                              AND revision=? AND expires>?""",
                (self.owner, ticket, self.cfg.name, self.revision, now()),
            ).fetchone()
        if not row or not self.cfg.acquire:
            raise ProviderError("result_not_found")
        url, etag = json.loads(row["path"])
        return json.loads(row["item"]), safe_url(url, self.origin), etag

    def resolve(self, result_id):
        return self.offer(result_id)[0]

    def acquire(self, result_id):
        item, url, etag = self.offer(result_id)
        if self.cfg.kind == "gutenberg":
            number = item["external_id"]
            if url != f"{GUTENBERG_MIRROR}{number}/pg{number}-images-3.epub":
                raise ProviderError("invalid_endpoint")
        return "edition." + item["format"], self.fetch(
            url, headers={"If-Match": etag} if etag else {}, file=True
        )
