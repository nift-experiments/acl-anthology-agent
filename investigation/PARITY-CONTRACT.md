# Parity contract

- Route parity: all 300,278 upstream HTML routes must be represented (tracked Nift pages + generated alias/static/informational pages). Exact URL shapes preserved.
- Content parity (semantic): titles, authors/editors, venues, volumes, years, abstracts, links, PDFs/DOIs, citation metadata, canonical URLs, BibTeX/citation blocks, person publications/coauthors/venues, volume/venue/event/SIG relationships and author aliases derive from authoritative upstream data via pinned conversion helpers.
- Citation parity (semantic): per-volume `.bib`, `.xml`, `.enw` are generated from authoritative records; consolidated BibTeX and abstracts bundles preserve upstream ordering/format and valid gzip concatenation; decompressed content verified byte-equal against upstream `create_extra_bib.py` output on the full corpus.
- Search parity (semantic): author search buckets, ORCID shards, people stats, venue index generated directly from authoritative pipeline (no Hugo static copy).
- Browser/accessibility: sampled home/paper/person/volume pages at 390/1280 px; no layout overflow; sampled axe-core violations zero after accessibility CSS/tabindex fixes (faithful external Font Awesome CORS warning noted separately).
- Allowed intentional divergences: documented in `KNOWN-DIVERGENCES.md` (simplified interactive widgets, static catalogue surface).
- Incremental correctness: unchanged pages retain bytes and mtimes (unless a shared template changes); changed authoritative records propagate to affected paper/person/volume/venue/event/SIG/search/citation outputs; deletion prunes stale pages and tracked entries; state restore is deterministic.
