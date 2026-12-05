# Vendored front-end libraries

Self-hosted so the bundled UI makes no CDN requests — it must work on
intranets, offline, and in regions where public CDNs are unreachable. All
are optional at runtime: if one fails to load, the UI falls back to
escaped plain text and skips highlighting/diagrams/charts.

ECharts and mermaid are not in `templates/index.html`: `js/render/charts.js`
injects ECharts on the first chart and `js/render/diagrams.js` injects mermaid
on the first diagram, each pinned by its own `integrity` constant.

Preact is not a script tag either, nor optional: it is an ES module that
`js/files/viewer/viewer-chrome-view.js` imports by relative path (`../../../vendor/preact.js`),
so it works under any path prefix and never meets a deployer's import map.
A static import takes no `integrity`; its hash below is checked by the test.
`preact.d.ts` beside it types the few exports the UI calls, for `checkJs`.
The module carries no notice of its own, so `preact.LICENSE` ships beside it.

Its hooks are an ES module the same way (`js/chat/composer/model-chip-view.js` imports
`../../../vendor/preact-hooks.js`). Upstream they import Preact by bare specifier
(`preact`), which only resolves through an import map — and a deployer's
import map would then decide what lovia's own modules load. So that import
was rewritten to the relative file beside it, and no vendored module may keep
a bare specifier (the test checks). `preact-hooks.d.ts` types what the UI
calls; `preact.LICENSE` covers both files.

- `preact-hooks.js` — `hooks/dist/hooks.mjs` of preact 11.0.1 (the same file
  as `examples/web_extensions/vendor/preact-hooks.js`,
  sha384-9YJz1QA6Pp/iXAAIDHLYic6Fn9ZePI80OGiaFPM7CvOEpFQH7AtlrkcAK75nYSCx);
  one substitution: `from"preact"` → `from"./preact.js"`.

htm (`js/ui/preact-html.js` imports `../../vendor/htm.js` and binds it to Preact's
`h`) is the views' template syntax. It imports nothing, so it is copied
unchanged. `htm.d.ts` types its one export. The module carries no notice:
`htm.LICENSE` beside it is the npm package's own `LICENSE`, unchanged
(Apache License 2.0, with htm's copyright line).

| File | Package | Version | License | Source |
| --- | --- | --- | --- | --- |
| `purify.min.js` | DOMPurify | 3.2.6 | Apache-2.0 OR MPL-2.0 | <https://cdn.jsdelivr.net/npm/dompurify@3.2.6/dist/purify.min.js> |
| `marked.min.js` | marked | 4.3.0 | MIT | <https://cdn.jsdelivr.net/npm/marked@4.3.0/marked.min.js> |
| `highlight.min.js` | highlight.js | 11.9.0 | BSD-3-Clause | <https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/highlight.min.js> |
| `mermaid.min.js` | mermaid | 11.6.0 | MIT | <https://cdn.jsdelivr.net/npm/mermaid@11.6.0/dist/mermaid.min.js> |
| `echarts.min.js` | Apache ECharts | 6.1.0 | Apache-2.0 | <https://cdn.jsdelivr.net/npm/echarts@6.1.0/dist/echarts.min.js> |
| `preact.js` | preact | 11.0.1 | MIT | `dist/preact.mjs` in the npm package (the same file as `examples/web_extensions/vendor/preact.js`) |
| `preact-hooks.js` | preact (hooks) | 11.0.1 | MIT | `hooks/dist/hooks.mjs` in the npm package, its import rewritten (above) |
| `htm.js` | htm | 3.1.1 | Apache-2.0 | `dist/htm.mjs` in the npm package (the same file as `examples/web_extensions/vendor/htm.js`) |

Integrity (sha384 — the same values pinned as `integrity=` attributes on
the script tags in `templates/index.html`, or for ECharts and mermaid as
`ECHARTS_SRI` in `js/render/charts.js` and `MERMAID_SRI` in `js/render/diagrams.js`):

```
purify.min.js     sha384-JEyTNhjM6R1ElGoJns4U2Ln4ofPcqzSsynQkmEc/KGy6336qAZl70tDLufbkla+3
marked.min.js     sha384-QsSpx6a0USazT7nK7w8qXDgpSAPhFsb2XtpoLFQ5+X2yFN6hvCKnwEzN8M5FWaJb
highlight.min.js  sha384-F/bZzf7p3Joyp5psL90p/p89AZJsndkSoGwRpXcZhleCWhd8SnRuoYo4d0yirjJp
mermaid.min.js    sha384-zkWMJO4sgpPUzyuOgDx8HB/K55glbAwajEpk1Go2NWRuPkPA/wIhoEJTuSkmOYrV
echarts.min.js    sha384-C2iskrW/uPW46KzOjrvJIQo4YkV8lkD+QS0CrDN18IIPIpT/g2USu8bTP3nvmIAD
preact.js         sha384-DkxYjK8gX7bN0S6XuKuF/jXosxTji3EaCBxyZSRvUoE6zoign9lQo0dAIoIXHhlt
preact-hooks.js   sha384-Oc+d5KEy4Jz34tybuccioPMcqRXh75ZdCIeZ3jc34n4N6DWbvJTLva8saqk2waOd
htm.js            sha384-k7/PyxcXOQ/zfJq1v0TM/CcBLQ2m2NzGg2tfHehdgJGqcY7RBwIP4Ye+ssG+QK1I
```

To upgrade one: download the new pinned file, compute its hash
(`openssl dgst -sha384 -binary <file> | openssl base64 -A`), update **both**
this file and the `integrity=` attribute in `templates/index.html` (or
`ECHARTS_SRI`), then re-test a chat with markdown, code blocks, a mermaid
diagram, and a chart. For Preact, update the hash here, check `preact.d.ts`
still says what the new version exports, and run `pytest tests/web/browser`;
take its hooks from the same version and redo the substitution above.
`tests/web/test_vendor_integrity.py` fails with the correct hash in its
message if any of the three drift apart.
