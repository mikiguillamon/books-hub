"""Outbound policy for authenticated file references."""

import asyncio
import ipaddress
import json
import logging
import re
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from .ledger import Problem, require

REFERENCE_TOOLS = frozenset(
    {
        "library_import_file",
        "library_import_batch",
        "library_import_from_url",
        "library_update_cover",
    }
)
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_DNS = re.compile(rf"(?:{_LABEL}\.)+[a-z](?:[a-z0-9-]{{0,61}}[a-z0-9])?")
_V6_PUBLIC = ipaddress.ip_network("2000::/3")
_RESOLVER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="attachment-dns")
_DNS_SLOT = threading.BoundedSemaphore()
_LOG = logging.getLogger("uvicorn.error")


def dns_name(value):
    host = value.lower().removesuffix(".")
    require(len(host) <= 253 and _DNS.fullmatch(host), "attachment_invalid_hostname")
    return host


def public_ip(ip):
    return (
        ip.is_global
        and not ip.is_multicast
        and not ip.is_reserved
        and str(ip) != "168.63.129.16"  # Azure WireServer, outside the private ranges.
        and (
            ip.version == 4
            or (
                ip in _V6_PUBLIC
                and not (ip.scope_id or ip.is_site_local or ip.sixtofour or ip.teredo)
            )
        )
    )


@dataclass
class ReferenceTrace:
    correlation_id: str
    tool: str
    actor: dict
    policy: str
    fields: dict
    phase: str = "input"
    scheme: str | None = None
    hostname: str | None = None
    port: int | None = None
    origin: str = "not_checked"
    dns: str = "not_checked"
    addresses: str = "not_checked"
    redirected: bool = False
    diagnostic: dict | None = None

    def record(self, error=None, job_id=None):
        # Only structured metadata from validated fields goes to the private service log.
        _LOG.info(
            "attachment_transfer %s",
            json.dumps(dict(vars(self), error=error, job_id=job_id), separators=(",", ":")),
        )


class OriginPolicy:
    def __init__(self, mode, hosts):
        require(mode in {"public_https", "allowlist", "disabled"}, "invalid_attachment_policy")
        self.mode = mode
        self.hosts = (
            frozenset(dns_name(h.strip()) for h in hosts) if mode == "allowlist" else frozenset()
        )
        require(mode != "allowlist" or self.hosts, "invalid_attachment_hosts")

    @property
    def enabled(self):
        return self.mode != "disabled"

    def check(self, value, trace):
        trace.phase = "url"
        require(self.enabled, "attachment_source_disabled")
        require(
            value.isascii()
            and all(32 < ord(c) < 127 for c in value)
            and "\\" not in value
            and "#" not in value,
            "attachment_invalid_url",
        )
        try:
            parts = urlsplit(value)
            trace.scheme = parts.scheme if parts.scheme in {"https", "http", "file"} else "other"
            require(parts.scheme == "https", "attachment_scheme_denied")
            require(parts.hostname and "@" not in parts.netloc, "attachment_invalid_url")
            original = parts.hostname
            try:
                literal = ipaddress.ip_address(original)
            except ValueError:
                literal = None
            host = str(literal) if literal else dns_name(original)
            trace.hostname = host if "%" not in host else None
            port = parts.port
            trace.port = 443 if port is None else port
            require(port in (None, 443), "attachment_port_denied")
            authority = f"[{original}]" if literal and literal.version == 6 else original
            if port is not None:
                authority += ":443"
            require(
                parts.netloc.lower() == authority and "%" not in authority, "attachment_invalid_url"
            )
            url = httpx.URL(value)
            # Preserve the exact escaped request target used by signed URLs.
            target = (parts.path or "/") + ("?" + parts.query if "?" in value else "")
            require(
                url.raw_host.decode("ascii") == original and url.raw_path == target.encode("ascii"),
                "attachment_invalid_url",
            )
        except ValueError, httpx.InvalidURL:
            raise Problem("attachment_invalid_url") from None
        trace.phase = "origin"
        if self.mode == "allowlist" and host not in self.hosts:
            trace.origin = "denied"
            raise Problem("attachment_source_denied")
        trace.origin = "allowed"
        if literal:
            trace.phase = "address"
            trace.addresses = "public" if public_ip(literal) else "denied"
            require(trace.addresses == "public", "attachment_address_denied")
        return url, host, parts.netloc, literal


def _resolve(host):
    # The final dot avoids resolver search domains. The result is never resolved again.
    return socket.getaddrinfo(host + ".", 443, type=socket.SOCK_STREAM)


async def pin(host, literal, trace):
    if literal:
        return str(literal)
    trace.phase = "dns"
    trace.dns = "failed"
    require(_DNS_SLOT.acquire(blocking=False), "attachment_dns_failed")
    future = _RESOLVER.submit(_resolve, host)
    future.add_done_callback(lambda _: _DNS_SLOT.release())
    try:
        async with asyncio.timeout(5):
            records = await asyncio.wrap_future(future)
        addresses = [ipaddress.ip_address(row[4][0]) for row in records]
    except TimeoutError, OSError, ValueError:
        raise Problem("attachment_dns_failed") from None
    require(addresses, "attachment_dns_failed")
    trace.dns = "resolved"
    trace.phase = "address"
    trace.addresses = "public" if all(public_ip(ip) for ip in addresses) else "denied"
    require(trace.addresses == "public", "attachment_address_denied")
    # On Docker prefer IPv4 when both families are strictly public.
    return str(min(addresses, key=lambda ip: ip.version))
