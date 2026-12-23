import asyncio
import time
from typing import Any
from urllib.parse import urljoin

import httpx

try:
    from .cache import TTLCache
    from .config import settings
except ImportError:
    # Cloudflare Python Workers loads sibling modules from the entrypoint directory.
    from cache import TTLCache
    from config import settings


class UpstreamError(Exception):
    """An upstream failure that maps to a safe client-facing status and code."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        super().__init__(message)


def _text(value: Any) -> str | None:
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned:
            return cleaned
    return None


def _http_url(value: Any) -> str | None:
    url = _text(value)
    if url is None:
        return None
    if url.startswith("//"):
        url = "https:" + url
    if url.startswith(("http://", "https://")):
        return url
    return None


def _first_size_url(sizes: Any) -> str | None:
    if not isinstance(sizes, dict):
        return None
    for name in ("full", "large", "medium_large", "medium", "thumbnail"):
        size = sizes.get(name)
        if isinstance(size, dict):
            url = _http_url(size.get("source_url")) or _http_url(size.get("url"))
            if url:
                return url
    for size in sizes.values():
        if isinstance(size, dict):
            url = _http_url(size.get("source_url")) or _http_url(size.get("url"))
            if url:
                return url
    return None


def _media_image_url(item: dict[str, Any]) -> str | None:
    """Extract the real image URL from a WordPress media record, if present."""
    url = _http_url(item.get("source_url"))
    if url:
        return url

    details = item.get("media_details")
    if isinstance(details, dict):
        url = _first_size_url(details.get("sizes"))
        if url:
            return url

    embedded = item.get("_embedded")
    if isinstance(embedded, dict):
        featured = embedded.get("wp:featuredmedia")
        if isinstance(featured, list) and featured:
            first = featured[0]
            if isinstance(first, dict):
                url = _http_url(first.get("source_url"))
                if url:
                    return url
                first_details = first.get("media_details")
                if isinstance(first_details, dict):
                    url = _first_size_url(first_details.get("sizes"))
                    if url:
                        return url
    return None


def _author_name(item: dict[str, Any]) -> str | None:
    embedded = item.get("_embedded")
    if isinstance(embedded, dict):
        authors = embedded.get("author")
        if isinstance(authors, list) and authors:
            first = authors[0]
            if isinstance(first, dict):
                name = _text(first.get("name"))
                if name:
                    return name
    return None


def normalize_media_item(item: Any) -> Any:
    """Keep the original record and add safe, source-derived image metadata.

    Records without a usable image URL get ``image_url: None``. No placeholder
    image is generated, and WordPress ``_embedded`` data is never assumed.
    """
    if not isinstance(item, dict):
        return {"image_url": None, "attribution": {"source": "DBKPOP"}, "raw": item}

    normalized = dict(item)
    normalized["image_url"] = _media_image_url(item)
    normalized["attribution"] = {
        "source": "DBKPOP",
        "link": _http_url(item.get("link")),
        "author": _author_name(item),
    }
    return normalized


class DBKpopClient:
    """Small, read-only client for DBKPOP's public WordPress REST API."""

    def __init__(self) -> None:
        self.api_base = settings.dbkpop_api_base_url.rstrip("/") + "/"
        self.site_base = settings.dbkpop_base_url.rstrip("/") + "/"
        self.cache = TTLCache(settings.cache_ttl_seconds, settings.cache_max_entries)
        # Locks are created per event loop. Workers may reuse an isolate while
        # giving each request a fresh event loop; a module-level asyncio.Lock
        # would raise "bound to a different event loop" on the next request.
        self._upstream_locks: dict[int, asyncio.Lock] = {}
        self._clients: dict[int, tuple[asyncio.AbstractEventLoop, httpx.AsyncClient]] = {}
        self._last_request = 0.0

    async def close(self) -> None:
        # Clients are tied to the event loop that created them and are never
        # closed from FastAPI's per-request lifespan. Kept for API compatibility.
        return None

    def _client(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        loop_key = id(loop)
        entry = self._clients.get(loop_key)
        if entry is not None and entry[0] is loop and not entry[1].is_closed:
            return entry[1]
        # Keep at most a few loop-bound clients; drop stale ones without
        # awaiting them on a loop that may already be gone.
        if len(self._clients) >= 2:
            for key in list(self._clients):
                if key != loop_key:
                    self._clients.pop(key, None)
        client = httpx.AsyncClient(
            timeout=self._timeout(),
            headers={"User-Agent": "Kpoprs/0.1 (+read-only API adapter)"},
            follow_redirects=True,
        )
        self._clients[loop_key] = (loop, client)
        return client

    def _upstream_lock(self) -> asyncio.Lock:
        loop_key = id(asyncio.get_running_loop())
        lock = self._upstream_locks.get(loop_key)
        if lock is None:
            lock = asyncio.Lock()
            if len(self._upstream_locks) >= 16:
                for key in list(self._upstream_locks):
                    if key != loop_key and not self._upstream_locks[key].locked():
                        self._upstream_locks.pop(key, None)
            self._upstream_locks[loop_key] = lock
        return lock

    def _timeout(self) -> httpx.Timeout:
        total = max(0.5, float(settings.request_timeout_seconds))
        connect = min(max(0.5, float(settings.connect_timeout_seconds)), total)
        return httpx.Timeout(total, connect=connect, read=total, write=total, pool=connect)

    async def _throttle_locked(self) -> None:
        elapsed = time.monotonic() - self._last_request
        wait = settings.upstream_min_interval_seconds - elapsed
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_request = time.monotonic()

    async def _fetch(self, url: str, params: dict[str, Any] | None) -> Any:
        # Serialize upstream work per event loop: this respects DBKPOP's rate
        # limit and keeps the Python Worker inside its CPU/memory budget when
        # several requests arrive at the same time in one isolate.
        async with self._upstream_lock():
            await self._throttle_locked()
            try:
                # One client per event loop: no shared pool across loops and no
                # per-request SSL/client setup cost inside the Worker.
                response = await self._client().get(url, params=params)
            except httpx.TimeoutException as exc:
                raise UpstreamError(
                    504, "UPSTREAM_TIMEOUT", "Upstream service timed out"
                ) from exc
            except httpx.HTTPError as exc:
                raise UpstreamError(
                    502, "UPSTREAM_CONNECTION_ERROR", "Unable to connect to upstream service"
                ) from exc
            except TimeoutError as exc:
                raise UpstreamError(
                    504, "UPSTREAM_TIMEOUT", "Upstream service timed out"
                ) from exc
            except Exception as exc:
                # The Workers httpx shim can raise runtime errors that are not
                # httpx.HTTPError. Never let those become an unhandled HTTP 500.
                raise UpstreamError(
                    502, "UPSTREAM_CONNECTION_ERROR", "Unable to connect to upstream service"
                ) from exc

        if response.status_code == 403:
            # Do not retry or try to work around upstream access controls.
            raise UpstreamError(
                503, "UPSTREAM_ACCESS_DENIED", "Upstream service refused the request"
            )
        if response.status_code == 429:
            # Do not retry or bypass upstream rate limits.
            raise UpstreamError(
                429, "UPSTREAM_RATE_LIMITED", "Upstream service rate-limited the request"
            )
        if response.status_code == 404:
            raise UpstreamError(404, "NOT_FOUND", "Upstream resource was not found")
        if response.status_code >= 500:
            raise UpstreamError(502, "UPSTREAM_ERROR", "Upstream service returned an error")
        if response.status_code >= 400:
            raise UpstreamError(502, "UPSTREAM_ERROR", "Upstream service rejected the request")

        try:
            return response.json()
        except Exception as exc:
            raise UpstreamError(
                502, "UPSTREAM_INVALID_RESPONSE", "Upstream service returned an invalid response"
            ) from exc

    async def get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        expected: type | tuple[type, ...] | None = None,
    ) -> Any:
        clean_path = path.lstrip("/")
        url = urljoin(self.api_base, clean_path)
        normalized_params = {
            key: value for key, value in (params or {}).items() if value is not None
        }
        query = httpx.QueryParams(sorted(normalized_params.items()))
        cache_key = f"{url}?{query}"

        async def load() -> Any:
            data = await self._fetch(url, normalized_params or None)
            if expected is not None and not isinstance(data, expected):
                raise UpstreamError(
                    502,
                    "UPSTREAM_INVALID_RESPONSE",
                    "Upstream service returned an unexpected response format",
                )
            return data

        wait_timeout = max(
            1.0,
            float(settings.request_timeout_seconds)
            + float(settings.connect_timeout_seconds)
            + float(settings.upstream_min_interval_seconds)
            + 1.0,
        )
        return await self.cache.get_or_load(cache_key, load, wait_timeout=wait_timeout)

    async def index(self) -> dict[str, Any]:
        data = await self.get("", expected=dict)
        return data

    async def discover_types(self) -> dict[str, Any]:
        data = await self.get("wp/v2/types", {"context": "view"}, expected=dict)
        return data

    async def collection(
        self,
        route: str,
        *,
        page: int = 1,
        per_page: int = 20,
        search: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> list[Any]:
        params: dict[str, Any] = {"page": page, "per_page": per_page}
        if search:
            params["search"] = search
        if extra:
            params.update(extra)
        data = await self.get(route, params, expected=list)
        return data

    async def search(
        self,
        query: str,
        page: int = 1,
        per_page: int = 20,
        subtype: str | None = None,
    ) -> list[Any]:
        extra: dict[str, Any] = {"type": "post"}
        if subtype:
            extra["subtype"] = subtype
        return await self.collection(
            "wp/v2/search", page=page, per_page=per_page, search=query, extra=extra
        )

    async def media(self, page: int = 1, per_page: int = 20, search: str | None = None) -> list[Any]:
        rows = await self.collection(
            "wp/v2/media",
            page=page,
            per_page=per_page,
            search=search,
            extra={"_embed": "1"},
        )
        return [normalize_media_item(row) for row in rows]

    async def galleries(self, page: int = 1, per_page: int = 20) -> list[Any]:
        return await self.collection("foogallery/v1/galleries", page=page, per_page=per_page)

    async def content(
        self, post_type: str, page: int = 1, per_page: int = 20, search: str | None = None
    ) -> list[Any]:
        # The REST route is derived only from a post type exposed by DBKPOP itself.
        types = await self.discover_types()
        item = types.get(post_type)
        if not isinstance(item, dict):
            raise UpstreamError(404, "NOT_FOUND", f"Unknown DBKPOP REST post type: {post_type}")
        rest_base = item.get("rest_base")
        if not isinstance(rest_base, str) or not rest_base.strip("/"):
            raise UpstreamError(
                404, "NOT_FOUND", f"Post type {post_type} has no public REST route"
            )
        # WordPress custom post types may use a namespace other than wp/v2.
        rest_namespace = item.get("rest_namespace", "wp/v2")
        if not isinstance(rest_namespace, str) or not rest_namespace.strip("/"):
            rest_namespace = "wp/v2"
        route = f"{rest_namespace.strip('/')}/{rest_base.strip('/')}"
        return await self.collection(route, page=page, per_page=per_page, search=search)
