"""Settings → Skills in a real browser: the skill directories in the order
they are asked, what each holds (its skills, the ones an earlier directory
shadows, the ones that could not be read), adding and removing one, and
bringing back the default one.

The directories are the test's own; the default one (``~/.agents/skills``)
is never listed unless a test adds it, and then only its path is looked at.
Skipped without ``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterator

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    load,
)
from ._settings_site import (
    Site,
    at,
    bodies,
    config_file,
    go_to,
    open_settings,
    pane,
    refuse,
    reopen,
    saved,
    serve,
    settings_page,
    writes_to,
)
from .test_models_pane import error_toasts, toasted

pytestmark = pytest.mark.browser

PUT = "/api/config/skills"
LONG = (
    "Turns a folder of meeting notes into a summary with decisions, owners and "
    "dates, then files each action item where the team tracks its work. "
) * 4


class Dirs:
    """The test's skill directories, as config.json names them."""

    def __init__(self, root: Path) -> None:
        self.first = root / "skills-a"
        self.second = root / "skills-b"
        self.empty = root / "skills-empty"
        self.missing = root / "skills-missing"
        self.spare = root / "skills-spare"
        for d in (self.first, self.second, self.empty, self.spare):
            d.mkdir()
        skill(self.first, "notes", LONG)
        skill(self.first, "review", "Reviews a change.")
        skill(self.second, "notes", "Another notes skill.")
        skill(self.second, "deploy", "Ships it.")
        (self.second / "broken").mkdir()
        (self.second / "broken" / "SKILL.md").write_text(
            "---\nname: Not A Valid Name!\ndescription: x\n---\n"
        )
        skill(self.spare, "spare", "A spare skill.")

    def listed(self) -> list[str]:
        return [str(d) for d in (self.first, self.second, self.empty, self.missing)]


def skill(root: Path, name: str, description: str) -> None:
    (root / name).mkdir()
    (root / name / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\nDo it.\n"
    )


@pytest.fixture(scope="module")
def dirs(tmp_path_factory: pytest.TempPathFactory) -> Dirs:
    return Dirs(tmp_path_factory.mktemp("skill-dirs"))


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, dirs: Dirs) -> Iterator[Site]:
    config = config_file(skills={"dirs": dirs.listed()})
    with serve(tmp_path_factory.mktemp("settings-skills"), config) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with settings_page(browser, site) as fresh:
        yield fresh


def rows(page: Any) -> Any:
    """The configured directories' rows: not lovia's or an extension's."""
    return shipped_and_listed(page).filter(has=page.locator(".lv-skills-path"))


def shipped_and_listed(page: Any) -> Any:
    return pane(page).locator(".lv-skills-root")


def builtin(page: Any) -> Any:
    """lovia's own directory's row."""
    return shipped_and_listed(page).filter(
        has=page.locator(".lv-skills-origin", has_text="Comes with lovia")
    )


def row(page: Any, path: Path | str) -> Any:
    return rows(page).filter(has=page.locator(".lv-skills-path", has_text=str(path)))


def path_input(page: Any) -> Any:
    return pane(page).locator(".lv-skills-add input")


def add_button(page: Any) -> Any:
    return pane(page).get_by_role("button", name="＋ Add directory")


def restore_button(page: Any) -> Any:
    return pane(page).get_by_role("button", name="Restore default directories")


def open_skills(page: Any, count: int = 4) -> None:
    open_settings(page, "Skills")
    expect(rows(page)).to_have_count(count)


def saving(page: Any) -> Any:
    return page.expect_response(
        lambda r: r.url.endswith(PUT) and r.request.method == "PUT"
    )


def listed(page: Any, site: Site) -> list[str]:
    return saved(page, site)["skills"]["dirs"]


# ---- what is drawn ----------------------------------------------------------------


def test_skills_lists_each_directory_in_order_with_what_it_holds(
    page: Any, site: Site, dirs: Dirs
) -> None:
    load(page, site.url)
    open_skills(page)
    expect(pane(page).locator(".lv-cfg-pane-title")).to_have_text("Skill directories")
    expect(pane(page).locator(".lv-skills-intro")).to_be_visible()
    expect(pane(page).get_by_role("note")).to_have_count(0)
    expect(rows(page).locator(".lv-skills-path")).to_have_text(dirs.listed())
    expect(rows(page).locator(".lv-model-row-meta")).to_have_text(
        [
            "2 skills",
            "2 skills · 1 problems",
            "no skills found (each skill is a subdirectory with a SKILL.md)",
            "directory not found",
        ]
    )
    # A missing directory is drawn as off; none of these is the default one.
    expect(row(page, dirs.missing)).to_have_class(re.compile(r"\blv-off\b"))
    expect(row(page, dirs.first)).not_to_have_class(re.compile(r"\blv-off\b"))
    expect(rows(page).locator(".lv-model-row-name .lv-badge")).to_have_count(0)
    # Details only where there is something to show.
    expect(row(page, dirs.first).locator("details summary")).to_have_text("Details")
    expect(row(page, dirs.empty).locator("details")).to_have_count(0)
    expect(row(page, dirs.missing).locator("details")).to_have_count(0)
    for r in rows(page).all():
        expect(r.get_by_role("button", name="Remove")).to_be_visible()
    # lovia's own comes after them, named by where it comes from, to keep.
    expect(shipped_and_listed(page)).to_have_count(5)
    expect(shipped_and_listed(page).nth(4)).to_contain_text("Comes with lovia")
    expect(builtin(page).locator(".lv-model-row-meta")).to_have_text("1 skills")
    expect(builtin(page).get_by_role("button", name="Remove")).to_have_count(0)
    expect(path_input(page)).to_have_attribute("placeholder", "~/my-skills")
    expect(restore_button(page)).to_be_visible()  # the default one is not listed


def test_details_show_each_skill_the_shadowed_and_the_problems(
    page: Any, site: Site, dirs: Dirs
) -> None:
    load(page, site.url)
    open_skills(page)
    second = row(page, dirs.second)
    second.locator("details summary").click()
    items = second.locator(".lv-skills-item")
    expect(items).to_have_count(3)
    expect(second.locator(".lv-skills-item-name")).to_have_text(["deploy", "notes"])
    # The first directory has a "notes" too, and is asked first.
    notes = items.filter(has=page.locator(".lv-skills-item-name", has_text="notes"))
    expect(notes.locator(".lv-badge")).to_have_text("shadowed")
    deploy = items.filter(has=page.locator(".lv-skills-item-name", has_text="deploy"))
    expect(deploy.locator(".lv-badge")).to_have_count(0)
    expect(deploy.locator(".lv-skills-item-desc")).to_have_text("Ships it.")
    expect(second.locator(".lv-skills-item-problem")).to_have_text(
        re.compile(r"^broken: ")
    )


def test_a_long_description_is_clamped_with_more_and_less(
    page: Any, site: Site, dirs: Dirs
) -> None:
    load(page, site.url)
    open_skills(page)
    first = row(page, dirs.first)
    first.locator("details summary").click()
    long = first.locator(".lv-skills-item").filter(
        has=page.locator(".lv-skills-item-name", has_text="notes")
    )
    short = first.locator(".lv-skills-item").filter(
        has=page.locator(".lv-skills-item-name", has_text="review")
    )
    expect(long).to_have_class(re.compile(r"\blv-clamped\b"))
    expect(short).not_to_have_class(re.compile(r"\blv-clamped\b"))
    expect(short.get_by_role("button", name="More")).to_be_hidden()
    more = long.get_by_role("button", name="More")
    expect(more).to_have_attribute("aria-expanded", "false")
    long.hover()  # quiet until its skill is pointed at
    more.click()
    expect(long).to_have_class(re.compile(r"\blv-open\b"))
    less = long.get_by_role("button", name="Less")
    expect(less).to_have_attribute("aria-expanded", "true")
    less.click()
    expect(long.get_by_role("button", name="More")).to_have_attribute(
        "aria-expanded", "false"
    )
    expect(long).not_to_have_class(re.compile(r"\blv-open\b"))


# ---- changing the list --------------------------------------------------------------


def test_a_directory_added_is_saved_last_and_listed_with_its_skills(
    page: Any, site: Site, dirs: Dirs
) -> None:
    load(page, site.url)
    open_skills(page)
    sent = writes_to(page, PUT)
    add_button(page).click()  # nothing typed: nothing sent
    path_input(page).fill(f"  {dirs.spare}  ")
    with saving(page):
        add_button(page).click()
    assert bodies(sent) == [{"dirs": [*dirs.listed(), str(dirs.spare)]}]
    toasted(page, "Saved")
    expect(rows(page)).to_have_count(5)
    expect(row(page, dirs.spare).locator(".lv-model-row-meta")).to_have_text("1 skills")
    expect(path_input(page)).to_have_value("")
    assert listed(page, site) == [*dirs.listed(), str(dirs.spare)]
    reopen(page, "Skills")
    expect(rows(page).locator(".lv-skills-path")).to_have_text(
        [*dirs.listed(), str(dirs.spare)]
    )


def test_enter_in_the_path_adds_it(page: Any, site: Site, dirs: Dirs) -> None:
    load(page, site.url)
    open_skills(page)
    sent = writes_to(page, PUT)
    path_input(page).fill(str(dirs.spare))
    with saving(page):
        path_input(page).press("Enter")
    assert bodies(sent) == [{"dirs": [*dirs.listed(), str(dirs.spare)]}]
    expect(rows(page)).to_have_count(5)


def test_a_directory_removed_is_saved_and_gone(
    page: Any, site: Site, dirs: Dirs
) -> None:
    load(page, site.url)
    open_skills(page)
    sent = writes_to(page, PUT)
    with saving(page):
        row(page, dirs.second).get_by_role("button", name="Remove").click()
    rest = [str(dirs.first), str(dirs.empty), str(dirs.missing)]
    assert bodies(sent) == [{"dirs": rest}]
    toasted(page, "Saved")
    expect(rows(page).locator(".lv-skills-path")).to_have_text(rest)
    # The second's "notes" no longer shadows anything, and the first's stays.
    assert listed(page, site) == rest


def test_restore_puts_the_default_directory_first(
    page: Any, site: Site, dirs: Dirs
) -> None:
    load(page, site.url)
    open_skills(page)
    sent = writes_to(page, PUT)
    with saving(page):
        restore_button(page).click()
    assert bodies(sent) == [{"dirs": ["~/.agents/skills", *dirs.listed()]}]
    expect(rows(page)).to_have_count(5)
    default = rows(page).nth(0)
    expect(default.locator(".lv-skills-path")).to_have_text("~/.agents/skills")
    expect(default.locator(".lv-model-row-name .lv-badge")).to_have_text("default")
    expect(restore_button(page)).to_have_count(0)


def test_no_directory_at_all_says_so(page: Any, site: Site, dirs: Dirs) -> None:
    load(page, site.url)
    open_skills(page)
    for path in dirs.listed():
        with saving(page):
            row(page, path).get_by_role("button", name="Remove").click()
        expect(row(page, path)).to_have_count(0)
    expect(pane(page).locator(".lv-model-list > .lv-cfg-hint")).to_have_text(
        "No directories configured"
    )
    expect(builtin(page)).to_have_count(1)  # lovia's own stays
    assert listed(page, site) == []


# ---- refusals and late answers ----------------------------------------------------


def test_a_refused_directory_says_why_and_the_list_stays(
    page: Any, site: Site, dirs: Dirs
) -> None:
    load(page, site.url)
    open_skills(page)
    # The server's own refusal: a relative path.
    path_input(page).fill("my-skills")
    add_button(page).click()
    toasted(page, "'my-skills' is not a global path", error=True)
    expect(rows(page).locator(".lv-skills-path")).to_have_text(dirs.listed())
    assert listed(page, site) == dirs.listed()
    # And a refused removal.
    refuse(page, PUT, "the list is locked")
    row(page, dirs.first).get_by_role("button", name="Remove").click()
    toasted(page, "the list is locked", error=True)
    expect(rows(page).locator(".lv-skills-path")).to_have_text(dirs.listed())


def test_a_list_that_could_not_be_read_says_why(page: Any, site: Site) -> None:
    refuse(page, PUT, "the disk is gone", status=500, method="GET")
    load(page, site.url)
    open_settings(page, "Skills")
    expect(pane(page).locator(".lv-cfg-error")).to_have_text("the disk is gone")
    expect(rows(page)).to_have_count(0)


def test_while_the_list_is_scanned_the_pane_says_it_is_working(
    page: Any, site: Site
) -> None:
    release = held(page, at(PUT))
    load(page, site.url)
    open_settings(page, "Skills")
    expect(pane(page).locator(".lv-cfg-hint")).to_have_text("…")
    expect(rows(page)).to_have_count(0)
    release()
    expect(rows(page)).to_have_count(4)


def test_a_save_answered_after_leaving_the_tab_is_shown_on_coming_back(
    page: Any, site: Site, dirs: Dirs
) -> None:
    load(page, site.url)
    open_skills(page)
    release = held(page, at(PUT))
    row(page, dirs.missing).get_by_role("button", name="Remove").click()
    go_to(page, "About")
    release()
    toasted(page, "Saved")
    go_to(page, "Skills")
    expect(rows(page)).to_have_count(3)
    expect(row(page, dirs.missing)).to_have_count(0)
    assert error_toasts(page) == []


def test_a_read_only_config_says_so_and_offers_nothing_to_change(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
    dirs: Dirs,
) -> None:
    config = config_file(skills={"dirs": dirs.listed()})
    with (
        serve(tmp_path, config, read_only=True) as ro,
        settings_page(browser, ro) as page,
    ):
        load(page, ro.url)
        open_skills(page)
        expect(pane(page).get_by_role("note")).to_contain_text(
            "config.json isn't writable"
        )
        for path in dirs.listed():
            expect(
                row(page, path).get_by_role("button", name="Remove")
            ).to_be_disabled()
        expect(path_input(page)).to_be_disabled()
        expect(add_button(page)).to_be_disabled()
        expect(restore_button(page)).to_be_disabled()
        # And look it: dimmed, as the other panes' disabled controls are.
        expect(add_button(page)).to_have_css("opacity", "0.4")
        expect(restore_button(page)).to_have_css("opacity", "0.4")
        expect(path_input(page)).to_have_css("opacity", "0.6")
        # What each directory holds is still there to read.
        row(page, dirs.first).locator("summary").click()
        expect(row(page, dirs.first).locator(".lv-skills-item-name")).to_have_text(
            ["notes", "review"]
        )


EXTENSION = """
from lovia.web.extensions import Extension

def extension(ctx):
    return Extension(skills="skills")
"""


def test_an_extensions_skills_come_last_under_its_name_without_remove(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
    dirs: Dirs,
) -> None:
    # Installed by hand, as pip install --target would leave it.
    directory = tmp_path / "home" / "extensions" / "reports"
    site_dir = directory / "site-1"
    package = site_dir / "ext_reports"
    package.mkdir(parents=True)
    (directory / "extension.json").write_text('{"site": "site-1"}')
    (package / "__init__.py").write_text(EXTENSION)
    (package / "skills").mkdir()
    skill(package / "skills", "notes", "The extension's notes.")
    skill(package / "skills", "monthly", "A monthly report.")
    info = site_dir / "ext_reports-0.1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: ext_reports\nVersion: 0.1.0\n"
    )
    (info / "entry_points.txt").write_text(
        "[lovia.web.extensions]\nreports = ext_reports:extension\n"
    )
    config = config_file(skills={"dirs": [str(dirs.first)]})
    with serve(tmp_path, config) as s, settings_page(browser, s) as page:
        load(page, s.url)
        open_skills(page, 1)
        # The global directory, lovia's own, then the extension's.
        expect(shipped_and_listed(page)).to_have_count(3)
        expect(shipped_and_listed(page).nth(1)).to_contain_text("Comes with lovia")
        shipped = shipped_and_listed(page).nth(2)
        expect(shipped.locator(".lv-skills-origin")).to_have_text("Extension · reports")
        expect(shipped.locator(".lv-skills-origin")).to_have_attribute(
            "title", str((package / "skills").resolve())
        )
        expect(shipped.get_by_role("button", name="Remove")).to_have_count(0)
        expect(rows(page).nth(0).get_by_role("button", name="Remove")).to_be_visible()
        expect(shipped.locator(".lv-model-row-meta")).to_have_text("2 skills")
        shipped.locator("details summary").click()
        notes = shipped.locator(".lv-skills-item").filter(
            has=page.locator(".lv-skills-item-name", has_text="notes")
        )
        # The global directory's "notes" wins over the extension's.
        expect(notes.locator(".lv-badge")).to_have_text("shadowed")
