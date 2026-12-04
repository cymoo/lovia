"""The browser tests' own helpers (``_harness.py``) do what they say.

Skipped without ``playwright``.
"""

from __future__ import annotations

from typing import Any

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    held,
    new_page,
)

pytestmark = pytest.mark.browser

SITE = "http://harness.test/"


def test_a_request_held_with_stub_is_answered_by_the_tests_stub(
    browser: Any,  # noqa: F811  (the fixture)
) -> None:
    # An endpoint whose server would ask a live service is stubbed; holding it
    # too must not let it reach that service once let go.
    with new_page(browser) as page:
        page.route(
            SITE, lambda r: r.fulfill(body="<!doctype html>", content_type="text/html")
        )
        page.route("**/api/answer", lambda r: r.fulfill(json={"from": "stub"}))
        page.goto(SITE)
        release = held(page, "**/api/answer", stub=True)
        with page.expect_request("**/api/answer"):
            page.evaluate(
                "() => { window.got = fetch('/api/answer').then(r => r.json()); }"
            )
        page.wait_for_timeout(0)  # the route's handler takes it in its turn
        release()
        assert page.evaluate("() => window.got") == {"from": "stub"}
