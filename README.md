# Kpoprs

**Kpoprs** is a read-only REST API adapter for publicly exposed data on [DBKPOP](https://dbkpop.com).

The project uses DBKPOP's public WordPress REST API. It does not require a DBKPOP account, does not attempt to bypass access controls, and does not download or rehost images.

## Current status

This is the initial integration layer. It discovers the WordPress REST API index and public post types at runtime. Idol/group routes are enabled only when DBKPOP exposes a matching public post type; otherwise they return an explicit `501` instead of inventing data or schemas.

## Response format

All endpoints return JSON with a consistent envelope.

Success:

```json
{
  "ok": true,
  "data": [],
  "count": 0,
  "source": "DBKPOP"
}
```

Error:

```json
{
  "ok": false,
  "error": {
    "code": "UPSTREAM_TIMEOUT",
    "message": "Upstream service timed out"
  }
}
```

`/media` also exposes `items` as an alias of `data` for existing consumers.
Each media record keeps its original WordPress fields, adds `image_url` (the
source image URL, or `null` when no usable image is present), and adds
`attribution` (`source`, `link`, `author`) when available.

Error codes include `INVALID_REQUEST`, `NOT_FOUND`, `RATE_LIMITED`,
`NOT_SUPPORTED`, `UPSTREAM_TIMEOUT`, `UPSTREAM_CONNECTION_ERROR`,
`UPSTREAM_ACCESS_DENIED`, `UPSTREAM_RATE_LIMITED`, `UPSTREAM_ERROR`,
`UPSTREAM_INVALID_RESPONSE`, and `INTERNAL_ERROR`.

## Endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/` | API information |
| GET | `/health` | Service health |
| GET | `/sources` | Discover public namespaces and post types |
| GET | `/search?q=&subtype=` | WordPress search; optional public subtype filter |
| GET | `/profiles/search?q=&subtype=` | Search DBKPOP public content subtypes |
| GET | `/profile-subtypes` | List the publicly documented search subtypes and their limitations |
| GET | `/media?page=` | Public WordPress media |
| GET | `/galleries?page=` | FooGallery galleries, if publicly available |
| GET | `/content/{post_type}` | Read a discovered public post type |
| GET | `/idols?page=` | Idol collection when a public post type exists |
| GET | `/idols/{slug}` | Idol detail when supported |
| GET | `/groups?page=` | Group collection when a public post type exists |
| GET | `/groups/{slug}` | Group detail when supported |

All collection routes accept `page` and `per_page` (maximum 50). Search routes accept `q`. The profile search supports `producex101`, `khiphop`, `girlsplanet999`, `boysplanet`, and `instagram`, based on the public WordPress search schema. These are content subtypes, not a verified complete idol/group taxonomy. Use `/media?q=` for public media records; image URLs remain on their original hosts.

## Run locally

Requires Python 3.13 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/docs`.

## Configuration

See [`.env.example`](.env.example). The default upstream is DBKPOP's public REST API.

## Responsible access

- Read-only requests only.
- At least one second between upstream requests.
- Responses are cached for 15 minutes by default.
- Concurrent requests for the same resource share one upstream call.
- No retries or workarounds after HTTP 403 or 429.
- Respect DBKPOP's terms, robots directives, and published access rules.
- Preserve original image URLs, source links, and credits where supplied.
- Public visibility is not a blanket redistribution licence. Confirm rights before republishing content.
- Do not store article bodies or personal data for unrelated purposes.

## Tests

```bash
pytest
```

Tests use local mocks and do not scrape DBKPOP.

## License

No license has been added yet. Until a license is explicitly selected, all rights in this repository's original code are reserved by its owner.
