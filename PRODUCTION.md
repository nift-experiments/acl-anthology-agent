# Production adoption notes

- Keep upstream Worker + authoritative `data/` tree and `acl_anthology` library as the metadata source of truth.
- Both paths now run an authoritative incremental pipeline directly from `data/xml` + `data/json`: changed collections are reparsed selectively, people/venue/event/SIG derived data and search indexes update incrementally, per-volume citation exports update only for changed volumes, and consolidated citation bundles reuse cached compressed members.
- Page contexts live in `generated/data/<route-name>.json`; templates inject that single file and read short keys (`t`, `d`, `c`, `h`, `b`). Nift runs with `optional-content: true` and line-oriented `.nift/tracked.json`; content is emitted flat and nginx/CDN rewrites directory URLs to `<name>.html`. Preserve this rewrite (or add a static rewrite layer) when hosting.
- Faithful path preserves upstream metadata conversion semantics and CSS compiled from upstream SCSS; agent path uses compact templates/CSS and a smaller catalogue surface. Routes and authoritative metadata remain equivalent.
- Preserve URL routes (`/<paper_id>/`, `/people/<id>/`, `/volumes/<id>/`, `/venues/<slug>/`, `/events/<id>/`, `/sigs/<slug>/`), alias routes, canonical/citation metadata, PDFs/attachments external, and citation files (`volumes/<id>.bib|.xml|.enw`, consolidated anthology bundles).
- Incremental operation: `tools/prepare.py --upstream ...` updates authority/derived data and pages; `nift build` renders changed pages. `--citation-bundles deferred` is available for fast edits, followed by a complete rebuild before publication. `incremental-mode` is `modified` by default; `hybrid` and `hash` are supported but substantially slower at this corpus size (see `CAMPAIGN.md`).
- Rollback: keep previous static output version; upstream Hugo build remains fallback until route/content/citation/accessibility checks pass.
- Before outreach/maintainer adoption: add upstream CI parity gate, confirm citation/interactive-widget expectations, and re-run formal scaling/hash/hybrid/memory validation on the target host.

Round-three evidence and remaining limits are summarised in `CAMPAIGN.md` and the lab report at https://lab.nift.dev/sites/acl-anthology/.
