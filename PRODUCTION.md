# Production adoption notes

- Keep upstream Worker + authoritative `data/` tree and `acl_anthology` library as the metadata source of truth.
- Both paths now run an authoritative incremental pipeline directly from `data/xml` + `data/json`: changed collections are reparsed selectively, people/venue/event/SIG derived data and search indexes update incrementally, per-volume citation exports update only for changed volumes, and consolidated citation bundles reuse cached compressed members. Previously generated Hugo output is no longer an input.
- Faithful path preserves upstream metadata conversion semantics and CSS compiled from upstream SCSS; agent path additionally uses compact templates/CSS and a smaller catalogue surface.
- Preserve URL routes (`/<paper_id>/`, `/people/<id>/`, `/volumes/<id>/`, `/venues/<slug>/`, `/events/<id>/`, `/sigs/<slug>/`), aliases, canonical/citation metadata, PDFs/attachments external, and citation files (`volumes/<id>.bib|.xml|.enw`, consolidated anthology bundles).
- Rollback: keep previous static output version; upstream Hugo build remains fallback until route/content/citation/accessibility checks pass.
- Before outreach/maintainer adoption: add upstream CI parity gate, confirm citation/interactive-widget expectations and complete formal scaling/hash/hybrid validation.
