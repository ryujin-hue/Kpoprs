import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

try:
    from workers import asgi
except (ImportError, ModuleNotFoundError):
    # The Workers runtime package is only required in the deployed environment.
    asgi = None

try:
    from .client import DBKpopClient, UpstreamError
    from .config import settings
except ImportError:
    # Cloudflare Python Workers loads app/main.py as the entrypoint module.
    from client import DBKpopClient, UpstreamError
    from config import settings

logger = logging.getLogger("kpoprs")
client = DBKpopClient()

app = FastAPI(
    title=settings.app_name,
    version="0.2.0",
    description=(
        "Read-only API adapter for publicly exposed DBKPOP WordPress REST resources. "
        "Image URLs remain linked to their original hosts; this service does not rehost media."
    ),
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_methods=["GET", "OPTIONS"],
    allow_headers=["*"],
    max_age=86400,
)

_HTTP_ERROR_CODES = {
    400: "INVALID_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    429: "RATE_LIMITED",
    501: "NOT_SUPPORTED",
    503: "SERVICE_UNAVAILABLE",
}


def error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"ok": False, "error": {"code": code, "message": message}},
    )


def success(
    data: Any, *, source: str = "DBKPOP", count: int | None = None
) -> dict[str, Any]:
    if count is None:
        if isinstance(data, list):
            count = len(data)
        else:
            count = 1 if data is not None else 0
    return {"ok": True, "data": data, "count": count, "source": source}


@app.exception_handler(UpstreamError)
async def upstream_error_handler(_: Request, exc: UpstreamError) -> JSONResponse:
    return error_response(exc.status_code, exc.code, exc.message)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_: Request, __: RequestValidationError) -> JSONResponse:
    return error_response(400, "INVALID_REQUEST", "Invalid request parameters")


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(_: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = _HTTP_ERROR_CODES.get(exc.status_code, "REQUEST_FAILED")
    message = exc.detail if isinstance(exc.detail, str) else "Request failed"
    return error_response(exc.status_code, code, message)


@app.exception_handler(Exception)
async def unhandled_error_handler(_: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled API error", exc_info=exc)
    return error_response(500, "INTERNAL_ERROR", "Internal server error")


def page_args(page: int, per_page: int) -> tuple[int, int]:
    if page < 1:
        raise HTTPException(400, "page must be at least 1")
    if per_page < 1 or per_page > settings.max_page_size:
        raise HTTPException(400, f"per_page must be between 1 and {settings.max_page_size}")
    return page, per_page


@app.get("/")
async def root() -> dict[str, Any]:
    return success(
        {"name": settings.app_name, "docs": "/docs", "health": "/health"}, source="Kpoprs"
    )


@app.get("/health")
async def health() -> dict[str, Any]:
    return success({"status": "ok", "upstream": settings.dbkpop_base_url}, source="Kpoprs")


@app.get("/sources")
async def sources() -> dict[str, Any]:
    index = await client.index()
    types = await client.discover_types()
    exposed = {
        key: {"name": value.get("name"), "rest_base": value.get("rest_base")}
        for key, value in types.items()
        if isinstance(value, dict)
    }
    namespaces = index.get("namespaces", [])
    return success(
        {
            "site": settings.dbkpop_base_url,
            "api_index_namespaces": namespaces if isinstance(namespaces, list) else [],
            "post_types": exposed,
            "policy": "read-only; source attribution required; no media rehosting",
        }
    )


@app.get("/search")
async def search(
    q: str = Query(min_length=1, max_length=120),
    page: int = 1,
    per_page: int = 20,
    subtype: str = Query(
        default="any",
        pattern="^(any|post|producex101|khiphop|girlsplanet999|boysplanet|instagram)$",
    ),
) -> dict[str, Any]:
    page, per_page = page_args(page, per_page)
    rows = await client.search(q, page, per_page, None if subtype == "any" else subtype)
    return success(rows)


@app.get("/profiles/search")
async def profile_search(
    q: str = Query(min_length=1, max_length=120),
    subtype: str = Query(
        default="any",
        pattern="^(any|producex101|khiphop|girlsplanet999|boysplanet|instagram)$",
    ),
    page: int = 1,
    per_page: int = 20,
) -> dict[str, Any]:
    """Search only the publicly exposed DBKPOP WordPress search subtypes."""
    page, per_page = page_args(page, per_page)
    rows = await client.search(q, page, per_page, None if subtype == "any" else subtype)
    return success(rows)


@app.get("/profile-subtypes")
async def profile_subtypes() -> dict[str, Any]:
    return success(
        {
            "source": "https://dbkpop.com/wp-json/",
            "endpoint": "wp/v2/search",
            "supported_subtypes": [
                "producex101",
                "khiphop",
                "girlsplanet999",
                "boysplanet",
                "instagram",
            ],
            "note": (
                "These are public WordPress search subtypes, not a verified complete idol/group "
                "profile taxonomy. Results include source URLs; image records are available "
                "through /media and retain their original URLs."
            ),
        }
    )


@app.get("/media")
async def media(
    page: int = 1,
    per_page: int = 20,
    q: str | None = Query(default=None, max_length=120),
) -> dict[str, Any]:
    page, per_page = page_args(page, per_page)
    rows = await client.media(page, per_page, q)
    body = success(rows)
    # Compatibility alias for consumers that read `items`.
    body["items"] = body["data"]
    return body


@app.get("/galleries")
async def galleries(page: int = 1, per_page: int = 20) -> dict[str, Any]:
    page, per_page = page_args(page, per_page)
    rows = await client.galleries(page, per_page)
    return success(rows)


@app.get("/content/{post_type}")
async def content(
    post_type: str,
    page: int = 1,
    per_page: int = 20,
    q: str | None = Query(default=None, max_length=120),
) -> dict[str, Any]:
    page, per_page = page_args(page, per_page)
    rows = await client.content(post_type, page, per_page, q)
    return success(rows)


@app.get("/idols")
async def idols(
    page: int = 1,
    per_page: int = 20,
    q: str | None = Query(default=None, max_length=120),
) -> dict[str, Any]:
    page, per_page = page_args(page, per_page)
    types = await client.discover_types()
    for key in ("idol", "idols", "artist", "artists"):
        if key in types:
            rows = await client.content(key, page, per_page, q)
            return success(rows)
    raise HTTPException(
        501,
        detail="DBKPOP does not currently expose a confirmed public idol post type. See /sources.",
    )


@app.get("/groups")
async def groups(
    page: int = 1,
    per_page: int = 20,
    q: str | None = Query(default=None, max_length=120),
) -> dict[str, Any]:
    page, per_page = page_args(page, per_page)
    types = await client.discover_types()
    for key in ("group", "groups", "kpop_group", "kpop_groups"):
        if key in types:
            rows = await client.content(key, page, per_page, q)
            return success(rows)
    raise HTTPException(
        501,
        detail="DBKPOP does not currently expose a confirmed public group post type. See /sources.",
    )


@app.get("/idols/{slug}")
async def idol_detail(slug: str) -> dict[str, Any]:
    return await find_detail(("idol", "idols", "artist", "artists"), slug)


@app.get("/groups/{slug}")
async def group_detail(slug: str) -> dict[str, Any]:
    return await find_detail(("group", "groups", "kpop_group", "kpop_groups"), slug)


async def find_detail(candidates: tuple[str, ...], slug: str) -> dict[str, Any]:
    types = await client.discover_types()
    matched_type = next((key for key in candidates if key in types), None)
    if matched_type is None:
        raise HTTPException(
            501,
            detail="DBKPOP does not currently expose a confirmed public profile post type. See /sources.",
        )
    rows = await client.content(matched_type, page=1, per_page=1, search=slug)
    for row in rows:
        if isinstance(row, dict) and row.get("slug") == slug:
            return success(row)
    raise HTTPException(404, "No matching public profile was found")


# Register FastAPI as the Cloudflare Python Worker ASGI fetch handler.
Default = asgi.entrypoint(app) if asgi is not None else app
