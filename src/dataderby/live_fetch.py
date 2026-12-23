"""Live WhoScored fetcher behind the existing pipeline ``Fetcher`` protocol.

The adapter owns one headed offscreen Patchright/Edge session, route aborts,
pacing and gate classification. It returns raw HTML for the pipeline to land as
gzipped Bronze evidence before parsing; it never mutates SQLite or DuckDB
directly.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from patchright.sync_api import sync_playwright

from dataderby.ops import Job
from dataderby.pipeline import FetchResult
from dataderby.timeutil import utc_now
from dataderby.whoscored_parse import (
    MatchCentreDataError,
    extract_match_centre_data,
    parse_live_match_html,
    parse_match_status,
)

DEFAULT_EDGE_PATH = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
MATCH_URL_TEMPLATE = "https://www.whoscored.com/Matches/{match_id}/Live/"

LAUNCH_ARGS = [
    "--no-sandbox",
    "--window-position=-32000,-32000",
    "--window-size=1280,800",
    "--disable-gpu",
    "--mute-audio",
    "--disable-background-networking",
    "--renderer-process-limit=1",
]

BLOCKED_URL_MARKERS = (
    "fingerprint",
    "podname.com",
    "/accounts/",
    "google-analytics",
    "googletagmanager",
    "doubleclick",
    "googlesyndication",
    "hotjar",
    "facebook.net",
    "cloudflare",
    "adsystem",
    "criteo",
    "taboola",
    "outbrain",
)

GATE_PAGE_MARKERS = (
    b"verify-client",
    b"checking your browser",
    b"captcha",
    b"access denied",
    b"requested does not exist",
    b"rate limit",
)

FEED_FETCH_SCRIPT = """
async (url) => {
  const response = await fetch(url, {
    method: 'GET',
    credentials: 'include',
    headers: {
      'accept': '*/*',
      'x-requested-with': 'XMLHttpRequest',
    },
  });
  return { status: response.status, text: await response.text() };
}
"""

FEED_BOOTSTRAP_URL = "https://www.whoscored.com/"
WHOSCORED_ORIGIN = "https://www.whoscored.com"


class GateError(RuntimeError):
    """Raised when the live source returns a gate, 403 or 429 response."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        """Store the gate cause and optional HTTP status code."""
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class LiveFetcherConfig:
    """Explicit browser, pacing and timeout settings for live acquisition."""

    edge_path: Path = DEFAULT_EDGE_PATH
    headless: bool = False
    pause_seconds: float = 4.5
    wait_ms: int = 2500
    navigation_timeout_ms: int = 60_000
    dom_wait_timeout_ms: int = 20_000
    dom_settle_ms: int = 600


def detect_gate(status_code: int | None, raw: bytes) -> None:
    """Raise ``GateError`` on HTTP 403/429 or obvious gate-page markers."""
    if status_code in {403, 429}:
        raise GateError(f"HTTP {status_code} gate response", status_code=status_code)
    lowered = raw.lower()
    for marker in GATE_PAGE_MARKERS:
        if marker in lowered:
            raise GateError(
                f"gate marker in page: {marker.decode()}",
                status_code=status_code,
            )


def parse_retry_after_seconds(value: str | None) -> int | None:
    """Parse a numeric ``Retry-After`` header, returning None when absent."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return max(0, int(text))
    except ValueError:
        return None


def classify_match_page_response(
    status_code: int | None,
    raw: bytes,
    *,
    expected_match_id: int,
    now: datetime,
    retry_after_seconds: int | None = None,
) -> FetchResult:
    """Map one live match-page response to the pipeline ``FetchResult`` contract."""
    if status_code == 403:
        return FetchResult(
            kind="failed",
            error_code="gate_403",
            message="HTTP 403 gate response",
        )
    if status_code == 429:
        delay = min(max(retry_after_seconds or 60, 1), 60)
        return FetchResult(
            kind="retryable",
            error_code="http_429",
            next_check_at=now + timedelta(seconds=delay),
            message=f"HTTP 429; retry after {delay}s",
        )
    if status_code is not None and 500 <= status_code < 600:
        return FetchResult(
            kind="retryable",
            error_code=f"http_{status_code}",
            message=f"HTTP {status_code} from WhoScored",
        )
    if status_code is not None and status_code not in {200, 304}:
        return FetchResult(
            kind="failed",
            error_code=f"http_{status_code}",
            message=f"HTTP {status_code} from WhoScored",
        )
    try:
        detect_gate(status_code, raw)
    except GateError as exc:
        return FetchResult(
            kind="retryable",
            error_code="gate_page",
            message=str(exc),
        )
    try:
        match_data = extract_match_centre_data(raw)
    except MatchCentreDataError as exc:
        return FetchResult(
            kind="failed",
            error_code="schema_drift",
            message=str(exc),
        )
    status = parse_match_status(match_data)
    if not status.is_finished:
        return FetchResult(
            kind="not_finished",
            extra_minutes=status.extra_minutes,
            message=(
                f"statusCode={status.status_code}, periodCode={status.period_code}, "
                f"extra_minutes={status.extra_minutes}"
            ),
        )
    try:
        parse_live_match_html(raw, expected_match_id=expected_match_id)
    except ValueError as exc:
        return FetchResult(
            kind="failed",
            error_code="invalid_live_match_html",
            message=str(exc),
        )
    return FetchResult(
        kind="valid",
        payload=raw,
        payload_format="html",
    )


class LiveWhoScoredFetcher:
    """Fetch match HTML through one paced, route-aborted Patchright session."""

    def __init__(
        self,
        config: LiveFetcherConfig | None = None,
        *,
        now_fn: Callable[[], datetime] = utc_now,
    ) -> None:
        """Create a lazy live fetcher; the browser starts on first use."""
        self._config = config or LiveFetcherConfig()
        self._now_fn = now_fn
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._last_action = 0.0
        self._allow_statistics_feed = False
        self.blocked_total = 0

    def __enter__(self) -> LiveWhoScoredFetcher:
        """Enter a context manager and ensure the browser page exists."""
        self._ensure_page()
        return self

    def __exit__(self, *_exc: object) -> None:
        """Close browser resources when leaving the context."""
        self.close()

    def close(self) -> None:
        """Close page/context/browser/playwright resources quietly."""
        for resource in (self._context, self._browser):
            with contextlib.suppress(Exception):
                if resource is not None:
                    resource.close()
        with contextlib.suppress(Exception):
            if self._playwright is not None:
                self._playwright.stop()
        self._page = None
        self._context = None
        self._browser = None
        self._playwright = None

    def _ensure_page(self) -> Any:
        if self._page is not None:
            return self._page
        playwright = sync_playwright().start()
        try:
            browser = playwright.chromium.launch(
                executable_path=str(self._config.edge_path),
                headless=self._config.headless,
                args=list(LAUNCH_ARGS),
            )
            context = browser.new_context(
                viewport={"width": 1280, "height": 800},
                locale="en-US",
            )
            page = context.new_page()
            page.set_default_timeout(self._config.navigation_timeout_ms)
            page.route("**/*", self._route_handler)
        except Exception:
            with contextlib.suppress(Exception):
                playwright.stop()
            raise
        self._playwright = playwright
        self._browser = browser
        self._context = context
        self._page = page
        return page

    def _route_handler(self, route: Any) -> None:
        request = route.request
        url = str(request.url).lower()
        resource_type = str(request.resource_type)
        blocked = (
            resource_type in {"image", "media", "font", "stylesheet"}
            or any(marker in url for marker in BLOCKED_URL_MARKERS)
            or ("/statisticsfeed/" in url and not self._allow_statistics_feed)
        )
        if blocked:
            self.blocked_total += 1
            route.abort()
            return
        route.continue_()

    def _pace(self) -> None:
        delay = self._config.pause_seconds - (time.perf_counter() - self._last_action)
        if delay > 0:
            time.sleep(delay)
        self._last_action = time.perf_counter()

    def _navigate(
        self,
        url: str,
        *,
        dom_selector: str | None = None,
        expect_marker: str | None = None,
    ) -> tuple[int | None, bytes, dict[str, str]]:
        page = self._ensure_page()
        self._pace()
        response = page.goto(
            url,
            wait_until="domcontentloaded",
            timeout=self._config.navigation_timeout_ms,
        )
        status = int(response.status) if response is not None else None
        headers = (
            {str(key).lower(): str(value) for key, value in response.headers.items()}
            if response is not None
            else {}
        )
        if dom_selector is not None:
            page.wait_for_selector(dom_selector, timeout=self._config.dom_wait_timeout_ms)
            page.wait_for_timeout(self._config.dom_settle_ms)
            raw = page.content().encode("utf-8")
            return status, raw, headers
        page.wait_for_timeout(self._config.wait_ms)
        raw = b""
        if response is not None:
            with contextlib.suppress(Exception):
                raw = response.body()
        if not raw or (expect_marker is not None and expect_marker.encode("utf-8") not in raw):
            with contextlib.suppress(Exception):
                content = page.content().encode("utf-8")
                if len(content) > len(raw):
                    raw = content
        return status, raw, headers

    def __call__(self, job: Job) -> FetchResult:
        """Fetch, classify and return one live match page raw HTML result."""
        now = self._now_fn()
        url = MATCH_URL_TEMPLATE.format(match_id=job.whoscored_match_id)
        try:
            status, raw, headers = self._navigate(url, expect_marker="matchCentreData")
        except Exception as exc:
            return FetchResult(
                kind="retryable",
                error_code="browser_error",
                message=f"{type(exc).__name__}: {exc}",
            )
        return classify_match_page_response(
            status,
            raw,
            expected_match_id=job.whoscored_match_id,
            now=now,
            retry_after_seconds=parse_retry_after_seconds(headers.get("retry-after")),
        )

    def capture_page_html(
        self, url: str, *, dom_selector: str | None = None
    ) -> tuple[int | None, bytes]:
        """Capture one raw page, optionally waiting for a rendered DOM selector."""
        try:
            status, raw, _headers = self._navigate(url, dom_selector=dom_selector)
        except Exception as exc:
            raise RuntimeError(f"page capture failed: {type(exc).__name__}: {exc}") from exc
        detect_gate(status, raw)
        if status is not None and status >= 500:
            raise RuntimeError(f"HTTP {status} from WhoScored")
        return status, raw

    def _ensure_source_origin(self, page: Any) -> None:
        """Load a same-origin page when the browser session is still on about:blank.

        In-page ``fetch`` only sends cookies and passes CORS from a WhoScored
        document; calling it from a fresh ``about:blank`` page fails with
        ``TypeError: Failed to fetch``.
        """
        current = str(getattr(page, "url", "") or "")
        if current.startswith(WHOSCORED_ORIGIN):
            return
        status, raw, _headers = self._navigate(FEED_BOOTSTRAP_URL)
        detect_gate(status, raw)
        if status is not None and status >= 500:
            raise RuntimeError(f"HTTP {status} from WhoScored")

    def fetch_feed_bytes(self, url: str) -> tuple[int | None, bytes]:
        """Fetch one season statistics feed in-page with same-origin credentials.

        Temporarily lets ``/statisticsfeed/`` requests past the route blocker so
        the page's own ``fetch`` sends cookies and XMLHttpRequest headers exactly
        like the old live flow. Bootstraps a same-origin page first when the
        browser has not navigated to WhoScored yet. Returns the HTTP status and
        UTF-8 encoded response body, and raises ``GateError`` on 403/429
        responses or gate markers.
        """
        page = self._ensure_page()
        self._ensure_source_origin(page)
        self._pace()
        self._allow_statistics_feed = True
        try:
            payload = page.evaluate(FEED_FETCH_SCRIPT, url)
            status, raw = self._decode_feed_response(payload)
        except Exception as exc:
            raise RuntimeError(f"in-page feed fetch failed: {type(exc).__name__}: {exc}") from exc
        finally:
            self._allow_statistics_feed = False
        detect_gate(status, raw)
        return status, raw

    @staticmethod
    def _decode_feed_response(payload: Any) -> tuple[int | None, bytes]:
        """Convert an in-page fetch result into status and UTF-8 response bytes."""
        if not isinstance(payload, dict):
            raise TypeError(f"feed payload must be a dict, got {type(payload).__name__}")
        raw_status = payload.get("status")
        status = int(raw_status) if raw_status is not None else None
        text = payload.get("text")
        raw = str(text).encode("utf-8") if text else b""
        return status, raw
