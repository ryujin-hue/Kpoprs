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
    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        self.message = message
        super().__init__(message)


class DBKpopClient:
    """Small, read-only client for DBKPOP's public WordPress REST API."""

    def __init__(self) -> None:
        self.api_base = settings.dbkpop_api_base_url.rstrip("/") + "/"
        self.site_base = settings.dbkpop_base_url.rstrip("/") + "/"
        self.cache = TTLCache(settings.cache_ttl_seconds)
        self._rate_lock = asyncio.Lock()
        self._last_request = 0.0
        self._http = httpx.AsyncClient(
            timeout=settings.request_timeout_seconds,
            headers={"User-Agent": "Kpoprs/0.1 (+read-only API adapter)"},
            follow_redirects=True,
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def _throttle(self) -> None:
        async with self._rate_lock:
            elapsed = time.monotonic() - self._last_request
            wait = settings.upstream_min_interval_seconds - elapsed
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_request = time.monotonic()

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        clean_path = path.lstrip("/")
        url = urljoin(self.api_base, clean_path)
        cache_key = f"{url}?{httpx.QueryParams(params or {})}"
        cached = await self.cache.get(cache_key)
        if cached is not None:
            return cached

        await self._throttle()
        try:
            response = await self._http.get(url, params=params)
        except httpx.TimeoutException as exc:
            raise UpstreamError(504, "DBKPOP request timed out") from exc
        except httpx.HTTPError as exc:
            raise UpstreamError(502, "Unable to connect to DBKPOP") from exc

        if response.status_code in (403, 429):
            # Do not retry or attempt to work around upstream access controls.
            raise UpstreamError(response.status_code, "DBKPOP refused or rate-limited the request")
        if response.status_code >= 400:
            raise UpstreamError(response.status_code, f"DBKPOP returned HTTP {response.status_code}")

        try:
            data = response.json()
        except ValueError as exc:
            raise UpstreamError(502, "DBKPOP returned a non-JSON response") from exc

        await self.cache.set(cache_key, data)
        return data

    async def index(self) -> dict[str, Any]:
        data = await self.get("")
        return data if isinstance(data, dict) else {}

    async def discover_types(self) -> dict[str, Any]:
        data = await self.get("wp/v2/types", {"context": "view"})
        return data if isinstance(data, dict) else {}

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
        data = await self.get(route, params)
        return data if isinstance(data, list) else [data]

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
        return await self.collection(
            "wp/v2/media",
            page=page,
            per_page=per_page,
            search=search,
            extra={"_embed": "1"},
        )

    async def galleries(self, page: int = 1, per_page: int = 20) -> list[Any]:
        return await self.collection("foogallery/v1/galleries", page=page, per_page=per_page)

    async def content(
        self, post_type: str, page: int = 1, per_page: int = 20, search: str | None = None
    ) -> list[Any]:
        # The REST route is derived only from a post type exposed by DBKPOP itself.
        types = await self.discover_types()
        item = types.get(post_type)
        if not isinstance(item, dict):
            raise UpstreamError(404, f"Unknown DBKPOP REST post type: {post_type}")
        rest_base = item.get("rest_base")
        if not isinstance(rest_base, str) or not rest_base:
            raise UpstreamError(404, f"Post type {post_type} has no public REST route")
        # WordPress custom post types may use a namespace other than wp/v2.
        rest_namespace = item.get("rest_namespace", "wp/v2")
        if not isinstance(rest_namespace, str) or not rest_namespace.strip("/"):
            rest_namespace = "wp/v2"
        route = f"{rest_namespace.strip('/')}/{rest_base.strip('/')}"
        return await self.collection(route, page=page, per_page=per_page, search=search)
