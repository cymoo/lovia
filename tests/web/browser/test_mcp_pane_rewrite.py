"""Settings → MCP as components (#656): what the rewrite itself could get
wrong, beside the pane's own tests (``test_mcp_pane.py``, whose server,
fixtures and helpers these share)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from ._harness import expect, held, load
from .test_mcp_pane import (  # noqa: F401  (browser, site, url, page: fixtures)
    badges,
    browser,
    document_of,
    edit,
    editor,
    one_project,
    open_mcp,
    page,
    row,
    row_button,
    save,
    saved_spec,
    site,
    switch,
    url,
)

pytestmark = pytest.mark.browser


def test_a_server_added_to_the_project_elsewhere_shows_as_that_project_has_it(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
    site: Any,  # noqa: F811  (the fixture)
) -> None:
    # The change is heard on the event stream: open before the change is made.
    with page.expect_response(lambda r: "/api/events" in r.url):
        load(page, url)
    open_mcp(page)
    one_project(page)
    doc = {"mcpServers": {"from-afar": {"command": "nope-afar"}}}
    answer = page.request.post(
        f"{url}api/config/mcp", data={"document": doc, "root": site.roots[0]}
    )
    assert answer.ok
    # On in this project only — not off, as every project has it.
    expect(switch(page, "Use from-afar in this project")).to_have_attribute(
        "aria-checked", "true"
    )
    expect(badges(page, "from-afar")).to_have_text(["stdio", "On in this project only"])


def test_edit_waits_for_the_rows_own_write(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_mcp(page)
    release = held(page, "**/api/config/mcp/files/enabled")
    with page.expect_request("**/api/config/mcp/files/enabled"):
        switch(page, "Use files").click()
    # An editor opened now would hold the server as it was, on.
    expect(row_button(page, "files", "Edit")).to_be_disabled()
    expect(row_button(page, "docs", "Edit")).to_be_enabled()
    release()
    expect(row_button(page, "files", "Edit")).to_be_enabled()
    edit(page, "files")
    spec = document_of(page)["mcpServers"]["files"]
    assert spec["disabled"] is True
    editor(page).fill(
        json.dumps({"mcpServers": {"files": {**spec, "args": ["-y", "other"]}}})
    )
    save(page, "PUT")
    expect(row(page, "files").locator(".lv-mcp-target")).to_have_text(
        "nope-files -y other"
    )
    assert saved_spec(page, url, "files")["disabled"] is True
