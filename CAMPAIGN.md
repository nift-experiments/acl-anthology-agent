# ACL Anthology campaign summary (Nift v4.20.0)

- Upstream pinned: `acl-org/acl-anthology` at `52af33d12cd14ff3fb543df3fd6ff2b00953ffce`.
- Runtime inventory: 139,893 papers, 150,065 people, 3,573 volumes, 551 venues,
  2,334 events, 35 SIGs, 3,773 person aliases; 300,278 HTML routes.
- Full upstream `make site` on the 8 GiB dedicated Sydney Linode (24 GiB swap
  added because the account plan limit blocked 16/32 GiB plans): **94m 46s**
  (data prep 207 s, citation exports 194 s, Hugo 5,278 s, sitemap 8 s), peak
  RSS 7.31 GiB, output 12.53 GB / 311,111 files. Dependency sync 8.85 s.
- Faithful Nift pipeline on identical hardware: prep 138.25 s (2.02 GiB RSS),
  Nift full build 180.48 s (more typically 76 s warm), complete 318.7 s
  (~17.8x faster than full upstream); Nift RSS 1.59 GiB; output ~4.8 GB.
- Agent Nift pipeline: prep 120.04 s (2.02 GiB RSS), Nift full build 227.1 s
  (warm earlier 96.7 s), complete 347.1 s; Nift RSS 1.59 GiB.
- Incremental prepared-data publication (complete prep + Nift, faithful/agent):
  no change 6.6/7.3 s; abstract edit 11.8/12.3 s; title edit 11.1/11.0 s;
  author-name edit 18.6/18.9 s; add paper 20.7/20.3 s; remove added paper
  measured; shared template ~65 s faithful. Nift-only no-op 2.8 s, single page
  4.4–4.6 s, because Nift scans 296k tracked pages.
- All 300,278 HTML routes are covered (papers, people, aliases, volumes,
  venues, events, SIGs, static pages and top-level files). Browser checks
  (Playwright, 390/1280 px) show no overflow/console errors after removing
  external errors in agent; axe-core zero violations on sampled home/paper/
  person/volume pages for both after accessibility CSS/tabindex fixes.
- Incremental and clean generation share the same deterministic page renderer;
  state cache preserves unchanged bytes/mtimes.
- **Scope/limitations:** The faithful migration intentionally retains the
  upstream Python library and `create_hugo_data.py` data-preparation boundary;
  incremental publication is implemented over its generated `build/data` JSON
  and upstream citation assets. Authoritative XML→`build/data` regeneration
  remains a full upstream prep pass in this experiment (not yet incremental),
  which is an important next step for agent maintenance. Full visual parity
  with every upstream interactive widget (metadata correction modal, search,
  publication metadata dialogs) is simplified to static catalogue, citations,
  author/volume/venue/event relationships and external upstream links. Hugo
  baseline ran under a constrained 8 GiB + swap host due Linode plan limits.
- Nift core was not modified.
