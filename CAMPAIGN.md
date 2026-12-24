# ACL Anthology campaign summary — round three (Nift v4.20.0)

- Upstream pinned unchanged: `acl-org/acl-anthology` at `52af33d12cd14ff3fb543df3fd6ff2b00953ffce`. Nift v4.20.0 unchanged.
- Inventory unchanged: 139,893 papers, 150,065 people, 3,573 volumes, 551 venues, 2,334 events, 35 SIGs, 3,773 person aliases, 300,278 HTML routes.
- **Round-three host:** Linode `g6-standard-6` instance 114625411, 6 shared vCPU, 16 GiB RAM, 320 GB SSD, Sydney. Hugo baseline was not repeated; round-two swap-backed Hugo baseline (51m09s complete, 45m47s Hugo, 12.73 GiB RSS) is retained as historical comparison.
- **Pre-change baseline on this host:** faithful prep 390.1 s wall / 1.88 GiB RSS; Nift fresh 93.31 s, warm 39.77 s, no-op 2.08–2.19 s; prep-no-op 0.72 s. Agent prep 320.53 s / 1.98 GiB; Nift fresh 72.67 s, warm 42.60 s, no-op 1.81–2.16 s; prep-no-op 0.86 s.
- **What changed:**
  - Nift `optional-content: true`; compact per-page JSON contexts under `generated/data/<name>.json` injected per template; short keys `t,d,c,h,b`; line-oriented compact `.nift/tracked.json`; flat tracked outputs (`public/<name>.html`, people/volumes/venues/events/SIGs flat) with nginx directory→flat rewrite; static/alias/section routes remain HTML shells instead of leaked YAML frontmatter.
  - Parallel full authoritative export of papers/volumes/people; compact SQLite/state parts; batched bibutils conversion (byte-identical on all 7,146 upstream `.xml`/`.enw` outputs vs baseline); cached citation members at gzip level 3; sendfile/mmap shard assembly with cached hashes.
  - Incremental sync: resolver cache and source fingerprinting via scandir; parallel state parts; incremental people resolver update; fixed volume BibTeX rebuild to use concise authoritative XML no-abstract bib (previous bug included abstracts and falsely dirtied citation bundles on abstract edits); fixed global people-name lookup so people.json author edits propagate to paper pages; incremental citation bundle invalidation; deferred citation bundle workflow; incremental render maps; partial static linking.
- **Final full authoritative run (clean state, final tools):**

| Metric | Faithful | Agent |
| --- | ---: | ---: |
| Preparation wall (incl. interpreter) | 180.05 s | 173.21 s |
| Preparation internal `total_s` | 172.72 s | 166.27 s |
| Load upstream Anthology | 22.08 s | 20.27 s |
| Export authoritative data | 42.12 s | 43.09 s |
| State SQLite/JSON parts | 23.27 s | 23.74 s |
| Citation conversion | 34.33 s | 33.31 s |
| Citation members + assembly + globals | 8.47 s | 7.89 s |
| Content render (papers/people/other) | 44.47 s (17.75/18.77/2.61) | 40.09 s (16.83/16.10/1.82) |
| Static/tracked | 4.77 s | 4.73 s |
| Preparation peak RSS | 1.265 GiB | 1.264 GiB |
| Nift fresh full build | 35.47 s / 349 MiB RSS | 35.66 s / 350 MiB RSS |
| Nift warm full build (`--all`) | 28.19 s / 274 MiB | 27.76 s / 273 MiB |
| Nift no-op (3 reps) | 1.05 / 0.97 / 0.93 s; median **0.97 s** | 1.43 / 0.98 / 0.88 s; median **0.98 s** |
| Prep-only no-op (3 reps) | 0.126 / 0.099 / 0.093 s; ~23 MiB | 0.158 / 0.094 / 0.098 s; ~23 MiB |
| Complete publication (prep + fresh Nift) | **215.52 s (3m36s)** | **208.88 s (3m29s)** |

  Targets: complete publication <240 s met; Nift fresh <90 s met; warm <30 s met (27.8–28.2 s); Nift-only no-op <1 s met on medians (0.97/0.98 s, with first-run variance up to 1.43 s); complete no-op ~1.06–1.08 s, borderline vs <1 s; preparation RSS <1 GiB **not met** (1.26 GiB, dominated by pinned upstream library full load/export); generation RSS <1 GiB met (349–350 MiB); complete single-paper targets <3 s **not met** (core edits 4.3–5.8 s; add/remove 7.8–8.9 s; deferred edit 3.8–4.0 s).
- **Final incremental authoritative matrix (median prep / Nift / total seconds, all verified True):**

| Scenario | Faithful | Agent |
| --- | ---: | ---: |
| No changes | 0.09 / 1.27 / 1.36 | 0.10 / 1.36 / 1.45 |
| Title edit (XML) | 2.89 / 2.15 / 5.05 | 3.04 / 2.24 / 5.28 |
| Abstract edit (XML) | 2.47 / 2.23 / 4.72 | 2.10 / 2.19 / 4.29 |
| 10 paper edits | 3.18 / 2.33 / 5.51 | 4.04 / 2.35 / 6.39 |
| 100 paper edits | 4.42 / 2.26 / 6.67 | 4.95 / 2.21 / 7.16 |
| Author name edit (people.json) | 3.31 / 2.49 / 5.80 | 3.35 / 2.61 / 5.71 |
| Add paper (+new author) | 4.89 / 3.04 / 7.93 | 5.18 / 3.48 / 8.87 |
| Remove added paper | 4.70 / 3.08 / 7.77 | 5.25 / 3.05 / 8.30 |
| Volume metadata edit | 3.01 / 2.31 / 5.33 | 2.73 / 2.17 / 4.91 |
| Shared paper template edit | 0.11 / 17.42 / 17.53 | 0.13 / 18.41 / 18.54 |
| Shared page template edit | 0.12 / 20.98 / 21.09 | 0.16 / 34.80 / 34.95 |
| Shared stylesheet edit | 0.17 / 2.27 / 2.44 | 0.10 / 1.92 / 2.02 |
| Deferred title edit (prep / Nift / total) | 1.85 / 2.15 / 4.00 | 1.71 / 2.12 / 3.83 |
| Deferred finalize complete | 3.34 s | 3.55 s |

  All scenario checks `verified: True`, including authoritative restore, citation bundles/search/state updates, author propagation, added/removed pages and tracked entries, shared dependency rebuilds and deferred finalize. Host variance is material on shared vCPUs (no-op Nift varied 0.88–1.43 s across samples; scenario no-op 1.27–1.36 s).
- **Fresh route verification:** both migrations 0 missing of 300,278 expected routes, 0 missing author IDs, 3,773 aliases, 5 known legacy static extra routes (`/404/`, `/google1675cfdc3c492111/`, `/google8ff8feffd5c8f6ac/`, `/old/`, `/watermark/`), sampled page checks true, citation bundles present.
- **Scaling subsets (Nift only, evenly sampled routes preserving page-type mix, full/warm/no-op/single-edit):**

| Routes | Faithful full / RSS | Faithful no-op / edit | Agent full / RSS | Agent no-op / edit |
| ---: | ---: | ---: | ---: | ---: |
| 10,000 | 2.06 s / 17 MiB | 0.27 / 0.21 s | 1.57 s / 17 MiB | 0.24 / 0.23 s |
| 50,000 | 8.98 s / 51 MiB | 0.17 / 0.22 s | 5.94 s / 50 MiB | 0.21 / 0.25 s |
| 100,000 | 12.84 s / 92 MiB | 0.35 / 0.44 s | 10.28 s / 89 MiB | 0.39 / 0.43 s |
| 200,000 | 26.70 s / 168 MiB | 0.76 / 1.03 s | 23.03 s / 169 MiB | 0.79 / 0.95 s |

  Full build time and memory scale close to linearly (~0.9–1.1× per +100k routes); no-op/edit costs grow with tracked entries and show the 296k scan floor.
- **Correctness/provenance:** Nift v4.20.0 unmodified; full citation conversion byte-identical to upstream helpers; no Hugo-output dependency; `--citation-bundles deferred` available with dirty marker; all benchmark scenarios use authoritative input edits rather than direct output edits. Nift modified-mode same-second timestamp caveat and mode comparison are recorded in the lab report/evidence.
- **Nift incremental modes (single observations unless noted; seconds):**

| Project · mode | No-op | Single edit | Same-second edit | Shared template | Relocation no-op |
| --- | ---: | ---: | ---: | ---: | ---: |
| faithful · modified | 0.95 / 1.05 / 1.28 (3 reps) | 1.21–2.01 (3 reps, all ok) | 1.26 (stale) | 12.39 | 1.23 |
| faithful · hybrid | 21.20 | 13.38 (ok) | 18.92 (ok) | 46.50 | 14.26 |
| faithful · hash | 18.70 | 13.37 (ok) | 15.07 (ok) | 47.01 | 16.48 |
| agent · modified | 1.16 / 0.99 / 1.11 (3 reps) | 1.21–1.37 (3 reps, all ok) | 1.12 (stale) | 17.63 | 1.31 |
| agent · hybrid | 24.62 | 18.49 (ok) | 13.27 (ok) | 48.31 | 18.63 |
| agent · hash | 17.34 | 14.63 (ok) | 13.67 (ok) | 45.51 | 17.15 |

  Mode-switch metadata warmup (full rebuild) was 29.2 s faithful modified / 52.7 s agent modified; hybrid/hash switches took 60–146 s depending on state/cache. `modified` is 10–20× faster at this corpus size; hybrid/hash catch same-second timestamp edits via hashing but pay the per-build cost. Production keeps `modified` and requires timestamp-distinct edits (or hybrid/hash for timestamp-edge correctness). Directory relocation succeeded in all modes. A real cache copy/delete/restore passed for faithful modified (1.07 s no-op restored); for the other mode runs relocation was tested by directory rename rather than full 296k-file copy.

- **Scope/limits:** simplified static catalogue surface relative to full Hugo interactive widgets; external Google CSE; full authoritative prep peak RSS 1.26 GiB above 1 GiB target; mode/scaling/recovery tests reflect a single shared host; no maintainer contact or production deployment change.

Round-three evidence: `lab-evidence/sites/acl-anthology/20261224-v420-r3`.
Public report: https://lab.nift.dev/sites/acl-anthology/

---

# ACL Anthology campaign summary — round two (Nift v4.20.0)

- Upstream pinned: `acl-org/acl-anthology` at `52af33d12cd14ff3fb543df3fd6ff2b00953ffce`.
- Inventory: 139,893 papers, 150,065 people, 3,573 volumes, 551 venues, 2,334 events,
  35 SIGs, 3,773 person aliases; 300,278 HTML routes.
- **Authoritative pipeline:** `tools/prepare.py` invokes `tools/acl_sync.py` under the
  upstream `.venv`; inputs are the pinned `data/xml` + `data/json` tree plus pinned
  `hugo/static` and SCSS only. Previously generated Hugo output is not read. Full
  sync uses pinned upstream conversion helpers once; incremental sync reparses changed
  XML collections with a lightweight resolver, updates an SQLite state database,
  people/venue/event/SIG/search/citation records, and renders only affected pages.
  Citations: per-volume `.bib/.xml/.enw`; consolidated raw BibTeX + shards + gzip
  bundles from cached per-volume/per-collection members (full-corpus raw/shard/
  decompressed gzip bytes verified equal to upstream `create_extra_bib.py`).
  Search: author buckets, ORCID shards, people stats, venue index generated by pipeline.
- **Round-two host:** Linode `g6-standard-6` (114603347), 6 shared vCPU, 16 GiB RAM,
  320 GB SSD, Sydney (`ap-southeast`), Ubuntu 24.04.5, Nift v4.20.0 unchanged.
- **Full authoritative pipeline (same host):** faithful prep 327.17 s wall (316.78 s
  internal; peak RSS 2.40 GiB) + Nift fresh 67.97 s (RSS 1.58 GiB); agent prep
  338.47 s (326.89 s internal; RSS 2.41 GiB) + Nift fresh 65.81 s (RSS 1.58 GiB).
  Warm full Nift: 43.48 s faithful / 50.02 s agent. Complete authoritative
  XML→static pipeline: **6m35s–6m44s**. Prep-only no-op: 0.89 s faithful / 2.27 s
  agent (61 MiB RSS); Nift-only no-op: 2.10/2.00 s faithful, 2.55/2.47 s agent.
  Incremental single-paper preparation peak RSS: **~608 MiB** (both variants).
- **Hugo baseline on 16 GiB (same host):** unconstrained `make site` without added
  swap was OOM-killed during Hugo generation at ~415 s (hugo anon RSS ~15.8 GiB).
  With a 24 GiB swapfile: complete pipeline **51m09s (3,069 s)** = prerequisite
  rebuild 309 s (data prep ~195 s + citation exports ~106 s on same-host earlier
  stage run) + Hugo **45m47s (2,746.8 s)** + sitemap 9.5 s. Hugo peak RSS
  12.73 GiB; swap peak 12.57 GiB; minimum MemAvailable ~1.43 GiB; CPU busy
  fraction 45.1%, steal ticks 49,878 across 2,760 s (~3.1% CPU time). Output
  12.53 GB / 311,111 files. Memory pressure remained material; historical 8 GiB +
  24 GiB swap baseline retained separately (94m46s, 7.31 GiB reported peak RSS).
- **Incremental authoritative scenarios (prep / Nift / total, seconds):**
  - No change: faithful 0.55/2.63/3.18 s; agent 0.60/2.55/3.15 s; verified True.
  - Abstract edit (authoritative XML): faithful 9.22/5.41/14.63 s; agent 7.54/4.94/12.48 s; verified True.
  - Title edit (authoritative XML): faithful 9.30/4.79/14.09 s; agent 7.49/4.93/12.42 s; verified True.
  - Author name edit (authoritative data/json/people.json): faithful 7.88/5.27/13.15 s; agent 6.99/4.58/11.57 s; verified True.
  - Add paper (authoritative XML + new author): faithful 8.58/4.70/13.27 s; agent 8.37/4.54/12.91 s; verified True.
  - Remove added paper (orphan unverified person pruned): faithful 7.73/6.97/14.69 s; agent 7.05/4.38/11.44 s; verified True.
  - Shared template edit (156,560 page.html pages rebuilt; paper.html unchanged): faithful 0.62/43.00/43.63 s; agent 0.78/35.97/36.75 s; verified True.
- **Comparison:** complete authoritative Nift pipeline (6m35–6m44) is ~7.6–7.8×
  faster than swap-backed 16 GiB Hugo complete site (51m09); Nift generation alone
  (66–68 s) is ~40× faster than Hugo generation (2,746.8 s). Nift uses 1.51–1.55 GiB
  generation RSS vs Hugo 12.73 GiB; output is smaller (~4.8 GB vs 12.53 GB).
- **Targets:** Nift fresh <90 s met; warm full <50 s met borderline (43.5/50.0);
  Nift-only no-op <1 s not met (2.0–2.6 s tracked-page scan); complete no-op <2 s
  not met (~3.15 s both variants); single-paper <5 s not met (11.6–14.7 s incl.
  hundreds-of-MB consolidated citation bundles); prep RSS <1 GiB met incrementally
  (~608 MiB) and no-op (61 MiB), not for full authoritative sync (~2.4 GiB due
  upstream library model); generation RSS <1 GiB not met (~1.5 GiB). Correctness
  was not traded for targets.
- **Scope/limitations:** static catalogue/relationship/metadata surface simplified
  relative to full Hugo interactive widgets; external Google CSE search; per-edit
  consolidated citation bundles rewrite 76 MB raw + 77 MB shards + ~60 MB compressed
  members; formal scaling and full-corpus hash/hybrid modes not repeated; shared-vCPU
  single-sample incremental timings show variance; Nift core unmodified.

Round-two evidence: https://github.com/nift-experiments/lab-evidence/tree/73d6e3a295c90c7452945443736da43c8850bf3a/sites/acl-anthology/20261224-v420-r2
Public report: https://lab.nift.dev/sites/acl-anthology/
