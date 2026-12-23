# Production adoption notes

- Keep upstream Worker + authoritative data/library and D1/KV/Supabase services.
- Faithful path: retain `create_hugo_data.py`/`create_extra_bib.py`, replace only Hugo with Nift for entity/static catalogue pages; deploy with nginx/CDN or Cloudflare Worker static branch.
- Agent path: compact templates/CSS and incremental page publication from prepared data; next step is moving incremental delta detection upstream to authoritative XML/JSON and citation export updates.
- Preserve URL routes (`/<paper_id>/`, `/people/<id>/`, `/volumes/<id>/`, `/venues/<slug>/`, `/events/<id>/`, `/sigs/<slug>/`), aliases, canonical/JSON-LD/citation metadata, PDFs/attachments external, and citation files.
- Rollback: keep previous static output version; upstream Hugo build remains fallback until route/content/citation/accessibility checks pass.
