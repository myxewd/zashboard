"""Same-origin image proxy with SSRF guards, content validation and optional disk cache."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import socket
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

import httpx

from ..config import AppConfig
from ..errors import ApiError

logger = logging.getLogger("zashd.image")

_ALLOWED_TYPES = {
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "image/avif",
}
_SVG_TYPE = "image/svg+xml"

# Explicit deny ranges in addition to ipaddress' is_global/is_private checks.
_BLOCKED_V4 = [
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("255.255.255.255/32"),
]
_BLOCKED_V6 = [
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("::ffff:0:0/96"),
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("64:ff9b:1::/48"),
    ipaddress.ip_network("100::/64"),
    ipaddress.ip_network("2001::/32"),
    ipaddress.ip_network("2001:db8::/32"),
    ipaddress.ip_network("2002::/16"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
]


class ImageProxyError(ApiError):
    pass


@dataclass
class ImageResult:
    data: bytes
    content_type: str
    max_age: int
    cache_status: str = "miss"
    svg: bool = False


def is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if isinstance(ip, ipaddress.IPv4Address):
        if any(ip in net for net in _BLOCKED_V4):
            return True
    else:
        if any(ip in net for net in _BLOCKED_V6):
            return True
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return True
    if not ip.is_global:
        return True
    return False


def _magic_matches(content_type: str, data: bytes) -> bool:
    if content_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if content_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if content_type == "image/gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if content_type == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if content_type == "image/avif":
        if len(data) < 12 or data[4:8] != b"ftyp":
            return False
        brand = data[8:12]
        return brand in (b"avif", b"avis", b"mif1", b"msf1")
    if content_type == _SVG_TYPE:
        head = data[:4096].lstrip()
        if head.startswith(b"\xef\xbb\xbf"):
            head = head[3:].lstrip()
        lowered = head.lower()
        if lowered.startswith(b"<?xml"):
            end = lowered.find(b"?>")
            if end >= 0:
                lowered = lowered[end + 2:].lstrip()
        return lowered.startswith(b"<svg") or b"<svg" in lowered[:512]
    return False


def _host_matches_allowlist(host: str, allowed: list[str]) -> bool:
    host = host.lower().rstrip(".")
    for entry in allowed:
        if host == entry:
            return True
        if entry.startswith("*.") and host.endswith(entry[1:]) and host != entry[2:]:
            return True
    return False


class ImageProxy:
    def __init__(
        self,
        config: AppConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Callable[[str, int], Awaitable[list[str]]] | None = None,
        allow_private_hosts: bool = False,
    ) -> None:
        self.app_config = config
        self.config = config.image_proxy
        self.allow_private_hosts = allow_private_hosts
        self._allowed_private_networks = tuple(
            ipaddress.ip_network(cidr, strict=False) for cidr in self.config.allowed_private_cidrs
        )
        self._resolver = resolver or self._default_resolve
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=None,
            follow_redirects=False,
            trust_env=False,
            limits=httpx.Limits(max_connections=max(4, self.config.max_concurrency * 2), max_keepalive_connections=8),
        )
        self._semaphore = asyncio.Semaphore(self.config.max_concurrency)
        self._rate: dict[str, deque[float]] = defaultdict(deque)
        self._cache_dir = Path(self.config.cache_dir) if self.config.cache_dir else None
        self._own_hosts: set[str] = set()
        for value in [config.server.public_url, *config.server.allowed_origins]:
            try:
                host = urlsplit(value).hostname
            except ValueError:
                host = None
            if host:
                self._own_hosts.add(host.lower().rstrip("."))

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _default_resolve(self, host: str, port: int) -> list[str]:
        loop = asyncio.get_running_loop()

        def resolve() -> list[str]:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            out: list[str] = []
            for info in infos:
                addr = info[4][0]
                if isinstance(addr, str) and addr not in out:
                    out.append(addr)
            return out

        try:
            return await loop.run_in_executor(None, resolve)
        except OSError as exc:
            raise ImageProxyError(502, "image_upstream_error", "Image host could not be resolved") from exc

    def _check_rate(self, session_key: str) -> None:
        limit = self.config.rate_limit_per_minute
        if limit <= 0:
            return
        now = time.monotonic()
        dq = self._rate[session_key]
        while dq and now - dq[0] > 60.0:
            dq.popleft()
        if len(dq) >= limit:
            raise ImageProxyError(
                429,
                "rate_limited",
                "Too many image requests; please slow down",
                headers={"Retry-After": "60"},
            )
        dq.append(now)

    def _validate_url(self, raw_url: str) -> tuple[str, str, str, int, str]:
        if not isinstance(raw_url, str):
            raise ImageProxyError(400, "invalid_url", "url must be a string")
        url = raw_url.strip()
        if not url:
            raise ImageProxyError(400, "invalid_url", "url is required")
        if len(url) > self.config.max_url_length:
            raise ImageProxyError(400, "invalid_url", "url is too long")
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url) or "\\" in url or " " in url:
            raise ImageProxyError(400, "invalid_url", "url contains forbidden characters")
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError as exc:
            raise ImageProxyError(400, "invalid_url", "url is not valid") from exc
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https"):
            raise ImageProxyError(400, "invalid_url", "Only http(s) image URLs are supported")
        if scheme == "http" and not self.config.allow_http:
            raise ImageProxyError(400, "invalid_url", "Only HTTPS image URLs are allowed")
        if not parts.hostname:
            raise ImageProxyError(400, "invalid_url", "url is missing a host")
        if parts.username is not None or parts.password is not None:
            raise ImageProxyError(400, "invalid_url", "Image URLs must not contain credentials")
        try:
            host = parts.hostname.lower().rstrip(".")
            host_ascii = host.encode("idna").decode("ascii") if not host.isascii() else host
        except (UnicodeError, ValueError) as exc:
            raise ImageProxyError(400, "invalid_url", "url has an invalid host") from exc
        if not host_ascii:
            raise ImageProxyError(400, "invalid_url", "url is missing a host")
        if port is None:
            port = 443 if scheme == "https" else 80
        if not self.config.allow_nonstandard_ports and port not in (80, 443):
            raise ImageProxyError(400, "invalid_url", "Non-standard ports are not allowed for image URLs")
        if scheme == "http" and port != 80 and not self.config.allow_nonstandard_ports:
            raise ImageProxyError(400, "invalid_url", "Invalid port for the image URL")
        if scheme == "https" and port != 443 and not self.config.allow_nonstandard_ports:
            raise ImageProxyError(400, "invalid_url", "Invalid port for the image URL")
        if host_ascii in self._own_hosts:
            raise ImageProxyError(403, "image_blocked", "Image URLs pointing at this service are not allowed")
        if self.config.mode == "allowlist" and not _host_matches_allowlist(host_ascii, self.config.allowed_hosts):
            raise ImageProxyError(403, "image_blocked", "Image host is not in the allowlist")
        path = parts.path or "/"
        query = parts.query
        return url, scheme, host_ascii, port, path + ("?" + query if query else "")

    def _is_allowed_private_ip(self, ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
        if not self._allowed_private_networks:
            return False
        # Match IPv4-mapped IPv6 destinations against IPv4 networks using the
        # same unmapping as is_blocked_ip().
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        return any(ip.version == network.version and ip in network for network in self._allowed_private_networks)

    async def _resolve_and_validate(self, host: str, port: int) -> list[str]:
        try:
            addresses = await self._resolver(host, port)
        except ImageProxyError:
            raise
        except Exception as exc:
            logger.info("image resolver failure host=%s", host)
            raise ImageProxyError(502, "image_upstream_error", "Image host could not be resolved") from exc
        if not addresses:
            raise ImageProxyError(502, "image_upstream_error", "Image host could not be resolved")
        validated: list[str] = []
        for addr in addresses:
            try:
                ip = ipaddress.ip_address(addr)
            except ValueError:
                continue
            if not self.allow_private_hosts and is_blocked_ip(ip) and not self._is_allowed_private_ip(ip):
                raise ImageProxyError(403, "image_blocked", "Image host resolves to a blocked address")
            validated.append(str(ip))
        if not validated:
            raise ImageProxyError(403, "image_blocked", "Image host has no usable address")
        return validated

    def _cache_key(self, url: str) -> str:
        return hashlib.sha256(url.encode("utf-8")).hexdigest()

    def _cache_paths(self, key: str) -> tuple[Path, Path]:
        assert self._cache_dir is not None
        return self._cache_dir / f"{key}.bin", self._cache_dir / f"{key}.json"

    def _cache_get_sync(self, key: str) -> tuple[str, bytes] | None:
        if self._cache_dir is None:
            return None
        bin_path, meta_path = self._cache_paths(key)
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            fetched_at = float(meta.get("fetched_at", 0))
            if time.time() - fetched_at > self.config.cache_ttl_seconds:
                bin_path.unlink(missing_ok=True)
                meta_path.unlink(missing_ok=True)
                return None
            data = bin_path.read_bytes()
            content_type = str(meta.get("content_type", ""))
            if not data or not content_type or len(data) > self.config.max_bytes:
                return None
            now = time.time()
            try:
                os.utime(bin_path, (now, now))
                os.utime(meta_path, (now, now))
            except OSError:
                pass
            return content_type, data
        except (OSError, ValueError, TypeError):
            return None

    def _cache_put_sync(self, key: str, content_type: str, data: bytes) -> None:
        if self._cache_dir is None or len(data) > self.config.cache_max_bytes:
            return
        try:
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            bin_path, meta_path = self._cache_paths(key)
            tmp_bin = bin_path.with_suffix(".bin.tmp")
            tmp_meta = meta_path.with_suffix(".json.tmp")
            tmp_bin.write_bytes(data)
            tmp_meta.write_text(
                json.dumps({"content_type": content_type, "size": len(data), "fetched_at": time.time()}),
                encoding="utf-8",
            )
            os.replace(tmp_bin, bin_path)
            os.replace(tmp_meta, meta_path)
            self._evict_sync()
        except OSError as exc:
            logger.warning("image cache write failed: %s", type(exc).__name__)

    def _evict_sync(self) -> None:
        if self._cache_dir is None:
            return
        try:
            files = []
            total = 0
            for path in self._cache_dir.iterdir():
                if path.suffix not in (".bin", ".json"):
                    continue
                try:
                    stat = path.stat()
                except OSError:
                    continue
                total += stat.st_size
                files.append((stat.st_mtime, stat.st_size, path))
            if total <= self.config.cache_max_bytes:
                return
            files.sort(key=lambda item: item[0])
            for _mtime, size, path in files:
                try:
                    path.unlink()
                except OSError:
                    continue
                total -= size
                if total <= self.config.cache_max_bytes:
                    break
        except OSError:
            return

    async def _cache_get(self, key: str) -> tuple[str, bytes] | None:
        # The cache is explicitly optional and small; direct file I/O keeps it
        # independent of the event loop's default thread pool (which matters for
        # clean shutdown in long-lived multi-test / multi-request processes).
        return self._cache_get_sync(key)

    async def _cache_put(self, key: str, content_type: str, data: bytes) -> None:
        self._cache_put_sync(key, content_type, data)

    async def fetch(self, raw_url: str, *, session_key: str) -> ImageResult:
        url, scheme, host, port, path_query = self._validate_url(raw_url)
        self._check_rate(session_key)
        cache_key = self._cache_key(url)
        cached = await self._cache_get(cache_key)
        if cached is not None:
            content_type, data = cached
            svg = content_type == _SVG_TYPE
            if svg and not self.config.allow_svg:
                cached = None
            else:
                return ImageResult(
                    data=data,
                    content_type=content_type,
                    max_age=self.config.cache_ttl_seconds,
                    cache_status="hit",
                    svg=svg,
                )

        async with self._semaphore:
            # A concurrent request may have populated the cache while we waited.
            cached = await self._cache_get(cache_key)
            if cached is not None:
                content_type, data = cached
                svg = content_type == _SVG_TYPE
                if not (svg and not self.config.allow_svg):
                    return ImageResult(
                        data=data,
                        content_type=content_type,
                        max_age=self.config.cache_ttl_seconds,
                        cache_status="hit",
                        svg=svg,
                    )
            addresses = await self._resolve_and_validate(host, port)
            ip = addresses[0]
            ip_host = f"[{ip}]" if ":" in ip else ip
            default_port = 443 if scheme == "https" else 80
            host_header = host
            if ":" in host and not host.startswith("["):
                host_header = f"[{host}]"
            if port != default_port:
                host_header = f"{host_header}:{port}"
            pinned_url = f"{scheme}://{ip_host}:{port}{path_query}"
            headers = {
                "Host": host_header,
                "User-Agent": "zashd-image-proxy/0.1",
                "Accept": "image/avif,image/webp,image/png,image/jpeg,image/gif,*/*;q=0.01",
                "Accept-Encoding": "identity",
            }
            extensions: dict[str, Any] = {}
            # Preserve SNI/Host for hostname targets while connecting to the
            # validated IP. IP literals are not sent as SNI.
            if scheme == "https":
                try:
                    ipaddress.ip_address(host)
                except ValueError:
                    extensions["sni_hostname"] = host
            timeout = httpx.Timeout(self.config.timeout_seconds)
            request = self._client.build_request(
                "GET",
                pinned_url,
                headers=headers,
                extensions=extensions or None,
                timeout=timeout,
            )
            try:
                response = await self._client.send(request, stream=True)
            except httpx.TimeoutException as exc:
                raise ImageProxyError(504, "image_upstream_timeout", "The image upstream timed out") from exc
            except (httpx.HTTPError, OSError) as exc:
                logger.info("image fetch failed host=%s: %s", host, type(exc).__name__)
                raise ImageProxyError(502, "image_upstream_error", "The image upstream could not be reached") from exc
            try:
                if 300 <= response.status_code < 400:
                    raise ImageProxyError(502, "image_upstream_error", "Image redirects are not followed")
                if response.status_code < 200 or response.status_code >= 300:
                    raise ImageProxyError(502, "image_upstream_error", "The image upstream returned an error")
                raw_type = (response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
                if raw_type == _SVG_TYPE:
                    if not self.config.allow_svg:
                        raise ImageProxyError(415, "image_unsupported_type", "SVG images are not allowed")
                elif raw_type not in _ALLOWED_TYPES:
                    raise ImageProxyError(415, "image_unsupported_type", "Unsupported image type")
                length_header = response.headers.get("content-length")
                if length_header:
                    try:
                        if int(length_header) > self.config.max_bytes:
                            raise ImageProxyError(413, "image_too_large", "Image is too large")
                    except ValueError:
                        pass
                chunks: list[bytes] = []
                total = 0
                try:
                    async for chunk in response.aiter_bytes():
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > self.config.max_bytes:
                            raise ImageProxyError(413, "image_too_large", "Image is too large")
                        chunks.append(chunk)
                except httpx.TimeoutException as exc:
                    raise ImageProxyError(504, "image_upstream_timeout", "The image upstream timed out") from exc
                except httpx.HTTPError as exc:
                    raise ImageProxyError(502, "image_upstream_error", "The image upstream stream failed") from exc
                data = b"".join(chunks)
                if not data:
                    raise ImageProxyError(502, "image_upstream_error", "The image upstream returned an empty body")
                if not _magic_matches(raw_type, data):
                    raise ImageProxyError(415, "image_unsupported_type", "Image content does not match its declared type")
            finally:
                await response.aclose()

        content_type = raw_type
        svg = content_type == _SVG_TYPE
        max_age = self.config.cache_ttl_seconds if self._cache_dir is not None else 300
        await self._cache_put(cache_key, content_type, data)
        return ImageResult(data=data, content_type=content_type, max_age=max_age, cache_status="miss", svg=svg)
