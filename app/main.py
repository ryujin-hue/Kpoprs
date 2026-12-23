from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

try:
    from workers import asgi
except ModuleNotFoundError:
    # The Workers runtime package is only required in the deployed environment.
    asgi = None

try:
    from .client import DBKpopClient, UpstreamError
    from .config import settings
except ImportError:
    # Cloudflare Python Workers loads app/main.py as the entrypoint module.
    from client import DBKpopClient, UpstreamError

    from config import settings

client = DBKpopClient()


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    await client.close()


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description=(
        "Read-only API adapter for publicly exposed DBKPOP WordPress REST resources. "
        "Image URLs remain linked to their original hosts; this service does not rehost media."
    ),
    lifespan=lifespan,
)


app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://starpop-dwi.pages.dev"],
    allow_methods=["GET", "OPTIONS"],
    allow_headers=["*"],
    max_age=86400,
)


@app.exception_handler(UpstreamError)
async def upstream_error_handler(_, exc: UpstreamError):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})


def page_args(page: int, per_page: int) -> tuple[int, int]:
    if page < 1:
        raise HTTPException(422, "page must be at least 1")
    if per_page < 1 or per_page > settings.max_page_size:
        raise HTTPException(422, f"per_page must be between 1 and {settings.max_page_size}")
    return page, per_page


@app.get("/")
async def root() -> dict[str, str]:
    return {"name": settings.app_name, "docs": "/docs", "health": "/health"}


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "upstream": settings.dbkpop_base_url}


@app.get("/sources")
async def sources() -> dict[str, Any]:
    index = await client.index()
    types = await client.discover_types()
    exposed = {
        key: {"name": value.get("name"), "rest_base": value.get("rest_base")}
        for key, value in types.items()
        if isinstance(value, dict)
    }
    return {
        "site": settings.dbkpop_base_url,
        "api_index_namespaces": index.get("namespaces", []),
        "post_types": exposed,
        "policy": "read-only; source attribution required; no media rehosting",
    }


@app.get("/search")
async def search(
    q: str = Query(min_length=1, max_length=120),
    page: int = 1,
    per_page: int = 20,
    subtype: str = Query(
        default="any",
        pattern="^(any|post|producex101|khiphop|girlsplanet999|boysplanet|instagram)$",
    ),
) -> list[Any]:
    page, per_page = page_args(page, per_page)
    return await client.search(q, page, per_page, None if subtype == "any" else subtype)


@app.get("/profiles/search")
async def profile_search(
    q: str = Query(min_length=1, max_length=120),
    subtype: str = Query(
        default="any",
        pattern="^(any|producex101|khiphop|girlsplanet999|boysplanet|instagram)$",
    ),
    page: int = 1,
    per_page: int = 20,
) -> list[Any]:
    """Search only the publicly exposed DBKPOP WordPress search subtypes."""
    page, per_page = page_args(page, per_page)
    return await client.search(q, page, per_page, None if subtype == "any" else subtype)


@app.get("/profile-subtypes")
async def profile_subtypes() -> dict[str, Any]:
    return {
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
            "profile taxonomy. Results include source URLs; image records are available through "
            "/media and retain their original URLs."
        ),
    }


@app.get("/media")
async def media(
    page: int = 1,
    per_page: int = 20,
    q: str | None = Query(default=None, max_length=120),
) -> list[Any]:
    page, per_page = page_args(page, per_page)
    return await client.media(page, per_page, q)


@app.get("/galleries")
async def galleries(page: int = 1, per_page: int = 20) -> list[Any]:
    page, per_page = page_args(page, per_page)
    return await client.galleries(page, per_page)


@app.get("/content/{post_type}")
async def content(
    post_type: str,
    page: int = 1,
    per_page: int = 20,
    q: str | None = Query(default=None, max_length=120),
) -> list[Any]:
    page, per_page = page_args(page, per_page)
    return await client.content(post_type, page, per_page, q)


@app.get("/idols")
async def idols(
    page: int = 1,
    per_page: int = 20,
    q: str | None = Query(default=None, max_length=120),
) -> list[Any]:
    page, per_page = page_args(page, per_page)
    types = await client.discover_types()
    for key in ("idol", "idols", "artist", "artists"):
        if key in types:
            return await client.content(key, page, per_page, q)
    raise HTTPException(
        501,
        detail="DBKPOP does not currently expose a confirmed public idol post type. See /sources.",
    )


@app.get("/groups")
async def groups(
    page: int = 1,
    per_page: int = 20,
    q: str | None = Query(default=None, max_length=120),
) -> list[Any]:
    page, per_page = page_args(page, per_page)
    types = await client.discover_types()
    for key in ("group", "groups", "kpop_group", "kpop_groups"):
        if key in types:
            return await client.content(key, page, per_page, q)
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
    for key in candidates:
        if key not in types:
            continue
        rows = await client.content(key, page=1, per_page=1, search=slug)
        for row in rows:
            if isinstance(row, dict) and row.get("slug") == slug:
                return row
    raise HTTPException(404, "No matching public profile was found")


# Register FastAPI as the Cloudflare Python Worker ASGI fetch handler.
Default = asgi.entrypoint(app) if asgi is not None else app
