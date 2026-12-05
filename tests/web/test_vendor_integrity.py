"""The vendored UI libraries, the template's SRI attributes, and the vendor
README manifest must agree.

The template pins each vendored script with ``integrity="sha384-..."`` so a
corrupted or tampered file refuses to execute in the browser. That pin lives
in three places — the file itself, the ``<script>`` tag, and the manifest in
``static/vendor/README.md`` — and upgrading a library while forgetting one of
them would make the script silently fail its hash and stop loading. This test
turns that silent runtime failure into a loud CI failure with the correct
hash in the message.
"""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[2] / "lovia" / "web"
VENDOR = WEB / "static" / "vendor"
TEMPLATE = WEB / "templates" / "index.html"
MANIFEST = VENDOR / "README.md"
# Loaded on demand by a module (not a template <script>), which pins the hash.
LAZY = {
    "echarts.min.js": WEB / "static" / "js" / "render" / "charts.js",
    "mermaid.min.js": WEB / "static" / "js" / "render" / "diagrams.js",
}
# ES modules imported by relative path: a static import takes no integrity,
# so the manifest's hash is their only pin. Each with one module importing it.
MODULES = {
    "preact.js": WEB / "static" / "js" / "files" / "viewer" / "viewer-chrome-view.js",
    "preact-hooks.js": WEB
    / "static"
    / "js"
    / "chat"
    / "composer"
    / "model-chip-view.js",
    "htm.js": WEB / "static" / "js" / "ui" / "preact-html.js",
}
# What a static or dynamic import names, in minified or formatted source.
SPECIFIER = re.compile(r"""(?:\bfrom|\bimport)\s*\(?\s*["']([^"']+)["']""")


def sha384_sri(path: Path) -> str:
    digest = hashlib.sha384(path.read_bytes()).digest()
    return "sha384-" + base64.b64encode(digest).decode("ascii")


def vendored_files() -> list[Path]:
    return sorted(VENDOR.glob("*.min.js"))


def test_every_vendored_script_is_pinned_somewhere() -> None:
    scripts = {p.name for p in VENDOR.glob("*.js")}
    unpinned = scripts - {p.name for p in vendored_files()} - set(MODULES)
    assert not unpinned, f"vendored but neither a script tag nor a module: {unpinned}"


def test_modules_are_imported_and_listed_with_their_actual_hash() -> None:
    manifest = MANIFEST.read_text(encoding="utf-8")
    for name, importer in MODULES.items():
        source = importer.read_text(encoding="utf-8")
        up = "../" * len(importer.relative_to(WEB / "static").parent.parts)
        assert f"'{up}vendor/{name}'" in source or f'"./{name}"' in source, (
            f"{importer.name} does not import {name}"
        )
        assert sha384_sri(VENDOR / name) in manifest, (
            f"{name}: hash in vendor/README.md does not match the file; "
            f"actual is {sha384_sri(VENDOR / name)}"
        )


def test_vendored_modules_import_only_by_relative_path() -> None:
    # A bare specifier ("preact") resolves only through an import map, so a
    # deployer's map (examples/web_extensions/index.html) could swap what
    # lovia's own modules load. A relative one never meets the map.
    for name in MODULES:
        found = SPECIFIER.findall((VENDOR / name).read_text(encoding="utf-8"))
        bare = [s for s in found if not s.startswith(("./", "../"))]
        assert not bare, f"{name} imports by bare specifier: {bare}"
    hooks = (VENDOR / "preact-hooks.js").read_text(encoding="utf-8")
    assert SPECIFIER.findall(hooks) == ["./preact.js"], (
        "the specifier pattern no longer matches preact-hooks.js's import"
    )


def test_vendor_directory_is_not_empty() -> None:
    assert vendored_files(), f"no vendored libraries found under {VENDOR}"


def test_template_pins_every_vendored_file_with_its_actual_hash() -> None:
    html = TEMPLATE.read_text(encoding="utf-8")
    for path in vendored_files():
        if path.name in LAZY:
            continue
        tag = re.search(rf"""<script[^>]*vendor/{re.escape(path.name)}[^>]*>""", html)
        assert tag, f"{path.name} is vendored but not referenced by index.html"
        expected = sha384_sri(path)
        integrity = re.search(r'integrity="([^"]+)"', tag.group(0))
        assert integrity, f"{path.name}: script tag has no integrity attribute"
        assert integrity.group(1) == expected, (
            f"{path.name}: template integrity is stale.\n"
            f"  template: {integrity.group(1)}\n"
            f"  actual:   {expected}\n"
            "Update the integrity attribute in templates/index.html and the "
            "manifest in static/vendor/README.md."
        )


def test_lazy_loaders_pin_their_file_with_its_actual_hash() -> None:
    for name, module in LAZY.items():
        source = module.read_text(encoding="utf-8")
        assert f"vendor/{name}" in source, f"{module.name} does not load {name}"
        expected = sha384_sri(VENDOR / name)
        assert expected in source, (
            f"{name}: the integrity pinned in {module.name} is stale; "
            f"actual is {expected}"
        )


def test_manifest_lists_every_vendored_file_with_its_actual_hash() -> None:
    manifest = MANIFEST.read_text(encoding="utf-8")
    for path in vendored_files():
        assert path.name in manifest, f"{path.name} missing from vendor/README.md"
        assert sha384_sri(path) in manifest, (
            f"{path.name}: hash in vendor/README.md does not match the file; "
            f"actual is {sha384_sri(path)}"
        )


def test_template_references_no_external_script_or_style_origins() -> None:
    html = TEMPLATE.read_text(encoding="utf-8")
    external = re.findall(r'(?:src|href)="(https?://[^"]+)"', html)
    assert not external, f"index.html references external origins: {external}"
