"""The composer's ``@`` menu under a press held while typing: the list is
refiltered under the pointer, and the release must not pick an option the
user never pressed (``chat/composer/composer-complete.js`` keys its rows by item).

``lovia web`` on a model stub in this process (``_composer_complete_site.py``),
its path list answered by the test. Skipped without ``playwright``.
"""

from __future__ import annotations

import json
from typing import Any, Iterator

import pytest

from ._chat_widgets_site import (
    Model,
    Site,
    fresh_model,  # noqa: F401  (a fixture)
    model,  # noqa: F401  (a fixture)
    open_app,
    settle,
)
from ._composer_complete_site import (
    PROMPT,
    file_menu,
    labels,
    options,
    serving_complete,
    type_in,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    with serving_complete(tmp_path_factory.mktemp("press"), model.url) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        yield fresh


def test_a_press_held_while_typing_picks_no_other_file(page: Any, site: Site) -> None:
    paths = [f"a{i:02}.txt" for i in range(50)] + [f"b{i:02}.txt" for i in range(50)]
    body = json.dumps({"paths": paths, "truncated": False})
    page.route(
        "**/api/workspace/paths?*",
        lambda route: route.fulfill(content_type="application/json", body=body),
    )
    open_app(page, site.url)
    type_in(page, "@")
    menu = file_menu(page)
    expect(labels(menu).first).to_have_text("a00.txt")
    box = options(menu).first.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.keyboard.type("b")  # the pressed file is filtered out from under it
    expect(labels(menu).first).to_have_text("b00.txt")
    page.mouse.up()
    settle(page)
    expect(page.locator(PROMPT)).to_have_value("@b")
