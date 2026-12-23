# Known divergences

| ID | Route/component | Observed behaviour | Classification | Evidence | Resolution |
| --- | --- | --- | --- | --- | --- |
| D1 | Interactive widgets | Metadata-correction dialog, live author search UX, submission/verification panels and other dynamic Hugo widgets are simplified to static catalogue, metadata, citations and relationships. | intentional migration difference | round-one campaign summary; simplified templates | upstream dynamic services remain external; revisit before production |
| D2 | Informational pages | `/info`, `/faq`, `/posts`, `/old.html`, `/watermark.html` etc. rendered from upstream markdown with a minimal static renderer rather than Hugo layouts. | intentional migration difference | `tools/prepare.py` markdown renderer | maintainer review/visual polish needed |
| D3 | SIG volume ordering | Deterministic sorted volume order replaces upstream Python set-iteration order (upstream itself is unstable across processes). | intentional/upstream nondeterminism | full vs incremental cache comparison | documented; semantic set unchanged |
| D4 | Paper Details Anthology ID | Round-two renders full Anthology ID (e.g. `1952.earlymt-1.1`) instead of local paper ID (`1`). | correctness improvement | `paper_body(..., full_id=)` | retain |
| D5 | Faithful CSS | Compiled from pinned upstream SCSS into `/css/acl.css` instead of Hugo fingerprint filename. | intentional migration difference | `sync_static` Sass build | visual review pending |
| D6 | Search | Google Custom Search remains external; local author/ORCID/venue indexes are generated incrementally. | intentional migration difference | pipeline static indexes | possible local search extension |
