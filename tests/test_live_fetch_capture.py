"""Offline tests for in-page season-feed capture on the live fetcher."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from dataderby.live_fetch import (
    GateError,
    LiveFetcherConfig,
    LiveWhoScoredFetcher,
    parse_retry_after_seconds,
)

FEED_URL = "https://www.whoscored.com/statisticsfeed/1/2/3"


class FakePage:
    """Record an in-page evaluate call and return or raise a scripted result."""

    def __init__(
        self,
        *,
        result: Any = None,
        error: Exception | None = None,
        on_evaluate: Callable[[], None] | None = None,
        url: str = "https://www.whoscored.com/Regions/252/Tournaments/2",
        gateway_status: int = 200,
        gateway_body: bytes = b"<html></html>",
    ) -> None:
        self.result = result
        self.error = error
        self.on_evaluate = on_evaluate
        self.url = url
        self.calls: list[tuple[Any, Any]] = []
        self.goto_calls: list[str] = []
        self.gateway_status = gateway_status
        self.gateway_body = gateway_body

    def evaluate(self, script: Any, url: Any) -> Any:
        """Capture the script and URL, then mimic Patchright evaluate."""
        self.calls.append((script, url))
        if self.on_evaluate is not None:
            self.on_evaluate()
        if self.error is not None:
            raise self.error
        return self.result

    def goto(self, url: str, *, wait_until: str, timeout: int) -> Any:
        """Record bootstrap navigation and move the fake page same-origin."""
        self.goto_calls.append(url)
        self.url = url

        class _Response:
            def __init__(self, status: int, body: bytes) -> None:
                self.status = status
                self.headers: dict[str, str] = {}
                self._body = body

            def body(self) -> bytes:
                return self._body

        return _Response(self.gateway_status, self.gateway_body)

    def wait_for_timeout(self, ms: int) -> None:
        """Accept the navigation settle wait without sleeping."""
        return None


class FakeRequest:
    """Minimal request surface used by the route handler."""

    def __init__(self, url: str, resource_type: str) -> None:
        self.url = url
        self.resource_type = resource_type


class FakeRoute:
    """Record whether the route handler aborted or continued a request."""

    def __init__(self, url: str, resource_type: str = "xhr") -> None:
        self.request = FakeRequest(url, resource_type)
        self.aborted = False
        self.continued = False

    def abort(self) -> None:
        """Mark the route as aborted."""
        self.aborted = True

    def continue_(self) -> None:
        """Mark the route as continued."""
        self.continued = True


def _fetcher() -> LiveWhoScoredFetcher:
    return LiveWhoScoredFetcher(LiveFetcherConfig(pause_seconds=0))


def test_fetch_feed_bytes_returns_utf8_body_and_resets_allow_flag() -> None:
    fetcher = _fetcher()
    allow_during_evaluate: list[bool] = []

    def record_flag() -> None:
        allow_during_evaluate.append(fetcher._allow_statistics_feed)

    page = FakePage(
        result={"status": 200, "text": '{"ok": true}'},
        on_evaluate=record_flag,
    )
    fetcher._page = page

    assert fetcher.fetch_feed_bytes(FEED_URL) == (200, b'{"ok": true}')
    assert fetcher._allow_statistics_feed is False
    assert allow_during_evaluate == [True]
    assert len(page.calls) == 1
    script, url = page.calls[0]
    assert url == FEED_URL
    assert "credentials: 'include'" in script
    assert "'x-requested-with': 'XMLHttpRequest'" in script


def test_fetch_feed_bytes_raises_gate_error_on_403_and_resets_flag() -> None:
    fetcher = _fetcher()
    fetcher._page = FakePage(result={"status": 403, "text": "denied"})

    with pytest.raises(GateError) as exc_info:
        fetcher.fetch_feed_bytes(FEED_URL)

    assert exc_info.value.status_code == 403
    assert fetcher._allow_statistics_feed is False


def test_fetch_feed_bytes_propagates_evaluate_errors_and_resets_flag() -> None:
    fetcher = _fetcher()
    fetcher._page = FakePage(error=RuntimeError("page closed"))

    with pytest.raises(RuntimeError, match="page closed"):
        fetcher.fetch_feed_bytes(FEED_URL)

    assert fetcher._allow_statistics_feed is False


def test_fetch_feed_bytes_bootstraps_source_origin_from_blank_page() -> None:
    fetcher = _fetcher()
    page = FakePage(
        url="about:blank",
        result={"status": 200, "text": '{"ok": true}'},
    )
    fetcher._page = page

    assert fetcher.fetch_feed_bytes(FEED_URL) == (200, b'{"ok": true}')
    assert page.goto_calls == ["https://www.whoscored.com/"]
    assert len(page.calls) == 1
    assert fetcher._allow_statistics_feed is False


def test_fetch_feed_bytes_rejects_gated_bootstrap_page() -> None:
    fetcher = _fetcher()
    page = FakePage(url="about:blank", gateway_status=403, gateway_body=b"denied")
    fetcher._page = page

    with pytest.raises(GateError) as exc_info:
        fetcher.fetch_feed_bytes(FEED_URL)

    assert exc_info.value.status_code == 403
    assert page.calls == []
    assert fetcher._allow_statistics_feed is False


def test_route_handler_blocks_statistics_feed_unless_explicitly_allowed() -> None:
    fetcher = _fetcher()

    blocked = FakeRoute(FEED_URL)
    fetcher._route_handler(blocked)
    assert blocked.aborted is True
    assert blocked.continued is False
    assert fetcher.blocked_total == 1

    fetcher._allow_statistics_feed = True
    allowed = FakeRoute(FEED_URL)
    fetcher._route_handler(allowed)
    assert allowed.aborted is False
    assert allowed.continued is True
    assert fetcher.blocked_total == 1


def test_route_handler_still_blocks_asset_markers_while_feed_allowed() -> None:
    fetcher = _fetcher()
    fetcher._allow_statistics_feed = True

    tracker = FakeRoute("https://www.google-analytics.com/collect")
    fetcher._route_handler(tracker)
    assert tracker.aborted is True
    assert tracker.continued is False

    image = FakeRoute(FEED_URL, resource_type="image")
    fetcher._route_handler(image)
    assert image.aborted is True
    assert fetcher.blocked_total == 2


def test_parse_retry_after_seconds_still_parses_numeric_headers() -> None:
    assert parse_retry_after_seconds("30") == 30
    assert parse_retry_after_seconds(None) is None
