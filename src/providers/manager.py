"""One bounded search pool for the process. Cache and searches stay reader-scoped."""

import copy
import json
import logging
import threading
import time
from collections import Counter, OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor, wait
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from src.library.ledger import now, require, uid

from .base import ProviderError
from .normalize import normalize_language, ranked, validate_query
from .public import ENDPOINTS, PublicCatalog
from .registry import Registry
from .remote import Remote


class Manager:
    def __init__(self, ledger, limit, key="", contact="", transport=None):
        self.ledger, self.limit, self.transport = ledger, limit, transport
        self.registry = Registry(ledger, key, contact)
        self.pool = ThreadPoolExecutor(12, thread_name_prefix="discovery")
        self.slots = threading.BoundedSemaphore(48)
        self.lock = threading.RLock()
        self.local = threading.local()
        self.stats = defaultdict(Counter)
        self.cache = OrderedDict()
        self.windows = {}
        self.pending = {}
        self.gates = defaultdict(lambda: threading.BoundedSemaphore(2))

    def sources(self, catalog):
        configs = self.registry.settings(catalog._sources)
        active = {}
        for name, (cfg, revision, _) in configs.items():
            if not cfg.enabled:
                continue
            if name in ENDPOINTS and not cfg.acquire:
                source = PublicCatalog(
                    name,
                    cfg.timeout,
                    catalog.transport or self.transport,
                    self.registry.contact,
                    pause=lambda value, c=cfg: self.pause(c, value),
                )
            elif name in catalog._sources and name not in ENDPOINTS:
                source = copy.copy(catalog._sources[name])
                source.timeout = cfg.timeout
            else:
                source = Remote(self, catalog.owner, cfg, revision)
            active[name] = (source, cfg, revision)
        return active

    def close(self):
        with self.lock:
            for task in self.pending.values():
                task.cancel()
        self.pool.shutdown(wait=True, cancel_futures=True)

    def check_cancel(self):
        flag = getattr(self.local, "cancelled", None)
        if flag and flag.is_set():
            raise ProviderError("cancelled")

    def wait(self, seconds):
        flag = getattr(self.local, "cancelled", None)
        if flag:
            flag.wait(seconds)
            self.check_cancel()
        else:
            time.sleep(seconds)

    def throttle(self, cfg, deadline):
        key = urlsplit(cfg.endpoint).hostname or cfg.name
        while True:
            self.check_cancel()
            with self.lock:
                t = time.monotonic()
                delay = self.windows.get(key, 0) - t
                if t >= deadline or t + delay >= deadline:
                    raise ProviderError("provider_limit")
                if delay <= 0:
                    self.windows[key] = t + cfg.interval
                    return
            self.wait(delay)

    def pause(self, cfg, value):
        key = urlsplit(cfg.endpoint).hostname or cfg.name
        try:
            duration = (
                int(value)
                if value.isdecimal()
                else parsedate_to_datetime(value).timestamp() - time.time()
            )
        except ValueError, TypeError, OverflowError, OSError:
            duration = 60
        duration = min(86400, duration)
        with self.lock:
            self.windows[key] = max(self.windows.get(key, 0), time.monotonic() + max(1, duration))

    def record(self, name, field):
        with self.lock:
            self.stats[name][field] += 1

    def healthy(self, name):
        with self.lock:
            s = self.stats[name]
            return s["last_success"] > now() - 900 and not s["streak"]

    def metrics(self):
        with self.lock:
            return {
                k: dict(
                    v,
                    healthy=self.healthy(k),
                    success_rate=v["success"] / max(1, v["calls"]),
                    error_rate=v["errors"] / max(1, v["calls"]),
                )
                for k, v in self.stats.items()
            }

    def clear(self, name):
        with self.lock:
            self.cache = OrderedDict((k, v) for k, v in self.cache.items() if k[0] != name)

    def call(self, name, fn):
        start = time.monotonic()
        error = ""
        try:
            with self.lock:
                if self.stats[name]["open_until"] > now():
                    raise ProviderError("provider_paused")
            return fn()
        except Exception as exc:
            error = exc.code if isinstance(exc, ProviderError) else "provider_unavailable"
            raise ProviderError(error) from None
        finally:
            elapsed = int(1000 * (time.monotonic() - start))
            with self.lock:
                stats = self.stats[name]
                stats["calls"] += 1
                stats["latency_ms"] = elapsed
                stats["total_ms"] += elapsed
                if error in ("provider_limit", "provider_paused", "cancelled"):
                    stats[error] += 1
                elif error:
                    stats["errors"] += 1
                    stats["streak"] += 1
                    stats["last_error"] = error
                    stats["last_failure"] = now()
                    if stats["streak"] >= 3:
                        stats["open_until"] = now() + 60
                else:
                    stats["success"] += 1
                    stats["last_success"] = now()
                    stats["streak"] = 0
            logging.getLogger("uvicorn.error").info(
                json.dumps(dict(event="provider", source=name, elapsed_ms=elapsed, error=error))
            )

    def lookup(self, owner, entry, query, language, formats, cursor, cancel):
        source, cfg, revision = entry
        self.local.cancelled = cancel
        self.check_cancel()
        key = (cfg.name, owner, revision, query, language, tuple(sorted(formats)), cursor)
        cacheable = cfg.kind not in ("folder", "shelfmark")
        with self.lock:
            if key in self.cache and self.cache[key][0] > time.monotonic():
                self.record(cfg.name, "cache_hits")
                return self.cache[key][1]

        def run():
            if cfg.name in ENDPOINTS or cfg.name == "shelfmark":
                self.throttle(cfg, time.monotonic() + cfg.timeout)
            self.registry.check_revision(cfg, revision)
            items, more = source.search(query, language, formats, cursor)
            self.check_cancel()
            self.registry.check_revision(cfg, revision)
            return [
                item
                for item in items
                if cfg.allows(item) and (cfg.acquire or item["action"] != "acquire")
            ], more

        # A static direct-file listing is local. Health reflects actual file requests only.
        result = run() if cfg.kind == "direct" else self.call(cfg.name, run)
        if cacheable:
            with self.lock:
                self.cache[key] = (time.monotonic() + 300, result)
                while len(self.cache) > 128:
                    self.cache.popitem(last=False)
        return result

    def start(
        self,
        catalog,
        query,
        language=None,
        formats=(),
        cursor=0,
        *,
        names=(),
        edition="",
        availability="",
        preferences=("es", "en"),
        background=False,
        revisions=None,
    ):
        formats = {x.lower() for x in formats}
        validate_query(query, language, formats, cursor)
        active = self.sources(catalog)
        if names:
            active = {k: v for k, v in active.items() if k in names}
        if background:
            active = {
                k: v
                for k, v in active.items()
                if v[1].scheduled and (not revisions or v[2] == revisions.get(k))
            }
        if not active:
            raise ProviderError("provider_disabled")
        require(
            availability in ("", "visit", "request", "acquire", "metadata") and len(edition) <= 160,
            "invalid_query",
        )
        task = Search(
            self, catalog.owner, query.strip(), active, cursor, edition, availability, preferences
        )
        for name, entry in active.items():
            gate = self.gates[urlsplit(entry[1].endpoint).hostname or name]
            if not gate.acquire(False):
                self.record(name, "provider_limit")
                task.failed.append(name)
            elif self.slots.acquire(False):
                f = self.pool.submit(
                    self.lookup,
                    catalog.owner,
                    entry,
                    query.strip(),
                    normalize_language(language) or None,
                    formats,
                    cursor,
                    task.flag,
                )
                f.add_done_callback(lambda _: self.slots.release())
                f.add_done_callback(lambda _, g=gate: g.release())
                task.futures[name] = f
            else:
                gate.release()
                task.failed.append(name)
        return task

    def remember(self, task):
        with self.lock:
            for key, prior in list(self.pending.items()):
                if prior.owner == task.owner or prior.expired():
                    prior.cancel()
                    del self.pending[key]
            token = uid()
            self.pending[token] = task
            return token

    def poll(self, owner, token, cancel=False):
        with self.lock:
            task = self.pending.get(token)
            require(task and task.owner == owner, "not_found")
            if cancel or task.expired():
                task.cancel()
                del self.pending[token]
                return {"done": True, "cancelled": True}
        result = task.result()
        if result["done"]:
            with self.lock:
                self.pending.pop(token, None)
        return result


class Search:
    def __init__(self, manager, owner, query, active, cursor, edition, availability, preferences):
        self.manager, self.owner, self.query, self.cursor = manager, owner, query, cursor
        self.active = active
        self.filters = (edition, availability)
        self.preferences = preferences
        self.flag = threading.Event()
        self.futures = {}
        self.failed = []
        self.started = time.monotonic()

    def expired(self):
        return time.monotonic() - self.started > 90

    def cancel(self):
        self.flag.set()
        for f in self.futures.values():
            f.cancel()

    def result(self, block=False):
        if block:
            wait(self.futures.values(), timeout=max(v[1].timeout for v in self.active.values()))
        items, failed, more, done = [], self.failed.copy(), False, True
        for name, f in self.futures.items():
            _, cfg, revision = self.active[name]
            if not f.done():
                if time.monotonic() - self.started >= cfg.timeout:
                    failed.append(name)
                    f.cancel()
                else:
                    done = False
                continue
            try:
                rows, extra = f.result()
                self.manager.registry.check_revision(cfg, revision)
                items.extend(rows)
                more |= extra
            except Exception:
                failed.append(name)
        if done:
            self.cancel()
        groups = ranked(
            items,
            self.query,
            self.preferences,
            {n: v[1].priority for n, v in self.active.items()},
            *self.filters,
        )
        flat = [offer for g in groups for e in g["editions"] for offer in e["offers"]]
        return dict(
            done=done,
            items=flat,
            groups=groups,
            unavailable=failed,
            next_cursor=self.cursor + 1 if more and self.cursor < 499 else None,
        )
