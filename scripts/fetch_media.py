"""Fetch the DBKPOP media API with a real Chromium session.

The script opens the public homepage in headless Chromium, waits for a possible
JavaScript challenge, keeps the resulting session cookies, then calls the
target endpoint through the same browser context with ``page.request``.
If the API still returns HTTP 403, the script stops with a clear message.
"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, Playwright, sync_playwright

DEFAULT_HOME_URL = "https://dbkpop.com"
DEFAULT_API_URL = "https://dbkpop.com/wp-json/wp/v2/media?page=1&per_page=5&_embed=1"
VIEWPORT = {"width": 1440, "height": 900}
NAVIGATION_TIMEOUT_MS = 60_000
API_TIMEOUT_MS = 60_000
CHALLENGE_WAIT_SECONDS = 35

CHALLENGE_TITLE_HINTS = ("just a moment", "attention required", "checking your browser")
CHALLENGE_SELECTORS = (
    "#challenge-form",
    "#cf-challenge-running",
    "iframe[src*='challenges.cloudflare.com']",
)


def env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def proxy_settings() -> dict[str, str] | None:
    server = env("PLAYWRIGHT_PROXY_SERVER")
    if not server:
        return None
    proxy = {"server": server}
    username = env("PLAYWRIGHT_PROXY_USERNAME")
    password = env("PLAYWRIGHT_PROXY_PASSWORD")
    if username:
        proxy["username"] = username
    if password:
        proxy["password"] = password
    return proxy


def auth_headers() -> dict[str, str]:
    headers: dict[str, str] = {}
    bearer = env("DBKPOP_BEARER_TOKEN") or env("API_BEARER_TOKEN")
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    api_key = env("DBKPOP_API_KEY") or env("API_KEY")
    if api_key:
        headers[env("API_KEY_HEADER", "X-API-Key")] = api_key
    return headers


def is_challenge_page(page: Page) -> bool:
    try:
        title = (page.title() or "").strip().lower()
    except PlaywrightError:
        title = ""
    if any(hint in title for hint in CHALLENGE_TITLE_HINTS):
        return True
    try:
        return page.locator(", ".join(CHALLENGE_SELECTORS)).count() > 0
    except PlaywrightError:
        return False


def wait_for_challenge(page: Page, seconds: int) -> bool:
    """Wait for an automatic JS challenge to clear. Returns True when clear."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not is_challenge_page(page):
            return True
        page.wait_for_timeout(1000)
    return not is_challenge_page(page)


def browser_user_agent(version: str) -> str:
    override = env("BROWSER_USER_AGENT")
    if override:
        return override
    return (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{version} Safari/537.36"
    )


def summarize(payload: Any) -> str:
    if isinstance(payload, list):
        return f"JSON array with {len(payload)} item(s)"
    if isinstance(payload, dict):
        for key in ("items", "data"):
            value = payload.get(key)
            if isinstance(value, list):
                return f"JSON object with {len(value)} item(s) in '{key}'"
        keys = ", ".join(sorted(payload)[:10])
        return f"JSON object with keys: {keys}"
    return f"JSON {type(payload).__name__}"


def run_fetch(playwright: Playwright) -> int:
    home_url = env("TARGET_HOME_URL", DEFAULT_HOME_URL)
    api_url = env("TARGET_API_URL", DEFAULT_API_URL)
    proxy = proxy_settings()
    output_path = env("OUTPUT_PATH")
    extra_headers = auth_headers()

    browser = playwright.chromium.launch(
        headless=True,
        # Use the full Chromium build in new headless mode. The default
        # headless shell is easier for bot checks to detect.
        channel="chromium",
        args=[
            "--disable-blink-features=AutomationControlled",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--no-sandbox",
            "--window-size=1440,900",
        ],
    )
    context = None
    try:
        user_agent = browser_user_agent(browser.version)
        context_args: dict[str, Any] = {
            "user_agent": user_agent,
            "viewport": VIEWPORT,
            "locale": "en-US",
            "timezone_id": "Asia/Seoul",
            "extra_http_headers": {
                "Referer": f"{home_url.rstrip('/')}/",
                "Accept-Language": "en-US,en;q=0.9",
            },
        }
        if proxy:
            context_args["proxy"] = proxy
        context = browser.new_context(**context_args)
        context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        page = context.new_page()

        print(f"Opening homepage: {home_url}")
        try:
            page.goto(home_url, wait_until="networkidle", timeout=NAVIGATION_TIMEOUT_MS)
        except PlaywrightError as exc:
            print(f"Warning: homepage did not reach networkidle: {exc}", file=sys.stderr)

        if not wait_for_challenge(page, CHALLENGE_WAIT_SECONDS):
            print(
                "Warning: homepage still shows a bot challenge. "
                "The API call may be rejected.",
                file=sys.stderr,
            )

        request_headers = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": f"{home_url.rstrip('/')}/",
            "User-Agent": user_agent,
            **extra_headers,
        }
        print(f"Requesting API: {api_url}")
        try:
            response = page.request.get(
                api_url,
                headers=request_headers,
                timeout=API_TIMEOUT_MS,
            )
        except PlaywrightError as exc:
            print(f"ERROR: API request failed before a response: {exc}", file=sys.stderr)
            return 1

        status = response.status
        headers = response.headers
        body = response.text()

        if status == 403:
            print("ERROR: API returned HTTP 403 Forbidden.", file=sys.stderr)
            print(f"  cf-ray: {headers.get('cf-ray', 'n/a')}", file=sys.stderr)
            print(f"  server: {headers.get('server', 'n/a')}", file=sys.stderr)
            print(f"  content-type: {headers.get('content-type', 'n/a')}", file=sys.stderr)
            print(f"  body: {body[:400]!r}", file=sys.stderr)
            print(
                "The request is still blocked. Do not retry in a loop. "
                "Use a proxy via PLAYWRIGHT_PROXY_SERVER (with optional "
                "PLAYWRIGHT_PROXY_USERNAME and PLAYWRIGHT_PROXY_PASSWORD), "
                "or ask DBKPOP for official API access or IP allowlisting.",
                file=sys.stderr,
            )
            return 2

        if not 200 <= status < 300:
            print(f"ERROR: API returned HTTP {status}.", file=sys.stderr)
            print(f"  body: {body[:400]!r}", file=sys.stderr)
            return 1

        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            print("ERROR: API returned a non-JSON body.", file=sys.stderr)
            print(f"  content-type: {headers.get('content-type', 'n/a')}", file=sys.stderr)
            print(f"  body: {body[:400]!r}", file=sys.stderr)
            return 1

        print(f"HTTP {status}: {summarize(payload)}")
        if output_path:
            with open(output_path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
            print(f"Response saved to {output_path}")
        return 0
    finally:
        if context is not None:
            context.close()
        browser.close()


def main() -> int:
    try:
        with sync_playwright() as playwright:
            return run_fetch(playwright)
    except PlaywrightError as exc:
        print(f"ERROR: Playwright failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
